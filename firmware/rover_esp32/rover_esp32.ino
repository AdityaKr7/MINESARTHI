#include <Arduino.h>
#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include <DHT.h>
#include "control_packet.h"

// ============================================================================
// 1. MOTOR DRIVER PINS (BTS7960 - matches your existing main.cpp)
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
// 2. SENSOR PINS (Sent to Raspberry Pi 5 over USB Serial @ 115200 baud)
//    NOTE: Use a voltage divider (e.g. 10k + 20k) on MQ-4 & MQ-7 AO pins
//    if powered at 5V so ESP32 GPIO never exceeds 3.3V.
// ============================================================================
constexpr uint8_t PIN_MQ4_AO = 34;  // ADC1_CH6 (Methane CH4)
constexpr uint8_t PIN_MQ7_AO = 35;  // ADC1_CH7 (Carbon Monoxide CO)
constexpr uint8_t PIN_DHT22  = 4;   // Digital 1-wire (Temp & Humidity)
#define DHT_TYPE DHT22

// Clean-air ADC baselines (tune after 2-min preheat in clean air)
constexpr int MQ4_CLEAN_AIR_ADC = 650;
constexpr int MQ7_CLEAN_AIR_ADC = 600;

constexpr uint32_t PWM_FREQUENCY = 20000;
constexpr uint8_t PWM_RESOLUTION = 8;
constexpr uint32_t PACKET_TIMEOUT_MS = 500;
constexpr uint32_t TELEMETRY_INTERVAL_MS = 500;
constexpr size_t USB_CMD_BUF_SIZE = 128;

DHT dht(PIN_DHT22, DHT_TYPE);

portMUX_TYPE packetMux = portMUX_INITIALIZER_UNLOCKED;
ControlPacket pendingPacket = {};
bool packetPending = false;
bool pwmReady = false;
bool emergencyStopped = false;
uint32_t lastPacketMs = 0;
uint32_t lastTelemetryMs = 0;

float lastTempC = 28.0f;
float lastHumPct = 55.0f;
char usbCmdBuf[USB_CMD_BUF_SIZE];
size_t usbCmdLen = 0;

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

void applyControls(const ControlPacket &packet) {
  if (!pwmReady || emergencyStopped) {
    stopMotors();
    return;
  }

  int steering = static_cast<int>(packet.x) * 2;
  int throttle = -static_cast<int>(packet.y) * 2;
  int leftSpeed = throttle + steering;
  int rightSpeed = throttle - steering;
  int largestMagnitude = max(abs(leftSpeed), abs(rightSpeed));

  if (largestMagnitude > 255) {
    leftSpeed = leftSpeed * 255 / largestMagnitude;
    rightSpeed = rightSpeed * 255 / largestMagnitude;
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

float estimateCh4Percent(int rawAdc) {
  int delta = max(0, rawAdc - MQ4_CLEAN_AIR_ADC);
  return constrain(0.10f + (delta / 3400.0f) * 4.90f, 0.0f, 10.0f);
}

float estimateCoPpm(int rawAdc) {
  int delta = max(0, rawAdc - MQ7_CLEAN_AIR_ADC);
  return constrain(2.0f + (delta / 3400.0f) * 178.0f, 0.0f, 1000.0f);
}

void sendTelemetryOverUsb() {
  int mq4Raw = analogRead(PIN_MQ4_AO);
  int mq7Raw = analogRead(PIN_MQ7_AO);
  float t = dht.readTemperature();
  float h = dht.readHumidity();
  if (!isnan(t)) lastTempC = t;
  if (!isnan(h)) lastHumPct = h;

  float ch4Pct = estimateCh4Percent(mq4Raw);
  float coPpm = estimateCoPpm(mq7Raw);

  Serial.printf(
      "{\"type\":\"telemetry\",\"ch4_pct\":%.2f,\"mq4_raw\":%d,"
      "\"co_ppm\":%.1f,\"mq7_raw\":%d,\"temperature\":%.1f,\"humidity\":%.1f,"
      "\"emergency_stop\":%s,\"uptime_ms\":%lu}\n",
      ch4Pct, mq4Raw, coPpm, mq7Raw, lastTempC, lastHumPct,
      emergencyStopped ? "true" : "false",
      static_cast<unsigned long>(millis()));
}

void handleUsbCommandLine(const char *line) {
  String body(line);
  if (body.indexOf("\"stop\"") >= 0 || body.equalsIgnoreCase("STOP")) {
    emergencyStopped = true;
    stopMotors();
    return;
  }

  int sIdx = body.indexOf("\"steering\":");
  int tIdx = body.indexOf("\"throttle\":");
  if (sIdx >= 0 || tIdx >= 0) {
    emergencyStopped = false;
    int steering = sIdx >= 0 ? constrain(body.substring(sIdx + 11).toInt(), -127, 127) : 0;
    int throttle = tIdx >= 0 ? constrain(body.substring(tIdx + 11).toInt(), -127, 127) : 0;
    ControlPacket pkt = {
        CONTROL_PACKET_MARKER,
        static_cast<int8_t>(steering),
        static_cast<int8_t>(-throttle),
        0};
    portENTER_CRITICAL(&packetMux);
    pendingPacket = pkt;
    packetPending = true;
    portEXIT_CRITICAL(&packetMux);
  }
}

void readUsbCommands() {
  while (Serial.available()) {
    char c = static_cast<char>(Serial.read());
    if (c == '\n' || c == '\r') {
      if (usbCmdLen > 0) {
        usbCmdBuf[usbCmdLen] = '\0';
        handleUsbCommandLine(usbCmdBuf);
        usbCmdLen = 0;
      }
    } else if (usbCmdLen < USB_CMD_BUF_SIZE - 1) {
      usbCmdBuf[usbCmdLen++] = c;
    } else {
      usbCmdLen = 0;
    }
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
    Serial.println("# PWM initialization failed; motors remain disabled");
    stopMotors();
  }

  WiFi.mode(WIFI_STA);
  if (esp_wifi_set_ps(WIFI_PS_NONE) != ESP_OK ||
      esp_wifi_set_channel(ESPNOW_CHANNEL, WIFI_SECOND_CHAN_NONE) != ESP_OK ||
      esp_now_init() != ESP_OK ||
      esp_now_register_recv_cb(onDataReceived) != ESP_OK) {
    Serial.println("# ESP-NOW initialization failed");
  } else {
    Serial.printf("# ESP-NOW ready on channel %u | USB telemetry active\n", ESPNOW_CHANNEL);
  }

  lastPacketMs = millis();
}

void loop() {
  readUsbCommands();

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
    if (packet.x != 0 || packet.y != 0) {
      emergencyStopped = false;
    }
    applyControls(packet);
  }

  if (millis() - lastPacketMs > PACKET_TIMEOUT_MS) {
    stopMotors();
  }

  if (millis() - lastTelemetryMs >= TELEMETRY_INTERVAL_MS) {
    lastTelemetryMs = millis();
    sendTelemetryOverUsb();
  }
}
