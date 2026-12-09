#include <Arduino.h>
#include <WiFi.h>
#include <WebServer.h>
#include <HTTPClient.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include <DHT.h>
#include "control_packet.h"

// ============================================================================
// 1. WI-FI & RASPBERRY PI 5 KAVACH BACKEND CONFIGURATION (EDIT THESE!)
// ============================================================================
const char *WIFI_SSID = "YOUR_WIFI_SSID";
const char *WIFI_PASS = "YOUR_WIFI_PASSWORD";
// IP address of your Raspberry Pi 5 running kavach/backend/server.py
const char *PI_TELEMETRY_URL = "http://192.168.1.50:8000/api/telemetry/esp32";

// ============================================================================
// 2. MOTOR DRIVER PINS (BTS7960 - matches your existing main.cpp)
// ============================================================================
constexpr uint8_t LEFT_RPWM = 25;
constexpr uint8_t LEFT_LPWM = 26;
constexpr uint8_t LEFT_REN  = 27;
constexpr uint8_t LEFT_LEN  = 14;
constexpr uint8_t RIGHT_RPWM = 32;
constexpr uint8_t RIGHT_LPWM = 33;
constexpr uint8_t RIGHT_REN  = 18;
constexpr uint8_t RIGHT_LEN  = 19;

// ============================================================================
// 3. SENSOR PINS (ADC1 ONLY for analog sensors so Wi-Fi never blocks ADC!)
//    NOTE: Use a voltage divider (e.g. 10k + 20k) on MQ-4 & MQ-7 AO pins
//    if powered at 5V so ESP32 GPIO never exceeds 3.3V.
// ============================================================================
constexpr uint8_t PIN_MQ4_AO = 34;  // ADC1_CH6 (Methane CH4)
constexpr uint8_t PIN_MQ7_AO = 35;  // ADC1_CH7 (Carbon Monoxide CO)
constexpr uint8_t PIN_DHT22  = 4;   // Digital 1-wire (Temp & Humidity)
#define DHT_TYPE DHT22

// Baseline calibration values (adjust after 2-min preheat in clean air)
constexpr int MQ4_CLEAN_AIR_ADC = 650;
constexpr int MQ7_CLEAN_AIR_ADC = 600;

constexpr uint32_t PWM_FREQUENCY = 20000;
constexpr uint8_t PWM_RESOLUTION = 8;
constexpr uint32_t PACKET_TIMEOUT_MS = 500;
constexpr uint32_t TELEMETRY_INTERVAL_MS = 500;

DHT dht(PIN_DHT22, DHT_TYPE);
WebServer webServer(80);

portMUX_TYPE packetMux = portMUX_INITIALIZER_UNLOCKED;
ControlPacket pendingPacket = {};
bool packetPending = false;
bool pwmReady = false;
bool emergencyStopped = false;
uint32_t lastPacketMs = 0;
uint32_t lastTelemetryMs = 0;
uint32_t lastStatusLogMs = 0;

float lastTempC = 28.0f;
float lastHumPct = 55.0f;

void onDataReceived(const esp_now_recv_info_t *, const uint8_t *data, int length) {
  if (length != sizeof(ControlPacket)) return;

  ControlPacket packet;
  memcpy(&packet, data, sizeof(packet));
  if (packet.marker != CONTROL_PACKET_MARKER || packet.x < -127 || packet.y < -127) {
    return;
  }

  portENTER_CRITICAL(&packetMux);
  pendingPacket = packet;
  packetPending = true;
  portEXIT_CRITICAL(&packetMux);
}

void setMotor(uint8_t rpwmPin, uint8_t lpwmPin, int speed) {
  speed = constrain(speed, -255, 255);
  if (speed >= 0) {
    ledcWrite(rpwmPin, speed);
    ledcWrite(lpwmPin, 0);
  } else {
    ledcWrite(rpwmPin, 0);
    ledcWrite(lpwmPin, -speed);
  }
}

void stopMotors() {
  ledcWrite(LEFT_RPWM, 0);
  ledcWrite(LEFT_LPWM, 0);
  ledcWrite(RIGHT_RPWM, 0);
  ledcWrite(RIGHT_LPWM, 0);
  digitalWrite(LEFT_REN, LOW);
  digitalWrite(LEFT_LEN, LOW);
  digitalWrite(RIGHT_REN, LOW);
  digitalWrite(RIGHT_LEN, LOW);
}

void applyControls(int8_t rawX, int8_t rawY) {
  if (!pwmReady || emergencyStopped) {
    stopMotors();
    return;
  }

  int steering = static_cast<int>(rawX) * 2;
  int throttle = -static_cast<int>(rawY) * 2;
  int leftSpeed = throttle + steering;
  int rightSpeed = throttle - steering;
  int largestMagnitude = max(abs(leftSpeed), abs(rightSpeed));

  if (largestMagnitude > 255) {
    leftSpeed = leftSpeed * 255 / largestMagnitude;
    rightSpeed = rightSpeed * 255 / largestMagnitude;
  }

  if (millis() - lastStatusLogMs >= 250) {
    Serial.printf("RX steering=%d throttle=%d left=%d right=%d\n",
                  rawX, throttle, leftSpeed, rightSpeed);
    lastStatusLogMs = millis();
  }

  if (leftSpeed == 0 && rightSpeed == 0) {
    stopMotors();
    return;
  }

  digitalWrite(LEFT_REN, HIGH);
  digitalWrite(LEFT_LEN, HIGH);
  digitalWrite(RIGHT_REN, HIGH);
  digitalWrite(RIGHT_LEN, HIGH);
  setMotor(LEFT_RPWM, LEFT_LPWM, leftSpeed);
  setMotor(RIGHT_RPWM, RIGHT_LPWM, rightSpeed);
}

// Parse small JSON control payload from KAVACH Dashboard via Pi 5:
// {"steering":0,"throttle":60,"action":"drive"}
void handleHttpControl() {
  if (!webServer.hasArg("plain")) {
    webServer.send(400, "application/json", "{\"error\":\"missing body\"}");
    return;
  }
  String body = webServer.arg("plain");
  if (body.indexOf("\"stop\"") >= 0) {
    emergencyStopped = true;
    stopMotors();
    webServer.send(200, "application/json", "{\"status\":\"stopped\"}");
    return;
  }

  emergencyStopped = false;
  int steering = 0;
  int throttle = 0;

  int sIdx = body.indexOf("\"steering\":");
  if (sIdx >= 0) steering = constrain(body.substring(sIdx + 11).toInt(), -127, 127);

  int tIdx = body.indexOf("\"throttle\":");
  if (tIdx >= 0) throttle = constrain(body.substring(tIdx + 11).toInt(), -127, 127);

  ControlPacket pkt = {
      CONTROL_PACKET_MARKER,
      static_cast<int8_t>(steering),
      static_cast<int8_t>(-throttle),
      0};
  portENTER_CRITICAL(&packetMux);
  pendingPacket = pkt;
  packetPending = true;
  portEXIT_CRITICAL(&packetMux);

  webServer.send(200, "application/json", "{\"status\":\"ok\"}");
}

float estimateCh4Percent(int rawAdc) {
  int delta = max(0, rawAdc - MQ4_CLEAN_AIR_ADC);
  // Demo mapping: 0..3400 delta -> 0.10% .. 5.00% CH4 LEL range
  return constrain(0.10f + (delta / 3400.0f) * 4.90f, 0.0f, 10.0f);
}

float estimateCoPpm(int rawAdc) {
  int delta = max(0, rawAdc - MQ7_CLEAN_AIR_ADC);
  // Demo mapping: 0..3400 delta -> 2.0 .. 180.0 ppm CO
  return constrain(2.0f + (delta / 3400.0f) * 178.0f, 0.0f, 1000.0f);
}

void sendTelemetryToPi() {
  if (WiFi.status() != WL_CONNECTED) return;

  int mq4Raw = analogRead(PIN_MQ4_AO);
  int mq7Raw = analogRead(PIN_MQ7_AO);
  float t = dht.readTemperature();
  float h = dht.readHumidity();
  if (!isnan(t)) lastTempC = t;
  if (!isnan(h)) lastHumPct = h;

  float ch4Pct = estimateCh4Percent(mq4Raw);
  float coPpm = estimateCoPpm(mq7Raw);

  String json = "{";
  json += "\"ch4_pct\":" + String(ch4Pct, 2) + ",";
  json += "\"mq4_raw\":" + String(mq4Raw) + ",";
  json += "\"co_ppm\":" + String(coPpm, 1) + ",";
  json += "\"mq7_raw\":" + String(mq7Raw) + ",";
  json += "\"temperature\":" + String(lastTempC, 1) + ",";
  json += "\"humidity\":" + String(lastHumPct, 1) + ",";
  json += "\"rssi\":" + String(WiFi.RSSI()) + ",";
  json += "\"rover_ip\":\"" + WiFi.localIP().toString() + "\",";
  json += "\"emergency_stop\":" + String(emergencyStopped ? "true" : "false") + ",";
  json += "\"uptime_ms\":" + String(millis());
  json += "}";

  HTTPClient http;
  http.setTimeout(350);
  if (http.begin(PI_TELEMETRY_URL)) {
    http.addHeader("Content-Type", "application/json");
    http.POST(json);
    http.end();
  }
}

void setup() {
  Serial.begin(115200);

  pinMode(LEFT_REN, OUTPUT);
  pinMode(LEFT_LEN, OUTPUT);
  pinMode(RIGHT_REN, OUTPUT);
  pinMode(RIGHT_LEN, OUTPUT);
  stopMotors();

  analogReadResolution(12);
  analogSetPinAttenuation(PIN_MQ4_AO, ADC_11db);
  analogSetPinAttenuation(PIN_MQ7_AO, ADC_11db);
  dht.begin();

  pwmReady =
      ledcAttach(LEFT_RPWM, PWM_FREQUENCY, PWM_RESOLUTION) &&
      ledcAttach(LEFT_LPWM, PWM_FREQUENCY, PWM_RESOLUTION) &&
      ledcAttach(RIGHT_RPWM, PWM_FREQUENCY, PWM_RESOLUTION) &&
      ledcAttach(RIGHT_LPWM, PWM_FREQUENCY, PWM_RESOLUTION);
  if (!pwmReady) {
    Serial.println("PWM initialization failed; motors remain disabled");
    stopMotors();
  }

  WiFi.mode(WIFI_STA);
  esp_wifi_set_ps(WIFI_PS_NONE);
  WiFi.begin(WIFI_SSID, WIFI_PASS);

  Serial.print("Connecting to Wi-Fi");
  uint32_t wifiStart = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - wifiStart < 12000) {
    delay(250);
    Serial.print(".");
  }
  Serial.println();

  if (WiFi.status() == WL_CONNECTED) {
    Serial.printf("Wi-Fi connected! IP=%s | channel=%u\n",
                  WiFi.localIP().toString().c_str(), WiFi.channel());
  } else {
    Serial.println("Wi-Fi timeout; falling back to ESPNOW_CHANNEL only");
    esp_wifi_set_channel(ESPNOW_CHANNEL, WIFI_SECOND_CHAN_NONE);
  }

  if (esp_now_init() == ESP_OK) {
    esp_now_register_recv_cb(onDataReceived);
    Serial.println("ESP-NOW receiver active");
  }

  webServer.on("/control", HTTP_POST, handleHttpControl);
  webServer.begin();
  lastPacketMs = millis();
}

void loop() {
  webServer.handleClient();

  ControlPacket packet;
  bool hasPacket = false;

  portENTER_CRITICAL(&packetMux);
  if (packetPending) {
    packet = pendingPacket;
    packetPending = false;
    hasPacket = true;
  }
  portEXIT_CRITICAL(&packetMux);

  if (hasPacket) {
    lastPacketMs = millis();
    // Button bit 0x01 or 0x10 can clear emergency stop if user uses physical joystick
    if (packet.x != 0 || packet.y != 0) {
      emergencyStopped = false;
    }
    applyControls(packet.x, packet.y);
  }

  if (millis() - lastPacketMs > PACKET_TIMEOUT_MS) {
    stopMotors();
  }

  if (millis() - lastTelemetryMs >= TELEMETRY_INTERVAL_MS) {
    lastTelemetryMs = millis();
    sendTelemetryToPi();
  }
}
