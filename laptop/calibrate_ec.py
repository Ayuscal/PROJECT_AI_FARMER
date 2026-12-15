"""AI Farmer - calibrate the soil EC rods with salt solutions of known EC.

You need: a cup of distilled or rain water, table salt, a kitchen scale (or a
store-bought 1413 uS/cm calibration solution), and the rover with the laptop
side running (Mosquitto + this script; subscriber.py can run too).

Approximate solutions (non-iodised salt, at 25 C, mixed well):
    0.5 g salt per litre   ~ 1000 uS/cm
    1.0 g salt per litre   ~ 2000 uS/cm
    2.0 g salt per litre   ~ 3900 uS/cm
Rinse the rods with distilled water and dry them between solutions.

    python calibrate_ec.py            # walks you through it, saves ec_calibration.json

The script lowers the rods (soil "down"), averages the live readings for each
solution, fits a straight line and lifts the rods at the end. Use at least two
solutions with EC_MODE 0 (PH-4502C); one is enough with EC_MODE 1.
"""
import json
import os
import statistics
import sys
import threading
import time

import ec_calibration
import farm_config as cfg


def main():
    base = f"farm/{cfg.NODE_ID}"
    live, cv = [], threading.Condition()
    info = {"mode": None, "temp": None}
    client = cfg.make_client(f"ai-farmer-ec-cal-{os.getpid()}")

    def on_connect(c, u, f, rc, p):
        c.subscribe([(f"{base}/sensors", 0), (f"{base}/soil", 1)])

    def on_message(c, u, msg):
        try:
            d = json.loads(msg.payload)
        except json.JSONDecodeError:
            return
        with cv:
            if msg.topic.endswith("/soil"):
                info["mode"] = d.get("ec_mode", info["mode"])
            elif "ec_live_raw" in d:
                # DS18B20 temperature if the probe is in the solution too, else the DHT22 air temperature
                live.append((d["ec_live_raw"], d.get("soil_live_temp_c", d.get("temperature_c"))))
                cv.notify_all()

    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(cfg.MQTT_HOST, cfg.MQTT_PORT, keepalive=30)
    client.loop_start()

    mode = input("EC_MODE in your config.h: 0 = PH-4502C board, 1 = AC excitation [0]: ").strip() or "0"
    mode = "ac" if mode == "1" else "galvanic"
    points = []
    client.publish(f"{base}/cmd/soil", json.dumps({"action": "down"}), qos=1)
    print("Rods lowering. Readings arrive with each sensors message (every 5 s).")
    try:
        while True:
            known = input("\nPut the rods in a solution, then type its EC in uS/cm (Enter when done): ").strip()
            if not known:
                break
            temp = input("Solution temperature in C (Enter = use the DS18B20, or DHT22 if none): ").strip()
            with cv:
                live.clear()
            print("Waiting for the reading to settle (about 30 s)...", end="", flush=True)
            got = []
            end = time.monotonic() + 45
            while len(got) < 6 and time.monotonic() < end:
                with cv:
                    cv.wait(1)
                    got, temps = [v for v, _ in live], [t for _, t in live if t is not None]
                print(".", end="", flush=True)
            print()
            if len(got) < 3:
                print("Not enough live readings. Is the rover online and the probe held down?")
                continue
            values = got[2:]                       # drop the first readings while it settles
            raw = statistics.mean(values)
            spread = (max(values) - min(values)) / (abs(raw) or 1) * 100
            t = float(temp) if temp else (statistics.mean(temps) if temps else 25.0)
            points.append({"raw": round(raw, 2), "ec25": float(known), "temp_c": round(t, 1)})
            print(f"  raw {raw:.1f} (varied {spread:.0f}%), {t:.1f} C -> {known} uS/cm")
            if spread > 10:
                print("  The reading drifted by more than 10%. Stir, wait a minute, and repeat this solution if you can.")
        if not points:
            print("No points taken; calibration unchanged.")
            return
        if mode == "galvanic" and len(points) < 2:
            print("The PH-4502C reading needs at least two solutions; calibration unchanged.")
            return
        cal = ec_calibration.fit(points, mode)
        ec_calibration.save(cal)
        print(f"\nSaved {ec_calibration.CAL_PATH}: EC = {cal['a']:.4g} x raw + {cal['b']:.4g} (before 25 C correction)")
        for p in points:
            back = ec_calibration.to_ec25(p["raw"], p["temp_c"], cal)
            print(f"  check: {p['ec25']:.0f} uS/cm solution reads as {back:.0f}")
    finally:
        client.publish(f"{base}/cmd/soil", json.dumps({"action": "up"}), qos=1)
        time.sleep(0.5)
        client.loop_stop()
        client.disconnect()
        print("Rods lifted.")


if __name__ == "__main__":
    sys.exit(main())
