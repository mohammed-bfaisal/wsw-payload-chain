/*
  esp32_mpu6050.ino -- WSW 2026 RESOLVE, Experiment 3 ADCS sensor (ESP32 + MPU6050 on I2C).
  Wiring: SDA=GPIO21, SCL=GPIO22, 3V3, GND, AD0 low (address 0x68). No library needed (raw registers).
  The MPU6050 has accelerometer + gyro only (no magnetometer, no fusion): the host computes roll/pitch with a Madgwick
  IMU filter; yaw is integrated from the gyro and drifts (stated in the report). mx,my,mz are sent as 0.
  Serial 921600 8N1. Commands: HELP | INFO | START | STOP | RATE <hz> | GYROCAL (hold still 2 s)
  CSV header "t,ax,ay,az,gx,gy,gz,mx,my,mz": t seconds since START, accel m/s^2, gyro deg/s (bias removed), mag 0.
*/
#include <Wire.h>

static const uint8_t MPU = 0x68;
static bool streaming = false;
static uint32_t rateHz = 100, t0us = 0, nextUs = 0;
static float gb[3] = {0, 0, 0};

static void wr(uint8_t r, uint8_t v) { Wire.beginTransmission(MPU); Wire.write(r); Wire.write(v); Wire.endTransmission(); }
static bool rd(uint8_t r, uint8_t* b, size_t n) {
  Wire.beginTransmission(MPU); Wire.write(r);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom((int)MPU, (int)n) != (int)n) return false;
  for (size_t i = 0; i < n; i++) b[i] = Wire.read();
  return true;
}
static int16_t be(const uint8_t* b) { return (int16_t)((b[0] << 8) | b[1]); }

static bool initImu() {
  uint8_t id = 0;
  if (!rd(0x75, &id, 1)) return false;                          // WHO_AM_I: 0x68 (some clones 0x70/0x72)
  wr(0x6B, 0x80); delay(100); wr(0x6B, 0x01); delay(50);        // reset, PLL gyro clock
  wr(0x1A, 0x03);                                               // DLPF ~44 Hz
  wr(0x1B, 0x08);                                               // gyro +-500 dps (65.5 LSB/dps)
  wr(0x1C, 0x08);                                               // accel +-4 g   (8192 LSB/g)
  return true;
}

static bool sample(float* o) {                                  // ax ay az gx gy gz
  uint8_t b[14];
  if (!rd(0x3B, b, 14)) return false;
  o[0] = be(b) / 8192.0f * 9.80665f; o[1] = be(b + 2) / 8192.0f * 9.80665f; o[2] = be(b + 4) / 8192.0f * 9.80665f;
  o[3] = be(b + 8) / 65.5f - gb[0]; o[4] = be(b + 10) / 65.5f - gb[1]; o[5] = be(b + 12) / 65.5f - gb[2];
  return true;
}

static void gyroCal() {
  double s[3] = {0, 0, 0}; int n = 0; float o[6];
  gb[0] = gb[1] = gb[2] = 0;
  for (int i = 0; i < 400; i++) { if (sample(o)) { s[0] += o[3]; s[1] += o[4]; s[2] += o[5]; n++; } delay(5); }
  if (n) { gb[0] = s[0] / n; gb[1] = s[1] / n; gb[2] = s[2] / n; }
  Serial.printf("# GYROCAL n=%d bias=%.3f %.3f %.3f dps\n", n, gb[0], gb[1], gb[2]);
}

void setup() {
  Serial.begin(921600);
  Wire.begin(21, 22); Wire.setClock(400000);
  delay(300);
  if (!initImu()) { Serial.println("# MPU6050 NOT FOUND (check SDA=21 SCL=22 3V3 GND)"); return; }
  Serial.println("# esp32_mpu6050 ready mag=NONE");
  gyroCal();
}

void loop() {
  if (Serial.available()) {
    String s = Serial.readStringUntil('\n'); s.trim();
    if (s == "START") { Serial.println("t,ax,ay,az,gx,gy,gz,mx,my,mz"); t0us = micros(); nextUs = t0us; streaming = true; }
    else if (s == "STOP") streaming = false;
    else if (s.startsWith("RATE ")) { rateHz = constrain(s.substring(5).toInt(), 1, 200); Serial.printf("# RATE %lu\n", (unsigned long)rateHz); }
    else if (s == "GYROCAL") gyroCal();
    else if (s == "INFO" || s == "HELP") Serial.printf("# esp32_mpu6050 mag=NONE rate=%luHz\n", (unsigned long)rateHz);
  }
  if (streaming && (int32_t)(micros() - nextUs) >= 0) {
    nextUs += 1000000UL / rateHz;
    float o[6];
    if (sample(o))
      Serial.printf("%.4f,%.4f,%.4f,%.4f,%.3f,%.3f,%.3f,0,0,0\n", (micros() - t0us) * 1e-6f, o[0], o[1], o[2], o[3], o[4], o[5]);
  }
}
