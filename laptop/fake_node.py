"""AI Farmer - simulated ESP32 rover node, for testing the laptop side with no hardware.

Publishes the same JSON as the real sketch and answers motor / soil / pump /
buzzer commands the same way, including the servo soil-probe sequence and the
rule that wheels stay locked while the probe is down.

    python fake_node.py                      # environment every 5 s, soil sample every 60 s
    python fake_node.py --interval 1 --soil-every 0 --node node2
"""
import argparse
import json
import math
import random
import threading
import time

import farm_config as cfg

SERVO_MOVE_S = 0.8
SOIL_SETTLE_S = 2.0
MOTOR_MAX_MS = 3000


def fake_ec_raw(moisture):
    """PH-4502C Po in mV: wetter soil conducts more and moves Po further from its 2500 mV rest point."""
    return round(2500 + moisture * 12 + random.uniform(-15, 15), 1)


def fake_soil_temp():
    """Soil follows the air slowly: a gentle daily swing around 24 C."""
    hour = time.localtime().tm_hour + time.localtime().tm_min / 60
    return round(24 + 3 * math.sin((hour - 9) / 24 * 2 * math.pi) + random.uniform(-0.2, 0.2), 1)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--node", default=cfg.NODE_ID)
    p.add_argument("--interval", type=float, default=5.0, help="seconds between environment messages")
    p.add_argument("--soil-every", type=float, default=60.0, help="automatic soil sample period in s (0 = off)")
    p.add_argument("--count", type=int, default=0, help="stop after N environment messages (0 = forever)")
    p.add_argument("--ultrasonic", action="store_true", help="simulate the HC-SR04 (range topic, obstacle stops)")
    args = p.parse_args()

    base = f"farm/{args.node}"
    lock = threading.Lock()
    st = {"pump_on": False, "pump_off_at": 0.0, "motor": "stop", "motor_stop_at": 0.0,
          "probe": "up", "probe_next": 0.0, "trigger": "auto", "moisture": 45.0,
          "last_soil": None, "last_sample_at": time.time(), "pan": 90, "tilt": 90,
          "range": 150.0, "last_range_pub": 0.0}
    OBSTACLE_CM = 25
    client = cfg.make_client(f"ai-farmer-fake-{args.node}")
    client.will_set(f"{base}/status", "offline", qos=1, retain=True)

    def ack(cmd, result):
        client.publish(f"{base}/ack", json.dumps({"cmd": cmd, "result": result, "uptime_s": int(time.monotonic())}))

    def start_sample(trigger):
        st.update(motor="stop", motor_stop_at=0, probe="lowering",
                  probe_next=time.time() + SERVO_MOVE_S, trigger=trigger)

    def on_connect(client, userdata, flags, reason_code, properties):
        client.publish(f"{base}/status", "online", qos=1, retain=True)
        client.subscribe(f"{base}/cmd/#", 1)
        print(f"Fake {args.node} connected")

    def on_message(client, userdata, msg):
        cmd = msg.topic.rsplit("/", 1)[-1]
        try:
            body = json.loads(msg.payload)
        except json.JSONDecodeError as e:
            return ack(cmd, f"bad json: {e}")
        with lock:
            busy = st["probe"] in ("lowering", "settling", "raising")
            if cmd == "motor":
                action = body.get("action", "stop")
                if action == "stop":
                    st.update(motor="stop", motor_stop_at=0); return ack("motor", "stop")
                if st["probe"] != "up":
                    st.update(motor="stop", motor_stop_at=0)
                    return ack("motor", f"refused: soil probe is {st['probe']}")
                if action == "forward" and args.ultrasonic and st["range"] < OBSTACLE_CM:
                    st.update(motor="stop", motor_stop_at=0)
                    return ack("motor", f"refused: obstacle at {st['range']:.0f} cm")
                if action not in ("forward", "backward", "left", "right"):
                    return ack("motor", f"unknown action: {action}")
                ms = body.get("ms", int(body.get("seconds", 0.5) * 1000))
                ms = max(50, min(int(ms), MOTOR_MAX_MS))
                was_same = st["motor"] == action
                st.update(motor=action, motor_stop_at=time.time() + ms / 1000)
                if not was_same:
                    ack("motor", f"{action} speed {body.get('speed', 180)} for {ms}ms")
            elif cmd == "soil":
                action = body.get("action", "sample")
                if action in ("sample", "down", "angle") and busy:
                    return ack("soil", f"busy: {st['probe']}")
                if action == "sample":
                    start_sample("command"); ack("soil", "sampling")
                elif action == "down":
                    st.update(motor="stop", motor_stop_at=0, probe="down")
                    ack("soil", "probe down (wheels locked until up)")
                elif action == "up":
                    st.update(probe="raising", probe_next=time.time() + SERVO_MOVE_S); ack("soil", "raising")
                elif action == "angle":
                    st.update(motor="stop", motor_stop_at=0, probe="manual")
                    ack("soil", f"servo at {int(body.get('deg', 10))} deg (send up to park)")
                else:
                    ack("soil", f"unknown action: {action}")
            elif cmd == "camera":
                if body.get("center"):
                    st.update(pan=90, tilt=90)
                else:
                    st["pan"] = max(20, min(160, int(body.get("pan", st["pan"]))))
                    st["tilt"] = max(45, min(135, int(body.get("tilt", st["tilt"]))))
                ack("camera", f"pan {st['pan']} tilt {st['tilt']}")
            elif cmd == "pump":
                if body.get("state") == "on":
                    secs = max(1, min(int(body.get("seconds", 5)), 30))
                    st.update(pump_on=True, pump_off_at=time.time() + secs)
                    ack("pump", f"on for {secs}s")
                else:
                    st.update(pump_on=False, pump_off_at=0)
                    ack("pump", "off")
            elif cmd == "buzzer":
                ack("buzzer", f"beep {body.get('ms', 200)}ms")
            else:
                ack(cmd, "unknown command")

    def tick():
        """Advance timers and the probe state machine (called often)."""
        now = time.time()
        with lock:
            if st["pump_off_at"] and now >= st["pump_off_at"]:
                st.update(pump_on=False, pump_off_at=0); ack("pump", "auto off")
            if st["motor_stop_at"] and now >= st["motor_stop_at"]:
                st.update(motor="stop", motor_stop_at=0)
            if args.ultrasonic:
                # forward closes the gap, backward/turning opens it up again
                d = {"forward": -2.0, "backward": 2.0}.get(st["motor"], 0.0)
                if st["motor"] in ("left", "right"):
                    d = random.uniform(1, 5)
                st["range"] = max(5.0, min(300.0, st["range"] + d + random.uniform(-1, 1)))
                if st["motor"] == "forward" and st["range"] < OBSTACLE_CM:
                    st.update(motor="stop", motor_stop_at=0)
                    ack("motor", f"obstacle stop at {st['range']:.0f} cm")
                if now - st["last_range_pub"] >= 0.2:
                    st["last_range_pub"] = now
                    client.publish(f"{base}/range", json.dumps({"cm": round(st["range"], 1)}))
            if st["probe"] in ("lowering", "settling", "raising") and now >= st["probe_next"]:
                if st["probe"] == "lowering":
                    st.update(probe="settling", probe_next=now + SOIL_SETTLE_S)
                elif st["probe"] == "settling":
                    pct = round(st["moisture"])
                    raw = int(3000 - pct * 17)
                    sample = {"node": args.node, "soil_raw": raw, "soil_pct": pct,
                              "spread": random.randint(5, 30), "samples": 10,
                              "trigger": st["trigger"], "soil_temp_c": fake_soil_temp(),
                              "uptime_s": int(time.monotonic())}
                    sample.update(ec_mode="galvanic", ec_raw=fake_ec_raw(st["moisture"]),
                                  ec_temp_c=sample["soil_temp_c"])
                    client.publish(f"{base}/soil", json.dumps(sample), qos=1)
                    st.update(last_soil=sample, last_sample_at=now, probe="raising",
                              probe_next=now + SERVO_MOVE_S)
                else:
                    st["probe"] = "up"
            if (args.soil_every > 0 and st["probe"] == "up" and st["motor"] == "stop"
                    and now - st["last_sample_at"] >= args.soil_every):
                start_sample("auto")

    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(cfg.MQTT_HOST, cfg.MQTT_PORT, keepalive=15)
    client.loop_start()

    sent = 0
    next_pub = time.time()
    try:
        while args.count == 0 or sent < args.count:
            tick()
            if time.time() >= next_pub:
                next_pub += args.interval
                with lock:
                    # soil dries slowly, rises while the pump runs
                    st["moisture"] = max(0, min(100, st["moisture"] + (4 if st["pump_on"] else -0.3)))
                    soil = st["last_soil"]
                    reading = {
                        "node": args.node,
                        "uptime_s": int(time.monotonic()),
                        "temperature_c": round(random.uniform(24, 32), 1),
                        "humidity_pct": round(random.uniform(45, 75), 1),
                        "light_raw": random.randint(800, 3500),
                        "soil_pct": soil["soil_pct"] if soil else None,
                        "probe": st["probe"],
                        "pan": st["pan"],
                        "tilt": st["tilt"],
                        "pump_on": st["pump_on"],
                        "motor": st["motor"],
                        "rssi": random.randint(-70, -45),
                    }
                    if soil:
                        reading.update(soil_raw=soil["soil_raw"], soil_age_s=int(time.time() - st["last_sample_at"]))
                    if soil and soil.get("soil_temp_c") is not None:
                        reading["soil_temp_c"] = soil["soil_temp_c"]
                    if st["probe"] == "down":
                        reading["soil_live_temp_c"] = fake_soil_temp()
                        reading["ec_live_raw"] = fake_ec_raw(st["moisture"])
                client.publish(f"{base}/sensors", json.dumps(reading), qos=0)
                sent += 1
            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        client.publish(f"{base}/status", "offline", qos=1, retain=True).wait_for_publish(2)
        client.loop_stop()
        client.disconnect()


if __name__ == "__main__":
    main()
