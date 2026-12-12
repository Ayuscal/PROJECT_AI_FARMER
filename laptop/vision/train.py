"""AI Farmer - train the plant + disease model on PlantVillage (CPU friendly).

Transfer learning with MobileNetV2: the ImageNet-trained backbone is reused,
only a small classifier is trained first, then the top of the backbone is
fine-tuned. Training images are degraded on the fly (blur, low resolution,
JPEG artefacts, colour shifts, random crops) so the model copes better with the
ESP32-CAM than with PlantVillage's clean lab photos.

Quick first run (about 300 images per class; roughly an hour on a T480):
    python train.py --data "C:/path/to/PlantVillage" --max-per-class 300

Full run (all ~54,000 images; several hours, leave it overnight):
    python train.py --data "C:/path/to/PlantVillage"

Only the crops you actually grow (faster and more accurate):
    python train.py --data ... --crops Tomato,Potato,Pepper

Add your own ESP32-CAM photos (strongly recommended, see README):
    python train.py --data ... --extra-data ../dataset/field

--data may point at any of these layouts; the script finds the class folders:
    PlantVillage/<Plant___Disease>/*.jpg              (one folder per class)
    PlantVillage-Dataset/raw/color/<Plant___Disease>/  (spMohanty GitHub repo)
    New Plant Diseases Dataset/train/... and valid/... (Kaggle augmented copy)

Outputs in --out (default laptop/vision/models):
    plant_disease.keras    full Keras model
    plant_disease.tflite   smaller, faster model used by the detector
    labels.json            class list with plant / disease / category
    report.txt             accuracy per class on the held-out test images
    confusion_matrix.png, training_curves.png
"""
import argparse
import json
import os
import random
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")

sys.path.insert(0, str(Path(__file__).resolve().parent))
from labels import describe  # noqa: E402

IMG_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
SEED = 42


# ---------------------------------------------------------------- dataset files
def _class_dirs(root: Path):
    return [d for d in sorted(root.iterdir()) if d.is_dir() and any(
        f.suffix.lower() in IMG_EXTS for f in d.iterdir() if f.is_file())]


def find_class_root(root: Path) -> Path:
    """Walk down until we reach the folder whose children are class folders."""
    for candidate in [root, root / "color", root / "raw" / "color", root / "PlantVillage",
                      root / "plantvillage dataset" / "color"]:
        if candidate.is_dir() and len(_class_dirs(candidate)) >= 2:
            return candidate
    for dirpath, dirnames, _ in os.walk(root):
        p = Path(dirpath)
        if p.name.lower() in {"grayscale", "segmented"}:
            dirnames[:] = []
            continue
        if sum("___" in d for d in dirnames) >= 2 and len(_class_dirs(p)) >= 2:
            return p
    sys.exit(f"Could not find class folders (like Tomato___Early_blight) under {root}")


def list_images(class_root: Path, crops, max_per_class, rng):
    files = defaultdict(list)
    for d in _class_dirs(class_root):
        if crops and not any(d.name.lower().startswith(c.lower()) for c in crops):
            continue
        imgs = sorted(str(f) for f in d.iterdir() if f.suffix.lower() in IMG_EXTS)
        rng.shuffle(imgs)
        files[d.name] = imgs[:max_per_class] if max_per_class else imgs
    return files


def split(files, val_frac, test_frac, rng):
    train, val, test = [], [], []
    for cls, imgs in files.items():
        imgs = imgs[:]
        rng.shuffle(imgs)
        n_test = max(1, int(len(imgs) * test_frac))
        n_val = max(1, int(len(imgs) * val_frac))
        test += [(f, cls) for f in imgs[:n_test]]
        val += [(f, cls) for f in imgs[n_test:n_test + n_val]]
        train += [(f, cls) for f in imgs[n_test + n_val:]]
    return train, val, test


def collect(args):
    rng = random.Random(SEED)
    root = Path(args.data).expanduser()
    if not root.is_dir():
        sys.exit(f"--data folder not found: {root}")
    crops = [c.strip() for c in args.crops.split(",")] if args.crops else None

    # Kaggle "New Plant Diseases Dataset" already ships train/ and valid/.
    train_dir = next((root / n for n in ["train", "Train"] if (root / n).is_dir()), None)
    val_dir = next((root / n for n in ["valid", "val", "Valid"] if (root / n).is_dir()), None)
    if train_dir and val_dir:
        tr = list_images(find_class_root(train_dir), crops, args.max_per_class, rng)
        va = list_images(find_class_root(val_dir), crops, args.max_per_class, rng)
        train = [(f, c) for c, fs in tr.items() for f in fs]
        va_pairs = [(f, c) for c, fs in va.items() for f in fs]
        rng.shuffle(va_pairs)
        half = len(va_pairs) // 2
        val, test = va_pairs[:half], va_pairs[half:]
        print(f"Using existing split: {train_dir} / {val_dir}")
    else:
        class_root = find_class_root(root)
        print(f"Class folders found in: {class_root}")
        files = list_images(class_root, crops, args.max_per_class, rng)
        train, val, test = split(files, 0.1, 0.1, rng)

    # Your own photos: same folder names, added mostly to training.
    if args.extra_data:
        extra = list_images(find_class_root(Path(args.extra_data)), crops, 0, rng)
        for cls, imgs in extra.items():
            n_test = len(imgs) // 5
            test += [(f, cls) for f in imgs[:n_test]]
            # Repeat field photos so a few dozen of them are not drowned out.
            train += [(f, cls) for f in imgs[n_test:]] * args.extra_repeat
        print(f"Added own photos from {args.extra_data}: {sum(len(v) for v in extra.values())} images")

    classes = sorted({c for _, c in train})
    if len(classes) < 2:
        sys.exit("Need at least 2 classes to train. Check --data and --crops.")
    val = [p for p in val if p[1] in classes]
    test = [p for p in test if p[1] in classes]
    rng.shuffle(train)
    return classes, train, val, test


# ---------------------------------------------------------------- tf.data
def make_dataset(pairs, class_index, img_size, batch, training):
    import tensorflow as tf

    paths = [p for p, _ in pairs]
    labels = [class_index[c] for _, c in pairs]
    ds = tf.data.Dataset.from_tensor_slices((paths, labels))
    if training:
        ds = ds.shuffle(min(len(paths), 20000), seed=SEED, reshuffle_each_iteration=True)

    def load(path, label):
        img = tf.io.decode_image(tf.io.read_file(path), channels=3, expand_animations=False)
        img = tf.image.convert_image_dtype(img, tf.float32)  # 0..1
        if training:
            img = camera_like(img, img_size)
        else:
            img = tf.image.resize(img, (img_size, img_size))
        return img * 255.0, label

    ds = ds.map(load, num_parallel_calls=tf.data.AUTOTUNE)
    return ds.batch(batch).prefetch(tf.data.AUTOTUNE)


def camera_like(img, size):
    """Random degradations that make lab photos look more like ESP32-CAM frames."""
    import tensorflow as tf

    def maybe(p):
        return tf.random.uniform([]) < p

    # Random crop/zoom: the leaf is rarely perfectly centred and framed.
    big = int(size * 1.25)
    img = tf.image.resize(img, (big, big))
    crop = tf.random.uniform([], int(size * 0.75), big, dtype=tf.int32)
    img = tf.image.random_crop(img, tf.stack([crop, crop, 3]))
    img = tf.image.resize(img, (size, size))

    img = tf.image.random_flip_left_right(img)
    img = tf.image.random_flip_up_down(img)
    img = tf.image.rot90(img, tf.random.uniform([], 0, 4, dtype=tf.int32))

    # Lighting and white balance (outdoor sun, shade, cheap OV2640/OV3660 sensor).
    img = tf.image.random_brightness(img, 0.25)
    img = tf.image.random_contrast(img, 0.6, 1.4)
    img = tf.image.random_saturation(img, 0.6, 1.4)
    img = tf.image.random_hue(img, 0.04)
    img = tf.clip_by_value(img, 0.0, 1.0)

    # Low resolution: shrink to 48-160 px and blow back up (blurry, soft focus).
    low = tf.random.uniform([], 48, 160, dtype=tf.int32)
    img = tf.cond(maybe(0.6),
                  lambda: tf.image.resize(tf.image.resize(img, tf.stack([low, low])), (size, size)),
                  lambda: img)

    # JPEG artefacts from the camera's own compression.
    img = tf.cond(maybe(0.5),
                  lambda: tf.reshape(tf.image.random_jpeg_quality(img, 25, 90), (size, size, 3)),
                  lambda: img)

    # Sensor noise.
    noise = tf.random.normal(tf.shape(img), stddev=tf.random.uniform([], 0.0, 0.04))
    img = tf.cond(maybe(0.5), lambda: img + noise, lambda: img)
    return tf.clip_by_value(img, 0.0, 1.0)


# ---------------------------------------------------------------- model
def build_model(n_classes, img_size, weights):
    import keras
    from keras import layers

    base = keras.applications.MobileNetV2(input_shape=(img_size, img_size, 3), include_top=False,
                                          weights=weights, pooling="avg")
    base.trainable = False
    inp = keras.Input((img_size, img_size, 3), name="image_rgb_0_255")
    x = layers.Rescaling(1 / 127.5, offset=-1.0)(inp)  # MobileNetV2 wants -1..1
    x = base(x, training=False)  # keeps BatchNorm frozen during fine-tuning too
    x = layers.Dropout(0.3)(x)
    out = layers.Dense(n_classes, activation="softmax", name="probs")(x)
    return keras.Model(inp, out, name="plant_disease_mobilenetv2"), base


def class_weights(train, class_index):
    counts = Counter(c for _, c in train)
    total, n = sum(counts.values()), len(counts)
    return {class_index[c]: total / (n * k) for c, k in counts.items()}


def save_plots(history, out):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(1, 2, figsize=(11, 4))
    for key, a in [("accuracy", ax[0]), ("loss", ax[1])]:
        a.plot(history[key], label="train")
        a.plot(history["val_" + key], label="validation")
        a.set_title(key)
        a.set_xlabel("epoch")
        a.legend()
    fig.tight_layout()
    fig.savefig(out / "training_curves.png", dpi=110)
    plt.close(fig)


def evaluate(model, test_ds, test, classes, out):
    import numpy as np
    from sklearn.metrics import classification_report, confusion_matrix

    y_true = np.array([classes.index(c) for _, c in test])
    probs = model.predict(test_ds, verbose=0)
    y_pred = probs.argmax(1)
    acc = float((y_pred == y_true).mean())
    names = [f"{describe(c)['plant']} - {describe(c)['disease']}" for c in classes]
    report = classification_report(y_true, y_pred, labels=range(len(classes)),
                                   target_names=names, digits=3, zero_division=0)
    # Plant-only accuracy: was the crop right, whatever the disease?
    plant_true = [describe(classes[i])["plant"] for i in y_true]
    plant_pred = [describe(classes[i])["plant"] for i in y_pred]
    plant_acc = float(np.mean([a == b for a, b in zip(plant_true, plant_pred)]))

    text = (f"Test images: {len(test)}\n"
            f"Plant + disease accuracy: {acc:.3%}\n"
            f"Plant-only accuracy:      {plant_acc:.3%}\n\n"
            "NOTE: these are PlantVillage lab photos. Expect lower accuracy on\n"
            "ESP32-CAM frames until you add your own photos with --extra-data.\n\n"
            + report)
    (out / "report.txt").write_text(text, encoding="utf-8")
    print("\n" + text)

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    cm = confusion_matrix(y_true, y_pred, labels=range(len(classes)), normalize="true")
    size = max(6, len(classes) * 0.35)
    fig, ax = plt.subplots(figsize=(size + 2, size))
    im = ax.imshow(cm, cmap="Greens", vmin=0, vmax=1)
    ax.set_xticks(range(len(classes)), names, rotation=90, fontsize=7)
    ax.set_yticks(range(len(classes)), names, fontsize=7)
    ax.set_xlabel("predicted")
    ax.set_ylabel("true")
    fig.colorbar(im)
    fig.tight_layout()
    fig.savefig(out / "confusion_matrix.png", dpi=110)
    plt.close(fig)
    return acc


def export_tflite(model, path):
    import tensorflow as tf

    import contextlib
    import io

    conv = tf.lite.TFLiteConverter.from_keras_model(model)
    conv.optimizations = [tf.lite.Optimize.DEFAULT]  # weights to 8-bit: ~4x smaller, faster on CPU
    with contextlib.redirect_stdout(io.StringIO()):  # the converter prints pages of tensor specs
        path.write_bytes(conv.convert())


# ---------------------------------------------------------------- main
def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data", required=True, help="PlantVillage folder")
    p.add_argument("--extra-data", help="your own photos, one folder per class (same names as PlantVillage)")
    p.add_argument("--extra-repeat", type=int, default=5, help="how many times to repeat your own photos")
    p.add_argument("--crops", help="comma list, e.g. Tomato,Potato (default: all crops)")
    p.add_argument("--max-per-class", type=int, default=0, help="cap images per class (0 = all)")
    p.add_argument("--img-size", type=int, default=224, help="224 (best) or 160/128 (faster)")
    p.add_argument("--batch", type=int, default=32)
    p.add_argument("--epochs", type=int, default=6, help="epochs with the backbone frozen")
    p.add_argument("--fine-tune-epochs", type=int, default=4, help="epochs fine-tuning the top of the backbone (0 to skip)")
    p.add_argument("--fine-tune-at", type=int, default=100, help="unfreeze backbone layers from this index (MobileNetV2 has 154)")
    p.add_argument("--out", default=str(Path(__file__).resolve().parent / "models"))
    p.add_argument("--no-pretrained", action="store_true", help="random init (testing only)")
    args = p.parse_args()

    import keras
    import tensorflow as tf
    tf.random.set_seed(SEED)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "training_log.csv").unlink(missing_ok=True)
    classes, train, val, test = collect(args)
    class_index = {c: i for i, c in enumerate(classes)}
    print(f"{len(classes)} classes | train {len(train)} | validation {len(val)} | test {len(test)}")

    labels = {"img_size": args.img_size, "input": "RGB 0-255", "classes": [describe(c) for c in classes]}
    (out / "labels.json").write_text(json.dumps(labels, indent=2), encoding="utf-8")

    train_ds = make_dataset(train, class_index, args.img_size, args.batch, True)
    val_ds = make_dataset(val, class_index, args.img_size, args.batch, False)
    test_ds = make_dataset(test, class_index, args.img_size, args.batch, False)

    model, base = build_model(len(classes), args.img_size, None if args.no_pretrained else "imagenet")
    best = out / "plant_disease.keras"
    callbacks = [
        keras.callbacks.ModelCheckpoint(str(best), monitor="val_accuracy", save_best_only=True),
        keras.callbacks.ReduceLROnPlateau(monitor="val_loss", factor=0.3, patience=1, verbose=1),
        keras.callbacks.EarlyStopping(monitor="val_accuracy", patience=3, restore_best_weights=True),
        keras.callbacks.CSVLogger(str(out / "training_log.csv"), append=True),
    ]
    weights = class_weights(train, class_index)
    t0 = time.time()

    print("\n=== Stage 1: train the classifier head (backbone frozen) ===")
    model.compile(optimizer=keras.optimizers.Adam(1e-3), loss="sparse_categorical_crossentropy",
                  metrics=["accuracy"])
    h1 = model.fit(train_ds, validation_data=val_ds, epochs=args.epochs,
                   class_weight=weights, callbacks=callbacks)
    history = {k: list(v) for k, v in h1.history.items()}

    if args.fine_tune_epochs > 0:
        print(f"\n=== Stage 2: fine-tune backbone layers {args.fine_tune_at}+ ===")
        base.trainable = True
        for layer in base.layers[:args.fine_tune_at]:
            layer.trainable = False
        for layer in base.layers:
            if isinstance(layer, keras.layers.BatchNormalization):
                layer.trainable = False
        model.compile(optimizer=keras.optimizers.Adam(1e-5), loss="sparse_categorical_crossentropy",
                      metrics=["accuracy"])
        # Stage 1's best val_accuracy carries into the checkpoint, so it only saves improvements.
        h2 = model.fit(train_ds, validation_data=val_ds, epochs=args.fine_tune_epochs,
                       class_weight=weights, callbacks=callbacks)
        for k in history:
            history[k] += list(h2.history.get(k, []))

    print(f"\nTraining took {(time.time() - t0) / 60:.1f} min")
    if best.exists():
        model = keras.models.load_model(best)
    else:
        model.save(best)
    save_plots(history, out)
    evaluate(model, test_ds, test, classes, out)
    export_tflite(model, out / "plant_disease.tflite")
    print(f"Saved model, TFLite model and reports to {out}")


if __name__ == "__main__":
    main()
