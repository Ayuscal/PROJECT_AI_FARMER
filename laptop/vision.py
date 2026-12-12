"""AI Farmer - camera frames and plant / disease analysis for the laptop.

Two layers, so the rover works today and gets smarter when the model is ready:

1. Plant finder (always on): an OpenCV green-pixel check that says whether a
   plant is in view, how much of the frame it fills, and where it is (left /
   centre / right). Used by autopilot.py to steer toward plants.

2. Disease classifier (plug-in): if a trained Keras model is found, each frame
   with a plant is classified. Point DISEASE_MODEL at the model file and put a
   labels.txt next to it (one class name per line, in the model's output order,
   e.g. PlantVillage names like "Tomato___Early_blight"). Without a model the
   result says disease=None and model="none".

    from vision import Camera, PlantAnalyzer
    cam = Camera("http://192.168.1.60")       # ESP32-CAM base URL
    frame = cam.grab()
    result = PlantAnalyzer().analyze(frame)
"""
import os
import time
import urllib.request

import cv2
import numpy as np

# Green in OpenCV HSV (H 0-179). Widen if your plants or lighting differ.
GREEN_LO = np.array([30, 40, 40])
GREEN_HI = np.array([90, 255, 255])
PLANT_MIN_RATIO = 0.08          # at least 8% of the frame green = "plant in view"


class Camera:
    """Single JPEG snapshots from the ESP32-CAM CameraWebServer (/capture on port 80).

    Snapshots are used instead of the :81/stream because the ESP32-CAM serves
    one stream viewer at a time, so drive.py can keep the stream open.
    """

    def __init__(self, base_url, timeout=5.0):
        self.url = base_url.rstrip("/") + "/capture"
        self.timeout = timeout

    def grab(self):
        with urllib.request.urlopen(self.url, timeout=self.timeout) as r:
            data = np.frombuffer(r.read(), np.uint8)
        frame = cv2.imdecode(data, cv2.IMREAD_COLOR)
        if frame is None:
            raise IOError(f"camera at {self.url} did not return a JPEG")
        return frame


class FakeCamera:
    """Synthetic frames (soil background, sometimes a leaf) for testing without hardware."""

    def __init__(self, plant_chance=0.5, seed=None):
        self.rng = np.random.default_rng(seed)
        self.plant_chance = plant_chance

    def grab(self):
        frame = np.full((240, 320, 3), (40, 70, 110), np.uint8)     # brown-ish soil (BGR)
        frame = cv2.add(frame, self.rng.integers(0, 25, frame.shape, dtype=np.uint8))
        if self.rng.random() < self.plant_chance:
            cx, cy = int(self.rng.integers(60, 260)), int(self.rng.integers(80, 200))
            ax, ay = int(self.rng.integers(30, 70)), int(self.rng.integers(20, 50))
            cv2.ellipse(frame, (cx, cy), (ax, ay), float(self.rng.integers(0, 180)), 0, 360, (40, 160, 50), -1)
            if self.rng.random() < 0.4:   # a few brown spots, like early blight
                for _ in range(5):
                    cv2.circle(frame, (cx + int(self.rng.integers(-ax // 2, ax // 2)),
                                       cy + int(self.rng.integers(-ay // 2, ay // 2))), 4, (30, 60, 90), -1)
        return frame


class PlantAnalyzer:
    def __init__(self, model_path=None):
        self.model_path = model_path or os.getenv("DISEASE_MODEL", "")
        self._model = None
        self._labels = None
        self._input_size = None
        self.model_name = "none"
        if self.model_path and os.path.exists(self.model_path):
            self._load_model()

    def _load_model(self):
        import tensorflow as tf   # imported only when a model is configured

        self._model = tf.keras.models.load_model(self.model_path)
        h, w = self._model.input_shape[1:3]
        self._input_size = (w or 224, h or 224)
        labels_file = os.path.join(os.path.dirname(self.model_path), "labels.txt")
        with open(labels_file, encoding="utf-8") as f:
            self._labels = [line.strip() for line in f if line.strip()]
        self.model_name = os.path.basename(self.model_path)

    @staticmethod
    def find_plant(frame):
        """Green-pixel check. Returns ratio (0-1), centre x as -1 (left) .. +1 (right), and bounding box."""
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, GREEN_LO, GREEN_HI)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        ratio = float(np.count_nonzero(mask)) / mask.size
        if ratio == 0:
            return ratio, None, None
        ys, xs = np.nonzero(mask)
        cx = float(xs.mean()) / mask.shape[1] * 2 - 1
        box = (int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max()))
        return ratio, cx, box

    def classify(self, frame, box=None):
        """Run the disease model on the plant region. Returns (plant, disease, confidence)."""
        if self._model is None:
            return None, None, None
        crop = frame
        if box:
            x0, y0, x1, y1 = box
            pad = 10
            crop = frame[max(0, y0 - pad):y1 + pad, max(0, x0 - pad):x1 + pad]
        img = cv2.resize(cv2.cvtColor(crop, cv2.COLOR_BGR2RGB), self._input_size).astype("float32")
        # Most PlantVillage notebooks rescale to 0-1. Change this if your model has its own preprocessing layer.
        probs = self._model.predict(img[None] / 255.0, verbose=0)[0]
        i = int(np.argmax(probs))
        label = self._labels[i] if i < len(self._labels) else str(i)
        plant, _, disease = label.partition("___")       # "Tomato___Early_blight"
        return plant.replace("_", " ") or label, (disease or "unknown").replace("_", " "), float(probs[i])

    def analyze(self, frame):
        ratio, cx, box = self.find_plant(frame)
        present = ratio >= PLANT_MIN_RATIO
        plant = disease = conf = None
        if present:
            plant, disease, conf = self.classify(frame, box)
        return {
            "plant_present": present,
            "green_ratio": round(ratio, 3),
            "plant_x": None if cx is None else round(cx, 2),
            "plant": plant,
            "disease": disease,
            "confidence": None if conf is None else round(conf, 3),
            "model": self.model_name,
        }


def save_frame(frame, folder, tag):
    """Save a JPEG under folder/YYYY-MM-DD/ and return its path (for the dataset in Sprint 3)."""
    day = time.strftime("%Y-%m-%d")
    os.makedirs(os.path.join(folder, day), exist_ok=True)
    path = os.path.join(folder, day, f"{time.strftime('%H%M%S')}_{tag}.jpg")
    cv2.imwrite(path, frame)
    return path
