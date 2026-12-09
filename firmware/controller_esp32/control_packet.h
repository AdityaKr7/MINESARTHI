#pragma once

#include <stdint.h>

constexpr uint8_t CONTROL_PACKET_MARKER = 0xAA;

// Match this to your Wi-Fi router/hotspot channel printed by rover_esp32.ino
constexpr uint8_t ESPNOW_CHANNEL = 1;

struct __attribute__((packed)) ControlPacket {
  uint8_t marker;
  int8_t x;
  int8_t y;
  uint8_t buttons;
};
