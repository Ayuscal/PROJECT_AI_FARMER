"""AI Farmer - watch the ESP32-CAM, detect plant + disease, publish on MQTT.

    python vision/vision_node.py --cam http://192.168.1.61
    (or set CAM_IP once:  $env:CAM_IP="http://192.168.1.61")

Every --interval seconds it grabs a snapshot from http://<cam>/capture, runs
the model and publishes JSON on farm/<node>/vision:

    {"plant": "Tomato", "disease": "Early blight", "confidence": 0.91,
     "category": "Early Blight", "status": "ok", "frames": 3, "ts": ...}

The answer is averaged over the last --smooth frames, so one blurry frame
while the rover moves does not flip the result. The average restarts when no
leaf is in view.

On-demand scans: publish {"cmd": "scan"} (optionally "frames": 5) to
farm/<node>/vision/cmd and it answers on farm/<node>/vision with averaged
frames. Use --interval 0 to only scan on demand (the rover stops at a plant,
asks for a scan, waits for the answer).

Options worth knowing:
    --show            preview window with the result drawn on it
    --save-dir DIR    keep every frame + its result (your own dataset for
                      retraining, see README "Closing the lab-to-field gap")
    --no-mqtt         just print results (no broker needed)
"""
import argparse
import json
import os
import queue
import sys
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))  # laptop/ for farm_config
from detector import DEFAULT_MODEL_DIR, PlantDiseaseDetector, draw, fetch_frame  # noqa: E402


class Smoother:
    """Averages class probabilities over the last n frames that showed a leaf."""

    def __init__(self, n):
        self.buf = deque(maxlen=max(1, n))

    def add(self, probs):
        if probs is None:
            self.buf.clear()
            return None
        self.buf.append(probs)
        return np.mean(self.buf, axis=0)


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cam", default=os.getenv("CAM_IP", ""), help="ESP32-CAM address, e.g. http://192.168.1.61")
    p.add_argument("--node", default=None, help="node id (default from farm_config / NODE_ID)")
    p.add_argument("--model", default=str(DEFAULT_MODEL_DIR))
    p.add_argument("--interval", type=float, default=1.0, help="seconds between scans, 0 = only on demand")
    p.add_argument("--smooth", type=int, default=3, help="frames to average")
    p.add_argument("--min-confidence", type=float, default=0.55)
    p.add_argument("--no-leaf-gate", action="store_true")
    p.add_argument("--show", action="store_true", help="preview window")
    p.add_argument("--save-dir", help="save frames + results here")
    p.add_argument("--no-mqtt", action="store_true")
    args = p.parse_args()
    if not args.cam:
        p.error("give --cam http://<esp32-cam-ip> (or set CAM_IP)")

    det = PlantDiseaseDetector(args.model, args.min_confidence, use_leaf_gate=not args.no_leaf_gate)
    print(f"Model loaded ({det.backend}, {len(det.classes)} classes, {det.size}px)")

    client, node = None, args.node
    scan_requests = queue.Queue()
    if not args.no_mqtt:
        import farm_config as cfg
        node = node or cfg.NODE_ID
        client = cfg.make_client(f"vision-{node}")
        base = f"farm/{node}/vision"
        client.will_set(base + "/status", "offline", retain=True)

        def on_connect(c, *_):
            c.subscribe(base + "/cmd")
            c.publish(base + "/status", "online", retain=True)
            print(f"MQTT connected to {cfg.MQTT_HOST}:{cfg.MQTT_PORT}, publishing on {base}")

        def on_message(c, userdata, msg):
            try:
                cmd = json.loads(msg.payload or b"{}")
            except ValueError:
                cmd = {"cmd": msg.payload.decode(errors="ignore").strip()}
            if cmd.get("cmd") == "scan":
                scan_requests.put(int(cmd.get("frames", args.smooth)))

        client.on_connect, client.on_message = on_connect, on_message
        client.connect(cfg.MQTT_HOST, cfg.MQTT_PORT, keepalive=30)
        client.loop_start()
    node = node or "node1"
    topic = f"farm/{node}/vision"

    save_dir = Path(args.save_dir) if args.save_dir else None
    if save_dir:
        save_dir.mkdir(parents=True, exist_ok=True)

    smoother = Smoother(args.smooth)

    def scan_once():
        frame = fetch_frame(args.cam)
        probs, info = det.analyse(frame)
        res = det.result(smoother.add(probs), info)
        res["frames"] = len(smoother.buf)
        return frame, res

    def publish(frame, res, source):
        res.update({"ts": now_iso(), "node": node, "source": source})
        line = json.dumps(res)
        if client:
            client.publish(topic, line)
        print(f"{res['ts']} {res['status']:>14}  {res['plant']}: {res['disease']} "
              f"({res['confidence']:.0%}, {res.get('frames', 1)} frames)")
        if save_dir:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
            cv2.imwrite(str(save_dir / f"{stamp}.jpg"), frame)
            (save_dir / f"{stamp}.json").write_text(line, encoding="utf-8")
        if args.show:
            cv2.imshow("AI Farmer vision", draw(frame, res))

    next_auto = time.time()
    errors = 0
    try:
        while True:
            try:
                n = scan_requests.get_nowait()
            except queue.Empty:
                n = 0
            try:
                if n:  # on-demand scan: fresh average over n frames
                    smoother.buf = deque(maxlen=max(1, n))
                    for _ in range(n):
                        frame, res = scan_once()
                    publish(frame, res, "scan")
                    smoother.buf = deque(maxlen=max(1, args.smooth))
                elif args.interval > 0 and time.time() >= next_auto:
                    next_auto = time.time() + args.interval
                    frame, res = scan_once()
                    publish(frame, res, "auto")
                errors = 0
            except (OSError, ConnectionError) as e:
                errors += 1
                if errors in (1, 10) or errors % 60 == 0:
                    print(f"camera error ({errors}x): {e}")
                time.sleep(min(5, errors))
            if args.show:
                if cv2.waitKey(20) & 0xFF in (ord("q"), 27):
                    break
            else:
                time.sleep(0.02)
    except KeyboardInterrupt:
        pass
    finally:
        if client:
            client.publish(topic + "/status", "offline", retain=True)
            client.loop_stop()
            client.disconnect()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
