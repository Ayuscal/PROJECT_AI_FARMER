"""AI Farmer - turn the rover's raw EC reading into uS/cm at 25 C.

The ESP32 publishes ec_raw with every soil sample:
    EC_MODE 0 (PH-4502C board): Po voltage in mV  - relative, drifts, rough calibration only
    EC_MODE 1 (AC excitation):  conductance in uS - calibrates properly

calibrate_ec.py measures the rods in salt solutions of known EC and saves a
straight-line fit to ec_calibration.json next to this file. Everything that
shows EC (subscriber.py, dashboard.py) goes through to_ec25() below, so a new
calibration also corrects older readings on the dashboard.

Temperature: conductivity rises about 2% per degree C, so readings are
corrected to 25 C (the standard) with the probe temperature sent alongside.
"""
import json
import os

CAL_PATH = os.getenv("EC_CAL", os.path.join(os.path.dirname(os.path.abspath(__file__)), "ec_calibration.json"))
TEMP_COEF = 0.019          # per degree C, typical for soil water and salt solutions


def load(path=CAL_PATH):
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save(cal, path=CAL_PATH):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cal, f, indent=2)


def temp_factor(temp_c):
    return 1 + TEMP_COEF * ((temp_c if temp_c is not None else 25.0) - 25.0)


def fit(points, mode):
    """points: list of {"raw": r, "ec25": known uS/cm at 25 C, "temp_c": t}.

    Fits raw -> EC at the measured temperature as a straight line.
    One point: a line through zero (fine for EC_MODE 1, where conductance is
    proportional to EC). Two or more: least squares with an offset.
    """
    xs = [p["raw"] for p in points]
    ys = [p["ec25"] * temp_factor(p.get("temp_c")) for p in points]
    if len(points) == 1:
        if xs[0] == 0:
            raise ValueError("raw reading is 0: are the rods in the solution?")
        a, b = ys[0] / xs[0], 0.0
    else:
        n = len(xs)
        mx, my = sum(xs) / n, sum(ys) / n
        sxx = sum((x - mx) ** 2 for x in xs)
        if sxx == 0:
            raise ValueError("all raw readings are the same: the probe isn't responding to the solutions")
        a = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
        b = my - a * mx
    return {"mode": mode, "a": a, "b": b, "points": points}


def to_ec25(raw, temp_c=None, cal=None):
    """Raw reading -> uS/cm at 25 C, or None without a calibration (or for an open circuit)."""
    if raw is None:
        return None
    cal = cal if cal is not None else load()
    if not cal:
        return None
    if cal.get("mode") == "ac" and raw <= 0:
        return None                                  # rods not in contact with anything
    ec_t = cal["a"] * raw + cal["b"]
    return max(0.0, round(ec_t / temp_factor(temp_c), 1))
