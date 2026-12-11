#pragma once
#include <Arduino.h>

constexpr bool MATRIX_SERPENTINE = false;
constexpr bool MATRIX_MIRROR = false;
constexpr uint8_t MATRIX_ROTATION = 0;  // 0~3, 90도 단위
constexpr uint8_t LED_BRIGHTNESS[] = {0, 12, 18, 24};
constexpr uint8_t LED_RGB[][3] = {{0,0,0}, {240,190,0}, {255,65,0}, {255,0,0}};
constexpr uint16_t BLINK_MS[] = {0, 0, 0, 500};
constexpr uint8_t PWM_DUTY[] = {0, 125, 190, 255};
constexpr uint16_t MOTOR_ON_MS[] = {0, 150, 200, 300};
constexpr uint16_t MOTOR_GAP_MS[] = {0, 0, 150, 150};
constexpr uint8_t MOTOR_REPEATS[] = {0, 1, 2, 3};
