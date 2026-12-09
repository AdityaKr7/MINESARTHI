#include <Arduino.h>
#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include <ctype.h>
#include <stdlib.h>
#include <string.h>
#include "control_packet.h"

// ESP32 WROOM 30-pin controller wiring
constexpr uint8_t PIN_X = 34;
constexpr uint8_t PIN_Y = 35;
constexpr uint8_t PIN_SW = 32;
constexpr uint8_t PIN_B1 = 33;
constexpr uint8_t PIN_B2 = 25;
constexpr uint8_t PIN_B3 = 26;
constexpr uint8_t PIN_B4 = 27;

constexpr uint32_t SERIAL_TEST_PULSE_MS = 500;
constexpr uint32_t STATUS_INTERVAL_MS = 500;
constexpr size_t COMMAND_BUFFER_SIZE = 32;
constexpr uint8_t BROADCAST_ADDRESS[] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};

int xCenter = 2048;
int yCenter = 2048;
int testSteering = 0;
int testThrottle = 0;
uint32_t serialTestStartedMs = 0;
uint32_t lastStatusMs = 0;
uint32_t lastSendErrorLogMs = 0;
bool espNowReady = false;
bool serialTestActive = false;
char commandBuffer[COMMAND_BUFFER_SIZE];
size_t commandLength = 0;
bool commandOverflow = false;

int normalizeAxis(int rawValue, int centerValue, bool invertAxis) {
  int offset = rawValue - centerValue;
  int maxNegative = centerValue;
  int maxPositive = 4095 - centerValue;

  if (abs(offset) <= 24) {
    return 0;
  }

  if (offset < 0) {
    int scaled = map(offset, -maxNegative, 0, -127, 0);
    return invertAxis ? -scaled : scaled;
  }

  int scaled = map(offset, 0, maxPositive, 0, 127);
  return invertAxis ? -scaled : scaled;
}

void calibrateJoystickCenter() {
  constexpr int SAMPLE_COUNT = 32;
  long xTotal = 0;
  long yTotal = 0;

  for (int i = 0; i < SAMPLE_COUNT; ++i) {
    xTotal += analogRead(PIN_X);
    yTotal += analogRead(PIN_Y);
    delay(2);
  }

  xCenter = xTotal / SAMPLE_COUNT;
  yCenter = yTotal / SAMPLE_COUNT;
}

bool initializeEspNow() {
  if (!WiFi.mode(WIFI_STA) ||
      esp_wifi_set_ps(WIFI_PS_NONE) != ESP_OK ||
      esp_wifi_set_channel(ESPNOW_CHANNEL, WIFI_SECOND_CHAN_NONE) != ESP_OK) {
    Serial.println("ESP-NOW Wi-Fi setup failed");
    return false;
  }

  if (esp_now_init() != ESP_OK) {
    Serial.println("ESP-NOW initialization failed");
    return false;
  }

  esp_now_peer_info_t peer = {};
  memcpy(peer.peer_addr, BROADCAST_ADDRESS, sizeof(BROADCAST_ADDRESS));
  peer.channel = ESPNOW_CHANNEL;
  peer.encrypt = false;

  if (esp_now_add_peer(&peer) != ESP_OK) {
    Serial.println("ESP-NOW broadcast peer setup failed");
    return false;
  }

  return true;
}

bool parseAxis(char *text, int &value) {
  char *end = nullptr;
  long parsed = strtol(text, &end, 10);
  while (*end != '\0' && isspace(static_cast<unsigned char>(*end))) {
    ++end;
  }

  if (end == text || *end != '\0' || parsed < -127 || parsed > 127) {
    return false;
  }

  value = static_cast<int>(parsed);
  return true;
}

void handleSerialCommand(char *line) {
  char *comma = strchr(line, ',');
  if (comma == nullptr || strchr(comma + 1, ',') != nullptr) {
    Serial.println("Use steering,throttle (each -127 to 127); positive throttle is forward");
    return;
  }
  *comma = '\0';

  int steering = 0;
  int throttle = 0;
  if (!parseAxis(line, steering) || !parseAxis(comma + 1, throttle)) {
    Serial.println("Invalid command. Use steering,throttle from -127 to 127");
    return;
  }

  testSteering = steering;
  testThrottle = throttle;
  serialTestStartedMs = millis();
  serialTestActive = true;
  Serial.printf("Serial test pulse: steering=%d throttle=%d for %lu ms\n",
                testSteering, testThrottle,
                static_cast<unsigned long>(SERIAL_TEST_PULSE_MS));
}

void readSerialCommands() {
  while (Serial.available()) {
    char incoming = static_cast<char>(Serial.read());
    if (incoming == '\n' || incoming == '\r') {
      if (!commandOverflow && commandLength > 0) {
        commandBuffer[commandLength] = '\0';
        handleSerialCommand(commandBuffer);
      }
      commandLength = 0;
      commandOverflow = false;
    } else if (commandLength < COMMAND_BUFFER_SIZE - 1) {
      commandBuffer[commandLength++] = incoming;
    } else {
      commandOverflow = true;
    }
  }
}

void setup() {
  Serial.begin(115200);
  Serial.println("RC controller ready. Serial test: steering,throttle (e.g. 0,80)");

  pinMode(PIN_SW, INPUT_PULLUP);
  pinMode(PIN_B1, INPUT_PULLUP);
  pinMode(PIN_B2, INPUT_PULLUP);
  pinMode(PIN_B3, INPUT_PULLUP);
  pinMode(PIN_B4, INPUT_PULLUP);

  analogReadResolution(12);
  analogSetPinAttenuation(PIN_X, ADC_11db);
  analogSetPinAttenuation(PIN_Y, ADC_11db);
  calibrateJoystickCenter();

  espNowReady = initializeEspNow();
  if (espNowReady) {
    Serial.printf("ESP-NOW ready on channel %u\n", ESPNOW_CHANNEL);
  }
}

void loop() {
  readSerialCommands();

  int xAxis = 0;
  int yAxis = 0;
  uint8_t buttons = 0;
  bool usingSerialTest = serialTestActive &&
                         millis() - serialTestStartedMs < SERIAL_TEST_PULSE_MS;

  if (usingSerialTest) {
    xAxis = testSteering;
    yAxis = -testThrottle;
  } else {
    serialTestActive = false;
    xAxis = normalizeAxis(analogRead(PIN_X), xCenter, false);
    yAxis = normalizeAxis(analogRead(PIN_Y), yCenter, false);

    if (digitalRead(PIN_SW) == LOW) buttons |= 0x01;
    if (digitalRead(PIN_B1) == LOW) buttons |= 0x02;
    if (digitalRead(PIN_B2) == LOW) buttons |= 0x04;
    if (digitalRead(PIN_B3) == LOW) buttons |= 0x08;
    if (digitalRead(PIN_B4) == LOW) buttons |= 0x10;
  }

  if (espNowReady) {
    ControlPacket packet = {
        CONTROL_PACKET_MARKER,
        static_cast<int8_t>(xAxis),
        static_cast<int8_t>(yAxis),
        buttons};

    if (esp_now_send(BROADCAST_ADDRESS,
                     reinterpret_cast<const uint8_t *>(&packet),
                     sizeof(packet)) != ESP_OK &&
        millis() - lastSendErrorLogMs >= 1000) {
      Serial.println("ESP-NOW control packet send failed");
      lastSendErrorLogMs = millis();
    }
  }

  if (millis() - lastStatusMs >= STATUS_INTERVAL_MS) {
    Serial.printf("TX steering=%d throttle=%d buttons=0x%02X source=%s\n",
                  xAxis, -yAxis, buttons,
                  usingSerialTest ? "serial-test" : "joystick");
    lastStatusMs = millis();
  }

  delay(20);
}
