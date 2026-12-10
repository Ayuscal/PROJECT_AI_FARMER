// Copy this file to config.h (same folder) and fill in your values.
// config.h holds your WiFi and MQTT passwords: keep it out of Git
// (the repo's .gitignore already lists it).
#pragma once

// ---- WiFi ----
#define WIFI_SSID      "YourWiFiName"
#define WIFI_PASSWORD  "YourWiFiPassword"

// ---- MQTT broker (Mosquitto on the ThinkPad) ----
// Use the laptop's LAN IP, e.g. from `ipconfig` (Windows) or `ip a` (Linux).
#define MQTT_HOST      "192.168.1.50"
#define MQTT_PORT      1883
#define MQTT_USER      "esp32node"
#define MQTT_PASSWORD  "change-me"

// ---- Node identity ----
// Topics become farm/<NODE_ID>/...
#define NODE_ID        "node1"

// ---- Light sensor: pick one ----
// 1 = BH1750 on I2C (SDA 21, SCL 22), 0 = LDR voltage divider on GPIO35
#define USE_BH1750     0

// ---- Soil moisture calibration (raw 12-bit ADC values) ----
// Read the raw value with the probe in dry air and in a glass of water,
// then put those numbers here. Capacitive v1.2 probes are usually ~3000 dry / ~1300 wet.
#define SOIL_RAW_DRY   3000
#define SOIL_RAW_WET   1300

// ---- Timing and safety ----
#define PUBLISH_INTERVAL_MS   5000   // how often sensor data is sent
#define PUMP_MAX_SECONDS      30     // pump never runs longer than this per command
#define MOTOR_MAX_SECONDS     10     // motors never run longer than this per command

// Set to 1 if your relay board switches ON when the input is LOW
// (most cheap blue 5V relay modules are active-LOW).
#define RELAY_ACTIVE_LOW      1
