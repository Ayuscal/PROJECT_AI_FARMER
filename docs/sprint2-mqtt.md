# AI Farmer, Sprint 2: ESP32 to laptop over MQTT

```
ESP32 (DHT22, soil, light)  --WiFi/MQTT-->  Mosquitto on ThinkPad  -->  subscriber.py  -->  farm.db (SQLite)
ESP32 (relay/pump, L298N, buzzer)  <--MQTT--  send_command.py (later: AI decision engine)
```

## Folder layout

| Path | What it is |
|---|---|
| `esp32/esp32_sensor_node/esp32_sensor_node.ino` | ESP32 sketch: publishes sensors, obeys pump/motor/buzzer commands |
| `esp32/esp32_sensor_node/config.example.h` | Copy to `config.h` and fill in WiFi + MQTT details |
| `laptop/mosquitto.conf` | Broker config (LAN listener, password required) |
| `laptop/subscriber.py` | Logs every message into `farm.db` |
| `laptop/send_command.py` | Sends a command and waits for the ESP32's ack |
| `laptop/fake_node.py` | Simulated ESP32, to test the laptop side without hardware |
| `laptop/farm_config.py` | Shared settings, read from environment variables |

## MQTT topics

| Topic | Direction | Payload |
|---|---|---|
| `farm/node1/sensors` | ESP32 → laptop, every 5 s | `{"temperature_c":28.4,"humidity_pct":61.2,"soil_raw":2210,"soil_pct":46,"light_raw":1830,"pump_on":false,"motor":"stop","rssi":-58,"uptime_s":312}` |
| `farm/node1/status` | ESP32 → laptop, retained | `online` / `offline` (offline is sent by the broker if the ESP32 drops) |
| `farm/node1/ack` | ESP32 → laptop | `{"cmd":"pump","result":"on for 10s"}` |
| `farm/node1/cmd/pump` | laptop → ESP32 | `{"state":"on","seconds":10}` or `{"state":"off"}` |
| `farm/node1/cmd/motor` | laptop → ESP32 | `{"action":"forward","speed":180,"seconds":2}` (forward, backward, left, right, stop) |
| `farm/node1/cmd/buzzer` | laptop → ESP32 | `{"ms":300}` |

Safety built into the sketch: the pump stops by itself after at most 30 s and the motors after at most 10 s per command, and both stop at once if WiFi or the MQTT link drops.

---

## Step 1: Install Mosquitto on the ThinkPad

### Windows
1. Download the 64-bit installer from https://mosquitto.org/download/ and install to `C:\Program Files\mosquitto`.
2. Open **PowerShell as Administrator**:
   ```powershell
   cd "C:\Program Files\mosquitto"
   .\mosquitto_passwd -c passwd laptop       # prompts for a password (used by the Python scripts)
   .\mosquitto_passwd passwd esp32node       # no -c this time, or it wipes the first user
   ```
3. Copy `laptop/mosquitto.conf` over `C:\Program Files\mosquitto\mosquitto.conf`, and change the two paths in it to
   `password_file C:\Program Files\mosquitto\passwd` and `persistence_location C:\Program Files\mosquitto\data\` (create the `data` folder).
4. Restart the service: `Restart-Service mosquitto` (or `net stop mosquitto` then `net start mosquitto`).
5. Allow port 1883 through the firewall so the ESP32 can reach it:
   ```powershell
   New-NetFirewallRule -DisplayName "Mosquitto MQTT" -Direction Inbound -Protocol TCP -LocalPort 1883 -Action Allow -Profile Private
   ```
   Make sure your WiFi network is set to **Private** in Windows settings.

### Linux (Ubuntu/Debian)
```bash
sudo apt install mosquitto mosquitto-clients
sudo mosquitto_passwd -c /etc/mosquitto/passwd laptop
sudo mosquitto_passwd /etc/mosquitto/passwd esp32node
sudo chown mosquitto: /etc/mosquitto/passwd && sudo chmod 600 /etc/mosquitto/passwd
sudo cp laptop/mosquitto.conf /etc/mosquitto/conf.d/ai-farmer.conf
sudo systemctl restart mosquitto
sudo ufw allow 1883/tcp      # only if ufw is enabled
```
Note: on Debian/Ubuntu the main `/etc/mosquitto/mosquitto.conf` already sets `persistence_location`; if Mosquitto refuses to start with a "duplicate" error, delete those two persistence lines from `ai-farmer.conf`.

### Check the broker
Find the laptop's IP (`ipconfig` on Windows, `ip a` on Linux), e.g. `192.168.1.50`. In two terminals:
```bash
mosquitto_sub -h localhost -u laptop -P <password> -t "farm/#" -v
mosquitto_pub -h localhost -u laptop -P <password> -t farm/test -m hello
```
You should see `farm/test hello` in the first terminal.

## Step 2: Flash the ESP32

1. Arduino IDE → Library Manager: install **PubSubClient**, **ArduinoJson**, **DHT sensor library** (Adafruit, plus Adafruit Unified Sensor when asked), and **BH1750** if you use that sensor.
2. Copy `config.example.h` to `config.h` next to the `.ino`. Fill in WiFi, `MQTT_HOST` (the laptop IP), and the `esp32node` password.
3. Board: **ESP32 Dev Module**. Upload, then open Serial Monitor at **115200**. You should see `WiFi OK`, `MQTT ... OK`, then a `PUB {...}` line every 5 s.
4. Calibrate soil moisture: note `soil_raw` with the probe in dry air and in water, put the two numbers into `SOIL_RAW_DRY` / `SOIL_RAW_WET`, re-upload.

Wiring notes:
- Soil and LDR **must** be on ADC1 pins (GPIO32 to 39). ADC2 pins return nothing while WiFi is on.
- Remove the ENA/ENB jumpers on the L298N so GPIO25/33 control speed, and connect ESP32 GND to the motor battery GND.
- Most blue relay boards are active-LOW; if the pump runs when it should be off, set `RELAY_ACTIVE_LOW` to `0`.

## Step 3: Run the laptop side

In VS Code's terminal with `farenv` active, inside `laptop/`:
```powershell
pip install -r requirements.txt
$env:MQTT_USER="laptop"; $env:MQTT_PASSWORD="<password>"     # Linux: export MQTT_USER=laptop MQTT_PASSWORD=...
python subscriber.py
```
In a second terminal (same env vars):
```bash
python send_command.py pump on 5
python send_command.py motor forward 2 --speed 180
python send_command.py motor stop
python send_command.py buzzer 300
```
Each command prints the ESP32's ack, e.g. `ACK from node1: on for 5s`.

No hardware handy? Run `python fake_node.py` instead of the ESP32 (use the `esp32node` login: `MQTT_USER=esp32node`). It sends realistic readings and answers commands the same way.

Look at the data:
```bash
python -c "import sqlite3; [print(r) for r in sqlite3.connect('farm.db').execute('select received_at, temperature_c, humidity_pct, soil_pct from sensor_readings order by id desc limit 10')]"
```
Or open `farm.db` with the free *DB Browser for SQLite*. `received_at` is stored in UTC.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| ESP32 prints `MQTT failed, state=-2` | Wrong `MQTT_HOST`, broker not running, or firewall blocking 1883 |
| `state=5` / Python says "Not authorized" | Wrong username or password |
| `temperature_c: null` | DHT22 wiring, or missing pull-up resistor |
| `soil_raw` always 0 or 4095 | Sensor on an ADC2 pin, or AO not connected |
| Commands time out with "No ack" | ESP32 offline; check `farm/node1/status` |

## Next (rest of Sprint 2)
- ESP32-CAM image capture pipeline (HTTP snapshot from the laptop, saved next to the readings)
- Live sensor dashboard reading `farm.db`
