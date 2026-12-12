# AI Farmer, Sprint 2: ESP32 rover to laptop over MQTT

```
ESP32 DevKit (DHT22, light, servo soil probe) --WiFi/MQTT--> Mosquitto on ThinkPad --> subscriber.py --> farm.db (SQLite)
ESP32 DevKit (L298N 4 wheels, pump relay, buzzer) <--MQTT-- drive.py / send_command.py (later: AI decision engine)
ESP32-CAM --HTTP MJPEG video--> drive.py window on the laptop
```

Two boards, two jobs:
- **ESP32 DevKit** reads the sensors, moves the soil probe servo, and drives the wheels through the L298N.
- **ESP32-CAM** only streams video (the standard CameraWebServer sketch is fine). It is not wired to the DevKit; both join the same WiFi.

## Folder layout

| Path | What it is |
|---|---|
| `esp32/esp32_sensor_node/esp32_sensor_node.ino` | DevKit sketch: sensors, servo soil sampling, 4-wheel drive, pump, buzzer |
| `esp32/esp32_sensor_node/config.example.h` | Copy to `config.h` and fill in WiFi, MQTT, servo angles, calibration |
| `laptop/mosquitto.conf` | Broker config (LAN listener, password required) |
| `laptop/subscriber.py` | Logs every message into `farm.db` |
| `laptop/drive.py` | Drive window: ESP32-CAM video + keyboard driving + live readings |
| `laptop/send_command.py` | Sends one command and waits for the ESP32's ack |
| `laptop/fake_node.py` | Simulated DevKit, to test the laptop side without hardware |
| `laptop/farm_config.py` | Shared settings, read from environment variables |

## Wiring (ESP32 DevKit)

| Part | Part pin | ESP32 pin | Notes |
|---|---|---|---|
| DHT22 | DATA | GPIO4 | 10k pull-up to 3.3V if the module has none. VCC 3.3V |
| Soil moisture probe | AO | GPIO34 | Must be an ADC1 pin (GPIO32 to 39). VCC 3.3V |
| LDR divider | middle point | GPIO35 | ADC1. Or BH1750: SDA GPIO21, SCL GPIO22 |
| Servo (lifts soil probe) | signal (orange/yellow) | GPIO18 | Red and brown wires go to the **separate 5V supply**, see Power |
| L298N | ENA | GPIO25 | Left wheels speed. Remove the ENA jumper |
| L298N | IN1 / IN2 | GPIO27 / GPIO14 | Left wheels direction |
| L298N | IN3 / IN4 | GPIO16 / GPIO17 | Right wheels direction |
| L298N | ENB | GPIO33 | Right wheels speed. Remove the ENB jumper |
| Relay (pump) | IN | GPIO26 | Most blue relay boards are active-LOW (`RELAY_ACTIVE_LOW 1`) |
| Buzzer | + | GPIO23 | Use a transistor if it's a large buzzer |

**Four wheels on one L298N:** the L298N has two channels, so wire the two left motors in parallel to OUT1/OUT2 and the two right motors in parallel to OUT3/OUT4. If one side spins the wrong way, swap that side's two motor wires (or a single motor's wires if only one wheel is reversed). This gives tank steering: `left` and `right` spin the rover in place.

Pins left free on purpose: GPIO0, 2, 5, 12 and 15 are boot strapping pins and can stop the board from booting or uploading if a motor driver pulls them. GPIO6 to 11 belong to the flash chip. GPIO16/17 are fine on the common ESP32-WROOM DevKit; on a WROVER board (with PSRAM) move IN3/IN4 to GPIO19/GPIO13.

### Power

Motors and the servo draw current spikes that reset an ESP32 if they share its supply. Use three feeds with **one common ground**:

| Supply | Feeds |
|---|---|
| Motor battery, 7.4 to 12 V (2S/3S Li-ion or 6 to 8 AA) | L298N `12V` terminal |
| 5 V, at least 1 A (buck converter from the motor battery, or a power bank) | Servo red wire, relay module VCC |
| ESP32 USB, or the same 5 V into the DevKit `5V`/`VIN` pin | ESP32 DevKit (sensors on its 3.3V pin) |

- Join the GNDs of the motor battery, L298N, 5 V supply, servo, relay and ESP32. Without a shared ground, the control signals have no reference and the motors and servo behave randomly.
- Don't power the servo from the ESP32's 3.3V or 5V pin. An SG90 can pull 0.5 to 0.7 A when it stalls against hard soil; an MG90S/MG996R even more. Put a 470 to 1000 µF capacitor across the servo's 5 V and GND.
- The L298N loses about 2 V, so a 7.4 V pack gives the motors about 5.4 V. If the wheels only hum at low speed, raise `MOTOR_MIN_DUTY`.
- If you power the ESP32 from the L298N's onboard 5 V output (jumper on, battery 12 V or less), expect resets when the motors start. A separate buck converter is more reliable.

## MQTT topics

| Topic | Direction | Payload |
|---|---|---|
| `farm/node1/sensors` | DevKit → laptop, every 5 s | `{"temperature_c":28.4,"humidity_pct":61.2,"light_raw":1830,"soil_pct":46,"soil_raw":2210,"soil_age_s":120,"probe":"up","pump_on":false,"motor":"stop","rssi":-58,"uptime_s":312}` |
| `farm/node1/soil` | DevKit → laptop, after each sample | `{"soil_raw":2210,"soil_pct":46,"spread":14,"samples":10,"trigger":"auto"}` |
| `farm/node1/status` | DevKit → laptop, retained | `online` / `offline` (offline is sent by the broker if the DevKit drops) |
| `farm/node1/ack` | DevKit → laptop | `{"cmd":"soil","result":"sampling"}` |
| `farm/node1/cmd/motor` | laptop → DevKit | `{"action":"forward","speed":180,"ms":500}` (forward, backward, left, right, stop) |
| `farm/node1/cmd/soil` | laptop → DevKit | `{"action":"sample"}`, `{"action":"down"}`, `{"action":"up"}`, `{"action":"angle","deg":90}` |
| `farm/node1/cmd/pump` | laptop → DevKit | `{"state":"on","seconds":10}` or `{"state":"off"}` |
| `farm/node1/cmd/buzzer` | laptop → DevKit | `{"ms":300}` |

`soil_pct` in the `sensors` message is the last probe sample, and `soil_age_s` says how old it is. `probe` is one of `up`, `lowering`, `settling`, `raising`, `down` or `manual`.

### How a soil sample works

1. Wheels stop (a sample never starts while driving; an automatic one waits until the rover is still).
2. Servo turns to `SERVO_DOWN_DEG` and the probe goes into the soil (`SERVO_MOVE_MS`).
3. Wait `SOIL_SETTLE_MS` for the reading to settle.
4. Average `SOIL_SAMPLES` readings and publish them on `farm/node1/soil`. A large `spread` means poor contact with the soil.
5. Servo returns to `SERVO_UP_DEG` and the wheels unlock.

This runs every `SOIL_AUTO_INTERVAL_S` (10 minutes by default; set 0 for command only) and whenever you send `soil sample`.

### Safety built into the sketch

- The wheels refuse to move unless the probe is parked up. A drive command during a sample comes back as `refused: soil probe is settling`.
- Every drive command runs for `ms` milliseconds (at most `MOTOR_MAX_MS`, 3 s) and then stops on its own, so a crashed laptop script or a WiFi dropout can't leave the rover running.
- The pump stops after at most `PUMP_MAX_SECONDS`, 30 s.
- The wheels and pump stop at once if WiFi or MQTT drops. A soil sample in progress still finishes and lifts the probe.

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


## Step 2: Flash the ESP32 DevKit

1. Arduino IDE → Library Manager: install **PubSubClient**, **ArduinoJson**, **DHT sensor library** (Adafruit, plus Adafruit Unified Sensor when asked), and **BH1750** if you use that sensor. The servo needs no library.
2. Copy `config.example.h` to `config.h` next to the `.ino`. Fill in WiFi, `MQTT_HOST` (the laptop IP), and the `esp32node` password.
3. Board: **ESP32 Dev Module**. Upload, then open Serial Monitor at **115200**. You should see `WiFi OK`, `MQTT ... OK`, then a `PUB {...}` line every 5 s.
4. **Find the servo angles** (with the laptop side running, Step 3). Start with the probe off the robot or the robot lifted, so nothing jams:
   ```bash
   python send_command.py soil angle 10     # try values until the probe is clear of the ground
   python send_command.py soil angle 100    # try values until the probe is fully in the soil
   python send_command.py soil up
   ```
   Put the two angles into `SERVO_UP_DEG` / `SERVO_DOWN_DEG` and re-upload.
5. **Calibrate soil moisture:** `python send_command.py soil down` holds the probe down and adds a live `soil_live_raw` to each sensors message. Note it with the probe in dry air and in a glass of water, put the numbers into `SOIL_RAW_DRY` / `SOIL_RAW_WET`, re-upload, then `soil up`.

## Step 3: Run the laptop side

In VS Code's terminal with `farenv` active, inside `laptop/`:
```powershell
pip install -r requirements.txt
$env:MQTT_USER="laptop"; $env:MQTT_PASSWORD="<password>"     # Linux: export MQTT_USER=laptop MQTT_PASSWORD=...
python subscriber.py
```
In a second terminal (same env vars), send single commands:
```bash
python send_command.py soil sample            # prints the result about 4 s later
python send_command.py motor forward 1.5 --speed 180
python send_command.py motor stop
python send_command.py pump on 5
python send_command.py buzzer 300
```
Each command prints the DevKit's ack, e.g. `ACK from node1: sampling`, then `SOIL from node1: 46% (raw 2210, spread 14)`.

### Drive with the camera

Power the ESP32-CAM with the CameraWebServer sketch and note the IP it prints (Serial Monitor, 115200). Then:
```powershell
python drive.py --cam http://192.168.1.60:81/stream
```
Click the video window, then: **W A S D** or arrow keys to drive (hold to keep moving), **Space** to stop, **+ / -** for speed, **P** for a soil sample, **U** to lift the probe, **B** to beep, **Q** to quit. Live temperature, humidity, light, soil and probe state are drawn on the video. Letting go of a key stops the rover within 0.6 s (`--ms` changes this).

If the window shows "no camera", open `http://<cam-ip>` in a browser to check the camera works, and make sure no browser tab is still showing the stream: the ESP32-CAM serves only one viewer at a time.

### No hardware handy?

Run `python fake_node.py` instead of the DevKit (use the `esp32node` login: `MQTT_USER=esp32node`). It sends realistic readings, runs the same soil probe sequence, and answers commands the same way, including refusing to drive while the probe is down. `drive.py` works with it too, without `--cam`.

### Look at the data

```bash
python -c "import sqlite3; [print(r) for r in sqlite3.connect('farm.db').execute('select received_at, soil_pct, spread, sample_trigger from soil_samples order by id desc limit 10')]"
python -c "import sqlite3; [print(r) for r in sqlite3.connect('farm.db').execute('select received_at, temperature_c, humidity_pct, light_raw from sensor_readings order by id desc limit 10')]"
```
Or open `farm.db` with the free *DB Browser for SQLite*. `received_at` is stored in UTC. An older `farm.db` from before this update works as is; the `soil_samples` table is added on the next start.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| ESP32 prints `MQTT failed, state=-2` | Wrong `MQTT_HOST`, broker not running, or firewall blocking 1883 |
| `state=5` / Python says "Not authorized" | Wrong username or password |
| ESP32 resets or WiFi drops when the motors or servo start | Motors/servo sharing the ESP32's supply, or no common ground. See Power |
| Servo jitters or buzzes | Servo powered from the ESP32, or no capacitor across its supply |
| Drive commands answer `refused: soil probe is ...` | A sample is running or the probe is held down. Wait, or send `soil up` |
| Wheels hum but don't turn | Speed too low for the L298N's voltage drop. Raise `--speed` or `MOTOR_MIN_DUTY` |
| One side drives backward | Swap that side's motor wires on the L298N output |
| `temperature_c: null` | DHT22 wiring, or missing pull-up resistor |
| `soil_raw` always 0 or 4095 | Probe on an ADC2 pin, or AO not connected |
| Board won't boot or upload with everything connected | Something wired to a strapping pin (GPIO0, 2, 5, 12, 15) |
| Commands time out with "No ack" | DevKit offline; check `farm/node1/status` |

## Next (rest of Sprint 2)
- ESP32-CAM image capture pipeline (save snapshots from the stream, linked to the soil samples)
- Live sensor dashboard reading `farm.db`
