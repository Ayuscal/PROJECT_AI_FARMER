"""AI Farmer - live dashboard in the browser, served from the laptop (works offline).

Reads farm.db (written by subscriber.py) and shows the latest readings,
soil moisture, soil temperature and soil EC per sample, air temperature and humidity, and the plant checks
with their photos. The page refreshes itself every 5 seconds.

    python dashboard.py                    # then open http://localhost:8050
    python dashboard.py --host 0.0.0.0     # also reachable from a phone on the same WiFi
    python dashboard.py --cam http://192.168.1.60   # add the rover camera (or set CAM_BASE)

The camera panel shows snapshots from the ESP32-CAM's /capture (fetched by this
server, about one per second), or the live :81/stream on request. The stock
camera sketch serves one live stream at a time, so close drive.py's window
before switching the dashboard to live video.

Only Python's standard library is used; no install needed.
"""
import argparse
import json
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import ec_calibration
import farm_config as cfg

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = os.path.join(HERE, "dashboard.html")
CAPTURES = os.path.realpath(os.path.join(HERE, "captures"))
MAX_POINTS = 400

CAM = None          # {"base": "http://ip", "stream": "http://ip:81/stream"} once --cam is given
_cam_lock = threading.Lock()
_cam_frame = (0.0, None)   # (time fetched, jpeg bytes), shared by every open browser tab


def cam_urls(url):
    """Accept http://ip, ip, http://ip/ or http://ip:81/stream and return the base and stream URLs."""
    url = url.strip()
    if not url:
        return None
    u = urlparse(url if "://" in url else "http://" + url)
    if not u.hostname:
        raise ValueError(f"can't read a camera address from {url!r}")
    port = "" if u.port in (None, 80, 81) else f":{u.port}"
    base = f"{u.scheme}://{u.hostname}{port}"
    return {"base": base, "stream": f"{u.scheme}://{u.hostname}:81/stream"}


def cam_snapshot(max_age=0.8):
    """Latest JPEG from the ESP32-CAM's /capture, reused for max_age seconds."""
    global _cam_frame
    with _cam_lock:
        t, jpg = _cam_frame
        if jpg and time.monotonic() - t < max_age:
            return jpg
        with urllib.request.urlopen(CAM["base"] + "/capture", timeout=4) as r:
            jpg = r.read()
        _cam_frame = (time.monotonic(), jpg)
        return jpg


def connect():
    db = sqlite3.connect(f"file:{cfg.DB_PATH}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def table_exists(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def thin(rows, n=MAX_POINTS):
    """Keep at most n evenly spaced rows (always keeping the newest)."""
    if len(rows) <= n:
        return rows
    step = len(rows) / n
    out = [rows[int(i * step)] for i in range(n)]
    out[-1] = rows[-1]
    return out


def gather(node, hours):
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")
    out = {"node": node, "hours": hours, "status": None, "latest": None, "env": [], "soil": [],
           "vision": [], "ec": {"calibrated": False, "mode": None}}
    if not os.path.exists(cfg.DB_PATH):
        out["error"] = f"No database yet at {cfg.DB_PATH}. Start subscriber.py first."
        return out
    cal = ec_calibration.load()
    out["ec"]["calibrated"] = cal is not None
    db = connect()
    try:
        if table_exists(db, "events"):
            r = db.execute("SELECT received_at, payload FROM events WHERE node=? AND kind='status' "
                           "ORDER BY id DESC LIMIT 1", (node,)).fetchone()
            if r:
                out["status"] = {"t": r["received_at"], "value": r["payload"]}
        if table_exists(db, "sensor_readings"):
            r = db.execute("SELECT received_at, raw_json FROM sensor_readings WHERE node=? ORDER BY id DESC LIMIT 1",
                           (node,)).fetchone()
            if r:
                out["latest"] = {"t": r["received_at"], **json.loads(r["raw_json"])}
            rows = db.execute("SELECT received_at, temperature_c, humidity_pct FROM sensor_readings "
                              "WHERE node=? AND received_at>=? ORDER BY id", (node, since)).fetchall()
            out["env"] = [{"t": r[0], "temp": r[1], "hum": r[2]} for r in thin(rows)]
        if table_exists(db, "soil_samples"):
            cols = {row[1] for row in db.execute("PRAGMA table_info(soil_samples)")}
            opt = "".join(f", {c}" if c in cols else f", NULL AS {c}"
                          for c in ("soil_temp_c", "ec_raw", "ec_temp_c", "ec_mode"))
            q = (f"SELECT received_at, soil_pct, sample_trigger{opt} "
                 "FROM soil_samples WHERE node=? AND received_at>=? ORDER BY id")
            for r in thin(db.execute(q, (node, since)).fetchall()):
                out["soil"].append({
                    "t": r["received_at"], "moisture": r["soil_pct"], "soil_temp": r["soil_temp_c"],
                    "trigger": r["sample_trigger"], "ec_raw": r["ec_raw"],
                    # Current calibration, so a recalibration also fixes older points
                    "ec": ec_calibration.to_ec25(r["ec_raw"], r["ec_temp_c"], cal) if cal else None,
                })
                out["ec"]["mode"] = r["ec_mode"] or out["ec"]["mode"]
        if table_exists(db, "vision"):
            rows = db.execute("SELECT id, received_at, plant, disease, confidence, status, image FROM vision "
                              "WHERE node=? AND plant_present=1 ORDER BY id DESC LIMIT 12", (node,)).fetchall()
            out["vision"] = [{"id": r["id"], "t": r["received_at"], "plant": r["plant"], "disease": r["disease"],
                              "confidence": r["confidence"], "status": r["status"],
                              "has_image": bool(r["image"])} for r in rows]
    finally:
        db.close()
    return out


def image_path(vision_id):
    """Path of a saved capture, only if it lies inside laptop/captures/."""
    db = connect()
    try:
        r = db.execute("SELECT image FROM vision WHERE id=?", (vision_id,)).fetchone()
    finally:
        db.close()
    if not r or not r["image"]:
        return None
    path = os.path.realpath(r["image"] if os.path.isabs(r["image"]) else os.path.join(HERE, r["image"]))
    if os.path.commonpath([path, CAPTURES]) != CAPTURES or not os.path.isfile(path):
        return None
    return path


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlparse(self.path)
        qs = parse_qs(url.query)
        try:
            if url.path == "/":
                with open(PAGE, "rb") as f:
                    self._send(200, f.read(), "text/html; charset=utf-8")
            elif url.path == "/api/data":
                hours = max(1, min(24 * 30, int(qs.get("hours", ["24"])[0])))
                data = gather(qs.get("node", [cfg.NODE_ID])[0], hours)
                data["cam"] = CAM
                self._send(200, json.dumps(data).encode(), "application/json")
            elif url.path == "/image":
                path = image_path(int(qs.get("id", ["0"])[0]))
                if not path:
                    self._send(404, b"not found", "text/plain")
                    return
                with open(path, "rb") as f:
                    self._send(200, f.read(), "image/jpeg")
            elif url.path == "/cam.jpg":
                if not CAM:
                    self._send(404, b"no camera: start dashboard.py with --cam http://<cam-ip>", "text/plain")
                    return
                try:
                    self._send(200, cam_snapshot(), "image/jpeg")
                except (urllib.error.URLError, OSError) as e:
                    self._send(502, f"camera not answering: {e}".encode(), "text/plain")
            else:
                self._send(404, b"not found", "text/plain")
        except (ValueError, sqlite3.Error) as e:
            self._send(500, str(e).encode(), "text/plain")

    def log_message(self, fmt, *args):   # keep the terminal quiet
        pass


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8050)
    p.add_argument("--cam", default=os.getenv("CAM_BASE", ""), help="ESP32-CAM address, e.g. http://192.168.1.60")
    args = p.parse_args()
    global CAM
    try:
        CAM = cam_urls(args.cam)
    except ValueError as e:
        p.error(str(e))
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Dashboard: http://{'localhost' if args.host in ('127.0.0.1', '0.0.0.0') else args.host}:{args.port}"
          f"  (reading {cfg.DB_PATH})")
    print(f"Camera: {CAM['base']}" if CAM else "Camera: none (add --cam http://<cam-ip> to show the rover's view)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
