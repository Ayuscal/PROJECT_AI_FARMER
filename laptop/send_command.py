"""AI Farmer - send a command to the ESP32 and wait for its ack.

Examples:
    python send_command.py pump on 10        # pump on for 10 s (ESP32 caps at PUMP_MAX_SECONDS)
    python send_command.py pump off
    python send_command.py motor forward 1.5 --speed 180   # drive 1.5 s (ESP32 caps at MOTOR_MAX_MS)
    python send_command.py motor stop
    python send_command.py soil sample       # lower probe, settle, read, lift
    python send_command.py soil down         # hold probe in the soil (wheels locked)
    python send_command.py soil up
    python send_command.py soil angle 90     # move the moisture servo to 90 deg, to find UP/DOWN angles
    python send_command.py soil angle 90 --servo temp   # same for the DS18B20 servo
    python send_command.py camera 90 80      # pan 90 deg, tilt 80 deg
    python send_command.py camera center
    python send_command.py buzzer 300        # beep 300 ms
"""
import argparse
import json
import os
import sys
import threading

import farm_config as cfg


def build(args):
    if args.target == "pump":
        if args.action not in ("on", "off"):
            sys.exit("pump action must be on or off")
        body = {"state": args.action}
        if args.action == "on":
            body["seconds"] = int(args.value or 5)
    elif args.target == "motor":
        if args.action not in ("forward", "backward", "left", "right", "stop"):
            sys.exit("motor action must be forward, backward, left, right or stop")
        body = {"action": args.action}
        if args.action != "stop":
            body.update(speed=args.speed, ms=int(float(args.value or 1) * 1000))
    elif args.target == "soil":
        if args.action not in ("sample", "down", "up", "angle"):
            sys.exit("soil action must be sample, down, up or angle")
        body = {"action": args.action}
        if args.action == "angle":
            if args.value is None:
                sys.exit("soil angle needs a value in degrees, e.g. soil angle 90")
            body["deg"] = int(args.value)
            body["servo"] = args.servo
    elif args.target == "camera":
        if args.action == "center":
            body = {"center": True}
        else:
            body = {"pan": int(args.action)}
            if args.value is not None:
                body["tilt"] = int(args.value)
    else:  # buzzer
        body = {"ms": int(args.action)}
    return body


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("target", choices=["pump", "motor", "soil", "camera", "buzzer"])
    p.add_argument("action", help="pump: on/off; motor: forward/backward/left/right/stop; soil: sample/down/up/angle; camera: pan degrees or center; buzzer: ms")
    p.add_argument("value", nargs="?", help="seconds (pump/motor), degrees (soil angle), or tilt degrees (camera)")
    p.add_argument("--speed", type=int, default=180, help="motor PWM 0-255 (default 180)")
    p.add_argument("--servo", choices=["moisture", "temp"], default="moisture", help="which probe servo for soil angle")
    p.add_argument("--node", default=cfg.NODE_ID)
    p.add_argument("--timeout", type=float, default=5.0, help="seconds to wait for the ack")
    args = p.parse_args()

    topic = f"farm/{args.node}/cmd/{args.target}"
    payload = json.dumps(build(args))
    got_ack = threading.Event()
    got_soil = threading.Event()
    wants_soil = args.target == "soil" and args.action == "sample"
    failed = []
    rejected = []
    # Unique client id: two copies running at once would otherwise kick each other off the broker.
    client = cfg.make_client(f"ai-farmer-cmd-{args.target}-{os.getpid()}")

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            print(f"MQTT connect failed: {reason_code}", file=sys.stderr)
            failed.append(reason_code)
            got_ack.set()
            return
        client.subscribe([(f"farm/{args.node}/ack", 1), (f"farm/{args.node}/soil", 1)])

    def on_subscribe(client, userdata, mid, reason_codes, properties):
        client.publish(topic, payload, qos=1)
        print(f"Sent {topic} {payload}")

    def on_message(client, userdata, msg):
        data = json.loads(msg.payload)
        if msg.topic.endswith("/soil"):
            if wants_soil:
                print(f"SOIL from {args.node}: {data.get('soil_pct')}% (raw {data.get('soil_raw')}, spread {data.get('spread')}), "
                      f"soil temp {data.get('soil_temp_c')} C")
                got_soil.set()
            return
        ack = data
        if ack.get("cmd") == args.target and not got_ack.is_set():
            result = str(ack.get("result"))
            print(f"ACK from {args.node}: {result}")
            if result.startswith(("busy", "refused", "unknown", "bad json")):
                rejected.append(result)
            got_ack.set()

    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message
    client.connect(cfg.MQTT_HOST, cfg.MQTT_PORT, keepalive=30)
    client.loop_start()
    ok = got_ack.wait(args.timeout)
    soil_ok = True
    if ok and wants_soil and not failed and not rejected:
        soil_ok = got_soil.wait(20)   # lower + settle + read + lift takes a few seconds
    client.loop_stop()
    client.disconnect()
    if failed or rejected:
        sys.exit(1)
    if not ok:
        print(f"No ack within {args.timeout}s. Is the ESP32 online? (check farm/{args.node}/status)", file=sys.stderr)
        sys.exit(1)
    if not soil_ok:
        print("Sampling started but no soil reading arrived within 20 s.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
