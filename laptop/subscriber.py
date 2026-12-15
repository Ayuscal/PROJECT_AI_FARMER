"""AI Farmer - MQTT subscriber that logs every ESP32 message to SQLite.

Run (inside the farenv venv, with Mosquitto running):
    python subscriber.py

Tables in farm.db:
    sensor_readings  one row per environment message (farm/<node>/sensors).
                     soil_raw / soil_pct here repeat the LAST probe sample;
                     use soil_samples for real soil measurements.
    soil_samples     one row per servo-probe soil sample (farm/<node>/soil)
    vision           one row per camera analysis from autopilot.py (farm/<node>/vision)
    events           node status (online/offline) and command acks
"""
import json
import signal
import sqlite3
import sys
from datetime import datetime, timezone

import ec_calibration
import farm_config as cfg

SCHEMA = """
CREATE TABLE IF NOT EXISTS sensor_readings (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at   TEXT    NOT NULL,          -- UTC ISO-8601, laptop clock
    node          TEXT    NOT NULL,
    temperature_c REAL,
    humidity_pct  REAL,
    soil_raw      INTEGER,
    soil_pct      INTEGER,
    light_raw     INTEGER,
    light_lux     REAL,
    pump_on       INTEGER,
    motor         TEXT,
    rssi          INTEGER,
    uptime_s      INTEGER,
    raw_json      TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_readings_node_time ON sensor_readings(node, received_at);

CREATE TABLE IF NOT EXISTS soil_samples (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at   TEXT    NOT NULL,
    node          TEXT    NOT NULL,
    soil_raw      INTEGER,
    soil_pct      INTEGER,
    spread        INTEGER,                  -- max-min of the averaged readings
    sample_trigger TEXT,                    -- 'auto' or 'command'
    soil_temp_c   REAL,                     -- DS18B20 probe in the soil (NULL = no reading)
    ec_mode       TEXT,                     -- 'galvanic' (PH-4502C) or 'ac'
    ec_raw        REAL,                     -- Po mV or conductance uS, as sent by the ESP32
    ec_temp_c     REAL,                     -- temperature used for the 25 C correction
    ec_us_cm      REAL,                     -- uS/cm at 25 C with the calibration of the time (NULL = uncalibrated)
    raw_json      TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_soil_node_time ON soil_samples(node, received_at);

CREATE TABLE IF NOT EXISTS vision (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at   TEXT    NOT NULL,
    node          TEXT    NOT NULL,
    pan           INTEGER,
    tilt          INTEGER,
    plant_present INTEGER,
    green_ratio   REAL,
    plant         TEXT,
    disease       TEXT,
    confidence    REAL,
    status        TEXT,                     -- ok | low_confidence | no_leaf (trained model only)
    category      TEXT,
    model         TEXT,
    image         TEXT,                     -- path of the saved JPEG on the laptop
    raw_json      TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_vision_node_time ON vision(node, received_at);

CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at TEXT NOT NULL,
    node        TEXT NOT NULL,
    kind        TEXT NOT NULL,                -- 'status' or 'ack'
    payload     TEXT NOT NULL
);
"""

READING_FIELDS = ["temperature_c", "humidity_pct", "soil_raw", "soil_pct",
                  "light_raw", "light_lux", "pump_on", "motor", "rssi", "uptime_s"]


# Columns added after the first release; added to an existing farm.db on start.
MIGRATIONS = {
    "soil_samples": [("soil_temp_c", "REAL"), ("ec_mode", "TEXT"), ("ec_raw", "REAL"),
                     ("ec_temp_c", "REAL"), ("ec_us_cm", "REAL")],
    "vision": [("status", "TEXT"), ("category", "TEXT")],
}


def open_db(path):
    db = sqlite3.connect(path, check_same_thread=False)
    db.execute("PRAGMA journal_mode=WAL")   # lets a dashboard read while we write
    db.executescript(SCHEMA)
    for table, cols in MIGRATIONS.items():
        have = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        for name, typ in cols:
            if name not in have:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
    db.commit()
    return db


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def handle(db, topic, payload_bytes):
    parts = topic.split("/")
    if len(parts) != 3 or parts[0] != "farm":
        return
    node, kind = parts[1], parts[2]
    text = payload_bytes.decode("utf-8", errors="replace")
    ts = now_iso()

    if kind == "sensors":
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            print(f"[{ts}] {node}: bad JSON ignored: {text!r}", file=sys.stderr)
            return
        values = [data.get(f) for f in READING_FIELDS]
        if values[READING_FIELDS.index("pump_on")] is not None:
            values[READING_FIELDS.index("pump_on")] = int(bool(data["pump_on"]))
        db.execute(
            f"INSERT INTO sensor_readings (received_at, node, {', '.join(READING_FIELDS)}, raw_json) "
            f"VALUES (?, ?, {', '.join('?' * len(READING_FIELDS))}, ?)",
            [ts, node, *values, text],
        )
        db.commit()
        light = data.get("light_lux", data.get("light_raw"))
        print(f"[{ts}] {node}  T={data.get('temperature_c')}C  H={data.get('humidity_pct')}%  "
              f"light={light}  probe={data.get('probe')}  pump={'ON' if data.get('pump_on') else 'off'}  "
              f"motor={data.get('motor')}")
    elif kind == "soil":
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            print(f"[{ts}] {node}: bad soil JSON ignored: {text!r}", file=sys.stderr)
            return
        ec = ec_calibration.to_ec25(data.get("ec_raw"), data.get("ec_temp_c"))
        db.execute("INSERT INTO soil_samples (received_at, node, soil_raw, soil_pct, spread, sample_trigger, "
                   "soil_temp_c, ec_mode, ec_raw, ec_temp_c, ec_us_cm, raw_json) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (ts, node, data.get("soil_raw"), data.get("soil_pct"), data.get("spread"), data.get("trigger"),
                    data.get("soil_temp_c"), data.get("ec_mode"), data.get("ec_raw"), data.get("ec_temp_c"), ec, text))
        db.commit()
        ec_text = ""
        if "ec_raw" in data:
            ec_text = f"  EC={ec} uS/cm" if ec is not None else f"  EC raw={data['ec_raw']} (uncalibrated)"
        print(f"[{ts}] {node}  SOIL SAMPLE ({data.get('trigger')}): {data.get('soil_pct')}%  raw={data.get('soil_raw')}"
              f"  soil temp={data.get('soil_temp_c')} C{ec_text}")
    elif kind == "vision":
        try:
            d = json.loads(text)
        except json.JSONDecodeError:
            return
        # Accepts both autopilot.py results and vision/vision_node.py results.
        status = d.get("status")
        present = d.get("plant_present", status is not None and status != "no_leaf")
        ratio = d.get("green_ratio", d.get("leaf_fraction"))
        db.execute("INSERT INTO vision (received_at, node, pan, tilt, plant_present, green_ratio, plant, disease, "
                   "confidence, status, category, model, image, raw_json) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (ts, node, d.get("pan"), d.get("tilt"), int(bool(present)), ratio,
                    d.get("plant"), d.get("disease"), d.get("confidence"), status, d.get("category"),
                    d.get("model"), d.get("image"), text))
        db.commit()
        if present:
            print(f"[{ts}] {node}  VISION pan {d.get('pan')}: plant={d.get('plant')} disease={d.get('disease')} "
                  f"conf={d.get('confidence')}")
    elif kind in ("status", "ack"):
        db.execute("INSERT INTO events (received_at, node, kind, payload) VALUES (?, ?, ?, ?)",
                   (ts, node, kind, text))
        db.commit()
        print(f"[{ts}] {node}  {kind.upper()}: {text}")


def main():
    db = open_db(cfg.DB_PATH)
    client = cfg.make_client("ai-farmer-logger")

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            print(f"MQTT connect failed: {reason_code}", file=sys.stderr)
            return
        print(f"Connected to {cfg.MQTT_HOST}:{cfg.MQTT_PORT}, logging to {cfg.DB_PATH}")
        # (Re)subscribe on every connect so a broker restart is survived.
        client.subscribe([("farm/+/sensors", 1), ("farm/+/soil", 1), ("farm/+/vision", 1), ("farm/+/status", 1), ("farm/+/ack", 1)])

    def on_disconnect(client, userdata, flags, reason_code, properties):
        print(f"Disconnected ({reason_code}), retrying...", file=sys.stderr)

    def on_message(client, userdata, msg):
        try:
            handle(db, msg.topic, msg.payload)
        except Exception as exc:  # keep logging even if one message is odd
            print(f"Error handling {msg.topic}: {exc}", file=sys.stderr)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    client.reconnect_delay_set(min_delay=1, max_delay=30)

    signal.signal(signal.SIGINT, lambda *_: client.disconnect())
    client.connect_async(cfg.MQTT_HOST, cfg.MQTT_PORT, keepalive=30)
    try:
        client.loop_forever(retry_first_connection=True)
    finally:
        db.close()
        print("Stopped.")


if __name__ == "__main__":
    main()
