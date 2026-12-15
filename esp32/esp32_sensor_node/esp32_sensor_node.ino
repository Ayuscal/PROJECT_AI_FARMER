/*
  AI Farmer - ESP32 DevKit rover node

  Runs on the ESP32 DevKit. The ESP32-CAM is a separate board that only
  streams video; the laptop shows that stream and sends drive commands here.

  - Publishes temperature, humidity and light to the laptop over WiFi/MQTT.
  - Samples the soil with two servo-mounted probes: a soil moisture probe and
    a waterproof DS18B20 temperature probe. Both go down, settle, are read,
    and come back up. Runs every SOIL_AUTO_INTERVAL_S and on command.
  - Soil EC (conductivity) from two metal rods, read with each soil sample:
    through the PH-4502C board (EC_MODE 0, relative) or directly with AC
    excitation (EC_MODE 1, real conductance). The rods are lowered by a relay
    (EC_USE_RELAY 1) or ride on the probe arm (EC_USE_RELAY 0). The laptop
    turns the raw value into uS/cm after calibration (calibrate_ec.py).
  - Drives four wheels through one L298N (left pair on OUT1/OUT2, right pair
    on OUT3/OUT4), plus the pump relay and buzzer.
  - Aims the ESP32-CAM with two servos (pan = side to side, tilt = up/down).
  - Optional HC-SR04 ultrasonic sensor: brakes on its own before an obstacle,
    even if WiFi or the laptop lags (USE_ULTRASONIC in config.h).

  Libraries (Arduino IDE > Library Manager):
    - PubSubClient            by Nick O'Leary
    - ArduinoJson (v7)        by Benoit Blanchon
    - DHT sensor library      by Adafruit  (+ Adafruit Unified Sensor)
    - OneWire                 by Paul Stoffregen    (DS18B20)
    - DallasTemperature       by Miles Burton       (DS18B20)
    - BH1750                  by Christopher Laws   (only if USE_BH1750 = 1)
  No servo library needed: the servo is driven directly with the ESP32's LEDC PWM.
  Board: "ESP32 Dev Module" (esp32 core by Espressif, 2.x or 3.x)

  Topics (NODE_ID = node1 by default):
    farm/node1/sensors     <- every PUBLISH_INTERVAL_MS: environment + robot state
    farm/node1/soil        <- one message per completed soil sample (moisture, soil temperature, EC)
    farm/node1/range       <- {"cm":42.5} 5x per second (only with USE_ULTRASONIC)
    farm/node1/status      <- "online" / "offline" (retained, offline via MQTT last-will)
    farm/node1/ack         <- confirms each command
    farm/node1/cmd/soil    -> {"action":"sample"} | {"action":"down"} | {"action":"up"}
                              | {"action":"angle","deg":90}   (moisture servo, for finding angles)
                              | {"action":"angle","deg":90,"servo":"temp"}   (DS18B20 servo)
    farm/node1/cmd/motor   -> {"action":"forward","speed":180,"ms":500}
                              action: forward | backward | left | right | stop
    farm/node1/cmd/camera  -> {"pan":90,"tilt":80}  (either or both, degrees)
                              | {"center":true}
    farm/node1/cmd/pump    -> {"state":"on","seconds":10}  or  {"state":"off"}
    farm/node1/cmd/buzzer  -> {"ms":300}

  Pin map: see docs/sprint2-mqtt.md ("Wiring") and the #defines below.

  Safety:
    - Wheels refuse to move unless the soil probe is parked up, and any running
      drive stops before a soil sample starts, so the probe is never dragged.
    - Each drive command stops on its own after "ms" (max MOTOR_MAX_MS), so a
      lost connection or a crashed laptop script cannot leave the rover running.
    - Pump stops after at most PUMP_MAX_SECONDS.
    - Wheels and pump stop at once if WiFi or MQTT drops.
    - With USE_ULTRASONIC, "forward" is refused or stopped when something is
      closer than OBSTACLE_STOP_CM. Backward and turning still work, to get out.
*/

#include <WiFi.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <DHT.h>
#include "config.h"

// Defaults for settings added after your config.h was made (copy new lines from config.example.h to change them)
#ifndef USE_DS18B20
  #define USE_DS18B20 1
#endif
#ifndef TEMP_SERVO_SEPARATE
  #define TEMP_SERVO_SEPARATE 0
#endif
#ifndef USE_EC
  #define USE_EC 1
#endif
#ifndef EC_MODE
  #define EC_MODE 0
#endif
#ifndef EC_USE_RELAY
  #define EC_USE_RELAY 1
#endif
#ifndef EC_RELAY_ACTIVE_LOW
  #define EC_RELAY_ACTIVE_LOW 1
#endif
#ifndef EC_LOWER_MS
  #define EC_LOWER_MS 1500
#endif
#ifndef EC_SAMPLES
  #define EC_SAMPLES 20
#endif
#ifndef EC_DIVIDER_RATIO
  #define EC_DIVIDER_RATIO 1.5
#endif
#ifndef EC_SERIES_OHMS
  #define EC_SERIES_OHMS 1000
#endif
#ifndef USE_PUMP
  #define USE_PUMP 0
#endif
#ifndef USE_LDR
  #define USE_LDR 0
#endif
#ifndef TEMP_SERVO_UP_DEG
  #define TEMP_SERVO_UP_DEG 10
#endif
#ifndef TEMP_SERVO_DOWN_DEG
  #define TEMP_SERVO_DOWN_DEG 100
#endif
#if USE_DS18B20
  #include <OneWire.h>
  #include <DallasTemperature.h>
#endif

#if USE_BH1750
  #include <Wire.h>
  #include <BH1750.h>
  BH1750 lightMeter;
#endif
#if USE_EC && EC_USE_RELAY && TEMP_SERVO_SEPARATE
  #error "The EC rod relay and the separate DS18B20 servo both use GPIO22: move one of them"
#endif
#if USE_EC && EC_USE_RELAY && USE_BH1750
  #error "BH1750 (SCL GPIO22) and the EC rod relay (GPIO22) share a pin: move one of them"
#endif
#if USE_EC && EC_MODE == 1 && USE_PUMP
  #error "EC_MODE 1 drives the rods from GPIO26, which is the pump relay: move one of them"
#endif
#if USE_BH1750 && TEMP_SERVO_SEPARATE
  #error "BH1750 (SCL GPIO22) and the DS18B20 servo (GPIO22) share a pin: move one of them"
#endif
#if USE_BH1750 && USE_ULTRASONIC
  #error "BH1750 (SDA GPIO21) and the ultrasonic TRIG (GPIO21) share a pin: move one of them"
#endif

// ---------- Pins (ESP32 DevKit, WROOM module) ----------
#define PIN_DHT       4
#define PIN_SOIL      34     // ADC1 only - ADC2 pins do not work while WiFi is on
#define PIN_LDR       35     // ADC1
#define PIN_SERVO     18     // soil probe servo signal
#define PIN_PAN       19     // camera pan servo (side to side)
#define PIN_TILT      13     // camera tilt servo (up / down)
#define PIN_SOIL_PWR  32     // powers the soil probe only while reading (SOIL_POWER_SWITCHED)
#define PIN_TEMP_SERVO 22    // servo that lowers the DS18B20 probe (TEMP_SERVO_SEPARATE)
#define PIN_DS18B20   5      // DS18B20 data: PH-4502C pin To (probe in its T2 header), 4.7k pull-up to 3.3V (also keeps this boot pin high)
#define PIN_TRIG      21     // HC-SR04 TRIG (USE_ULTRASONIC)
#define PIN_ECHO      39     // HC-SR04 ECHO via 1k/2k divider - input-only pin, 3.3V max
#define PIN_EC_RELAY  22     // relay that lowers the EC rods (EC_USE_RELAY)
#define PIN_EC_SIG    36     // EC_MODE 0: PH-4502C Po via 10k/20k divider; EC_MODE 1: rod A junction
#define PIN_EC_DRV_A  26     // EC_MODE 1 only: 1k resistor to rod A (free because the pump is off)
#define PIN_EC_DRV_B  15     // EC_MODE 1 only: rod B
#define PIN_RELAY     26
#define PIN_BUZZER    23
#define PIN_ENA       25     // L298N ENA - left wheels speed
#define PIN_ENB       33     // L298N ENB - right wheels speed
#define PIN_IN1       27     // left wheels direction
#define PIN_IN2       14
#define PIN_IN3       16     // right wheels direction
#define PIN_IN4       17

// LEDC: motors on channels 0/1 (timer 0, 1 kHz, 8-bit),
// servos on channels 4/5 (timer 2) and 6 (timer 3), all 50 Hz 16-bit,
// so motor and servo timers never clash.
#define MOTOR_PWM_FREQ   1000
#define MOTOR_PWM_BITS   8
#define SERVO_PWM_FREQ   50
#define SERVO_PWM_BITS   16
#define CH_ENA           0
#define CH_ENB           1
#define CH_SERVO         4
#define CH_PAN           5
#define CH_TILT          6
#define CH_TEMP_SERVO    7       // timer 3, shared with tilt (same 50 Hz)
#define SERVO_MIN_US     500     // pulse width at 0 degrees (SG90/MG90S)
#define SERVO_MAX_US     2400    // pulse width at 180 degrees

// ---------- Topics ----------
String T_SENSORS, T_SOIL, T_RANGE, T_STATUS, T_ACK, T_CMD_ALL;

DHT dht(PIN_DHT, DHT22);
#if USE_DS18B20
OneWire oneWire(PIN_DS18B20);
DallasTemperature soilThermo(&oneWire);
#endif
float lastSoilTempC = NAN;
WiFiClient wifiClient;
PubSubClient mqtt(wifiClient);

// ---------- State ----------
unsigned long lastPublish = 0;
unsigned long pumpOffAt = 0;      // 0 = not running
unsigned long motorStopAt = 0;
unsigned long buzzerOffAt = 0;
bool pumpOn = false;
String motorState = "stop";

// Soil probe state machine:
//   up -> lowering -> settling -> (read) -> raising -> up      (a sample)
//   down / manual: held there by command until "up" or "sample"
enum Probe { P_UP, P_LOWERING, P_SETTLING, P_RAISING, P_DOWN, P_MANUAL };
Probe probe = P_UP;
unsigned long probeNextAt = 0;
String sampleTrigger = "auto";
unsigned long lastSampleAt = 0;   // millis() of last completed sample (0 = none yet)
int lastSoilRaw = -1;
int lastSoilPct = -1;

int panDeg = CAM_PAN_CENTER;
int tiltDeg = CAM_TILT_CENTER;

float rangeCm = -1;               // -1 = no echo / sensor off
unsigned long lastRangeAt = 0;
unsigned long lastRangePub = 0;

const char* probeName(Probe p) {
  switch (p) {
    case P_UP: return "up";
    case P_LOWERING: return "lowering";
    case P_SETTLING: return "settling";
    case P_RAISING: return "raising";
    case P_DOWN: return "down";
    default: return "manual";
  }
}

// ---------- PWM helpers (esp32 core 2.x and 3.x) ----------
void pwmSetup(uint8_t pin, uint8_t channel, uint32_t freq, uint8_t bits) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcAttachChannel(pin, freq, bits, channel);
#else
  ledcSetup(channel, freq, bits);
  ledcAttachPin(pin, channel);
#endif
}
void pwmWrite(uint8_t pin, uint8_t channel, uint32_t duty) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcWrite(pin, duty);
#else
  ledcWrite(channel, duty);
#endif
}

// ---------- Actuators ----------
void servoWriteOn(uint8_t pin, uint8_t channel, int deg) {
  deg = constrain(deg, 0, 180);
  uint32_t us = SERVO_MIN_US + (uint32_t)(SERVO_MAX_US - SERVO_MIN_US) * deg / 180;
  uint32_t duty = us * ((1UL << SERVO_PWM_BITS) - 1) / 20000UL;   // 20 ms period
  pwmWrite(pin, channel, duty);
}
void servoWrite(int deg) { servoWriteOn(PIN_SERVO, CH_SERVO, deg); }   // soil probe

void aimCamera(int pan, int tilt) {
  panDeg = constrain(pan, CAM_PAN_MIN, CAM_PAN_MAX);
  tiltDeg = constrain(tilt, CAM_TILT_MIN, CAM_TILT_MAX);
  servoWriteOn(PIN_PAN, CH_PAN, panDeg);
  servoWriteOn(PIN_TILT, CH_TILT, tiltDeg);
}

void ecRods(bool down) {
#if USE_EC && EC_USE_RELAY
  bool level = EC_RELAY_ACTIVE_LOW ? !down : down;
  digitalWrite(PIN_EC_RELAY, level ? HIGH : LOW);
#endif
}

#if USE_EC
// Raw EC reading: EC_MODE 0 -> PH-4502C Po in mV (before the divider),
//                 EC_MODE 1 -> conductance between the rods in microsiemens.
float readEcRaw() {
#if EC_MODE == 0
  long sum = 0;
  for (int i = 0; i < EC_SAMPLES; i++) { sum += analogReadMilliVolts(PIN_EC_SIG); delay(5); }
  return (float)sum / EC_SAMPLES * EC_DIVIDER_RATIO;
#else
  // AC excitation: flip the polarity every reading so the rods don't polarise or plate.
  // Rod A is fed through EC_SERIES_OHMS from DRV_A; the ADC reads rod A.
  double gSum = 0; int n = 0;
  pinMode(PIN_EC_DRV_A, OUTPUT); pinMode(PIN_EC_DRV_B, OUTPUT);
  for (int i = 0; i < EC_SAMPLES; i++) {
    digitalWrite(PIN_EC_DRV_A, HIGH); digitalWrite(PIN_EC_DRV_B, LOW);
    delayMicroseconds(200);
    float v1 = analogReadMilliVolts(PIN_EC_SIG);              // soil drop, A->B
    digitalWrite(PIN_EC_DRV_A, LOW); digitalWrite(PIN_EC_DRV_B, HIGH);
    delayMicroseconds(200);
    float v2 = analogReadMilliVolts(PIN_EC_SIG);              // resistor drop, B->A
    digitalWrite(PIN_EC_DRV_B, LOW);
    const float vcc = 3300.0f;
    // A->B: Rsoil = R*v1/(vcc-v1)   B->A: Rsoil = R*(vcc-v2)/v2   ->  conductance G = 1/Rsoil
    if (v1 > 20 && v1 < vcc - 20) { gSum += (vcc - v1) / (EC_SERIES_OHMS * v1); n++; }
    if (v2 > 20 && v2 < vcc - 20) { gSum += v2 / (EC_SERIES_OHMS * (vcc - v2)); n++; }
    delay(2);
  }
  pinMode(PIN_EC_DRV_A, INPUT); pinMode(PIN_EC_DRV_B, INPUT);   // float the rods between samples
  return n ? (float)(gSum / n * 1e6) : 0.0f;                    // 0 = open circuit (dry or not in soil)
#endif
}
#endif

void soilPower(bool on) {
#if SOIL_POWER_SWITCHED
  digitalWrite(PIN_SOIL_PWR, on ? HIGH : LOW);
#endif
}

bool obstacleAhead() {
#if USE_ULTRASONIC
  return rangeCm > 0 && rangeCm < OBSTACLE_STOP_CM && millis() - lastRangeAt < 500;
#else
  return false;
#endif
}

void readRange() {
#if USE_ULTRASONIC
  digitalWrite(PIN_TRIG, LOW);  delayMicroseconds(2);
  digitalWrite(PIN_TRIG, HIGH); delayMicroseconds(10);
  digitalWrite(PIN_TRIG, LOW);
  unsigned long us = pulseIn(PIN_ECHO, HIGH, 25000UL);   // 25 ms = about 4 m
  rangeCm = us ? us / 58.0f : -1;
  lastRangeAt = millis();
#endif
}

void setRelay(bool on) {
#if USE_PUMP
  bool level = RELAY_ACTIVE_LOW ? !on : on;
  digitalWrite(PIN_RELAY, level ? HIGH : LOW);
#endif
  pumpOn = on;
  if (!on) pumpOffAt = 0;
}

void setMotors(const String& action, int speed) {
  // Commands use 0-255; scale to MOTOR_MAX_DUTY so a high-voltage pack can't overdrive the motors.
  speed = constrain(speed, 0, 255) * MOTOR_MAX_DUTY / 255;
  if (speed > 0 && speed < MOTOR_MIN_DUTY) speed = min(MOTOR_MIN_DUTY, MOTOR_MAX_DUTY);
  bool a1 = LOW, a2 = LOW, b1 = LOW, b2 = LOW;
  if (action == "forward")       { a1 = HIGH; b1 = HIGH; }
  else if (action == "backward") { a2 = HIGH; b2 = HIGH; }
  else if (action == "left")     { a2 = HIGH; b1 = HIGH; }   // spin in place, left
  else if (action == "right")    { a1 = HIGH; b2 = HIGH; }   // spin in place, right
  else                           { speed = 0; }              // stop
  digitalWrite(PIN_IN1, a1); digitalWrite(PIN_IN2, a2);
  digitalWrite(PIN_IN3, b1); digitalWrite(PIN_IN4, b2);
  pwmWrite(PIN_ENA, CH_ENA, speed);
  pwmWrite(PIN_ENB, CH_ENB, speed);
  motorState = (speed == 0) ? "stop" : action;
  if (speed == 0) motorStopAt = 0;
}

void stopDriveAndPump() {
  setRelay(false);
  setMotors("stop", 0);
  digitalWrite(PIN_BUZZER, LOW);
  buzzerOffAt = 0;
}

void ack(const char* cmd, const String& detail) {
  JsonDocument doc;
  doc["cmd"] = cmd;
  doc["result"] = detail;
  doc["uptime_s"] = millis() / 1000;
  char buf[200];
  serializeJson(doc, buf);
  mqtt.publish(T_ACK.c_str(), buf);
}

// ---------- Soil probe ----------
int soilPercent(int raw) {
  long pct = map(raw, SOIL_RAW_DRY, SOIL_RAW_WET, 0, 100);
  return constrain((int)pct, 0, 100);
}

bool probeBusy() { return probe == P_LOWERING || probe == P_SETTLING || probe == P_RAISING; }

void probesDown() {
  servoWrite(SERVO_DOWN_DEG);
#if TEMP_SERVO_SEPARATE
  servoWriteOn(PIN_TEMP_SERVO, CH_TEMP_SERVO, TEMP_SERVO_DOWN_DEG);
#endif
}
void probesUp() {
  servoWrite(SERVO_UP_DEG);
#if TEMP_SERVO_SEPARATE
  servoWriteOn(PIN_TEMP_SERVO, CH_TEMP_SERVO, TEMP_SERVO_UP_DEG);
#endif
}

// Starts a DS18B20 conversion (takes ~750 ms; the result is read later, without blocking).
void requestSoilTemp() {
#if USE_DS18B20
  soilThermo.requestTemperatures();
#endif
}
float readSoilTemp() {
#if USE_DS18B20
  float t = soilThermo.getTempCByIndex(0);
  return (t == DEVICE_DISCONNECTED_C || t < -55 || t > 125) ? NAN : t;
#else
  return NAN;
#endif
}

void startSample(const String& trigger) {
  setMotors("stop", 0);                 // never drag the probes
  sampleTrigger = trigger;
  soilPower(true);
  probesDown();
  ecRods(true);
  probe = P_LOWERING;
  probeNextAt = millis() + max((unsigned long)SERVO_MOVE_MS, (unsigned long)(USE_EC && EC_USE_RELAY ? EC_LOWER_MS : 0));
}

void raiseProbe() {
  soilPower(false);
  probesUp();
  ecRods(false);
  probe = P_RAISING;
  probeNextAt = millis() + SERVO_MOVE_MS;
}

void readAndPublishSoil() {
  long sum = 0; int lo = 4095, hi = 0;
  for (int i = 0; i < SOIL_SAMPLES; i++) {
    int v = analogRead(PIN_SOIL);
    sum += v; lo = min(lo, v); hi = max(hi, v);
    delay(5);
  }
  lastSoilRaw = sum / SOIL_SAMPLES;
  lastSoilPct = soilPercent(lastSoilRaw);
  lastSoilTempC = readSoilTemp();       // conversion was started when the probe reached the soil
  lastSampleAt = millis();

  JsonDocument doc;
  doc["node"] = NODE_ID;
  doc["soil_raw"] = lastSoilRaw;
  doc["soil_pct"] = lastSoilPct;
  doc["spread"] = hi - lo;              // large spread = poor probe contact
  doc["samples"] = SOIL_SAMPLES;
  doc["trigger"] = sampleTrigger;
  if (isnan(lastSoilTempC)) doc["soil_temp_c"] = nullptr;
  else doc["soil_temp_c"] = round(lastSoilTempC * 10) / 10.0;
#if USE_EC
  doc["ec_mode"] = EC_MODE == 0 ? "galvanic" : "ac";
  doc["ec_raw"] = round(readEcRaw() * 10) / 10.0;   // laptop converts to uS/cm with its calibration
  // Temperature for the 25 C correction: DS18B20 in the soil, else the DHT22 air temperature
  float ect = isnan(lastSoilTempC) ? dht.readTemperature() : lastSoilTempC;
  if (isnan(ect)) doc["ec_temp_c"] = nullptr; else doc["ec_temp_c"] = round(ect * 10) / 10.0;
#endif
  doc["uptime_s"] = millis() / 1000;
  char buf[384];
  size_t n = serializeJson(doc, buf);
  mqtt.publish(T_SOIL.c_str(), buf, n);
  Serial.printf("SOIL %s\n", buf);
}

void updateProbe(unsigned long now) {
  if (!probeBusy() || (long)(now - probeNextAt) < 0) return;
  if (probe == P_LOWERING) {
    probe = P_SETTLING;
    probeNextAt = now + max((unsigned long)SOIL_SETTLE_MS, 1000UL);   // DS18B20 needs 750 ms
    requestSoilTemp();
  } else if (probe == P_SETTLING) {
    readAndPublishSoil();
    raiseProbe();
  } else if (probe == P_RAISING) {
    probe = P_UP;
  }
}

// ---------- Incoming commands ----------
void onMessage(char* topic, byte* payload, unsigned int len) {
  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, payload, len);
  String t(topic);
  String cmd = t.substring(t.lastIndexOf('/') + 1);
  Serial.printf("CMD %s: %.*s\n", topic, len, (char*)payload);
  if (err) { ack(cmd.c_str(), String("bad json: ") + err.c_str()); return; }

  if (cmd == "motor") {
    String action = doc["action"] | "stop";
    if (action == "stop") { setMotors("stop", 0); ack("motor", "stop"); return; }
    if (probe != P_UP) { setMotors("stop", 0); ack("motor", String("refused: soil probe is ") + probeName(probe)); return; }
    if (action == "forward" && obstacleAhead()) {
      setMotors("stop", 0);
      ack("motor", "refused: obstacle at " + String(rangeCm, 0) + " cm");
      return;
    }
    int speed = doc["speed"] | 180;
    long ms = doc["ms"] | (long)((doc["seconds"] | 0.5f) * 1000);
    ms = constrain(ms, 50L, (long)MOTOR_MAX_MS);
    bool wasSame = (motorState == action);
    setMotors(action, speed);
    if (motorState == "stop") { ack("motor", "unknown action: " + action); return; }
    motorStopAt = millis() + ms;
    // Teleop repeats the same command every ~150 ms; only ack changes to keep MQTT quiet.
    if (!wasSame) ack("motor", action + " speed " + String(speed) + " for " + String(ms) + "ms");

  } else if (cmd == "soil") {
    String action = doc["action"] | "sample";
    if (action == "sample") {
      if (probeBusy()) { ack("soil", String("busy: ") + probeName(probe)); return; }
      startSample("command");
      ack("soil", "sampling");
    } else if (action == "down") {
      if (probeBusy()) { ack("soil", String("busy: ") + probeName(probe)); return; }
      setMotors("stop", 0);
      soilPower(true);
      probesDown();
      ecRods(true);
      probe = P_DOWN;
      ack("soil", "probe down (wheels locked until up)");
    } else if (action == "up") {
      raiseProbe();
      ack("soil", "raising");
    } else if (action == "angle") {
      if (probeBusy()) { ack("soil", String("busy: ") + probeName(probe)); return; }
      int deg = constrain((int)(doc["deg"] | SERVO_UP_DEG), 0, 180);
      String which = doc["servo"] | "moisture";
      setMotors("stop", 0);
      soilPower(true);
#if TEMP_SERVO_SEPARATE
      if (which == "temp") servoWriteOn(PIN_TEMP_SERVO, CH_TEMP_SERVO, deg);
      else servoWrite(deg);
#else
      servoWrite(deg);
#endif
      probe = P_MANUAL;
      ack("soil", which + " servo at " + String(deg) + " deg (send up to park)");
    } else {
      ack("soil", "unknown action: " + action);
    }

  } else if (cmd == "camera") {
    if (doc["center"] | false) {
      aimCamera(CAM_PAN_CENTER, CAM_TILT_CENTER);
    } else {
      aimCamera(doc["pan"] | panDeg, doc["tilt"] | tiltDeg);
    }
    ack("camera", "pan " + String(panDeg) + " tilt " + String(tiltDeg));

  } else if (cmd == "pump") {
#if !USE_PUMP
    ack("pump", "no pump fitted (USE_PUMP 0)");
    return;
#endif
    String state = doc["state"] | "off";
    if (state == "on") {
      int secs = constrain((int)(doc["seconds"] | 5), 1, PUMP_MAX_SECONDS);
      setRelay(true);
      pumpOffAt = millis() + secs * 1000UL;
      ack("pump", "on for " + String(secs) + "s");
    } else {
      setRelay(false);
      ack("pump", "off");
    }

  } else if (cmd == "buzzer") {
    int ms = constrain((int)(doc["ms"] | 200), 10, 5000);
    digitalWrite(PIN_BUZZER, HIGH);
    buzzerOffAt = millis() + ms;
    ack("buzzer", "beep " + String(ms) + "ms");

  } else {
    ack(cmd.c_str(), "unknown command");
  }
}

// ---------- Connectivity ----------
void connectWiFi() {
  if (WiFi.status() == WL_CONNECTED) return;
  Serial.printf("WiFi: connecting to %s", WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 15000) {
    delay(500); Serial.print(".");
    updateProbe(millis());               // let a running sample finish safely
  }
  Serial.println(WiFi.status() == WL_CONNECTED
                 ? "\nWiFi OK, IP " + WiFi.localIP().toString()
                 : "\nWiFi failed, will retry");
}

void connectMQTT() {
  static unsigned long lastTry = 0;
  if (mqtt.connected() || millis() - lastTry < 3000) return;
  lastTry = millis();
  String clientId = String("ai-farmer-") + NODE_ID;
  Serial.printf("MQTT: connecting to %s:%d ... ", MQTT_HOST, MQTT_PORT);
  if (mqtt.connect(clientId.c_str(), MQTT_USER, MQTT_PASSWORD,
                   T_STATUS.c_str(), 1, true, "offline")) {
    Serial.println("OK");
    mqtt.publish(T_STATUS.c_str(), "online", true);
    mqtt.subscribe(T_CMD_ALL.c_str(), 1);
  } else {
    Serial.printf("failed, state=%d (see PubSubClient.h for codes)\n", mqtt.state());
  }
}

// ---------- Environment sensors ----------
void publishSensors() {
  float t = dht.readTemperature();
  float h = dht.readHumidity();

  JsonDocument doc;
  doc["node"] = NODE_ID;
  doc["uptime_s"] = millis() / 1000;
  if (isnan(t) || isnan(h)) { doc["temperature_c"] = nullptr; doc["humidity_pct"] = nullptr; }
  else { doc["temperature_c"] = round(t * 10) / 10.0; doc["humidity_pct"] = round(h * 10) / 10.0; }
#if USE_BH1750
  float lux = lightMeter.readLightLevel();
  if (lux < 0) doc["light_lux"] = nullptr; else doc["light_lux"] = round(lux);
#elif USE_LDR
  doc["light_raw"] = analogRead(PIN_LDR);   // higher = brighter if LDR is on the 3.3V side
#endif
  // Last completed soil sample (null until the first one)
  if (lastSoilPct >= 0) {
    doc["soil_pct"] = lastSoilPct;
    doc["soil_raw"] = lastSoilRaw;
    doc["soil_age_s"] = (millis() - lastSampleAt) / 1000;
    if (!isnan(lastSoilTempC)) doc["soil_temp_c"] = round(lastSoilTempC * 10) / 10.0;
  } else {
    doc["soil_pct"] = nullptr;
  }
  // While the probe is held down by hand, also send a live reading (for calibration)
  if (probe == P_DOWN || probe == P_MANUAL) {
    doc["soil_live_raw"] = analogRead(PIN_SOIL);
#if USE_DS18B20
    float t = readSoilTemp();            // result of the conversion started 5 s ago
    if (!isnan(t)) doc["soil_live_temp_c"] = round(t * 10) / 10.0;
    requestSoilTemp();
#endif
#if USE_EC
    if (probe == P_DOWN) doc["ec_live_raw"] = round(readEcRaw() * 10) / 10.0;   // for calibrate_ec.py
#endif
  }
  doc["probe"] = probeName(probe);
  doc["pan"] = panDeg;
  doc["tilt"] = tiltDeg;
#if USE_ULTRASONIC
  if (rangeCm > 0) doc["range_cm"] = round(rangeCm); else doc["range_cm"] = nullptr;
#endif
  doc["pump_on"] = pumpOn;
  doc["motor"] = motorState;
  doc["rssi"] = WiFi.RSSI();

  char buf[448];
  size_t n = serializeJson(doc, buf);
  bool ok = mqtt.publish(T_SENSORS.c_str(), buf, n);
  Serial.printf("%s %s\n", ok ? "PUB" : "PUB FAILED", buf);
}

// ---------- Arduino ----------
void setup() {
  Serial.begin(115200);
  delay(200);

#if USE_PUMP
  pinMode(PIN_RELAY, OUTPUT);
#endif
#if USE_EC
#if EC_USE_RELAY
  pinMode(PIN_EC_RELAY, OUTPUT);
  ecRods(false);
#endif
  analogSetPinAttenuation(PIN_EC_SIG, ADC_11db);
#endif
  pinMode(PIN_BUZZER, OUTPUT);
  pinMode(PIN_IN1, OUTPUT); pinMode(PIN_IN2, OUTPUT);
  pinMode(PIN_IN3, OUTPUT); pinMode(PIN_IN4, OUTPUT);
  pwmSetup(PIN_ENA, CH_ENA, MOTOR_PWM_FREQ, MOTOR_PWM_BITS);
  pwmSetup(PIN_ENB, CH_ENB, MOTOR_PWM_FREQ, MOTOR_PWM_BITS);
  pwmSetup(PIN_SERVO, CH_SERVO, SERVO_PWM_FREQ, SERVO_PWM_BITS);
  pwmSetup(PIN_PAN, CH_PAN, SERVO_PWM_FREQ, SERVO_PWM_BITS);
  pwmSetup(PIN_TILT, CH_TILT, SERVO_PWM_FREQ, SERVO_PWM_BITS);
#if TEMP_SERVO_SEPARATE
  pwmSetup(PIN_TEMP_SERVO, CH_TEMP_SERVO, SERVO_PWM_FREQ, SERVO_PWM_BITS);
#endif
  stopDriveAndPump();
  aimCamera(CAM_PAN_CENTER, CAM_TILT_CENTER);
#if SOIL_POWER_SWITCHED
  pinMode(PIN_SOIL_PWR, OUTPUT);
  soilPower(false);
#endif
#if USE_ULTRASONIC
  pinMode(PIN_TRIG, OUTPUT);
  pinMode(PIN_ECHO, INPUT);
#endif
  probesUp();                            // park both probes at power-up
  probe = P_RAISING;
  probeNextAt = millis() + SERVO_MOVE_MS;

  analogReadResolution(12);
  analogSetPinAttenuation(PIN_SOIL, ADC_11db);   // full 0-3.3V range
  analogSetPinAttenuation(PIN_LDR, ADC_11db);
  dht.begin();
#if USE_DS18B20
  soilThermo.begin();
  soilThermo.setResolution(12);          // 0.0625 C steps, 750 ms per reading
  soilThermo.setWaitForConversion(false);
  if (soilThermo.getDeviceCount() == 0) Serial.println("DS18B20 not found: check PH-4502C To -> GPIO5, the 4.7k pull-up to 3.3V, and that the probe is in T2");
#endif
#if USE_BH1750
  Wire.begin(21, 22);
  lightMeter.begin();
#endif

  T_SENSORS = String("farm/") + NODE_ID + "/sensors";
  T_SOIL    = String("farm/") + NODE_ID + "/soil";
  T_RANGE   = String("farm/") + NODE_ID + "/range";
  T_STATUS  = String("farm/") + NODE_ID + "/status";
  T_ACK     = String("farm/") + NODE_ID + "/ack";
  T_CMD_ALL = String("farm/") + NODE_ID + "/cmd/#";

  mqtt.setServer(MQTT_HOST, MQTT_PORT);
  mqtt.setCallback(onMessage);
  mqtt.setBufferSize(512);
  mqtt.setKeepAlive(15);

  connectWiFi();
}

void loop() {
  unsigned long now = millis();

  // Safety timers (signed difference survives millis() rollover)
  if (pumpOffAt && (long)(now - pumpOffAt) >= 0)     { setRelay(false); ack("pump", "auto off"); }
  if (motorStopAt && (long)(now - motorStopAt) >= 0) { setMotors("stop", 0); }
  if (buzzerOffAt && (long)(now - buzzerOffAt) >= 0) { digitalWrite(PIN_BUZZER, LOW); buzzerOffAt = 0; }

  updateProbe(now);

#if USE_ULTRASONIC
  if (now - lastRangeAt >= 60) {
    readRange();
    if (motorState == "forward" && obstacleAhead()) {
      setMotors("stop", 0);
      if (mqtt.connected()) ack("motor", "obstacle stop at " + String(rangeCm, 0) + " cm");
    }
  }
#endif

  // Automatic soil sample, deferred while the rover is driving
  if (SOIL_AUTO_INTERVAL_S > 0 && probe == P_UP && motorState == "stop" &&
      (lastSampleAt == 0 ? now > 15000UL
                         : now - lastSampleAt >= SOIL_AUTO_INTERVAL_S * 1000UL)) {
    startSample("auto");
  }

  if (WiFi.status() != WL_CONNECTED) {
    if (pumpOn || motorState != "stop") stopDriveAndPump();
    connectWiFi();
    return;
  }
  if (!mqtt.connected()) {
    if (pumpOn || motorState != "stop") { Serial.println("MQTT lost: stopping wheels and pump"); stopDriveAndPump(); }
    connectMQTT();
    return;
  }
  mqtt.loop();

#if USE_ULTRASONIC
  if (now - lastRangePub >= 200) {
    lastRangePub = now;
    char rb[40];
    if (rangeCm > 0) snprintf(rb, sizeof rb, "{\"cm\":%.1f}", rangeCm);
    else snprintf(rb, sizeof rb, "{\"cm\":null}");
    mqtt.publish(T_RANGE.c_str(), rb);
  }
#endif

  if (now - lastPublish >= PUBLISH_INTERVAL_MS) {
    lastPublish = now;
    publishSensors();
  }
}
