// Board: XIAO ESP32S3 Sense
// Arduino-ESP32 3.x or 4.x
// PSRAM: OPI PSRAM
// 고해상도 저프레임 스트리밍 버전

#include <Arduino.h>
#include <WiFi.h>
#include <WiFiUdp.h>
#include <ctype.h>
#include <errno.h>
#include <math.h>
#include "esp_camera.h"
#include "esp_http_server.h"
#include "wifi_secrets.h"

// ========================================
// 좌우 모듈 선택
// true  : 왼쪽
// false : 오른쪽
// ========================================

constexpr bool IS_LEFT_MODULE = false;

constexpr char const* MODULE =
    IS_LEFT_MODULE ? "left" : "right";

const IPAddress PI_ADDRESS(192, 168, 50, 1);

const IPAddress SENSOR_ADDRESS(
    192, 168, 50, IS_LEFT_MODULE ? 2 : 3);

const IPAddress SUBNET_MASK(255, 255, 255, 0);

constexpr uint16_t PI_PORT = 5005;
constexpr uint16_t LOCAL_PORT = 5006;

// C4001 레이더 설정
constexpr int RADAR_RX = 44;  // D7 <- C4001 TX
constexpr int RADAR_TX = 43;  // D6 -> C4001 RX
constexpr int RADAR_BAUD = 9600;

// ========================================
// 고해상도 카메라 설정
// ========================================

constexpr framesize_t CAMERA_FRAME_SIZE = FRAMESIZE_VGA;
constexpr int CAMERA_JPEG_QUALITY = 20;
constexpr int CAMERA_XCLK = 10000000;
constexpr int CAMERA_FB_COUNT = 1;
constexpr int CAMERA_FRAME_DELAY = 200;
constexpr int CAMERA_MAX_RETRY = 5;

HardwareSerial radar(1);
WiFiUDP udp;

httpd_handle_t server = nullptr;

bool cameraReady = false;
bool udpReady = false;

uint32_t radarSeq = 0;
uint32_t pingSeq = 0;
uint32_t lastPingAt = 0;
uint32_t pingStartedUs = 0;
uint32_t lastNetworkAttempt = 0;

bool pingPending = false;


// ========================================
// 카메라 영상 스트리밍
// ========================================

esp_err_t streamHandler(httpd_req_t* request) {

  esp_err_t status = httpd_resp_set_type(
      request,
      "multipart/x-mixed-replace;boundary=frame");

  if (status != ESP_OK) return status;

  httpd_resp_set_hdr(request, "Cache-Control", "no-store");

  int failedFrames = 0;
  bool firstFrame = true;

  uint32_t frameCount = 0;
  uint32_t lastFpsAt = millis();

  Serial.println("[CAMERA] Stream connected");

  while (WiFi.status() == WL_CONNECTED) {

    camera_fb_t* frame = esp_camera_fb_get();

    // 프레임 캡처 실패 시 재시도
    if (!frame) {

      failedFrames++;

      Serial.printf(
          "[CAMERA] Capture failed (%d/%d)\n",
          failedFrames,
          CAMERA_MAX_RETRY);

      if (failedFrames >= CAMERA_MAX_RETRY) {
        Serial.println("[CAMERA] Stream closed");
        return ESP_FAIL;
      }

      delay(100);
      continue;
    }

    failedFrames = 0;

    // 첫 프레임의 실제 해상도 확인
    if (firstFrame) {

      Serial.printf(
          "[CAMERA] Actual resolution: %u x %u\n",
          static_cast<unsigned>(frame->width),
          static_cast<unsigned>(frame->height));

      Serial.printf(
          "[CAMERA] JPEG frame size: %u bytes\n",
          static_cast<unsigned>(frame->len));

      firstFrame = false;
    }

    char header[96];

    const int size = snprintf(
        header,
        sizeof(header),
        "--frame\r\n"
        "Content-Type: image/jpeg\r\n"
        "Content-Length: %u\r\n\r\n",
        static_cast<unsigned>(frame->len));

    status = httpd_resp_send_chunk(
        request, header, size);

    // JPEG 이미지 전송
    if (status == ESP_OK) {

      status = httpd_resp_send_chunk(
          request,
          reinterpret_cast<const char*>(frame->buf),
          frame->len);
    }

    // 사용한 프레임 버퍼 반환
    esp_camera_fb_return(frame);

    if (status == ESP_OK) {

      status = httpd_resp_send_chunk(
          request, "\r\n", 2);
    }

    if (status != ESP_OK) {

      Serial.println("[CAMERA] Stream disconnected");

      return status;
    }

    // 실제 영상 전송 FPS 측정
    frameCount++;

    const uint32_t now = millis();

    if (now - lastFpsAt >= 5000) {

      const float fps =
          frameCount * 1000.0f / (now - lastFpsAt);

      Serial.printf(
          "[CAMERA] Stream FPS: %.2f\n", fps);

      frameCount = 0;
      lastFpsAt = now;
    }

    // 고해상도 영상 전송 부하 감소
    delay(CAMERA_FRAME_DELAY);
  }

  return ESP_FAIL;
}


// ========================================
// 카메라 웹 페이지
// ========================================

esp_err_t indexHandler(httpd_req_t* request) {

  httpd_resp_set_type(
      request, "text/html; charset=utf-8");

  return httpd_resp_sendstr(
      request,
      "<!doctype html>"
      "<html>"
      "<head>"
      "<title>Rear Detection Camera</title>"
      "</head>"
      "<body style='background:#111;color:white;text-align:center;'>"
      "<h2>Rear Detection Camera</h2>"
      "<img src='/stream' style='max-width:100%;height:auto;'>"
      "</body>"
      "</html>");
}


// ========================================
// 카메라 초기화
// ========================================

bool startCamera() {

  if (!psramFound()) {

    Serial.println(
        "[CAMERA] OPI PSRAM unavailable");

    return false;
  }

  Serial.printf(
      "[CAMERA] PSRAM total: %u bytes\n",
      static_cast<unsigned>(ESP.getPsramSize()));

  Serial.printf(
      "[CAMERA] PSRAM free: %u bytes\n",
      static_cast<unsigned>(ESP.getFreePsram()));

  camera_config_t config = {};

  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer = LEDC_TIMER_0;

  // XIAO ESP32-S3 Sense 카메라 핀
  config.pin_d0 = 15;
  config.pin_d1 = 17;
  config.pin_d2 = 18;
  config.pin_d3 = 16;
  config.pin_d4 = 14;
  config.pin_d5 = 12;
  config.pin_d6 = 11;
  config.pin_d7 = 48;

  config.pin_xclk = 10;
  config.pin_pclk = 13;
  config.pin_vsync = 38;
  config.pin_href = 47;

  config.pin_sccb_sda = 40;
  config.pin_sccb_scl = 39;

  config.pin_pwdn = -1;
  config.pin_reset = -1;

  // 카메라 클럭 감소
  config.xclk_freq_hz = CAMERA_XCLK;

  // JPEG 이미지 사용
  config.pixel_format = PIXFORMAT_JPEG;

  // 고해상도 설정
  config.frame_size = CAMERA_FRAME_SIZE;
  config.jpeg_quality = CAMERA_JPEG_QUALITY;

  // 연속 캡처 부하 감소
  config.fb_count = CAMERA_FB_COUNT;
  config.fb_location = CAMERA_FB_IN_PSRAM;
  config.grab_mode = CAMERA_GRAB_WHEN_EMPTY;

  const esp_err_t status =
      esp_camera_init(&config);

  if (status != ESP_OK) {

    Serial.printf(
        "[CAMERA] Init failed: 0x%x\n", status);

    return false;
  }

  delay(200);

  Serial.println("[CAMERA] Initialization successful");

  // 카메라 센서 정보
  sensor_t* sensor = esp_camera_sensor_get();

  if (sensor) {

    Serial.printf(
        "[CAMERA] Sensor PID: 0x%04X\n",
        static_cast<unsigned>(sensor->id.PID));
  }

  Serial.println("[CAMERA] Requested resolution: VGA (640 x 480)");

  Serial.printf(
      "[CAMERA] JPEG Quality: %d\n",
      CAMERA_JPEG_QUALITY);

  Serial.printf(
      "[CAMERA] XCLK: %d Hz\n",
      CAMERA_XCLK);

  Serial.printf(
      "[CAMERA] Buffer count: %d\n",
      CAMERA_FB_COUNT);

  Serial.printf(
      "[CAMERA] Frame delay: %d ms\n",
      CAMERA_FRAME_DELAY);

  Serial.printf(
      "[CAMERA] Remaining PSRAM: %u bytes\n",
      static_cast<unsigned>(ESP.getFreePsram()));

  return true;
}


// ========================================
// HTTP 서버 시작
// ========================================

void startHttp() {

  httpd_config_t config = HTTPD_DEFAULT_CONFIG();

  config.stack_size = 8192;
  config.send_wait_timeout = 5;

  if (httpd_start(&server, &config) != ESP_OK) {

    server = nullptr;

    Serial.println("[HTTP] Server start failed");

    return;
  }

  httpd_uri_t root = {};

  root.uri = "/";
  root.method = HTTP_GET;
  root.handler = indexHandler;

  httpd_uri_t stream = {};

  stream.uri = "/stream";
  stream.method = HTTP_GET;
  stream.handler = streamHandler;

  if (httpd_register_uri_handler(server, &root) != ESP_OK ||
      httpd_register_uri_handler(server, &stream) != ESP_OK) {

    httpd_stop(server);
    server = nullptr;

    return;
  }

  Serial.printf(
      "[CAMERA] http://%s/stream\n",
      WiFi.localIP().toString().c_str());
}


// ========================================
// UDP 데이터 전송
// ========================================

bool sendUdp(const char* message, size_t size) {

  if (!udpReady ||
      WiFi.status() != WL_CONNECTED ||
      !udp.beginPacket(PI_ADDRESS, PI_PORT)) {

    return false;
  }

  udp.write(
      reinterpret_cast<const uint8_t*>(message),
      size);

  return udp.endPacket() == 1;
}


// ========================================
// C4001 레이더 데이터 전송
// ========================================

void sendRadar(
    bool detected,
    float distance,
    float speed,
    long energy) {

  char message[256];

  const int size = snprintf(
      message,
      sizeof(message),
      "{\"module\":\"%s\","
      "\"seq\":%lu,"
      "\"timestamp_ms\":%lu,"
      "\"valid\":true,"
      "\"detected\":%s,"
      "\"distance_m\":%.3f,"
      "\"speed_mps\":%.3f,"
      "\"energy\":%ld}",

      MODULE,
      static_cast<unsigned long>(radarSeq++),
      static_cast<unsigned long>(millis()),
      detected ? "true" : "false",
      distance,
      speed,
      energy);

  if (size > 0 &&
      static_cast<size_t>(size) < sizeof(message)) {

    sendUdp(message, size);
  }
}


// ========================================
// 문자열 공백 제거
// ========================================

char* trim(char* text) {

  while (isspace(static_cast<unsigned char>(*text))) {

    ++text;
  }

  size_t size = strlen(text);

  while (size &&
         isspace(
             static_cast<unsigned char>(text[size - 1]))) {

    text[--size] = '\0';
  }

  return text;
}


// ========================================
// 실수 데이터 파싱
// ========================================

bool parseFloatField(char* text, float& value) {

  char* end;

  errno = 0;

  value = strtof(text, &end);

  return text != end &&
         *end == '\0' &&
         errno != ERANGE &&
         isfinite(value);
}


// ========================================
// C4001 레이더 데이터 분석
// ========================================

void parseRadarLine(char* line) {

  char* fields[6];

  size_t count = 0;
  char* field = line;

  while (field && count < 6) {

    char* comma = strchr(field, ',');

    if (comma) {

      *comma = '\0';
    }

    fields[count++] = trim(field);

    field = comma ? comma + 1 : nullptr;
  }

  if (count < 2 ||
      strcmp(fields[0], "$DFDMD") != 0) {

    return;
  }

  // 감지 객체 없음
  if (strcmp(fields[1], "0") == 0) {

    sendRadar(false, 0, 0, 0);

    return;
  }

  if (count < 6) return;

  char* end;

  const long targetCount =
      strtol(fields[1], &end, 10);

  if (*end != '\0' || targetCount <= 0) {

    return;
  }

  float distance;
  float speed;

  if (!parseFloatField(fields[3], distance) ||
      distance <= 0 ||
      !parseFloatField(fields[4], speed)) {

    return;
  }

  errno = 0;

  const long energy =
      strtol(fields[5], &end, 10);

  if (fields[5] == end ||
      *end != '\0' ||
      errno == ERANGE) {

    return;
  }

  sendRadar(true, distance, speed, energy);
}


// ========================================
// C4001 UART 데이터 수신
// ========================================

void readRadar() {

  static char line[192];

  static size_t length = 0;
  static bool overflow = false;

  while (radar.available()) {

    const int byte = radar.read();

    if (byte < 0) break;

    if (byte == '\n' || byte == '\r') {

      if (length && !overflow) {

        line[length] = '\0';

        parseRadarLine(line);
      }

      length = 0;
      overflow = false;

    } else if (length < sizeof(line) - 1) {

      line[length++] = static_cast<char>(byte);

    } else {

      overflow = true;
    }
  }
}


// ========================================
// Raspberry Pi UDP 지연시간 측정
// ========================================

void handlePing(uint32_t now) {

  if (!udpReady) return;

  int size = udp.parsePacket();

  if (size > 0) {

    char expected[24];

    const int expectedSize = snprintf(
        expected,
        sizeof(expected),
        "PONG:%lu",
        static_cast<unsigned long>(pingSeq));

    char reply[24];

    const bool fromPi =
        udp.remoteIP() == PI_ADDRESS &&
        udp.remotePort() == PI_PORT;

    if (size < static_cast<int>(sizeof(reply))) {

      const int read = udp.read(
          reinterpret_cast<uint8_t*>(reply),
          size);

      if (fromPi &&
          pingPending &&
          read == expectedSize &&
          memcmp(reply, expected, expectedSize) == 0) {

        Serial.printf(
            "[UDP] RTT %.2f ms\n",
            (micros() - pingStartedUs) / 1000.0);

        pingPending = false;
      }
    }

    while (udp.available()) {

      udp.read();
    }
  }

  if (pingPending &&
      micros() - pingStartedUs >= 800000UL) {

    Serial.println("[UDP] PONG timeout");

    pingPending = false;
  }

  if (now - lastPingAt >= 1000) {

    lastPingAt = now;

    char message[24];

    const int count = snprintf(
        message,
        sizeof(message),
        "PING:%lu",
        static_cast<unsigned long>(++pingSeq));

    pingStartedUs = micros();

    pingPending = sendUdp(message, count);
  }
}


// ========================================
// Wi-Fi 설정 확인
// ========================================

constexpr bool WIFI_CONFIGURED =
    sizeof(WIFI_PASSWORD) >= 9;


// ========================================
// 초기 설정
// ========================================

void setup() {

  Serial.begin(115200);

  Serial.println();
  Serial.println("==============================");
  Serial.println("Rear Detection Module");
  Serial.printf("Module: %s\n", MODULE);
  Serial.println("Mode: High Resolution");
  Serial.println("==============================");

  if (!WIFI_CONFIGURED) {

    Serial.println(
        "[WIFI] Run Pi5/setup_pi_hotspot.sh --sync-esp32"
        " or update wifi_secrets.h.");

    return;
  }

  // C4001 레이더 초기화
  radar.begin(
      RADAR_BAUD,
      SERIAL_8N1,
      RADAR_RX,
      RADAR_TX);

  delay(700);

  radar.print("sensorStop\r\n");
  delay(700);

  radar.print("setRunApp 1\r\n");
  delay(1200);

  radar.print("sensorStart\r\n");
  delay(500);

  while (radar.available()) {

    radar.read();
  }

  // 카메라 초기화
  cameraReady = startCamera();

  // Wi-Fi 초기화
  WiFi.mode(WIFI_STA);

  WiFi.setSleep(false);
  WiFi.setAutoReconnect(true);

  if (!WiFi.config(
          SENSOR_ADDRESS,
          PI_ADDRESS,
          SUBNET_MASK)) {

    Serial.println("[WIFI] Static configuration failed");
  }

  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  Serial.println("[WIFI] Connecting to Raspberry Pi");
}


// ========================================
// 메인 루프
// ========================================

void loop() {

  if (!WIFI_CONFIGURED) {

    delay(1000);

    return;
  }

  const uint32_t now = millis();

  if (WiFi.status() == WL_CONNECTED) {

    if ((!udpReady || (cameraReady && !server)) &&
        now - lastNetworkAttempt >= 1000) {

      lastNetworkAttempt = now;

      if (!udpReady) {

        udpReady = udp.begin(LOCAL_PORT) == 1;

        if (udpReady) {

          Serial.printf(
              "[WIFI] %s at %s\n",
              MODULE,
              WiFi.localIP().toString().c_str());
        }
      }

      if (cameraReady && !server) {

        startHttp();
      }
    }

    handlePing(now);

  } else if (udpReady) {

    udp.stop();

    udpReady = false;
    pingPending = false;
  }

  // 카메라 전송 속도와 별개로 레이더 처리
  readRadar();

  delay(1);
}