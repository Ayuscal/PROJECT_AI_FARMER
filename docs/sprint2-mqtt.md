# AI Farmer, Sprint 2: self-driving ESP32 rover with a laptop brain

```
ESP32 DevKit (DHT22, light, servo soil probe) --WiFi/MQTT--> Mosquitto on ThinkPad --> subscriber.py --> farm.db (SQLite)
ESP32 DevKit (L298N 4 wheels, pump relay, buzzer) <--MQTT-- drive.py / send_command.py (later: AI decision engine)
ESP32 DevKit (2 camera servos: pan + tilt) <--MQTT-- drive.py / autopilot.py
ESP32-CAM --HTTP video / snapshots--> drive.py (you drive) or autopilot.py (it drives itself) + vision/ disease model
```

Two boards, two jobs:
- **ESP32 DevKit** reads the sensors, moves the soil probe servo and the camera's pan/tilt servos, and drives the wheels through the L298N.
- **ESP32-CAM** only streams video and serves snapshots (the standard CameraWebServer sketch is fine). Its only wires are power; it joins the same WiFi.
- **Laptop** is the brain: it looks at the camera images, decides where to drive, checks plants for disease, and logs everything.

## Folder layout

| Path | What it is |
|---|---|
| `esp32/esp32_sensor_node/esp32_sensor_node.ino` | DevKit sketch: sensors, servo soil sampling, 4-wheel drive, pump, buzzer |
| `esp32/esp32_sensor_node/config.example.h` | Copy to `config.h` and fill in WiFi, MQTT, servo angles, calibration |
| `laptop/mosquitto.conf` | Broker config (LAN listener, password required) |
| `laptop/subscriber.py` | Logs every message into `farm.db` |
| `laptop/drive.py` | Drive window: ESP32-CAM video + keyboard driving + camera aim + live readings |
| `laptop/autopilot.py` | Self-driving patrol: scan with the camera, visit plants, sample soil, avoid obstacles |
| `laptop/dashboard.py` + `dashboard.html` | Live dashboard in the browser: latest readings, soil moisture, soil temperature and soil EC charts, plant checks |
| `laptop/calibrate_ec.py` / `ec_calibration.py` | Calibrates the EC rods with salt solutions; converts raw EC to µS/cm at 25 °C |
| `laptop/plant_finder.py` | Camera snapshots and a simple green-area plant finder (used until the disease model is trained) |
| `laptop/vision/` | PlantVillage disease model: training, detector, and `vision_node.py` (see `laptop/vision/README.md`) |
| `laptop/send_command.py` | Sends one command and waits for the ESP32's ack |
| `laptop/fake_node.py` | Simulated DevKit, to test the laptop side without hardware |
| `laptop/farm_config.py` | Shared settings, read from environment variables |

## Wiring (ESP32 DevKit)

| Part | Part pin | ESP32 pin | Notes |
|---|---|---|---|
| DHT22 | DATA | GPIO4 | 10k pull-up to 3.3V if the module has none. VCC 3.3V |
| Soil moisture probe | AO | GPIO34 | Must be an ADC1 pin (GPIO32 to 39). VCC 3.3V |
| LDR divider (optional) | middle point | GPIO35 | Not on your rover. `USE_LDR 1` if you add one. Or BH1750: SDA GPIO21, SCL GPIO22 |
| Servo 1 (lowers the soil moisture probe) | signal (orange/yellow) | GPIO18 | Red and brown wires go to the **separate 5V supply**, see Power |
| Pan servo (camera side to side) | signal | GPIO19 | 5V supply, same as above |
| Tilt servo (camera up/down) | signal | GPIO13 | 5V supply, same as above |
| Soil probe board (HW-103) | VCC | GPIO32 | Powers the probe only while sampling, so the fork doesn't corrode (`SOIL_POWER_SWITCHED 1`). Use AO, not DO |
| HC-SR04 (optional) | TRIG / ECHO | GPIO21 / GPIO39 | VCC 5V. ECHO is 5V: use a 1k (from ECHO) + 2k (to GND) divider. Set `USE_ULTRASONIC 1` |
| L298N | ENA | GPIO25 | Left wheels speed. Remove the ENA jumper |
| L298N | IN1 / IN2 | GPIO27 / GPIO14 | Left wheels direction |
| L298N | IN3 / IN4 | GPIO16 / GPIO17 | Right wheels direction |
| L298N | ENB | GPIO33 | Right wheels speed. Remove the ENB jumper |
| Servo 2 (lowers the DS18B20 + EC rods) | signal | GPIO22 | The DS18B20 and the steel/copper EC rods ride on this arm (`TEMP_SERVO_SEPARATE 1`, `EC_USE_RELAY 0`). Red and brown to the servo 5V supply. No relay |
| PH-4502C | Po | GPIO36 (VP) | **Through a divider**: Po → 10k → GPIO36 → 20k → GND. Board VCC 5V (from the 12 V → 5 V module), GND to common ground. See *Soil EC* below |
| DS18B20 waterproof probe | yellow (data) | GPIO5 | **Wire it straight to the DevKit, not through the PH-4502C's T2 header.** Red to 3.3V, black to GND, and a **4.7 kΩ resistor from GPIO5 to 3.3V** (required). Some probes use white for data |
| Relay (pump, optional) | IN | GPIO26 | Not on your rover: set `USE_PUMP 1` if you add one. Most blue relay boards are active-LOW (`RELAY_ACTIVE_LOW 1`) |
| Buzzer | + | GPIO23 | Use a transistor if it's a large buzzer |

**Four wheels on one L298N:** the L298N has two channels, so wire the two left motors in parallel to OUT1/OUT2 and the two right motors in parallel to OUT3/OUT4. If one side spins the wrong way, swap that side's two motor wires (or a single motor's wires if only one wheel is reversed). This gives tank steering: `left` and `right` spin the rover in place.

Pins left free on purpose: GPIO0, 2, 12 and 15 are boot strapping pins and can stop the board from booting or uploading if a motor driver pulls them. GPIO5 is a strapping pin too, but it must be high at boot, and the DS18B20's 4.7k pull-up keeps it high. GPIO6 to 11 belong to the flash chip. GPIO16/17 are fine on the ESP32-WROOM-32 DevKit in your photos. The ultrasonic TRIG shares GPIO21 with a BH1750, so use one or the other (the sketch refuses to compile with both).

### Power

Motors and the servo draw current spikes that reset an ESP32 if they share its supply. Use three feeds with **one common ground**:

| Supply | Feeds |
|---|---|
| Motor battery (your 4×18650 pack) | L298N `12V` terminal, and the LM2596 buck converter input |
| LM2596 output set to 5.0 V (turn the screw and check with your multimeter **before** connecting anything) | **Servos only**: servo 1 (moisture), servo 2 (DS18B20 + EC rods), camera pan and tilt |
| Your 12 V → 5 V converter module | ESP32 DevKit `VIN`/`5V` pin, ESP32-CAM `5V`. Also the PH-4502C's `V+`. The DevKit's **3.3V** pin feeds the DHT22, the DS18B20 and its 4.7k pull-up on GPIO5, and the soil moisture board (through GPIO32). USB is only for flashing: unplug the 5 V feed first, or the battery |

- Join the GNDs of the motor battery, L298N, 5 V supply, servo, relay and ESP32. Without a shared ground, the control signals have no reference and the motors and servo behave randomly.
- Giving the servos their own converter (LM2596) and the two ESP32 boards the other one (your 12 V → 5 V module) keeps servo current spikes from resetting the boards. Each SG90 can pull 0.5 to 0.7 A when it stalls. With four servos (both probe servos push into the soil at the same moment while the camera servos hold their position), that's up to about 2.8 A, so use an LM2596 module rated **3 A** and give it a heatsink. If the probe servos stall in hard soil, use MG90S (metal gear) servos for the two probe arms. Put a 470 to 1000 µF capacitor across the servo 5 V and GND.
- Check your 12 V → 5 V module's input rating against the pack: a 4S pack reaches 16.8 V when full. Most of these modules take up to 24 V, but some are made for 12 V only.
- The ESP32-CAM browns out (random resets, "Brownout detector was triggered") on a weak 5 V. Feed it from the 5 V module with short, thick wires, never from the DevKit's 3.3V pin.
- Don't feed 5 V into the DevKit's `VIN` and plug in USB at the same time on cheap boards without a protection diode. Unplug one, or upload with the battery off.
- **Check how your 4×18650 holder is wired.** 2S2P (two in series, two in parallel) gives 7.4 V and is ideal. 4S (all in series) gives up to 16.8 V, which burns out the 3 to 6 V yellow TT motors: set `MOTOR_MAX_DUTY` to about 100 and `MOTOR_MIN_DUTY` to about 60, and keep the L298N's 5V-enable jumper **off** (its onboard regulator is only rated to 12 V).
- The L298N loses about 2 V, so a 7.4 V pack gives the motors about 5.4 V. If the wheels only hum at low speed, raise `MOTOR_MIN_DUTY`.
- If you power the ESP32 from the L298N's onboard 5 V output (jumper on, battery 12 V or less), expect resets when the motors start. A separate buck converter is more reliable.

## MQTT topics

| Topic | Direction | Payload |
|---|---|---|
| `farm/node1/sensors` | DevKit → laptop, every 5 s | `{"temperature_c":28.4,"humidity_pct":61.2,"light_raw":1830,"soil_pct":46,"soil_raw":2210,"soil_age_s":120,"probe":"up","pump_on":false,"motor":"stop","rssi":-58,"uptime_s":312}` |
| `farm/node1/soil` | DevKit → laptop, after each sample | `{"soil_raw":2210,"soil_pct":46,"spread":14,"samples":10,"trigger":"auto","soil_temp_c":23.4,"ec_mode":"galvanic","ec_raw":2731.5,"ec_temp_c":23.4}` |
| `farm/node1/status` | DevKit → laptop, retained | `online` / `offline` (offline is sent by the broker if the DevKit drops) |
| `farm/node1/ack` | DevKit → laptop | `{"cmd":"soil","result":"sampling"}` |
| `farm/node1/cmd/motor` | laptop → DevKit | `{"action":"forward","speed":180,"ms":500}` (forward, backward, left, right, stop) |
| `farm/node1/cmd/soil` | laptop → DevKit | `{"action":"sample"}`, `{"action":"down"}`, `{"action":"up"}`, `{"action":"angle","deg":90}` |
| `farm/node1/cmd/camera` | laptop → DevKit | `{"pan":90,"tilt":70}` (either or both) or `{"center":true}` |
| `farm/node1/range` | DevKit → laptop, 5×/s | `{"cm":42.5}` (only with `USE_ULTRASONIC 1`) |
| `farm/node1/vision` | autopilot / vision_node → logger | `{"pan":50,"plant_present":true,"plant":"Tomato","disease":"Early blight","confidence":0.91,"status":"ok","category":"Early Blight","image":"captures/2026-12-12/104501_pan50.jpg"}`. Only `status` `ok` is a confident result |
| `farm/node1/cmd/pump` | laptop → DevKit | `{"state":"on","seconds":10}` or `{"state":"off"}` |
| `farm/node1/cmd/buzzer` | laptop → DevKit | `{"ms":300}` |

`soil_pct` in the `sensors` message is the last probe sample, and `soil_age_s` says how old it is. `probe` is one of `up`, `lowering`, `settling`, `raising`, `down` or `manual`.

### How a soil sample works

1. Wheels stop (a sample never starts while driving; an automatic one waits until the rover is still).
2. Servo 1 turns to `SERVO_DOWN_DEG` and pushes the moisture probe into the soil. At the same time servo 2 turns to `TEMP_SERVO_DOWN_DEG` and pushes in the DS18B20 and the EC rods. The sketch waits `SERVO_MOVE_MS`.
3. Wait `SOIL_SETTLE_MS` for the readings to settle. The DS18B20 starts measuring now; it needs 0.75 s, and a probe that was in the sun takes a minute or more to cool to the true soil temperature, so for accurate soil temperature raise `SOIL_SETTLE_MS` to 30000 or more.
4. Average `SOIL_SAMPLES` moisture readings, read the DS18B20, average `EC_SAMPLES` EC readings, and publish them all on `farm/node1/soil`. A large `spread` means poor contact with the soil.
5. Both arms return up and the wheels unlock.

This runs every `SOIL_AUTO_INTERVAL_S` (10 minutes by default; set 0 for command only) and whenever you send `soil sample`.

### Safety built into the sketch

- The wheels refuse to move unless the probe is parked up. A drive command during a sample comes back as `refused: soil probe is settling`.
- Every drive command runs for `ms` milliseconds (at most `MOTOR_MAX_MS`, 3 s) and then stops on its own, so a crashed laptop script or a WiFi dropout can't leave the rover running.
- The pump stops after at most `PUMP_MAX_SECONDS`, 30 s.
- The wheels and pump stop at once if WiFi or MQTT drops. A soil sample in progress still finishes and lifts the probe.
- With the ultrasonic sensor fitted, the DevKit itself stops forward driving closer than `OBSTACLE_STOP_CM` (25 cm), even if the laptop is slow. Backward and turning still work.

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
4. **Find the camera angles:** `python send_command.py camera 90 90`, then try other values until the camera looks straight ahead and level. Put them into `CAM_PAN_CENTER` / `CAM_TILT_CENTER`, and set the MIN/MAX limits so the camera can't hit the chassis.
5. **Find the soil probe angles** (with the laptop side running, Step 3). Start with the probe off the robot or the robot lifted, so nothing jams:
   ```bash
   python send_command.py soil angle 10     # try values until the probe is clear of the ground
   python send_command.py soil angle 100    # try values until the probe is fully in the soil
   python send_command.py soil angle 10 --servo temp    # same for servo 2 (DS18B20 + EC rods)
   python send_command.py soil angle 100 --servo temp
   python send_command.py soil up
   ```
   Put servo 1's angles into `SERVO_UP_DEG` / `SERVO_DOWN_DEG`, servo 2's into `TEMP_SERVO_UP_DEG` / `TEMP_SERVO_DOWN_DEG`, and re-upload.
6. **Calibrate soil moisture:** `python send_command.py soil down` holds the probe down and adds a live `soil_live_raw` to each sensors message. Note it with the probe in dry air and in a glass of water, put the numbers into `SOIL_RAW_DRY` / `SOIL_RAW_WET`, re-upload, then `soil up`.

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
Click the video window, then: **W A S D** or arrow keys to drive (hold to keep moving), **Space** to stop, **+ / -** for speed, **J L** to turn the camera left/right, **I K** to tilt it up/down, **C** to centre it, **P** for a soil sample, **U** to lift the probe, **B** to beep, **Q** to quit. If the camera turns the wrong way, swap the signs on the marked line in `drive.py`. Live temperature, humidity, light, soil and probe state are drawn on the video. Letting go of a key stops the rover within 0.6 s (`--ms` changes this).

If the window shows "no camera", open `http://<cam-ip>` in a browser to check the camera works, and make sure no browser tab is still showing the stream: the ESP32-CAM serves only one viewer at a time.

### Let it drive itself

```powershell
python autopilot.py --cam http://192.168.1.60 --no-drive --steps 3    # first: scan and sample only, wheels stay still
python autopilot.py --cam http://192.168.1.60 --steps 10              # then: patrol 10 steps
```
Each step it turns the camera left, centre and right, takes a snapshot at each, and looks for plants. If it finds one, it turns the rover toward it, points the camera straight ahead and drives up to the plant step by step. After each short move it takes a new picture and steers so the plant stays in the middle of the view. It stops when the plant fills `--arrive-ratio` of the picture (30% by default), lowers both probes for a soil sample, then backs off and turns away to look for the next plant. With no plant in view, it drives forward a short way. If the ultrasonic sensor or the DevKit reports something in the way, it backs up and turns. Every snapshot is saved under `laptop/captures/<date>/`. This builds your Sprint 3 dataset as it drives. Every result goes into the `vision` table. Ctrl+C stops it, and the rover stops too.

Things to tune on your floor: `--turn-ms` (how long a ~30° spin takes), `--step-ms`, `--speed`, `--tilt` (look down at plants while scanning), `--pans`, and for the approach `--approach-tilt`, `--approach-ms` and `--arrive-ratio`. Set `--arrive-ratio` so the rover stops where its probes reach the soil beside the plant: drive up to a plant with `drive.py`, note how much of the picture it fills when the probes are in the right spot, and use that. If the rover turns away from plants it saw while scanning, add `--pan-reversed`. Use `--cam` with the **base** address (`http://<cam-ip>`), not the `:81/stream` one. It takes snapshots from `/capture`, so `drive.py` can keep the video open at the same time. If plants aren't detected, lower `PLANT_MIN_RATIO` in `plant_finder.py` (no model yet) or `--min-leaf-fraction` in the vision detector.

**Without an ultrasonic sensor**, the autopilot only sees what's in front of the camera. It can't see table edges, low obstacles, or anything beside it. Test on an open floor and stay close.

**Disease detection:** train the model once with `laptop/vision/train.py` (see `laptop/vision/README.md`). It ends up in `laptop/vision/models/`. The autopilot picks it up on its own and prints `Disease model: vision/models (...)` at the start. Each plant it sees then gets a plant, a disease, a confidence and a status in the log and the `vision` table. Only `status: ok` counts as a confident result. Until the model exists, the autopilot still runs, finding plants by their green colour only.

### Why the DS18B20 skips the PH-4502C board

The PH-4502C has two temperature pins. **T1** is the board's own built-in temperature sensor: it measures the air around the board, not the soil, and the DHT22 already covers air temperature, so leave T1 unconnected. **T2** is the 3-pin header for a DS18B20 probe. You can plug the probe in there, but the board runs on 5 V, and routing the probe's data line through it can put 5 V on an ESP32 pin, which only takes 3.3 V. The DS18B20 needs nothing from the pH board, so wire it straight to the DevKit (see the wiring table) and use the PH-4502C only for the EC rods on Po.

If you'd rather keep it in T2, first measure the board's To pin against G with the board powered and To **not** connected to anything. Wire To to GPIO5 (with the 4.7k to 3.3V) only if it reads near 0 V or jumps around. If it reads a steady 5 V, the board pulls the line up to 5 V. If it reads a steady voltage that changes when you warm the probe, To is an analog output. In either of those cases, wire the probe directly.

### Soil EC (conductivity) with the PH-4502C board and steel/copper rods

Each soil sample now reads moisture, soil temperature (DS18B20) and EC together. On your rover the EC rods ride on servo 2's arm with the DS18B20 (`EC_USE_RELAY 0`), so they go down with every sample. The sketch still supports a relay on GPIO22 (`EC_USE_RELAY 1`), but only when servo 2 isn't fitted.

**What this setup can and can't measure.** EC (electrical conductivity) is how easily current flows through the soil water, so measuring it means pushing a small current through the soil. The PH-4502C doesn't do that. It is a pH amplifier: it only *listens* for a voltage, very sensitively. With a steel rod and a copper rod in damp soil, the two different metals make a small battery, and the board amplifies that battery's voltage. That voltage does rise with the salts in the soil, and with moisture too, so it works as a **relative EC indicator**. But:
- It drifts as the rods corrode and polarise, and it mixes up moisture, salts and pH. Compare readings taken the same way, not absolute numbers.
- Calibration with salt water turns it into an approximate µS/cm. Recalibrate every few weeks, and clean the rods with fine sandpaper first.
- Power the board from 5 V and Po can swing up to about 5 V, which would damage the ESP32 pin. **Always use the 10k/20k divider**: Po → 10k → GPIO36, and GPIO36 → 20k → GND. Set `EC_DIVIDER_RATIO 1.5`.
- Turn the board's offset pot (the one next to the BNC socket) until Po reads about 2.5 V with the rods in air. That way it has room to swing both ways.

**Better, and just as cheap: measure real EC straight from the ESP32 (`EC_MODE 1`).** Leave the PH-4502C out and wire the rods like this:

| From | To |
|---|---|
| GPIO26 | 1 kΩ resistor → rod A (steel) |
| rod A (the rod side of the resistor) | GPIO36 |
| rod B (copper) | GPIO15 |

The sketch sends a short pulse through the soil, then flips the polarity on every reading (AC excitation), so the rods don't polarise or plate. It then works out the real conductance. That conductance is proportional to EC, so one calibration solution is enough and the reading stays stable. Two stainless steel rods are better than steel + copper here, because identical metals don't make a battery. GPIO26 is free because the pump is off (`USE_PUMP 0`). GPIO15 is a boot pin, but it only carries signals once the sketch is running, so booting isn't affected.

**Calibrate (either mode):** mix salt solutions in distilled water. 0.5 g of non-iodised salt per litre is about 1000 µS/cm, 1 g/L about 2000 µS/cm and 2 g/L about 3900 µS/cm. A shop-bought 1413 µS/cm calibration solution is more exact. Then:
```powershell
python calibrate_ec.py
```
It lowers the rods. You put them in each solution and type its EC, and it saves `ec_calibration.json`. Use two or more solutions for `EC_MODE 0`, and one or more for `EC_MODE 1`. Readings are corrected to 25 °C (about 1.9% per °C) using the DS18B20 soil temperature from the same sample (the DHT22 air temperature if the DS18B20 has no reading). If you hold the DS18B20 in the calibration solution too, the script uses its temperature. A new calibration also corrects the older readings shown on the dashboard.

Typical soil EC for reference (soil water, µS/cm): under 400 is low in nutrients, 400 to 1500 is fine for most crops, and above 2500 is salty enough to stress plants. Treat those as rough guides with `EC_MODE 0`.

### Dashboard

```powershell
python dashboard.py            # open http://localhost:8050
python dashboard.py --host 0.0.0.0    # also from your phone: http://<laptop-ip>:8050
python dashboard.py --cam http://10.209.250.161    # add the rover camera (use your ESP32-CAM's IP)
```
**Rover camera panel.** With `--cam` (or set it once per PowerShell window: `$env:CAM_BASE="http://<cam-ip>"`), the dashboard shows what the rover sees, between the tiles and the charts. It has three modes:
- **Snapshots** (default): `dashboard.py` fetches a photo from the camera's `/capture` about once a second and passes it to the page. It works alongside `drive.py`'s live window, and from your phone too.
- **Live video**: the page connects straight to the camera's `:81/stream` for smooth video. The stock CameraWebServer sketch serves **one** live viewer at a time, so close `drive.py`'s window (or any browser tab showing the stream) first. Your phone must be on the same WiFi as the camera.
- **Off**: stops loading pictures. Do this while `autopilot.py` runs if its snapshots get slow, because the camera handles one picture request at a time.

You can give `--cam` as `10.209.250.161`, `http://10.209.250.161` or `http://10.209.250.161:81/stream`: all of them work.

It needs `subscriber.py` running, because that's what fills `farm.db`. The dashboard shows the latest soil moisture, soil temperature, soil EC, air temperature, humidity and rover state. It has charts of soil moisture, soil temperature and soil EC for each sample, plus air temperature and humidity over time (6 h, 24 h, 7 days or 30 days). It also lists the last soil samples and shows the plants the camera found, with their photos. Hover over a chart to read exact values. Until you calibrate, the EC chart shows the raw value and says "uncalibrated". The page updates itself every 5 seconds, and nothing is loaded from the internet. For `--host 0.0.0.0`, allow port 8050 through the Windows firewall the same way as port 1883.

### No hardware handy?

Run `python fake_node.py --ultrasonic` instead of the DevKit (use the `esp32node` login: `MQTT_USER=esp32node`). It sends realistic readings, runs the same soil probe sequence, moves a pretend camera, simulates obstacles, and answers commands the same way. `drive.py` works with it without `--cam`. `python autopilot.py --fake-cam` runs a whole patrol on synthetic images.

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
| ESP32-CAM keeps restarting, "Brownout detector" | Weak 5 V: power it from the 12 V → 5 V module with short, thick wires |
| Autopilot never finds plants | Raise the camera tilt toward the plants, or lower `PLANT_MIN_RATIO` in `plant_finder.py` |
| Autopilot turns away from plants | The pan servo is mounted the other way round: add `--pan-reversed` |
| DS18B20 reads null or -127 | Missing 4.7 kΩ pull-up between GPIO5 and 3.3V, To not wired to GPIO5, DS18B20 plugged into T2 the wrong way round, or the PH-4502C not powered. Easiest fix: wire the probe straight to the DevKit as in the wiring table |
| Board won't boot or upload with everything connected | Something wired to a strapping pin (GPIO0, 2, 12, 15), or the DS18B20 pull-up missing on GPIO5 |
| Commands time out with "No ack" | DevKit offline; check `farm/node1/status` |

## Next
- Train the PlantVillage disease model (`laptop/vision/train.py`); the autopilot uses it automatically
- Irrigation decisions from soil moisture, soil temperature and EC (Q3 goal): suggest or switch the pump from the laptop
