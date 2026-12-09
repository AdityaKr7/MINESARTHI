#pragma once

#include <stdint.h>

constexpr uint8_t CONTROL_PACKET_MARKER = 0xAA;

// IMPORTANT: When the Rover ESP32 connects to Wi-Fi, ESP-NOW must use the
// same Wi-Fi channel as your router/hotspot. Check the Rover Serial Monitor
// ("Wi-Fi connected | channel = X") and set ESPNOW_CHANNEL to match X.
constexpr uint8_t ESPNOW_CHANNEL = 1;

struct __attribute__((packed)) ControlPacket {
  uint8_t marker;
  int8_t x;
  int8_t y;
  uint8_t buttons;
};
