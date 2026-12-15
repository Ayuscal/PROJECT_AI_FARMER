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

// ---- Optional extras (your rover: DHT22 only, so all off) ----
#define USE_BH1750     0      // 1 = BH1750 light sensor on I2C (SDA 21, SCL 22)
#define USE_LDR        0      // 1 = LDR voltage divider on GPIO35
#define USE_PUMP       0      // 1 = water pump relay on GPIO26

// ---- Soil moisture calibration (raw 12-bit ADC values) ----
// Lower the probe (python send_command.py soil down), read soil_raw in dry
// air and in a glass of water, then put those numbers here.
// Resistive fork probes (the two-prong YL-69 type) read about 4095 dry and
// 1200-1800 wet on AO; capacitive v1.2 probes about 3000 dry / 1300 wet.
#define SOIL_RAW_DRY   4095
#define SOIL_RAW_WET   1500

// ---- Soil probe servo ----
// Find these angles with: python send_command.py soil angle 90  (try values)
#define SERVO_UP_DEG          10     // moisture probe lifted clear of the ground (parked)
#define SERVO_DOWN_DEG        100    // probe pushed into the soil
#define SERVO_MOVE_MS         800    // time the servo needs to travel between the two
#define SOIL_SETTLE_MS        2000   // wait after insertion before reading
#define SOIL_SAMPLES          10     // ADC readings averaged per sample
#define SOIL_AUTO_INTERVAL_S  600    // automatic sample every N seconds (0 = only on command)

// Resistive fork probes (YL-69 / HW-103 board) corrode when powered all the time.
// 1 = probe VCC wired to GPIO32 and switched on only while sampling, 0 = VCC on 3.3V.
#define SOIL_POWER_SWITCHED   1

// ---- DS18B20 waterproof soil temperature probe ----
#define USE_DS18B20           1      // data on GPIO5 (wired straight to the DevKit), 4.7k pull-up to 3.3V
// 1 = servo 2 on GPIO22 lowers the DS18B20 and the EC rods (your rover); 0 = the DS18B20 rides on the moisture probe's arm
#define TEMP_SERVO_SEPARATE   1
// Find these with: python send_command.py soil angle 90 --servo temp
#define TEMP_SERVO_UP_DEG     10     // DS18B20 + EC rods lifted clear of the ground
#define TEMP_SERVO_DOWN_DEG   100    // DS18B20 + EC rods pushed into the soil

// ---- Soil EC (conductivity) rods ----
#define USE_EC                1
// 0 = read through the PH-4502C board (Po pin -> 10k/20k divider -> GPIO36).
//     Measures the voltage the two metals make in the soil, not conductance:
//     a relative reading that drifts. Calibration gives a rough uS/cm.
// 1 = AC excitation straight from the ESP32 (no PH-4502C): real conductance,
//     calibrates properly. Rod A via 1k to GPIO26 and to GPIO36, rod B to GPIO15.
#define EC_MODE               0
// 0 = the rods ride on servo 2's arm with the DS18B20 (your rover); 1 = a relay on GPIO22 pushes them down (not with servo 2)
#define EC_USE_RELAY          0
#define EC_RELAY_ACTIVE_LOW   1      // most blue relay boards switch ON with a LOW input
#define EC_LOWER_MS           1500   // time for the relay mechanism to push the rods into the soil
#define EC_SAMPLES            20     // readings averaged per sample
#define EC_DIVIDER_RATIO      1.5    // EC_MODE 0: (10k + 20k) / 20k
#define EC_SERIES_OHMS        1000   // EC_MODE 1: resistor between GPIO26 and rod A

// ---- Camera pan/tilt servos (degrees) ----
// Find the values with: python send_command.py camera 90 90
#define CAM_PAN_CENTER        90     // camera looking straight ahead
#define CAM_PAN_MIN           20
#define CAM_PAN_MAX           160
#define CAM_TILT_CENTER       90     // camera level
#define CAM_TILT_MIN          45     // keep the camera from hitting the chassis
#define CAM_TILT_MAX          135

// ---- Ultrasonic obstacle sensor (HC-SR04, optional) ----
// 1 = fitted (TRIG GPIO21, ECHO GPIO39 through a 1k/2k divider). Not with USE_BH1750.
#define USE_ULTRASONIC        0
#define OBSTACLE_STOP_CM      25     // forward driving stops closer than this

// ---- Timing and safety ----
#define PUBLISH_INTERVAL_MS   5000   // how often environment data is sent
#define PUMP_MAX_SECONDS      30     // pump never runs longer than this per command
#define MOTOR_MAX_MS          3000   // one drive command never runs longer than this
#define MOTOR_MIN_DUTY        120    // below this most gear motors on an L298N just hum
// Full-speed cap (0-255). TT gear motors are rated 3-6 V. The L298N drops about 2 V:
//   2 x 18650 in series (8.4 V full)  -> 255 is fine
//   4 x 18650 in series (16.8 V full) -> use about 100, and MOTOR_MIN_DUTY about 60
#define MOTOR_MAX_DUTY        255

// Set to 1 if your relay board switches ON when the input is LOW
// (most cheap blue 5V relay modules are active-LOW).
#define RELAY_ACTIVE_LOW      1
