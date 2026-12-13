"""Turn PlantVillage folder names into a plant name, a disease name and a
simple category.

PlantVillage stores each class in a folder named "<Plant>___<Disease>", e.g.
    Tomato___Early_blight
    Corn_(maize)___Common_rust_
    Pepper,_bell___healthy
The model predicts one of those folders; this module splits it into the
{"plant", "disease"} pair that goes on MQTT, plus the coarse category the Q3
plan asks for (Healthy, Early Blight, Late Blight, Rust, Leaf Spot, Other).
"""
import re

CATEGORIES = ["Healthy", "Early Blight", "Late Blight", "Rust", "Leaf Spot", "Other Disease"]


def _clean(text: str) -> str:
    text = text.replace("_", " ").replace(",", " ")
    return re.sub(r"\s+", " ", text).strip()


def split_class(folder: str) -> tuple[str, str]:
    """'Tomato___Early_blight' -> ('Tomato', 'Early blight')."""
    if "___" in folder:
        plant, disease = folder.split("___", 1)
    else:  # a folder you added yourself without the ___ separator
        plant, disease = folder, "unknown"
    plant, disease = _clean(plant), _clean(disease)
    if disease.lower() == "healthy":
        disease = "Healthy"
    return plant, disease


def category_of(disease: str) -> str:
    d = disease.lower()
    if d == "healthy":
        return "Healthy"
    if "early blight" in d:
        return "Early Blight"
    if "late blight" in d:
        return "Late Blight"
    if "rust" in d:
        return "Rust"
    if "spot" in d or "scab" in d or "leaf mold" in d:
        return "Leaf Spot"
    return "Other Disease"


def describe(folder: str) -> dict:
    plant, disease = split_class(folder)
    return {"class": folder, "plant": plant, "disease": disease, "category": category_of(disease)}
