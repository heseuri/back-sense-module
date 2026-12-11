// Board: ESP32-S3, Arduino-ESP32 3.x or 4.x.
#include <Arduino.h>
#include "config.h"
#include "led_icons.h"
#include <Adafruit_DotStar.h>
#include <esp_arduino_version.h>
#if ESP_ARDUINO_VERSION_MAJOR >= 4
#include <BLE.h>
#else
#include <BLEDevice.h>
#include <BLEServer.h>
#include <BLEUtils.h>
#endif

constexpr int LEFT_MOTOR_GPIO = 6;   // D5
constexpr int RIGHT_MOTOR_GPIO = 2;  // D1
constexpr int MATRIX_DATA_GPIO = 44; // D7
constexpr int MATRIX_CLOCK_GPIO = 8; // D9
Adafruit_DotStar matrix(64, MATRIX_DATA_GPIO, MATRIX_CLOCK_GPIO, DOTSTAR_BGR);

constexpr char DEVICE_NAME[] = "RearAlert-Wrist";
constexpr char SERVICE_UUID[] = "4fafc201-1fb5-459e-8fcc-c5c9c331914b";
constexpr char LEVEL_UUID[] = "beb5483e-36e1-4688-b7f5-ea07361b26a8";
constexpr uint32_t BLE_STALE_MS = 1200;
constexpr uint32_t PWM_HZ = 2000;
constexpr uint8_t PWM_BITS = 8;

struct Command {
  uint8_t left = 0;
  uint8_t right = 0;
  uint32_t receivedAt = 0;
  bool valid = false;
  bool legacy = false;
  uint16_t eventId = 0;
  uint16_t ttl = BLE_STALE_MS;
  uint8_t icon = 0;
  uint8_t leftPulse = 0;
  uint8_t rightPulse = 0;
  uint8_t displayLevel = 0;
};
portMUX_TYPE commandLock = portMUX_INITIALIZER_UNLOCKED;
Command command;
bool advertiseAgain = false;

// BLE 폴링 상태와 1회 진동 이벤트는 별도로 저장한다.
uint16_t lastEventId = 0;
uint32_t lastEventAt = 0;
uint8_t pendingLeft = 0;
uint8_t pendingRight = 0;

void receivePacket(const uint8_t* bytes, size_t length) {
  const bool legacy = length == 2;
  if (!bytes || (!legacy && (length != 15 || bytes[0] != 0xA1))) return;
  const uint8_t left = bytes[legacy ? 0 : 5];
  const uint8_t right = bytes[legacy ? 1 : 6];
  if (left > 3 || right > 3) return;
  const uint32_t now = millis();
  Command next;
  next.left = left;
  next.right = right;
  next.receivedAt = now;
  next.valid = true;
  next.legacy = legacy;
  next.displayLevel = max(left, right);
  if (!legacy) {
    next.eventId = bytes[3] | (uint16_t(bytes[4]) << 8);
    next.leftPulse = bytes[7];
    next.rightPulse = bytes[8];
    next.icon = bytes[9];
    next.ttl = bytes[13] | (uint16_t(bytes[14]) << 8);
    if (next.ttl == 0 || next.ttl > BLE_STALE_MS || next.icon >= 9 ||
        next.leftPulse > 3 || next.rightPulse > 3) return;
    if ((bytes[10] & 1) == 0) next.eventId = 0;
  }
  portENTER_CRITICAL(&commandLock);
  if (next.eventId && (next.eventId != lastEventId || now - lastEventAt > 60000)) {
    lastEventId = next.eventId;
    lastEventAt = now;
    pendingLeft = next.leftPulse;
    pendingRight = next.rightPulse;
  }
  command = next;
  portEXIT_CRITICAL(&commandLock);
}

void disconnected() {
  portENTER_CRITICAL(&commandLock);
  command.valid = false;
  pendingLeft = pendingRight = 0;
  lastEventId = 0;
  advertiseAgain = true;
  portEXIT_CRITICAL(&commandLock);
}

#if ESP_ARDUINO_VERSION_MAJOR < 4
class Receiver : public BLECharacteristicCallbacks {
  void onWrite(BLECharacteristic* characteristic) override {
    const auto bytes = characteristic->getValue();
    receivePacket(reinterpret_cast<const uint8_t*>(bytes.c_str()), bytes.length());
  }
};

class Connection : public BLEServerCallbacks {
  void onDisconnect(BLEServer*) override { disconnected(); }
};

Receiver receiver;
Connection connection;
#endif

struct Motor {
  int gpio;
  bool pwmReady = false;
  uint8_t level = 0;
  uint32_t startedAt = 0;
  int previousDuty = -1;

  void begin() {
    pinMode(gpio, OUTPUT);
    digitalWrite(gpio, LOW);
    pwmReady = ledcAttach(gpio, PWM_HZ, PWM_BITS);
    if (!pwmReady) Serial.printf("[MOTOR] PWM unavailable on GPIO %d\n", gpio);
  }

  void update(uint8_t nextLevel, uint32_t now, bool legacy, bool fresh) {
    if (!fresh) level = 0;
    if ((legacy && nextLevel != level) || (!legacy && nextLevel)) {
      level = nextLevel;
      startedAt = now;
    }
    const uint32_t phase = now - startedAt;
    uint8_t duty = 0;
    if (level) {
      const uint16_t cycle = MOTOR_ON_MS[level] + MOTOR_GAP_MS[level];
      if (legacy || phase < uint32_t(cycle) * MOTOR_REPEATS[level]) {
        if (phase % cycle < MOTOR_ON_MS[level]) duty = PWM_DUTY[level];
      } else {
        level = 0;
      }
    }
    if (pwmReady && duty != previousDuty) {
      ledcWrite(gpio, duty);
      previousDuty = duty;
    }
  }
};

Motor leftMotor{LEFT_MOTOR_GPIO};
Motor rightMotor{RIGHT_MOTOR_GPIO};
uint8_t pixelIndex(uint8_t row, uint8_t col) {
  if (MATRIX_MIRROR) col = 7 - col;
  for (uint8_t turn = 0; turn < MATRIX_ROTATION; ++turn) {
    const uint8_t oldRow = row;
    row = col;
    col = 7 - oldRow;
  }
  if (MATRIX_SERPENTINE && row % 2) col = 7 - col;
  return row * 8 + col;
}

void updateMatrix(uint8_t level, uint8_t icon, uint32_t now) {
  static uint8_t shownLevel = 255;
  static uint8_t shownIcon = 255;
  if (BLINK_MS[level] && now % BLINK_MS[level] >= BLINK_MS[level] * 3 / 4) level = 0;
  if (level == shownLevel && icon == shownIcon) return;
  shownLevel = level;
  shownIcon = icon;
  matrix.setBrightness(LED_BRIGHTNESS[level]);
  const uint8_t* rgb = LED_RGB[level];
  const uint32_t color = matrix.Color(rgb[0], rgb[1], rgb[2]);
  for (uint8_t row = 0; row < 8; ++row) {
    for (uint8_t col = 0; col < 8; ++col) {
      matrix.setPixelColor(pixelIndex(row, col), ICONS[icon][row] & (0x80 >> col)
                           ? color : 0);
    }
  }
  matrix.show();
}

void setup() {
  Serial.begin(115200);
  leftMotor.begin();
  rightMotor.begin();
  matrix.begin();
  updateMatrix(0, 0, 0);

  #if ESP_ARDUINO_VERSION_MAJOR >= 4
  if (!BLE.begin(DEVICE_NAME)) {
    Serial.println("[BLE] Init failed");
    return;
  }
  BLEServer server = BLE.createServer();
  if (!server) return;
  server.onDisconnect([](BLEServer, const BLEConnInfo&, uint8_t) { disconnected(); });
  BLEService service = server.createService(SERVICE_UUID);
  if (!service) return;
  BLECharacteristic levels = service.createCharacteristic(
      LEVEL_UUID, BLEProperty::Write | BLEProperty::WriteNR, BLEPermission::WriteOpen);
  if (!levels) return;
  levels.onWrite([](BLECharacteristic characteristic, const BLEConnInfo&) {
    size_t length = 0;
    const uint8_t* bytes = characteristic.getValue(&length);
    receivePacket(bytes, length);
  });
  if (!server.start()) return;
  BLEAdvertising advertising = BLE.getAdvertising();
  advertising.addServiceUUID(SERVICE_UUID);
  advertising.setScanResponse(true);
  if (!advertising.start()) return;
  #else
  BLEDevice::init(DEVICE_NAME);
  BLEServer* server = BLEDevice::createServer();
  server->setCallbacks(&connection);
  BLEService* service = server->createService(SERVICE_UUID);
  BLECharacteristic* levels = service->createCharacteristic(
      LEVEL_UUID, BLECharacteristic::PROPERTY_WRITE | BLECharacteristic::PROPERTY_WRITE_NR);
  levels->setCallbacks(&receiver);
  service->start();
  BLEAdvertising* advertising = BLEDevice::getAdvertising();
  advertising->addServiceUUID(SERVICE_UUID);
  advertising->setScanResponse(true);
  BLEDevice::startAdvertising();
  #endif
  Serial.println("[BLE] RearAlert-Wrist ready");
}

void loop() {
  portENTER_CRITICAL(&commandLock);
  const Command received = command;
  const uint8_t leftPulse = pendingLeft;
  const uint8_t rightPulse = pendingRight;
  pendingLeft = pendingRight = 0;
  const bool restartAdvertising = advertiseAgain;
  advertiseAgain = false;
  portEXIT_CRITICAL(&commandLock);

  const uint32_t now = millis();
  const bool fresh = received.valid && now - received.receivedAt < received.ttl;
  const uint8_t left = received.legacy ? received.left : leftPulse;
  const uint8_t right = received.legacy ? received.right : rightPulse;
  leftMotor.update(fresh ? left : 0, now, received.legacy, fresh);
  rightMotor.update(fresh ? right : 0, now, received.legacy, fresh);
  updateMatrix(fresh ? received.displayLevel : 0, received.icon, now);
  if (restartAdvertising) {
    #if ESP_ARDUINO_VERSION_MAJOR >= 4
    BLE.startAdvertising();
    #else
    BLEDevice::startAdvertising();
    #endif
  }
  delay(5);
}
