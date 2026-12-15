"""AI Farmer - autopilot: drive, look for plants, check them, sample the soil.

The rover's AI runs here on the laptop. The ESP32 boards only stream video and
carry out commands, and keep their own safety stops.

One patrol step:
  1. SCAN      turn the camera left, centre and right, take a snapshot at each,
               look for plants and (if a model is loaded) diseases. Each result
               is published on farm/<node>/vision and each image saved to captures/.
  2. APPROACH  if a plant is in view: turn the rover toward it, point the camera
               straight ahead, then close in step by step - steer so the plant
               stays in the middle of the picture, creep forward, look again -
               until the plant fills --arrive-ratio of the frame.
  3. SAMPLE    lower the soil moisture and temperature probes next to the plant,
               then back off and turn away to look for the next one.
  4. MOVE      no plant in view: drive forward for --step-ms. If the ESP32
               refuses (probe down, obstacle), back up and turn somewhere else.
Repeat for --steps steps or until Ctrl+C. The rover is told to stop on exit.

    python autopilot.py --cam http://192.168.1.60              # real rover
    python autopilot.py --fake-cam --steps 5                   # with fake_node.py, no hardware
    python autopilot.py --cam http://192.168.1.60 --no-drive   # scan and sample only, wheels stay still

Test it on the floor with the rover in sight first. Without an ultrasonic
sensor it cannot see obstacles below or beside the camera.
"""
import argparse
import json
import os
import random
import sys
import threading
import time

import farm_config as cfg
from plant_finder import Camera, FakeCamera, PlantAnalyzer, save_frame


class ModelAnalyzer:
    """Adapts vision/detector.py (the trained PlantVillage model) to the autopilot's result format."""

    def __init__(self, detector):
        self.det = detector
        self.model_name = f"vision/models ({detector.backend}, {len(detector.classes)} classes)"

    def analyze(self, frame):
        r = self.det.predict(frame)
        box = r.get("box")
        plant_x = None
        if box:
            x, y, w, h = box
            plant_x = round(((x + w / 2) / frame.shape[1]) * 2 - 1, 2)
        r.update(
            plant_present=r["status"] != "no_leaf",
            green_ratio=r.get("leaf_fraction", 0.0),
            plant_x=plant_x,
            model=self.model_name,
        )
        if r["status"] != "ok":       # only confident results are named
            r.update(plant=None if r["status"] == "no_leaf" else r["plant"])
        return r


def load_analyzer():
    """Trained model from vision/ if present, else the green-pixel plant finder."""
    try:
        from vision.detector import PlantDiseaseDetector
        return ModelAnalyzer(PlantDiseaseDetector())
    except (ImportError, FileNotFoundError, OSError) as e:
        print(f"Disease model not loaded ({type(e).__name__}: {e}); using the green-area plant finder.")
        return PlantAnalyzer()


class Rover:
    """Thin MQTT wrapper: send commands, wait for acks / soil results, track state."""

    def __init__(self, node):
        self.base = f"farm/{node}"
        self.sensors, self.status, self.range_cm = {}, "?", None
        self._acks, self._soil = [], []
        self._cv = threading.Condition()
        self.client = cfg.make_client(f"ai-farmer-autopilot-{os.getpid()}")
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.client.connect(cfg.MQTT_HOST, cfg.MQTT_PORT, keepalive=15)
        self.client.loop_start()

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            print(f"MQTT connect failed: {reason_code}", file=sys.stderr)
            return
        client.subscribe([(f"{self.base}/{t}", 1) for t in ("sensors", "soil", "ack", "status", "range")])

    def _on_message(self, client, userdata, msg):
        kind = msg.topic.rsplit("/", 1)[-1]
        text = msg.payload.decode(errors="replace")
        with self._cv:
            try:
                if kind == "status":
                    self.status = text
                elif kind == "sensors":
                    self.sensors = json.loads(text)
                elif kind == "range":
                    self.range_cm = json.loads(text).get("cm")
                elif kind == "ack":
                    self._acks.append(json.loads(text))
                elif kind == "soil":
                    self._soil.append(json.loads(text))
            except json.JSONDecodeError:
                return
            self._cv.notify_all()

    def send(self, target, body):
        self.client.publish(f"{self.base}/cmd/{target}", json.dumps(body), qos=1)

    def publish(self, kind, body):
        self.client.publish(f"{self.base}/{kind}", json.dumps(body), qos=1)

    def wait_ack(self, cmd, timeout=3.0):
        """Return the next ack for cmd, or None."""
        end = time.monotonic() + timeout
        with self._cv:
            while True:
                for i, a in enumerate(self._acks):
                    if a.get("cmd") == cmd:
                        return self._acks.pop(i).get("result", "")
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self._cv.wait(left)

    def clear(self):
        with self._cv:
            self._acks.clear()
            self._soil.clear()

    def wait_soil(self, timeout=20.0):
        end = time.monotonic() + timeout
        with self._cv:
            while not self._soil:
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self._cv.wait(left)
            return self._soil.pop(0)

    def drive(self, action, ms, speed):
        """Drive and wait for the move to finish. Returns False if refused or stopped by an obstacle."""
        self.clear()
        self.send("motor", {"action": action, "speed": speed, "ms": ms})
        result = self.wait_ack("motor", 1.5) or ""
        if "soil probe" in result:              # probe still lifting after a sample: wait and retry once
            time.sleep(1.5)
            self.clear()
            self.send("motor", {"action": action, "speed": speed, "ms": ms})
            result = self.wait_ack("motor", 1.5) or ""
        if result.startswith("refused"):
            print(f"  motor {action}: {result}")
            return False
        # Watch for an obstacle stop while moving
        stop = self.wait_ack("motor", ms / 1000 + 0.3)
        if stop and "obstacle" in stop:
            print(f"  motor {action}: {stop}")
            return False
        return True

    def stop(self):
        self.send("motor", {"action": "stop"})

    def close(self):
        self.stop()
        time.sleep(0.3)
        self.client.loop_stop()
        self.client.disconnect()


def scan(rover, cam, analyzer, angles, tilt, captures, settle):
    """Look around. Returns the list of (pan, result) and publishes each result."""
    results = []
    for pan in angles:
        rover.send("camera", {"pan": pan, "tilt": tilt})
        time.sleep(settle)                      # let the servo stop and the image settle
        try:
            frame = cam.grab()
        except Exception as e:
            print(f"  camera: {e}")
            continue
        r = analyzer.analyze(frame)
        r.update(pan=pan, tilt=tilt, image=save_frame(frame, captures, f"pan{pan}"))
        rover.publish("vision", r)
        results.append((pan, r))
        label = f"{r['plant']} / {r['disease']} ({r['confidence']}, {r.get('status', '')})" if r["plant"] else ""
        print(f"  pan {pan:3d}: green {r['green_ratio']:.2f} {'PLANT ' + label if r['plant_present'] else ''}")
    rover.send("camera", {"center": True})
    return results


def approach(rover, cam, analyzer, args):
    """Visual servoing toward the plant in front of the camera. Returns True when close enough."""
    rover.send("camera", {"pan": 90, "tilt": args.approach_tilt})
    time.sleep(args.settle)
    lost = 0
    for i in range(args.approach_steps):
        try:
            frame = cam.grab()
        except Exception as e:
            print(f"  approach: camera {e}")
            return False
        r = analyzer.analyze(frame)
        if not r["plant_present"] or r.get("plant_x") is None:
            lost += 1
            print(f"  approach {i + 1}: plant not in view ({lost}/2)")
            if lost >= 2:
                return False
            rover.drive("forward", args.approach_ms // 2, args.speed)   # it may be just below the view
            continue
        lost = 0
        x, size = r["plant_x"], r["green_ratio"]
        if size >= args.arrive_ratio:
            r.update(pan=90, tilt=args.approach_tilt, image=save_frame(frame, args.captures, "arrived"))
            rover.publish("vision", r)
            print(f"  approach {i + 1}: arrived (plant fills {size:.0%} of the view)")
            return True
        if abs(x) > args.center_band:
            # x is -1 (left edge) .. +1 (right edge); turn in proportion, at least a short nudge
            ms = max(80, int(args.turn_ms * min(1.0, abs(x)) * 0.8))
            side = "left" if x < 0 else "right"
            print(f"  approach {i + 1}: plant {side} of centre (x={x:+.2f}), turning {ms} ms")
            if not rover.drive(side, ms, args.speed):
                return False
        else:
            print(f"  approach {i + 1}: plant ahead, fills {size:.0%}, moving closer")
            if not rover.drive("forward", args.approach_ms, args.speed):
                print("  approach: blocked, sampling here")
                return True
    print("  approach: gave up after the step limit")
    return False


def sample_soil(rover):
    rover.clear()
    rover.send("soil", {"action": "sample"})
    ack = rover.wait_ack("soil", 3) or "no ack"
    soil = rover.wait_soil() if ack == "sampling" else None
    if soil:
        print(f"  soil next to the plant: moisture {soil.get('soil_pct')}%, temperature {soil.get('soil_temp_c')} C")
        time.sleep(1.0)                              # probes are still lifting
    else:
        print(f"  soil sample failed: {ack}")
    return soil


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cam", default=os.getenv("CAM_BASE", ""), help="ESP32-CAM base URL, e.g. http://192.168.1.60")
    p.add_argument("--fake-cam", action="store_true", help="use synthetic frames (testing)")
    p.add_argument("--node", default=cfg.NODE_ID)
    p.add_argument("--steps", type=int, default=20, help="patrol steps before stopping (0 = until Ctrl+C)")
    p.add_argument("--step-ms", type=int, default=800, help="forward drive per step")
    p.add_argument("--turn-ms", type=int, default=350, help="spin time for a ~30 deg turn; tune on your floor")
    p.add_argument("--speed", type=int, default=170)
    p.add_argument("--pans", default="50,90,130", help="camera pan angles to scan, degrees")
    p.add_argument("--tilt", type=int, default=70, help="camera tilt while scanning (look down at plants)")
    p.add_argument("--settle", type=float, default=0.6, help="seconds to wait after moving the camera")
    p.add_argument("--sample-every", type=int, default=1, help="min steps between soil samples")
    p.add_argument("--approach-tilt", type=int, default=60, help="camera tilt while closing in on a plant")
    p.add_argument("--approach-ms", type=int, default=400, help="forward creep per approach step")
    p.add_argument("--approach-steps", type=int, default=15, help="give up an approach after this many moves")
    p.add_argument("--arrive-ratio", type=float, default=0.30,
                   help="stop when the plant fills this share of the view (tune: probes must reach the soil)")
    p.add_argument("--center-band", type=float, default=0.25, help="plant counts as straight ahead within +-this")
    p.add_argument("--pan-reversed", action="store_true", help="your pan servo turns right for higher angles")
    p.add_argument("--no-drive", action="store_true", help="scan and sample only, never move the wheels")
    p.add_argument("--captures", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "captures"))
    args = p.parse_args()

    if not args.cam and not args.fake_cam:
        p.error("give --cam http://<esp32-cam-ip> or --fake-cam")
    cam = FakeCamera(track=True) if args.fake_cam else Camera(args.cam)
    analyzer = load_analyzer()
    angles = [int(a) for a in args.pans.split(",")]
    print(f"Disease model: {analyzer.model_name}")

    rover = Rover(args.node)
    deadline = time.monotonic() + 5
    while rover.status != "online" and time.monotonic() < deadline:
        time.sleep(0.1)
    if rover.status != "online":
        print(f"Rover {args.node} is not online (status: {rover.status}). Is the ESP32 running?", file=sys.stderr)
        rover.close()
        sys.exit(1)

    last_sample_step = -10**6
    step = 0
    try:
        while args.steps == 0 or step < args.steps:
            step += 1
            print(f"Step {step}")
            if rover.status != "online":
                print("Rover went offline, stopping.")
                break

            # 1. SCAN
            results = scan(rover, cam, analyzer, angles, args.tilt, args.captures, args.settle)
            plants = [(pan, r) for pan, r in results if r["plant_present"]]

            # 2. APPROACH the biggest plant in view, 3. SAMPLE next to it
            if plants:
                pan, best = max(plants, key=lambda pr: pr[1]["green_ratio"])
                offset = (90 - pan) if args.pan_reversed else (pan - 90)   # >0 = plant is to the left
                print(f"  plant at pan {pan}: heading for it")
                if args.no_drive:
                    arrived = True                         # can't move: sample where we are
                else:
                    if abs(offset) >= 20:
                        turns = max(1, round(abs(offset) / 30))
                        rover.drive("left" if offset > 0 else "right", args.turn_ms * turns, args.speed)
                    arrived = approach(rover, cam, analyzer, args)
                if arrived and step - last_sample_step >= args.sample_every:
                    if sample_soil(rover):
                        last_sample_step = step
                if arrived and not args.no_drive:
                    # leave this plant behind and look somewhere new
                    rover.drive("backward", 500, args.speed)
                    rover.drive(random.choice(["left", "right"]), args.turn_ms * 3, args.speed)
                    continue

            # 3. MOVE
            if args.no_drive:
                time.sleep(1)
                continue
            if not rover.drive("forward", args.step_ms, args.speed):
                rover.drive("backward", 400, args.speed)
                rover.drive(random.choice(["left", "right"]), args.turn_ms * random.randint(2, 4), args.speed)
    except KeyboardInterrupt:
        print("Stopping.")
    finally:
        rover.close()


if __name__ == "__main__":
    main()
