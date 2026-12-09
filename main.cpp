#include <Arduino.h>
#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include "control_packet.h"

// Each BTS7960 controls one motor. Change these pins to match your wiring.
constexpr uint8_t LEFT_RPWM = 25;
constexpr uint8_t LEFT_LPWM = 26;
constexpr uint8_t LEFT_REN = 27;
constexpr uint8_t LEFT_LEN = 14;
constexpr uint8_t RIGHT_RPWM = 32;
constexpr uint8_t RIGHT_LPWM = 33;
constexpr uint8_t RIGHT_REN = 18;
constexpr uint8_t RIGHT_LEN = 19;

constexpr uint32_t PWM_FREQUENCY = 20000;
constexpr uint8_t PWM_RESOLUTION = 8;
constexpr uint32_t PACKET_TIMEOUT_MS = 500;

portMUX_TYPE packetMux = portMUX_INITIALIZER_UNLOCKED;
ControlPacket pendingPacket = {};
bool packetPending = false;
bool pwmReady = false;
uint32_t lastPacketMs = 0;
uint32_t lastStatusLogMs = 0;

void onDataReceived(const esp_now_recv_info_t *, const uint8_t *data, int length) {
  if (length != sizeof(ControlPacket)) {
    return;
  }

  ControlPacket packet;
  memcpy(&packet, data, sizeof(packet));
  if (packet.marker != CONTROL_PACKET_MARKER ||
      packet.x < -127 || packet.y < -127) {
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
  if (!pwmReady) {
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

  if (millis() - lastStatusLogMs >= 250) {
    Serial.printf("RX steering=%d throttle=%d left=%d right=%d\n",
                  packet.x, throttle, leftSpeed, rightSpeed);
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

void setup() {
  Serial.begin(115200);

  pinMode(LEFT_REN, OUTPUT);
  pinMode(LEFT_LEN, OUTPUT);
  pinMode(RIGHT_REN, OUTPUT);
  pinMode(RIGHT_LEN, OUTPUT);
  stopMotors();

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
  if (esp_wifi_set_ps(WIFI_PS_NONE) != ESP_OK) {
    Serial.println("Wi-Fi power-save disable failed; motors remain disabled");
    return;
  }

  if (esp_wifi_set_channel(ESPNOW_CHANNEL, WIFI_SECOND_CHAN_NONE) != ESP_OK) {
    Serial.println("ESP-NOW channel setup failed; motors remain disabled");
    return;
  }

  if (esp_now_init() != ESP_OK) {
    Serial.println("ESP-NOW initialization failed; motors remain disabled");
    return;
  }

  if (esp_now_register_recv_cb(onDataReceived) != ESP_OK) {
    Serial.println("ESP-NOW receive callback setup failed; motors remain disabled");
    return;
  }

  lastPacketMs = millis();
}

void loop() {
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
    applyControls(packet);
  }

  if (millis() - lastPacketMs > PACKET_TIMEOUT_MS) {
    stopMotors();
  }
}
