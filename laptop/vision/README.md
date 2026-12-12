# Plant + disease detection (laptop)

The rover's ESP32-CAM takes the pictures; this folder holds the model that
looks at them on the ThinkPad and says which plant it sees and whether that
plant is diseased.

| File | What it does |
|---|---|
| `train.py` | Trains a MobileNetV2 model on PlantVillage (transfer learning, CPU friendly) |
| `detector.py` | Loads the model; frame in, `{plant, disease, confidence}` out. Also a command line tester for photos |
| `vision_node.py` | Polls the ESP32-CAM and publishes results on MQTT `farm/<node>/vision` |
| `labels.py` | Splits `Tomato___Early_blight` into plant / disease / category |

Why MobileNetV2 and not a CNN from scratch: the T480 has no GPU. Reusing a
network already trained on ImageNet needs far less training (an hour instead
of days) and is more accurate on PlantVillage (typically 95%+ on its test
split). It is also small enough (~3 MB as TFLite) to run at 10+ frames per
second on the laptop CPU.

## 1. Install (once)

```powershell
cd project_ai_farmer\laptop
..\..\farenv\Scripts\activate        # or however you activate farenv
pip install -r vision\requirements.txt
```

## 2. Train

Point `--data` at the PlantVillage folder you downloaded. The script finds the
class folders itself (`raw/color/...` from the GitHub copy, or the Kaggle
`train/` + `valid/` copy). It skips the `grayscale` and `segmented` copies.

```powershell
# First run: ~300 images per class, roughly an hour (estimate for a T480)
python vision\train.py --data "D:\datasets\PlantVillage-Dataset" --max-per-class 300

# Only the crops you actually grow: faster and more accurate
python vision\train.py --data "D:\datasets\PlantVillage-Dataset" --crops Tomato,Potato,Pepper

# Everything (~54,000 images): several hours, leave it overnight
python vision\train.py --data "D:\datasets\PlantVillage-Dataset"
```

If it is too slow, add `--img-size 160` (a bit less accurate, about twice as
fast). Training stops early when it stops improving.

Results land in `vision\models\`:
`plant_disease.tflite` (used by the detector), `plant_disease.keras`,
`labels.json`, `report.txt` (accuracy per class), `confusion_matrix.png`,
`training_curves.png`.

## 3. Try it

```powershell
# On photos (phone pictures of real leaves are a good honest test)
python vision\detector.py C:\photos\leaf1.jpg C:\photos\garden\ --save C:\photos\results

# One snapshot from the ESP32-CAM
python vision\detector.py --cam http://192.168.1.61
```

## 4. Run it with the rover

Mosquitto must be running and `MQTT_USER` / `MQTT_PASSWORD` set, the same as
for `subscriber.py`.

```powershell
python vision\vision_node.py --cam http://192.168.1.61 --show
```

Every second it grabs `http://<cam>/capture`, runs the model, averages the
last 3 frames, and publishes on `farm/node1/vision`:

```json
{"plant": "Tomato", "disease": "Early blight", "confidence": 0.91,
 "category": "Early Blight", "status": "ok", "plant_confidence": 0.97,
 "top3": [...], "frames": 3, "ts": "2026-12-12T10:51:22+00:00", "node": "node1"}
```

- `status` is `ok`, `low_confidence` (don't act on it) or `no_leaf` (nothing
  green in view; plant and disease are `"none"`).
- `category` maps to the Q3 plan's outputs: Healthy, Early Blight, Late
  Blight, Rust, Leaf Spot, Other Disease.
- On-demand scan: publish `{"cmd": "scan", "frames": 5}` to
  `farm/node1/vision/cmd`. Run with `--interval 0` to scan only when asked
  (the rover stops at a plant, asks, waits for the answer).
- `farm/node1/vision/status` is `online` / `offline` (retained).

From Python (the autonomy loop), skip MQTT and call it directly:

```python
from vision.detector import PlantDiseaseDetector, fetch_frame
det = PlantDiseaseDetector()
result = det.predict(fetch_frame("http://192.168.1.61"))
```

## 5. Closing the lab-to-field gap (important)

PlantVillage photos are single leaves on a plain background in good light.
The ESP32-CAM sees whole plants, soil, sky and shadows at low resolution, so
**expect accuracy on the rover to be much lower than `report.txt` says** at
first. What already helps:

- Training blurs, shrinks, re-compresses and colour-shifts the lab photos to
  look more like ESP32-CAM frames.
- The detector finds the biggest green blob in the frame and crops to it, so
  the model sees one leaf, like in training. Frames with no leaf are skipped.
- Results are averaged over several frames.

What helps most is a few dozen of **your own** ESP32-CAM pictures per class:

1. Drive the rover past your plants with
   `python vision\vision_node.py --cam ... --save-dir vision\field_photos\raw`.
   Every frame and its guess are saved.
2. Sort the good frames into folders named exactly like PlantVillage, e.g.
   `vision\field_photos\Tomato___healthy\`, `vision\field_photos\Tomato___Early_blight\`.
   A plant PlantVillage doesn't have can get its own folder, e.g. `Chilli___healthy`.
3. Retrain with them mixed in:
   `python vision\train.py --data ... --extra-data vision\field_photos`
   (20% of your photos are held back, so `report.txt` now includes real
   camera frames).

ESP32-CAM tips: in the camera's web page set the resolution to VGA or SVGA
and quality to about 10-12; mount the camera so the leaf fills most of the
frame (roughly 15-30 cm away); avoid pointing into the sun.

## Limits to know

- PlantVillage covers 14 crops (apple, blueberry, cherry, corn, grape, orange,
  peach, bell pepper, potato, raspberry, soybean, squash, strawberry, tomato).
  Any other plant will be forced into the nearest of these, usually with low
  confidence. Add your own classes as in step 5 to fix that.
- The leaf check is colour based: a green shirt or green paint counts as a
  leaf, and a fully brown, dead leaf may not.
