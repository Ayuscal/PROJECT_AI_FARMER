"""AI Farmer - plant + disease detector for ESP32-CAM frames.

Use it from other scripts (the autonomy loop):

    from vision.detector import PlantDiseaseDetector, fetch_frame
    det = PlantDiseaseDetector()                 # loads vision/models/
    frame = fetch_frame("http://192.168.1.61")   # BGR numpy image from /capture
    result = det.predict(frame)
    # {"plant": "Tomato", "disease": "Early blight", "confidence": 0.91,
    #  "category": "Early Blight", "status": "ok", "top3": [...], ...}

Or try it on photos straight away:

    python detector.py leaf.jpg  more_photos_folder/
    python detector.py --cam http://192.168.1.61        (one ESP32-CAM snapshot)

status is one of:
    ok              confident prediction
    low_confidence  best guess is below --min-confidence; don't act on it
    no_leaf         hardly any leaf colour in the frame, model not run
"""
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from labels import describe  # noqa: E402

DEFAULT_MODEL_DIR = Path(os.getenv("VISION_MODEL_DIR", HERE / "models"))


# ---------------------------------------------------------------- camera
def capture_url(cam: str) -> str:
    """'192.168.1.61', 'http://192.168.1.61' or a full URL -> snapshot URL."""
    cam = cam.strip().rstrip("/")
    if not cam.startswith("http"):
        cam = "http://" + cam
    if cam.endswith("/stream") or cam.endswith("/capture") or cam.endswith(".jpg"):
        return cam
    return cam + "/capture"


def fetch_frame(cam: str, timeout: float = 5.0):
    """Grab one JPEG from the ESP32-CAM's /capture and return it as a BGR image."""
    url = capture_url(cam)
    if url.endswith("/stream"):
        cap = cv2.VideoCapture(url)
        ok, frame = cap.read()
        cap.release()
        if not ok:
            raise ConnectionError(f"no frame from {url}")
        return frame
    with urllib.request.urlopen(url, timeout=timeout) as r:
        data = np.frombuffer(r.read(), np.uint8)
    frame = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if frame is None:
        raise ConnectionError(f"{url} did not return a JPEG")
    return frame


# ---------------------------------------------------------------- leaf finding
def leaf_mask(bgr):
    """Pixels that look like plant tissue: green, plus yellow/brown lesions on green."""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    green = cv2.inRange(hsv, (25, 40, 30), (95, 255, 255))
    yellow = cv2.inRange(hsv, (15, 60, 60), (25, 255, 255))
    mask = cv2.bitwise_or(green, yellow)
    k = np.ones((5, 5), np.uint8)
    return cv2.morphologyEx(mask, cv2.MORPH_OPEN, k)


def leaf_crop(bgr, mask, pad=0.15):
    """Square crop around the biggest leaf-coloured blob, or a centre square."""
    h, w = mask.shape
    mask = cv2.dilate(mask, np.ones((15, 15), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if contours:
        x, y, bw, bh = cv2.boundingRect(max(contours, key=cv2.contourArea))
        if bw * bh > 0.04 * w * h:
            side = int(max(bw, bh) * (1 + 2 * pad))
            side = min(side, w, h)
            cx, cy = x + bw // 2, y + bh // 2
            x0 = int(np.clip(cx - side // 2, 0, w - side))
            y0 = int(np.clip(cy - side // 2, 0, h - side))
            return bgr[y0:y0 + side, x0:x0 + side], (x0, y0, side, side)
    side = min(h, w)
    x0, y0 = (w - side) // 2, (h - side) // 2
    return bgr[y0:y0 + side, x0:x0 + side], (x0, y0, side, side)


# ---------------------------------------------------------------- detector
class PlantDiseaseDetector:
    def __init__(self, model_dir=DEFAULT_MODEL_DIR, min_confidence=0.55, min_leaf_fraction=0.04,
                 use_leaf_gate=True, threads=None):
        model_dir = Path(model_dir)
        meta = json.loads((model_dir / "labels.json").read_text(encoding="utf-8"))
        self.classes = meta["classes"]
        self.size = int(meta["img_size"])
        self.min_confidence = min_confidence
        self.min_leaf_fraction = min_leaf_fraction
        self.use_leaf_gate = use_leaf_gate
        self._probs_fn = self._load(model_dir, threads or os.cpu_count())

    def _load(self, model_dir, threads):
        tfl = model_dir / "plant_disease.tflite"
        if tfl.exists():
            try:
                from ai_edge_litert.interpreter import Interpreter
            except ImportError:  # pip install ai-edge-litert to skip loading TensorFlow
                import warnings
                warnings.filterwarnings("ignore", message=".*tf.lite.Interpreter is deprecated.*")
                import tensorflow as tf
                Interpreter = tf.lite.Interpreter
            it = Interpreter(model_path=str(tfl), num_threads=threads)
            it.allocate_tensors()
            inp, out = it.get_input_details()[0]["index"], it.get_output_details()[0]["index"]

            def run(batch):
                it.set_tensor(inp, batch)
                it.invoke()
                return it.get_tensor(out)[0]
            self.backend = "tflite"
            return run
        import keras
        model = keras.models.load_model(model_dir / "plant_disease.keras")
        self.backend = "keras"
        return lambda batch: model(batch, training=False).numpy()[0]

    def probabilities(self, bgr_square):
        img = cv2.resize(bgr_square, (self.size, self.size), interpolation=cv2.INTER_AREA)
        img = cv2.cvtColor(img, cv2.COLOR_BGR2RGB).astype(np.float32)[None]  # 0..255
        return np.asarray(self._probs_fn(img), dtype=np.float32)

    def analyse(self, bgr):
        """Leaf check + crop + class probabilities. Returns (probs or None, info)."""
        mask = leaf_mask(bgr)
        frac = float(np.count_nonzero(mask)) / mask.size
        info = {"leaf_fraction": round(frac, 3)}
        if self.use_leaf_gate and frac < self.min_leaf_fraction:
            return None, info
        crop, box = leaf_crop(bgr, mask) if self.use_leaf_gate else leaf_crop(bgr, np.zeros_like(mask))
        info["box"] = list(map(int, box))
        return self.probabilities(crop), info

    def result(self, probs, info):
        """Turn probabilities into the MQTT result dict."""
        if probs is None:
            return {"plant": "none", "disease": "none", "confidence": 0.0, "category": "none",
                    "status": "no_leaf", "top3": [], **info}
        order = np.argsort(probs)[::-1]
        top = self.classes[order[0]]
        conf = float(probs[order[0]])
        # Plant confidence = all probability mass on that plant, whatever the disease.
        plant_conf = float(sum(p for c, p in zip(self.classes, probs) if c["plant"] == top["plant"]))
        return {
            "plant": top["plant"],
            "disease": top["disease"],
            "confidence": round(conf, 3),
            "category": top["category"],
            "plant_confidence": round(plant_conf, 3),
            "status": "ok" if conf >= self.min_confidence else "low_confidence",
            "top3": [{"plant": self.classes[i]["plant"], "disease": self.classes[i]["disease"],
                      "confidence": round(float(probs[i]), 3)} for i in order[:3]],
            **info,
        }

    def predict(self, bgr):
        """One frame in, one result dict out."""
        t0 = time.perf_counter()
        probs, info = self.analyse(bgr)
        res = self.result(probs, info)
        res["ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return res


def draw(frame, res):
    """Overlay the result on a frame (for preview windows and saved images)."""
    out = frame.copy()
    if "box" in res:
        x, y, w, h = res["box"]
        cv2.rectangle(out, (x, y), (x + w, y + h), (0, 255, 0), 2)
    if res["status"] == "no_leaf":
        text = "no leaf in view"
    else:
        text = f"{res['plant']}: {res['disease']} {res['confidence']:.0%}"
        if res["status"] == "low_confidence":
            text += " (unsure)"
    color = (0, 200, 0) if res.get("category") == "Healthy" else (0, 140, 255)
    cv2.rectangle(out, (0, 0), (out.shape[1], 28), (0, 0, 0), -1)
    cv2.putText(out, text, (6, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)
    return out


def main():
    import argparse

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("images", nargs="*", help="image files or folders")
    p.add_argument("--cam", help="ESP32-CAM address, e.g. http://192.168.1.61")
    p.add_argument("--model", default=str(DEFAULT_MODEL_DIR))
    p.add_argument("--min-confidence", type=float, default=0.55)
    p.add_argument("--no-leaf-gate", action="store_true", help="always run the model on the centre of the frame")
    p.add_argument("--save", help="folder to save annotated images")
    args = p.parse_args()

    det = PlantDiseaseDetector(args.model, args.min_confidence, use_leaf_gate=not args.no_leaf_gate)
    print(f"Model: {args.model} ({det.backend}, {len(det.classes)} classes)")

    items = []
    if args.cam:
        items.append(("camera", fetch_frame(args.cam)))
    for path in args.images:
        path = Path(path)
        files = sorted(f for f in path.rglob("*") if f.is_file()) if path.is_dir() else [path]
        for f in files:
            img = cv2.imread(str(f))
            if img is not None:
                items.append((str(f), img))
    if not items:
        p.error("give image paths or --cam")

    if args.save:
        Path(args.save).mkdir(parents=True, exist_ok=True)
    for name, img in items:
        res = det.predict(img)
        print(f"{name}: {json.dumps({k: res[k] for k in ('plant', 'disease', 'confidence', 'status', 'ms')})}")
        if args.save:
            cv2.imwrite(str(Path(args.save) / (Path(name).stem + "_pred.jpg")), draw(img, res))


if __name__ == "__main__":
    main()
