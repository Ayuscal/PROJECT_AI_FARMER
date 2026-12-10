"""AI Farmer - send a command to the ESP32 and wait for its ack.

Examples:
    python send_command.py pump on 10        # pump on for 10 s (ESP32 caps at PUMP_MAX_SECONDS)
    python send_command.py pump off
    python send_command.py motor forward 2 --speed 180
    python send_command.py motor stop
    python send_command.py buzzer 300        # beep 300 ms
"""
import argparse
import json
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
        body = {"action": args.action, "speed": args.speed, "seconds": int(args.value or 1)}
    else:  # buzzer
        body = {"ms": int(args.action)}
    return body


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("target", choices=["pump", "motor", "buzzer"])
    p.add_argument("action", help="on/off, forward/backward/left/right/stop, or buzzer ms")
    p.add_argument("value", nargs="?", help="seconds to run (pump/motor)")
    p.add_argument("--speed", type=int, default=180, help="motor PWM 0-255 (default 180)")
    p.add_argument("--node", default=cfg.NODE_ID)
    p.add_argument("--timeout", type=float, default=5.0, help="seconds to wait for the ack")
    args = p.parse_args()

    topic = f"farm/{args.node}/cmd/{args.target}"
    payload = json.dumps(build(args))
    got_ack = threading.Event()
    failed = []
    client = cfg.make_client(f"ai-farmer-cmd-{args.target}")

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            print(f"MQTT connect failed: {reason_code}", file=sys.stderr)
            failed.append(reason_code)
            got_ack.set()
            return
        client.subscribe(f"farm/{args.node}/ack", 1)

    def on_subscribe(client, userdata, mid, reason_codes, properties):
        client.publish(topic, payload, qos=1)
        print(f"Sent {topic} {payload}")

    def on_message(client, userdata, msg):
        ack = json.loads(msg.payload)
        if ack.get("cmd") == args.target:
            print(f"ACK from {args.node}: {ack.get('result')}")
            got_ack.set()

    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message
    client.connect(cfg.MQTT_HOST, cfg.MQTT_PORT, keepalive=30)
    client.loop_start()
    ok = got_ack.wait(args.timeout)
    client.loop_stop()
    client.disconnect()
    if failed:
        sys.exit(1)
    if not ok:
        print(f"No ack within {args.timeout}s. Is the ESP32 online? (check farm/{args.node}/status)", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
