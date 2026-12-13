# AI Farmer

Intelligent crop monitoring and farm automation prototype: an ESP32 sensor and
actuator node, an ESP32-CAM, and a ThinkPad running the AI and database, all
working offline on the local network.

## Repository layout

| Path | Contents |
|---|---|
| `esp32/esp32_sensor_node/` | ESP32 DevKit sketch: DHT22, servo-lifted soil probe, camera pan/tilt, 4-wheel L298N drive, optional ultrasonic, pump, buzzer |
| `laptop/` | The rover's brain: Mosquitto config, SQLite logger, drive window, autopilot, plant/disease vision, command sender, simulator |
| `laptop/vision/` | Plant + disease detection: MobileNetV2 training on PlantVillage, ESP32-CAM detector, MQTT vision node ([guide](laptop/vision/README.md)) |
| `docs/` | Setup guides |

## Getting started

Follow [docs/sprint2-mqtt.md](docs/sprint2-mqtt.md) to install Mosquitto, flash
the ESP32 and start logging sensor data on the laptop.

## Roadmap (Q3)

- [x] Sprint 1: hardware validation
- [ ] Sprint 2: communication layer (MQTT pipeline, image capture, logging, live dashboard)
- [ ] Sprint 3: dataset collection
- [ ] Sprint 4: CNN disease detection
