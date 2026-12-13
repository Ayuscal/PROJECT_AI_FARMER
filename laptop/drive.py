"""AI Farmer - drive the rover from the laptop while watching the ESP32-CAM.

Opens the ESP32-CAM's live stream in a window and turns key presses into MQTT
drive commands for the ESP32 DevKit. Live sensor readings are drawn on top.

    python drive.py --cam http://192.168.1.60:81/stream
    (or set CAM_URL once:  $env:CAM_URL="http://192.168.1.60:81/stream")

Keys (click the video window first so it has keyboard focus):
    W / Up arrow      forward             S / Down arrow   backward
    A / Left arrow    spin left           D / Right arrow  spin right
    Space             stop now            + / -            speed up / down
    J / L             camera left/right   I / K            camera up/down
    C                 center camera
    P                 take a soil sample  U                lift soil probe
    B                 beep                Q or Esc         stop and quit

Hold a key to keep moving. Each press tells the ESP32 to move for --ms
milliseconds (default 600); holding the key repeats it, and letting go stops
the rover within that time even if this script or WiFi dies.

The stream URL is the one the ESP32-CAM prints on its serial monitor. With the
standard CameraWebServer sketch it is http://<cam-ip>:81/stream.
"""
import argparse
import json
import os
import threading
import time

import cv2
import numpy as np

import farm_config as cfg

KEYS = {
    ord("w"): "forward", ord("W"): "forward",
    ord("s"): "backward", ord("S"): "backward",
    ord("a"): "left", ord("A"): "left",
    ord("d"): "right", ord("D"): "right",
    # Arrow keys from cv2.waitKeyEx (Windows codes, then Linux/GTK codes)
    2490368: "forward", 2621440: "backward", 2424832: "left", 2555904: "right",
    65362: "forward", 65364: "backward", 65361: "left", 65363: "right",
}


class Stream:
    """Reads the MJPEG stream in a background thread and keeps only the newest frame."""

    def __init__(self, url):
        self.url = url
        self.frame = None
        self.error = "connecting to camera..."
        self.running = True
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while self.running:
            cap = cv2.VideoCapture(self.url)
            if not cap.isOpened():
                self.error = f"no camera at {self.url}, retrying"
                time.sleep(2)
                continue
            self.error = None
            while self.running:
                ok, frame = cap.read()
                if not ok:
                    self.error = "camera stream lost, reconnecting"
                    break
                self.frame = frame
            cap.release()


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cam", default=os.getenv("CAM_URL", ""), help="ESP32-CAM stream URL")
    p.add_argument("--node", default=cfg.NODE_ID)
    p.add_argument("--speed", type=int, default=180, help="starting motor PWM 0-255")
    p.add_argument("--ms", type=int, default=600, help="how long each key press drives (ms)")
    args = p.parse_args()

    base = f"farm/{args.node}"
    state = {"sensors": {}, "soil": None, "ack": "", "status": "?", "speed": args.speed,
             "pan": None, "tilt": None, "range": None}
    client = cfg.make_client("ai-farmer-drive")

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            state["ack"] = f"MQTT connect failed: {reason_code}"
            return
        client.subscribe([(f"{base}/sensors", 0), (f"{base}/soil", 1), (f"{base}/range", 0),
                          (f"{base}/ack", 1), (f"{base}/status", 1)])

    def on_message(client, userdata, msg):
        kind = msg.topic.rsplit("/", 1)[-1]
        text = msg.payload.decode(errors="replace")
        try:
            if kind == "sensors":
                state["sensors"] = json.loads(text)
                if state["pan"] is None:   # start from wherever the camera is pointing
                    state["pan"] = state["sensors"].get("pan", 90)
                    state["tilt"] = state["sensors"].get("tilt", 90)
            elif kind == "range":
                state["range"] = json.loads(text).get("cm")
            elif kind == "soil":
                state["soil"] = json.loads(text)
            elif kind == "ack":
                a = json.loads(text)
                state["ack"] = f"{a.get('cmd')}: {a.get('result')}"
            elif kind == "status":
                state["status"] = text
        except json.JSONDecodeError:
            pass

    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(cfg.MQTT_HOST, cfg.MQTT_PORT, keepalive=15)
    client.loop_start()

    def send(target, body):
        client.publish(f"{base}/cmd/{target}", json.dumps(body), qos=0 if target == "motor" else 1)

    stream = Stream(args.cam) if args.cam else None
    win = "AI Farmer - drive"
    cv2.namedWindow(win, cv2.WINDOW_NORMAL)
    last_action, last_sent = "stop", 0.0

    try:
        while True:
            frame = stream.frame.copy() if stream and stream.frame is not None else np.zeros((480, 640, 3), np.uint8)
            draw_hud(frame, state, last_action, stream)
            cv2.imshow(win, frame)

            key = cv2.waitKeyEx(30)
            now = time.monotonic()
            if key in (ord("q"), ord("Q"), 27):
                break
            if key in KEYS:
                action = KEYS[key]
                # Key auto-repeat fires ~30x/s; resend at most every 100 ms.
                if action != last_action or now - last_sent > 0.1:
                    send("motor", {"action": action, "speed": state["speed"], "ms": args.ms})
                    last_action, last_sent = action, now
            elif key == ord(" "):
                send("motor", {"action": "stop"})
                last_action = "stop"
            elif key in (ord("+"), ord("=")):
                state["speed"] = min(255, state["speed"] + 15)
            elif key in (ord("-"), ord("_")):
                state["speed"] = max(0, state["speed"] - 15)
            elif key in (ord("p"), ord("P")):
                send("soil", {"action": "sample"})
            elif key in (ord("u"), ord("U")):
                send("soil", {"action": "up"})
            elif key in (ord("b"), ord("B")):
                send("buzzer", {"ms": 200})
            elif key in (ord("j"), ord("J"), ord("l"), ord("L"), ord("i"), ord("I"), ord("k"), ord("K")):
                pan = state["pan"] if state["pan"] is not None else 90
                tilt = state["tilt"] if state["tilt"] is not None else 90
                ch = chr(key).lower()
                # Servo direction depends on how it is mounted; swap the signs here if it moves the wrong way.
                pan += {"j": 10, "l": -10}.get(ch, 0)
                tilt += {"i": 10, "k": -10}.get(ch, 0)
                state["pan"], state["tilt"] = max(0, min(180, pan)), max(0, min(180, tilt))
                send("camera", {"pan": state["pan"], "tilt": state["tilt"]})
            elif key in (ord("c"), ord("C")):
                state["pan"], state["tilt"] = None, None   # re-read the centre from the next sensors message
                send("camera", {"center": True})
            # Forget the held action once the ESP32's own timer would have stopped it
            if last_action != "stop" and now - last_sent > args.ms / 1000:
                last_action = "stop"
            if cv2.getWindowProperty(win, cv2.WND_PROP_VISIBLE) < 1:
                break
    finally:
        send("motor", {"action": "stop"})
        time.sleep(0.2)
        if stream:
            stream.running = False
        client.loop_stop()
        client.disconnect()
        cv2.destroyAllWindows()


def draw_hud(frame, state, action, stream):
    s = state["sensors"]
    soil = state["soil"]
    light = s.get("light_lux", s.get("light_raw"))
    lines = [
        f"node {state['status']}   drive: {action}   speed {state['speed']}   probe: {s.get('probe', '?')}",
        f"T {s.get('temperature_c')} C   H {s.get('humidity_pct')} %   light {light}   "
        f"cam pan {state['pan']} tilt {state['tilt']}"
        + (f"   range {state['range']} cm" if state["range"] is not None else ""),
        f"soil {soil['soil_pct']} % ({soil['trigger']})" if soil else f"soil {s.get('soil_pct')} %",
        state["ack"],
    ]
    if stream is None:
        lines.append("no --cam URL given: driving without video")
    elif stream.error:
        lines.append(stream.error)
    y = 24
    for text in lines:
        if not text:
            continue
        cv2.putText(frame, text, (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(frame, text, (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
        y += 22
    cv2.putText(frame, "WASD drive  space stop  +/- speed  IJKL camera  C center  P soil  U probe up  Q quit",
                (10, frame.shape[0] - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (200, 255, 200), 1, cv2.LINE_AA)


if __name__ == "__main__":
    main()
