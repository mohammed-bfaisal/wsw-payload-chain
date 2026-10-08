/*
  esp32cam_serial.ino -- WSW 2026 RESOLVE, Experiment 3 payload camera (AI-Thinker ESP32-CAM).
  Wiring: USB-serial adapter (or the ESP32-CAM-MB board) to U0R/U0T, 5 V + GND. Board: "AI Thinker ESP32-CAM".
  Protocol, 921600 baud 8N1, text commands ending in newline:
    PING          -> "PONG esp32cam"
    SNAP          -> "IMG <nbytes> <ms_capture>\n" + <nbytes> raw JPEG bytes + "\nEND\n"   (one frame, fresh)
    SIZE <n>      -> frame size: 5=QVGA(320x240) 6=CIF 8=VGA(640x480) 9=SVGA 10=XGA   -> "OK size"
    QUALITY <n>   -> JPEG quality 4..63 (lower = better)                               -> "OK quality"
  The photo is taken when SNAP is received; the host (payload computer) times the exposure from its own clock.
*/
#include "esp_camera.h"

#define PWDN_GPIO_NUM 32
#define RESET_GPIO_NUM -1
#define XCLK_GPIO_NUM 0
#define SIOD_GPIO_NUM 26
#define SIOC_GPIO_NUM 27
#define Y9_GPIO_NUM 35
#define Y8_GPIO_NUM 34
#define Y7_GPIO_NUM 39
#define Y6_GPIO_NUM 36
#define Y5_GPIO_NUM 21
#define Y4_GPIO_NUM 19
#define Y3_GPIO_NUM 18
#define Y2_GPIO_NUM 5
#define VSYNC_GPIO_NUM 25
#define HREF_GPIO_NUM 23
#define PCLK_GPIO_NUM 22

static bool camOk = false;

static bool camInit() {
  camera_config_t c = {};
  c.ledc_channel = LEDC_CHANNEL_0; c.ledc_timer = LEDC_TIMER_0;
  c.pin_d0 = Y2_GPIO_NUM; c.pin_d1 = Y3_GPIO_NUM; c.pin_d2 = Y4_GPIO_NUM; c.pin_d3 = Y5_GPIO_NUM;
  c.pin_d4 = Y6_GPIO_NUM; c.pin_d5 = Y7_GPIO_NUM; c.pin_d6 = Y8_GPIO_NUM; c.pin_d7 = Y9_GPIO_NUM;
  c.pin_xclk = XCLK_GPIO_NUM; c.pin_pclk = PCLK_GPIO_NUM; c.pin_vsync = VSYNC_GPIO_NUM; c.pin_href = HREF_GPIO_NUM;
  c.pin_sccb_sda = SIOD_GPIO_NUM; c.pin_sccb_scl = SIOC_GPIO_NUM;
  c.pin_pwdn = PWDN_GPIO_NUM; c.pin_reset = RESET_GPIO_NUM;
  c.xclk_freq_hz = 20000000; c.pixel_format = PIXFORMAT_JPEG;
  c.frame_size = FRAMESIZE_VGA; c.jpeg_quality = 12; c.fb_count = 1;
  c.fb_location = psramFound() ? CAMERA_FB_IN_PSRAM : CAMERA_FB_IN_DRAM;
  c.grab_mode = CAMERA_GRAB_LATEST;
  return esp_camera_init(&c) == ESP_OK;
}

static void snap() {
  uint32_t t0 = millis();
  camera_fb_t* fb = esp_camera_fb_get();            // drop the stale buffer, take a fresh frame
  if (fb) { esp_camera_fb_return(fb); }
  fb = esp_camera_fb_get();
  if (!fb) { Serial.println("ERR capture"); return; }
  Serial.printf("IMG %u %lu\n", (unsigned)fb->len, (unsigned long)(millis() - t0));
  Serial.write(fb->buf, fb->len);
  Serial.print("\nEND\n");
  esp_camera_fb_return(fb);
}

void setup() {
  Serial.begin(921600);
  delay(300);
  camOk = camInit();
  Serial.println(camOk ? "# esp32cam_serial ready" : "# esp32cam_serial CAMERA INIT FAILED");
}

void loop() {
  if (!Serial.available()) return;
  String s = Serial.readStringUntil('\n'); s.trim();
  if (s == "PING") Serial.println("PONG esp32cam");
  else if (s == "SNAP") { if (camOk) snap(); else Serial.println("ERR nocam"); }
  else if (s.startsWith("SIZE ")) { sensor_t* g = esp_camera_sensor_get(); if (g) g->set_framesize(g, (framesize_t)s.substring(5).toInt()); Serial.println("OK size"); }
  else if (s.startsWith("QUALITY ")) { sensor_t* g = esp_camera_sensor_get(); if (g) g->set_quality(g, s.substring(8).toInt()); Serial.println("OK quality"); }
}
