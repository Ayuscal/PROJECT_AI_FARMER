/*
  AI Farmer - ESP32 sensor node (Sprint 2)

  Publishes sensor readings to Mosquitto on the laptop over WiFi/MQTT, and
  listens for pump / motor / buzzer commands coming back from the laptop.

  Libraries (Arduino IDE > Library Manager):
    - PubSubClient            by Nick O'Leary
    - ArduinoJson (v7)        by Benoit Blanchon
    - DHT sensor library      by Adafruit  (+ Adafruit Unified Sensor)
    - BH1750                  by Christopher Laws   (only if USE_BH1750 = 1)
  Board: "ESP32 Dev Module" (esp32 core by Espressif, 2.x or 3.x)

  Topics (NODE_ID = node1 by default):
    farm/node1/sensors     <- ESP32 publishes JSON every PUBLISH_INTERVAL_MS
    farm/node1/status      <- "online" / "offline" (retained, offline via MQTT last-will)
    farm/node1/ack         <- ESP32 confirms each command it ran
    farm/node1/cmd/pump    -> {"state":"on","seconds":10}  or  {"state":"off"}
    farm/node1/cmd/motor   -> {"action":"forward","speed":180,"seconds":2}
                              action: forward | backward | left | right | stop
    farm/node1/cmd/buzzer  -> {"ms":300}

  Wiring (change the #defines below if yours differs):
    DHT22 data        GPIO4   (10k pull-up to 3.3V if your module has none)
    Soil moisture AO  GPIO34  (ADC1 - ADC2 pins do NOT work while WiFi is on)
    LDR divider       GPIO35  (ADC1)        or BH1750 on SDA 21 / SCL 22
    Relay IN (pump)   GPIO26
    Buzzer            GPIO23
    L298N ENA / ENB   GPIO25 / GPIO33  (remove the ENA/ENB jumpers for speed control)
    L298N IN1..IN4    GPIO27, GPIO14, GPIO16, GPIO17
    Tie ESP32 GND to the L298N / battery GND.

  Safety: the pump and motors always stop on their own after the commanded
  time (capped by PUMP_MAX_SECONDS / MOTOR_MAX_SECONDS), and stop at once if
  the MQTT connection to the laptop drops.
*/

#include <WiFi.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <DHT.h>
#include "config.h"

#if USE_BH1750
  #include <Wire.h>
  #include <BH1750.h>
  BH1750 lightMeter;
#endif

// ---------- Pins ----------
#define PIN_DHT       4
#define PIN_SOIL      34
#define PIN_LDR       35
#define PIN_RELAY     26
#define PIN_BUZZER    23
#define PIN_ENA       25
#define PIN_ENB       33
#define PIN_IN1       27
#define PIN_IN2       14
#define PIN_IN3       16
#define PIN_IN4       17

#define PWM_FREQ      1000
#define PWM_RES_BITS  8          // duty 0..255

// ---------- Topics ----------
String T_SENSORS, T_STATUS, T_ACK, T_CMD_ALL;

DHT dht(PIN_DHT, DHT22);
WiFiClient wifiClient;
PubSubClient mqtt(wifiClient);

unsigned long lastPublish = 0;
unsigned long pumpOffAt = 0;      // 0 = pump not running
unsigned long motorStopAt = 0;    // 0 = motors not running
unsigned long buzzerOffAt = 0;
bool pumpOn = false;
String motorState = "stop";

// ---------- PWM helpers (esp32 core 2.x and 3.x) ----------
void pwmSetup(uint8_t pin, uint8_t channel) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcAttach(pin, PWM_FREQ, PWM_RES_BITS);
#else
  ledcSetup(channel, PWM_FREQ, PWM_RES_BITS);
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
void setRelay(bool on) {
  bool level = RELAY_ACTIVE_LOW ? !on : on;
  digitalWrite(PIN_RELAY, level ? HIGH : LOW);
  pumpOn = on;
  if (!on) pumpOffAt = 0;
}

void setMotors(const String& action, int speed) {
  speed = constrain(speed, 0, 255);
  bool a1 = LOW, a2 = LOW, b1 = LOW, b2 = LOW;
  if (action == "forward")       { a1 = HIGH; b1 = HIGH; }
  else if (action == "backward") { a2 = HIGH; b2 = HIGH; }
  else if (action == "left")     { a2 = HIGH; b1 = HIGH; }   // spin left
  else if (action == "right")    { a1 = HIGH; b2 = HIGH; }   // spin right
  else                           { speed = 0; }              // stop
  digitalWrite(PIN_IN1, a1); digitalWrite(PIN_IN2, a2);
  digitalWrite(PIN_IN3, b1); digitalWrite(PIN_IN4, b2);
  pwmWrite(PIN_ENA, 0, speed);
  pwmWrite(PIN_ENB, 1, speed);
  motorState = (speed == 0) ? "stop" : action;
  if (speed == 0) motorStopAt = 0;
}

void stopEverything() {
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

// ---------- Incoming commands ----------
void onMessage(char* topic, byte* payload, unsigned int len) {
  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, payload, len);
  String t(topic);
  String cmd = t.substring(t.lastIndexOf('/') + 1);
  Serial.printf("CMD %s: %.*s\n", topic, len, (char*)payload);
  if (err) { ack(cmd.c_str(), String("bad json: ") + err.c_str()); return; }

  if (cmd == "pump") {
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
  } else if (cmd == "motor") {
    String action = doc["action"] | "stop";
    int speed = doc["speed"] | 180;
    int secs = constrain((int)(doc["seconds"] | 1), 1, MOTOR_MAX_SECONDS);
    setMotors(action, speed);
    if (motorState != "stop") {
      motorStopAt = millis() + secs * 1000UL;
      ack("motor", action + " speed " + String(speed) + " for " + String(secs) + "s");
    } else {
      ack("motor", "stop");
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
  // Last will: broker publishes "offline" (retained) if we vanish.
  if (mqtt.connect(clientId.c_str(), MQTT_USER, MQTT_PASSWORD,
                   T_STATUS.c_str(), 1, true, "offline")) {
    Serial.println("OK");
    mqtt.publish(T_STATUS.c_str(), "online", true);
    mqtt.subscribe(T_CMD_ALL.c_str(), 1);
  } else {
    Serial.printf("failed, state=%d (see PubSubClient.h for codes)\n", mqtt.state());
  }
}

// ---------- Sensors ----------
int soilPercent(int raw) {
  long pct = map(raw, SOIL_RAW_DRY, SOIL_RAW_WET, 0, 100);
  return constrain((int)pct, 0, 100);
}

void publishSensors() {
  float t = dht.readTemperature();
  float h = dht.readHumidity();
  int soilRaw = analogRead(PIN_SOIL);

  JsonDocument doc;
  doc["node"] = NODE_ID;
  doc["uptime_s"] = millis() / 1000;
  if (isnan(t) || isnan(h)) { doc["temperature_c"] = nullptr; doc["humidity_pct"] = nullptr; }
  else { doc["temperature_c"] = round(t * 10) / 10.0; doc["humidity_pct"] = round(h * 10) / 10.0; }
  doc["soil_raw"] = soilRaw;
  doc["soil_pct"] = soilPercent(soilRaw);
#if USE_BH1750
  float lux = lightMeter.readLightLevel();
  if (lux < 0) doc["light_lux"] = nullptr; else doc["light_lux"] = round(lux);
#else
  doc["light_raw"] = analogRead(PIN_LDR);   // higher = brighter if LDR is on the 3.3V side
#endif
  doc["pump_on"] = pumpOn;
  doc["motor"] = motorState;
  doc["rssi"] = WiFi.RSSI();

  char buf[384];
  size_t n = serializeJson(doc, buf);
  bool ok = mqtt.publish(T_SENSORS.c_str(), buf, n);
  Serial.printf("%s %s\n", ok ? "PUB" : "PUB FAILED", buf);
}

// ---------- Arduino ----------
void setup() {
  Serial.begin(115200);
  delay(200);

  pinMode(PIN_RELAY, OUTPUT);
  pinMode(PIN_BUZZER, OUTPUT);
  pinMode(PIN_IN1, OUTPUT); pinMode(PIN_IN2, OUTPUT);
  pinMode(PIN_IN3, OUTPUT); pinMode(PIN_IN4, OUTPUT);
  pwmSetup(PIN_ENA, 0);
  pwmSetup(PIN_ENB, 1);
  stopEverything();

  analogReadResolution(12);
  analogSetPinAttenuation(PIN_SOIL, ADC_11db);   // full 0-3.3V range
  analogSetPinAttenuation(PIN_LDR, ADC_11db);
  dht.begin();
#if USE_BH1750
  Wire.begin(21, 22);
  lightMeter.begin();
#endif

  T_SENSORS = String("farm/") + NODE_ID + "/sensors";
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
  if (motorStopAt && (long)(now - motorStopAt) >= 0) { setMotors("stop", 0); ack("motor", "auto stop"); }
  if (buzzerOffAt && (long)(now - buzzerOffAt) >= 0) { digitalWrite(PIN_BUZZER, LOW); buzzerOffAt = 0; }

  if (WiFi.status() != WL_CONNECTED) {
    if (pumpOn || motorState != "stop") stopEverything();
    connectWiFi();
    return;
  }
  if (!mqtt.connected()) {
    if (pumpOn || motorState != "stop") { Serial.println("MQTT lost: stopping pump and motors"); stopEverything(); }
    connectMQTT();
    return;
  }
  mqtt.loop();

  if (now - lastPublish >= PUBLISH_INTERVAL_MS) {
    lastPublish = now;
    publishSensors();
  }
}
