"""AI Farmer - simulated ESP32 node, for testing the laptop side with no hardware.

It publishes the same JSON the real sketch does and answers pump/motor/buzzer
commands with the same acks. Useful for checking Mosquitto + subscriber.py,
or for building the dashboard while the ESP32 is on the bench.

    python fake_node.py            # publishes every 5 s as node1
    python fake_node.py --interval 1 --node node2
"""
import argparse
import json
import random
import time

import farm_config as cfg


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--node", default=cfg.NODE_ID)
    p.add_argument("--interval", type=float, default=5.0)
    p.add_argument("--count", type=int, default=0, help="stop after N readings (0 = forever)")
    args = p.parse_args()

    base = f"farm/{args.node}"
    state = {"pump_on": False, "pump_off_at": 0.0, "motor": "stop", "motor_stop_at": 0.0, "soil": 45.0}
    client = cfg.make_client(f"ai-farmer-fake-{args.node}")
    client.will_set(f"{base}/status", "offline", qos=1, retain=True)

    def ack(cmd, result):
        client.publish(f"{base}/ack", json.dumps({"cmd": cmd, "result": result, "uptime_s": int(time.monotonic())}))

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
        if cmd == "pump":
            if body.get("state") == "on":
                secs = max(1, min(int(body.get("seconds", 5)), 30))
                state.update(pump_on=True, pump_off_at=time.time() + secs)
                ack("pump", f"on for {secs}s")
            else:
                state.update(pump_on=False, pump_off_at=0)
                ack("pump", "off")
        elif cmd == "motor":
            action = body.get("action", "stop")
            secs = max(1, min(int(body.get("seconds", 1)), 10))
            if action in ("forward", "backward", "left", "right"):
                state.update(motor=action, motor_stop_at=time.time() + secs)
                ack("motor", f"{action} speed {body.get('speed', 180)} for {secs}s")
            else:
                state.update(motor="stop", motor_stop_at=0)
                ack("motor", "stop")
        elif cmd == "buzzer":
            ack("buzzer", f"beep {body.get('ms', 200)}ms")
        else:
            ack(cmd, "unknown command")

    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(cfg.MQTT_HOST, cfg.MQTT_PORT, keepalive=15)
    client.loop_start()

    sent = 0
    try:
        while args.count == 0 or sent < args.count:
            now = time.time()
            if state["pump_off_at"] and now >= state["pump_off_at"]:
                state.update(pump_on=False, pump_off_at=0); ack("pump", "auto off")
            if state["motor_stop_at"] and now >= state["motor_stop_at"]:
                state.update(motor="stop", motor_stop_at=0); ack("motor", "auto stop")
            # soil dries slowly, rises while the pump runs
            state["soil"] = max(0, min(100, state["soil"] + (4 if state["pump_on"] else -0.3)))
            soil_pct = round(state["soil"])
            reading = {
                "node": args.node,
                "uptime_s": int(time.monotonic()),
                "temperature_c": round(random.uniform(24, 32), 1),
                "humidity_pct": round(random.uniform(45, 75), 1),
                "soil_raw": int(3000 - soil_pct * 17),
                "soil_pct": soil_pct,
                "light_raw": random.randint(800, 3500),
                "pump_on": state["pump_on"],
                "motor": state["motor"],
                "rssi": random.randint(-70, -45),
            }
            client.publish(f"{base}/sensors", json.dumps(reading), qos=0)
            sent += 1
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass
    finally:
        client.publish(f"{base}/status", "offline", qos=1, retain=True).wait_for_publish(2)
        client.loop_stop()
        client.disconnect()


if __name__ == "__main__":
    main()
