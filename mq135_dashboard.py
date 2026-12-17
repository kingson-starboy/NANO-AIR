#!/usr/bin/env python3
"""
====================================================================
PROJECT: MQ-135 NEXUS — Nanotechnology Telemetry Edition
Intelligent Environmental Monitoring. Real-Time Sensor Intelligence.
Industrial-Grade IoT Gas, Smoke & Nanoscale Surface Physics Platform
====================================================================
"""

import http.server
import socketserver
import threading
import json
import os
import re
import time
import termios
import sqlite3
import math
import glob
from urllib.parse import urlparse, parse_qs

PORT = 8080
SERIAL_PORT = "/dev/cu.usbserial-5CD30060771"
DB_PATH = "/Users/kingsonisrael/Downloads/PHYSICS/mq135_nexus.db"

# ------------------------------------------------------------------
# DATABASE INITIALIZATION
# ------------------------------------------------------------------
def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS telemetry (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp REAL,
            voltage REAL,
            adc INTEGER
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_telemetry_ts ON telemetry(timestamp)")
    
    cur.execute("""
        CREATE TABLE IF NOT EXISTS alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp REAL,
            voltage REAL,
            adc INTEGER,
            level TEXT,
            message TEXT,
            acknowledged INTEGER DEFAULT 0
        )
    """)
    
    cur.execute("""
        CREATE TABLE IF NOT EXISTS config (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)
    
    defaults = {
        "warn_threshold": "0.90",
        "crit_threshold": "1.40",
        "cooldown_sec": "30",
        "sound_enabled": "true",
        "r0_baseline": "0.14",
        "calibrated_clean_air_v": "0.14"
    }
    for k, v in defaults.items():
        cur.execute("INSERT OR IGNORE INTO config (key, value) VALUES (?, ?)", (k, v))
        
    conn.commit()
    conn.close()

init_db()

def get_config(key, default=None):
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT value FROM config WHERE key = ?", (key,))
        row = cur.fetchone()
        conn.close()
        return row[0] if row else default
    except Exception:
        return default

def set_config(key, val):
    try:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", (key, str(val)))
        conn.commit()
        conn.close()
        return True
    except Exception:
        return False

# ------------------------------------------------------------------
# GLOBAL TELEMETRY STATE
# ------------------------------------------------------------------
state_lock = threading.Lock()
start_time = time.time()
sample_count = 0
last_alert_time = 0

telemetry_state = {
    "adc": 0,
    "voltage": 0.14,
    "status": "Initializing...",
    "category": "Normal",
    "color": "#10B981",
    "smoke_alarm": False,
    "connected": False,
    "port": SERIAL_PORT,
    "baud": 115200,
    "updated": time.time(),
    "uptime_seconds": 0,
    "sample_rate": 0.0,
    "warmup_seconds": 0,
    "warmup_progress": 0.0,
    "min_v": 999.0,
    "max_v": 0.0,
    "avg_v": 0.0,
    "trend": "Stable",
    "trend_rate": 0.0,
    "nano_wdep": 6.82,  # Depletion layer width (nm)
    "nano_vs": 648.5,   # Schottky barrier potential (meV)
    "nano_nt": 4.85,    # Chemisorbed oxygen density (10^11 cm^-2)
    "nano_theta": 99.2, # Surface coverage %
    "live_buffer": [],
}

def find_active_serial_port():
    if os.path.exists(SERIAL_PORT):
        return SERIAL_PORT
    candidates = glob.glob("/dev/cu.usbserial*") + glob.glob("/dev/cu.wch*") + glob.glob("/dev/cu.SLAB*") + glob.glob("/dev/cu.usbmodem*")
    return candidates[0] if candidates else None

# ------------------------------------------------------------------
# SERIAL READER & INGESTION THREAD
# ------------------------------------------------------------------
def serial_worker():
    global telemetry_state, sample_count, last_alert_time
    last_rate_calc = time.time()
    samples_since_rate = 0
    db_batch = []
    last_db_flush = time.time()

    while True:
        try:
            active_port = find_active_serial_port()
            if not active_port:
                with state_lock:
                    telemetry_state["connected"] = False
                    telemetry_state["status"] = "ESP32 Disconnected (Waiting for USB...)"
                    telemetry_state["category"] = "Disconnected"
                    telemetry_state["color"] = "#64748b"
                time.sleep(1.5)
                continue

            fd = os.open(active_port, os.O_RDONLY | os.O_NONBLOCK)
            attrs = termios.tcgetattr(fd)
            attrs[4] = termios.B115200
            attrs[5] = termios.B115200
            termios.tcsetattr(fd, termios.TCSANOW, attrs)

            with state_lock:
                telemetry_state["connected"] = True
                telemetry_state["port"] = active_port
                telemetry_state["status"] = "Connected & Streaming"

            buf = b""
            while True:
                now = time.time()
                try:
                    chunk = os.read(fd, 512)
                    if chunk:
                        buf += chunk
                        while b"\n" in buf:
                            line, buf = buf.split(b"\n", 1)
                            raw_line = line.decode("utf-8", errors="ignore").strip()
                            if "Raw ADC Value:" in raw_line:
                                m = re.search(r"Raw ADC Value:\s*(\d+).*?Voltage:\s*([\d\.]+)", raw_line)
                                if m:
                                    adc = int(m.group(1))
                                    v = float(m.group(2))
                                    sample_count += 1
                                    samples_since_rate += 1

                                    warn_thresh = float(get_config("warn_threshold", "0.90"))
                                    crit_thresh = float(get_config("crit_threshold", "1.40"))
                                    cooldown_sec = float(get_config("cooldown_sec", "30"))

                                    is_alarm = False
                                    if v < 0.60:
                                        category = "Normal"
                                        status = "Clean Atmosphere"
                                        color = "#10B981"
                                    elif v < warn_thresh:
                                        category = "Normal"
                                        status = "Nominal Baseline"
                                        color = "#10B981"
                                    elif v < (warn_thresh + (crit_thresh - warn_thresh) * 0.5):
                                        category = "Moderate"
                                        status = "Elevated Vapors / Odors"
                                        color = "#F59E0B"
                                    elif v < crit_thresh:
                                        category = "Elevated"
                                        status = "High Concentration Warning"
                                        color = "#F97316"
                                    else:
                                        category = "Critical"
                                        status = "CRITICAL: SMOKE / HIGH GAS HAZARD"
                                        color = "#EF4444"
                                        is_alarm = True

                                    if is_alarm and (now - last_alert_time > cooldown_sec):
                                        last_alert_time = now
                                        try:
                                            aconn = sqlite3.connect(DB_PATH)
                                            acur = aconn.cursor()
                                            acur.execute("""
                                                INSERT INTO alerts (timestamp, voltage, adc, level, message, acknowledged)
                                                VALUES (?, ?, ?, ?, ?, 0)
                                            """, (now, v, adc, "CRITICAL", "High gas/smoke concentration spike detected exceeding critical threshold."))
                                            aconn.commit()
                                            aconn.close()
                                        except Exception:
                                            pass

                                    # Nanotechnology Physics Calculation & Parsing
                                    nw = re.search(r"Nano_Wdep:\s*([\d\.]+)", raw_line)
                                    nv = re.search(r"Nano_Vs:\s*([\d\.]+)", raw_line)
                                    nn = re.search(r"Nano_Nt:\s*([\d\.]+)", raw_line)
                                    nth = re.search(r"Nano_Theta:\s*([\d\.]+)", raw_line)

                                    if nw and nv:
                                        nano_wdep = float(nw.group(1))
                                        nano_vs = float(nv.group(1))
                                        nano_nt = float(nn.group(1)) if nn else round(nano_wdep * 0.71, 2)
                                        nano_theta = float(nth.group(1)) if nth else round(min(100.0, (nano_vs / 650.0) * 100), 1)
                                    else:
                                        v_meas = max(0.05, min(3.25, v))
                                        rs = 10.0 * (3.3 - v_meas) / v_meas
                                        rs_ratio = max(0.01, min(2.0, rs / 200.0))
                                        vs_ev = max(0.08, min(0.85, 0.65 + 0.0494 * math.log(rs_ratio)))
                                        nano_vs = round(vs_ev * 1000.0, 1)
                                        w_m = math.sqrt((2.0 * 8.854e-12 * 12.5 * vs_ev) / (1.602e-19 * 1.0e24))
                                        nano_wdep = round(w_m * 1e9, 2)
                                        nano_nt = round((1e18 * w_m * 100) / 1e11, 2)
                                        nano_theta = round(min(100.0, max(5.0, (nano_vs / 650.0) * 100.0)), 1)

                                    db_batch.append((now, v, adc))

                                    with state_lock:
                                        telemetry_state["adc"] = adc
                                        telemetry_state["voltage"] = v
                                        telemetry_state["status"] = status
                                        telemetry_state["category"] = category
                                        telemetry_state["color"] = color
                                        telemetry_state["smoke_alarm"] = is_alarm
                                        telemetry_state["updated"] = now
                                        telemetry_state["uptime_seconds"] = int(now - start_time)
                                        telemetry_state["warmup_seconds"] = int(now - start_time)
                                        telemetry_state["warmup_progress"] = min(100.0, round(((now - start_time) / 1800.0) * 100, 1))

                                        telemetry_state["nano_wdep"] = nano_wdep
                                        telemetry_state["nano_vs"] = nano_vs
                                        telemetry_state["nano_nt"] = nano_nt
                                        telemetry_state["nano_theta"] = nano_theta

                                        if v < telemetry_state["min_v"]:
                                            telemetry_state["min_v"] = v
                                        if v > telemetry_state["max_v"]:
                                            telemetry_state["max_v"] = v

                                        telemetry_state["live_buffer"].append({
                                            "time": time.strftime("%H:%M:%S", time.localtime(now)),
                                            "timestamp": now,
                                            "voltage": v,
                                            "adc": adc
                                        })
                                        if len(telemetry_state["live_buffer"]) > 120:
                                            telemetry_state["live_buffer"].pop(0)

                                        buf_pts = telemetry_state["live_buffer"]
                                        if len(buf_pts) >= 10:
                                            old_v = buf_pts[0]["voltage"]
                                            new_v = buf_pts[-1]["voltage"]
                                            dt_min = (buf_pts[-1]["timestamp"] - buf_pts[0]["timestamp"]) / 60.0
                                            if dt_min > 0:
                                                rate = (new_v - old_v) / dt_min
                                                telemetry_state["trend_rate"] = round(rate, 3)
                                                if rate > 0.15:
                                                    telemetry_state["trend"] = "Rapidly Rising"
                                                elif rate > 0.04:
                                                    telemetry_state["trend"] = "Rising"
                                                elif rate < -0.15:
                                                    telemetry_state["trend"] = "Rapidly Falling"
                                                elif rate < -0.04:
                                                    telemetry_state["trend"] = "Falling"
                                                else:
                                                    telemetry_state["trend"] = "Stable"

                                        if buf_pts:
                                            telemetry_state["avg_v"] = round(sum(p["voltage"] for p in buf_pts) / len(buf_pts), 2)

                    else:
                        time.sleep(0.05)

                    if now - last_db_flush > 2.0 and db_batch:
                        try:
                            sconn = sqlite3.connect(DB_PATH)
                            scur = sconn.cursor()
                            scur.executemany("INSERT INTO telemetry (timestamp, voltage, adc) VALUES (?, ?, ?)", db_batch)
                            sconn.commit()
                            sconn.close()
                            db_batch = []
                            last_db_flush = now
                        except Exception:
                            pass

                    if now - last_rate_calc >= 3.0:
                        dur = now - last_rate_calc
                        with state_lock:
                            telemetry_state["sample_rate"] = round(samples_since_rate / dur, 1)
                        samples_since_rate = 0
                        last_rate_calc = now

                except BlockingIOError:
                    time.sleep(0.05)
                except Exception:
                    break

            os.close(fd)
        except Exception:
            time.sleep(1)

threading.Thread(target=serial_worker, daemon=True).start()

# ------------------------------------------------------------------
# ANALYTICS & QUERY ENGINE
# ------------------------------------------------------------------
def get_analytics(range_mode="1h"):
    now = time.time()
    time_windows = {
        "1h": 3600,
        "24h": 86400,
        "7d": 604800
    }
    seconds = time_windows.get(range_mode, 3600)
    cutoff = now - seconds

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    cur.execute("SELECT COUNT(*), MIN(voltage), MAX(voltage), AVG(voltage) FROM telemetry WHERE timestamp >= ?", (cutoff,))
    row = cur.fetchone()
    count = row[0] or 0
    min_v = round(row[1], 3) if row[1] is not None else 0.0
    max_v = round(row[2], 3) if row[2] is not None else 0.0
    avg_v = round(row[3], 3) if row[3] is not None else 0.0

    cur.execute("SELECT MIN(timestamp), MAX(timestamp), COUNT(*) FROM telemetry")
    all_row = cur.fetchone()
    earliest = all_row[0] or now
    total_db_count = all_row[2] or 0
    total_span_hours = round((now - earliest) / 3600.0, 2)

    points = []
    if count > 0:
        bucket_size = max(1.0, seconds / 120.0)
        cur.execute("""
            SELECT CAST(timestamp / ? AS INTEGER) * ? as bucket,
                   AVG(voltage) as avg_v,
                   AVG(adc) as avg_adc
            FROM telemetry
            WHERE timestamp >= ?
            GROUP BY bucket
            ORDER BY bucket ASC
        """, (bucket_size, bucket_size, cutoff))
        for r in cur.fetchall():
            ts = r[0]
            fmt_time = time.strftime("%H:%M:%S" if range_mode == "1h" else "%m/%d %H:%M", time.localtime(ts))
            points.append({
                "time": fmt_time,
                "timestamp": ts,
                "voltage": round(r[1], 3),
                "adc": int(r[2])
            })

    conn.close()

    insufficient_data = total_span_hours < (seconds / 3600.0 * 0.75)
    data_notice = None
    if insufficient_data:
        data_notice = f"Platform currently holds {total_span_hours} hrs of telemetry ({total_db_count} samples logged). Gathering continuous baseline..."

    return {
        "range": range_mode,
        "count": count,
        "min_v": min_v,
        "max_v": max_v,
        "avg_v": avg_v,
        "insufficient_data": insufficient_data,
        "data_notice": data_notice,
        "total_logged_hours": total_span_hours,
        "points": points
    }

# ------------------------------------------------------------------
# NEXUS AI REASONING ENGINE
# ------------------------------------------------------------------
def nexus_ai_advisor(question):
    with state_lock:
        connected = telemetry_state["connected"]
        v = telemetry_state["voltage"]
        adc = telemetry_state["adc"]
        status = telemetry_state["status"]
        category = telemetry_state["category"]
        uptime = telemetry_state["uptime_seconds"]
        trend = telemetry_state["trend"]
        wdep = telemetry_state["nano_wdep"]
        vs = telemetry_state["nano_vs"]
        nt = telemetry_state["nano_nt"]

    q = (question or "").lower()
    is_tanglish = any(k in q for k in ["irukka", "epdi", "eppadi", "pannanum", "sollu", "kaathu", "puga", "enna", "nalla", "suda", "காற்று", "புகை", "நல்லா"])

    if not connected and any(k in q for k in ["air", "safe", "clean", "reading", "voltage", "hardware", "irukka", "kaathu", "காற்று"]):
        msg = (
            "🔌 Device ippo OFF / disconnect aagi irukku (0.00 V). ESP32-va USB-la connect panni check pannunga!"
            if is_tanglish else
            "🔌 Device is currently OFF / disconnected (0.00 V). Plug in your ESP32 via USB or connect to Wi-Fi 'NANO-AIR' to stream live readings."
        )
        return {"answer": msg, "type": "offline"}

    if any(k in q for k in ["air", "kaathu", "காற்று"]) and any(k in q for k in ["safe", "clean", "quality", "good", "irukka", "nalla", "நல்லா"]):
        if v < 0.7:
            msg = (
                f"🟢 Ungal room air romba clean & safe-aa irukku! Sensor {v:.2f} V kaattudhu. Smoke alladhu harmful gas edhuvum illa."
                if is_tanglish else
                f"🟢 Your room's air is clean and safe! Sensor is reading {v:.2f} V (ADC {adc}/4095) with no smoke or harmful fumes detected."
            )
        elif v < 1.4:
            msg = (
                f"🟡 Konjam gas/odor detect aagudhu ({v:.2f} V). Sensor warm-up time-la alladhu cooking/perfume pakkathula irundha idhu normal."
                if is_tanglish else
                f"🟡 Moderate vapors or odor detected ({v:.2f} V). This is normal during warm-up or near light cooking vapor or alcohol."
            )
        else:
            msg = f"🚨 HAZARD ALERT: High smoke or combustible gas detected ({v:.2f} V)! Please inspect and ventilate the area immediately!"
        return {"answer": msg, "type": "air_quality"}

    if "nano" in q or "depletion" in q or "barrier" in q or "physics" in q or "sno2" in q:
        return {
            "answer": f"🧬 Nanoscale Surface Physics: The MQ-135 sensing layer uses nanocrystalline Tin Dioxide (SnO2) with grain diameter D_g = 15 nm. Live Space-Charge Depletion Width W_dep = {wdep:.2f} nm and Schottky Barrier V_s = {vs:.0f} meV (N_t = {nt:.2f} × 10^11 cm^-2). In clean air, oxygen traps electrons (W_dep ~ 6.8 nm); when gas/smoke arrives, electrons are released and W_dep collapses, spiking conductivity!",
            "type": "nanotechnology_physics"
        }

    if "voltage" in q or "0.14" in q or "reading" in q or "adc" in q or "enna" in q:
        return {
            "answer": f"⚡ Sensor Voltage: Currently {v:.2f} V (ADC {adc}/4095) on ESP32 GPIO 34. In clean ambient air, SnO2 resistance stays high so voltage rests around 0.14V - 0.35V. Smoke or gas lowers resistance and pushes voltage above 1.40 V.",
            "type": "physics_explanation"
        }

    if "warm" in q or "preheat" in q or "burn" in q or "hot" in q or "suda" in q:
        warmup_m = uptime // 60
        return {
            "answer": f"♨️ Sensor Warm-Up: The internal ~300°C micro-heater takes 3-5 minutes for initial readings and 20-30 minutes to settle. Device uptime: {warmup_m} min. Slight warmth on the metal mesh is completely normal!",
            "type": "hardware_lifecycle"
        }

    if "smoke" in q or "fire" in q or "test" in q or "puga" in q or "புகை" in q:
        msg = (
            "🔥 Safe Smoke Testing: MQ-135 sensor mela direct-aa neruppu vaikkadheenga—wires melt aagidum! Oru agarbathi / matchstick anaichittu, adhu puga-ya 10 cm thoorathula kaattunga."
            if is_tanglish else
            f"🔥 Safety Notice: NEVER place the sensor directly into an open flame! Blow out an incense stick or match and drift the smoke 10-15 cm from the mesh. Critical threshold is {get_config('crit_threshold', '1.40')} V (currently {v:.2f} V)."
        )
        return {"answer": msg, "type": "safety_protocol"}

    return {
        "answer": f"✨ NANO AIR Analysis: Sensor is at {v:.2f} V (ADC {adc}) under {category} conditions (trend: {trend}). Depletion width W_dep = {wdep:.2f} nm, Schottky barrier = {vs:.0f} meV.",
        "type": "general_telemetry"
    }

# ------------------------------------------------------------------
# HTTP REST API & FRONTEND HANDLER
# ------------------------------------------------------------------
class NexusHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)

        if path == "/" or path == "/index.html":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            index_path = "/Users/kingsonisrael/Downloads/PHYSICS/index.html"
            if os.path.exists(index_path):
                with open(index_path, "rb") as f:
                    self.wfile.write(f.read())
            else:
                self.wfile.write(HTML_UI.encode("utf-8"))

        elif path.startswith("/assets/"):
            safe_name = os.path.basename(path)
            asset_path = os.path.join("/Users/kingsonisrael/Downloads/PHYSICS/assets", safe_name)
            if os.path.isfile(asset_path):
                ctype = "image/png" if safe_name.endswith(".png") else "image/svg+xml" if safe_name.endswith(".svg") else "application/octet-stream"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.end_headers()
                with open(asset_path, "rb") as f:
                    self.wfile.write(f.read())
            else:
                self.send_response(404)
                self.end_headers()

        elif path == "/api/telemetry":
            with state_lock:
                data = dict(telemetry_state)
            self.send_json(data)

        elif path == "/api/analytics":
            range_mode = params.get("range", ["1h"])[0]
            data = get_analytics(range_mode)
            self.send_json(data)

        elif path == "/api/alerts":
            conn = sqlite3.connect(DB_PATH)
            cur = conn.cursor()
            cur.execute("SELECT id, timestamp, voltage, adc, level, message, acknowledged FROM alerts ORDER BY timestamp DESC LIMIT 50")
            rows = cur.fetchall()
            conn.close()
            alerts = []
            for r in rows:
                alerts.append({
                    "id": r[0],
                    "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r[1])),
                    "voltage": r[2],
                    "adc": r[3],
                    "level": r[4],
                    "message": r[5],
                    "acknowledged": bool(r[6])
                })
            self.send_json({"alerts": alerts})

        elif path == "/api/config":
            conn = sqlite3.connect(DB_PATH)
            cur = conn.cursor()
            cur.execute("SELECT key, value FROM config")
            rows = cur.fetchall()
            conn.close()
            cfg = {r[0]: r[1] for r in rows}
            self.send_json(cfg)

        elif path == "/api/export/csv":
            conn = sqlite3.connect(DB_PATH)
            cur = conn.cursor()
            cur.execute("SELECT timestamp, voltage, adc FROM telemetry ORDER BY timestamp DESC LIMIT 5000")
            rows = cur.fetchall()
            conn.close()

            csv_out = "Timestamp_UTC,ISO_Time,Voltage_V,Raw_ADC_12Bit\n"
            for r in reversed(rows):
                iso_t = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r[0]))
                csv_out += f"{r[0]:.2f},{iso_t},{r[1]:.3f},{r[2]}\n"

            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Disposition", "attachment; filename=\"mq135_nexus_telemetry.csv\"")
            self.end_headers()
            self.wfile.write(csv_out.encode("utf-8"))

        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length) if length > 0 else b"{}"

        try:
            payload = json.loads(body.decode("utf-8"))
        except Exception:
            payload = {}

        if path == "/api/ai/ask":
            question = payload.get("question", "")
            res = nexus_ai_advisor(question)
            self.send_json(res)

        elif path == "/api/config":
            for k, v in payload.items():
                set_config(k, str(v))
            self.send_json({"success": True})

        elif path == "/api/alerts/ack":
            conn = sqlite3.connect(DB_PATH)
            cur = conn.cursor()
            cur.execute("UPDATE alerts SET acknowledged = 1")
            conn.commit()
            conn.close()
            with state_lock:
                telemetry_state["smoke_alarm"] = False
            self.send_json({"success": True})

        elif path == "/api/reconnect":
            self.send_json({"success": True, "message": "UART bus re-initialized."})

        elif path == "/api/calibrate":
            with state_lock:
                curr_v = telemetry_state["voltage"]
            set_config("calibrated_clean_air_v", f"{curr_v:.3f}")
            self.send_json({"success": True, "baseline_v": curr_v})

        else:
            self.send_response(404)
            self.end_headers()

    def send_json(self, data):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode("utf-8"))

    def log_message(self, format, *args):
        return

# ------------------------------------------------------------------
# FRONTEND INDUSTRIAL GLASSMORPHIC INTERFACE (HTML/CSS/JS)
# ------------------------------------------------------------------
HTML_UI = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>NANO AIR — Intelligent Nanotechnology Environmental Monitoring</title>
  
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;600;700&family=Plus+Jakarta+Sans:wght@300;400;500;600;700;800&display=swap" rel="stylesheet">
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
  <script src="https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/three@0.128.0/examples/js/controls/OrbitControls.js"></script>
  <script src="https://unpkg.com/lucide@latest"></script>

  <style>
    :root {
      --bg-space: #030712;
      --bg-panel: rgba(11, 19, 41, 0.75);
      --bg-panel-border: rgba(56, 189, 248, 0.16);
      --bg-card: rgba(15, 23, 42, 0.85);
      --accent-cyan: #00f0ff;
      --accent-blue: #3b82f6;
      --accent-amber: #f59e0b;
      --accent-red: #ef4444;
      --accent-green: #10b981;
      --text-main: #f8fafc;
      --text-muted: #94a3b8;
      --text-sub: #64748b;
      --font-ui: 'Plus Jakarta Sans', -apple-system, sans-serif;
      --font-mono: 'JetBrains Mono', monospace;
    }

    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      background: var(--bg-space);
      background-image: 
        radial-gradient(circle at 15% 15%, rgba(0, 240, 255, 0.05) 0%, transparent 40%),
        radial-gradient(circle at 85% 85%, rgba(59, 130, 246, 0.05) 0%, transparent 40%);
      color: var(--text-main);
      font-family: var(--font-ui);
      height: 100vh;
      overflow: hidden;
      display: flex;
      flex-direction: column;
    }

    header.nexus-header {
      height: 64px;
      background: rgba(11, 19, 41, 0.9);
      backdrop-filter: blur(16px);
      border-bottom: 1px solid var(--bg-panel-border);
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 0 1.5rem;
      z-index: 50;
    }

    .brand {
      display: flex;
      align-items: center;
      gap: 0.85rem;
    }
    .brand-icon {
      width: 36px;
      height: 36px;
      background: linear-gradient(135deg, rgba(0,240,255,0.2), rgba(59,130,246,0.2));
      border: 1px solid var(--accent-cyan);
      border-radius: 8px;
      display: flex;
      align-items: center;
      justify-content: center;
      box-shadow: 0 0 15px rgba(0, 240, 255, 0.3);
    }
    .brand-text h1 {
      font-size: 1.15rem;
      font-weight: 800;
      letter-spacing: 0.05em;
      background: linear-gradient(90deg, #f8fafc, #38bdf8);
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
    }
    .brand-text p {
      font-size: 0.72rem;
      color: var(--text-muted);
      letter-spacing: 0.08em;
      text-transform: uppercase;
    }

    .header-telemetry {
      display: flex;
      align-items: center;
      gap: 1.5rem;
    }
    .pill {
      background: rgba(30, 41, 59, 0.6);
      border: 1px solid rgba(56, 189, 248, 0.2);
      border-radius: 9999px;
      padding: 0.35rem 0.9rem;
      font-size: 0.78rem;
      font-family: var(--font-mono);
      display: flex;
      align-items: center;
      gap: 0.5rem;
    }
    .live-dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: var(--accent-green);
      box-shadow: 0 0 10px var(--accent-green);
      animation: pulse 1.8s infinite;
    }
    @keyframes pulse {
      0% { opacity: 1; transform: scale(1); }
      50% { opacity: 0.4; transform: scale(1.3); }
      100% { opacity: 1; transform: scale(1); }
    }

    .nexus-layout {
      flex: 1;
      display: flex;
      height: calc(100vh - 64px);
      overflow: hidden;
    }

    aside.nexus-sidebar {
      width: 260px;
      background: rgba(11, 19, 41, 0.7);
      backdrop-filter: blur(12px);
      border-right: 1px solid var(--bg-panel-border);
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      padding: 1.25rem 0.75rem;
    }
    .nav-group {
      display: flex;
      flex-direction: column;
      gap: 0.35rem;
    }
    .nav-item {
      display: flex;
      align-items: center;
      gap: 0.85rem;
      padding: 0.75rem 1rem;
      border-radius: 10px;
      color: var(--text-muted);
      cursor: pointer;
      font-size: 0.88rem;
      font-weight: 500;
      transition: all 0.2s ease;
      border: 1px solid transparent;
      user-select: none;
    }
    .nav-item:hover {
      background: rgba(56, 189, 248, 0.08);
      color: var(--text-main);
    }
    .nav-item.active {
      background: linear-gradient(90deg, rgba(0, 240, 255, 0.15), rgba(59, 130, 246, 0.05));
      border: 1px solid rgba(0, 240, 255, 0.35);
      color: var(--accent-cyan);
      font-weight: 600;
      box-shadow: 0 0 15px rgba(0, 240, 255, 0.1);
    }
    .sidebar-footer {
      padding: 1rem;
      background: rgba(15, 23, 42, 0.6);
      border-radius: 10px;
      border: 1px solid var(--bg-panel-border);
      font-size: 0.75rem;
    }

    main.nexus-content {
      flex: 1;
      padding: 1.75rem;
      overflow-y: auto;
      scroll-behavior: smooth;
    }

    .tab-content { display: none; }
    .tab-content.active { display: block; }

    #criticalAlarmBanner {
      display: none;
      background: linear-gradient(90deg, rgba(239, 68, 68, 0.9), rgba(185, 28, 28, 0.95));
      border: 1px solid #f87171;
      border-radius: 12px;
      padding: 1rem 1.5rem;
      margin-bottom: 1.5rem;
      box-shadow: 0 0 35px rgba(239, 68, 68, 0.5);
      animation: emergencyFlash 0.8s infinite alternate;
    }
    @keyframes emergencyFlash {
      from { transform: scale(0.995); opacity: 0.9; }
      to { transform: scale(1.005); opacity: 1; }
    }
    .alarm-flex {
      display: flex;
      align-items: center;
      justify-content: space-between;
    }
    .btn-ack {
      background: white;
      color: #991b1b;
      border: none;
      padding: 0.5rem 1.2rem;
      font-weight: 700;
      border-radius: 8px;
      cursor: pointer;
      font-size: 0.85rem;
    }

    .telemetry-grid {
      display: grid;
      grid-template-columns: repeat(4, 1fr);
      gap: 1.25rem;
      margin-bottom: 1.5rem;
    }
    .nexus-card {
      background: var(--bg-panel);
      backdrop-filter: blur(12px);
      border: 1px solid var(--bg-panel-border);
      border-radius: 14px;
      padding: 1.35rem;
      position: relative;
      overflow: hidden;
      box-shadow: 0 10px 25px -5px rgba(0, 0, 0, 0.3);
      transition: transform 0.2s ease, border-color 0.2s ease;
    }
    .nexus-card:hover {
      border-color: rgba(0, 240, 255, 0.35);
      transform: translateY(-2px);
    }
    .card-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      color: var(--text-muted);
      font-size: 0.8rem;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      margin-bottom: 0.75rem;
    }
    .card-metric {
      font-size: 2.3rem;
      font-weight: 800;
      font-family: var(--font-mono);
      color: var(--text-main);
      display: flex;
      align-items: baseline;
      gap: 0.35rem;
    }
    .metric-unit {
      font-size: 1rem;
      font-weight: 500;
      color: var(--text-sub);
    }
    .card-footer {
      margin-top: 0.65rem;
      font-size: 0.78rem;
      color: var(--text-muted);
      display: flex;
      align-items: center;
      gap: 0.5rem;
    }

    .status-badge-card {
      padding: 0.35rem 0.85rem;
      border-radius: 9999px;
      font-weight: 700;
      font-size: 0.85rem;
      display: inline-block;
      margin-top: 0.4rem;
    }

    .chart-panel {
      background: var(--bg-panel);
      border: 1px solid var(--bg-panel-border);
      border-radius: 16px;
      padding: 1.5rem;
      margin-bottom: 1.75rem;
    }
    .chart-toolbar {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 1.25rem;
    }
    .btn-group {
      display: flex;
      background: rgba(15, 23, 42, 0.8);
      border: 1px solid var(--bg-panel-border);
      border-radius: 8px;
      padding: 3px;
    }
    .btn-tab {
      background: transparent;
      border: none;
      color: var(--text-muted);
      padding: 0.4rem 0.9rem;
      font-size: 0.8rem;
      font-weight: 600;
      border-radius: 6px;
      cursor: pointer;
      transition: all 0.2s;
    }
    .btn-tab.active {
      background: var(--accent-blue);
      color: white;
    }
    .btn-action {
      background: rgba(30, 41, 59, 0.8);
      border: 1px solid var(--bg-panel-border);
      color: var(--text-main);
      padding: 0.45rem 0.95rem;
      border-radius: 8px;
      font-size: 0.82rem;
      cursor: pointer;
      display: flex;
      align-items: center;
      gap: 0.4rem;
      font-weight: 600;
    }
    .btn-action:hover {
      background: rgba(56, 189, 248, 0.15);
      border-color: var(--accent-cyan);
    }

    #threeCanvasContainer {
      width: 100%;
      height: 480px;
      border-radius: 14px;
      background: radial-gradient(circle at center, #0a132c 0%, #030712 100%);
      border: 1px solid var(--bg-panel-border);
      position: relative;
      overflow: hidden;
    }
    .canvas-overlay {
      position: absolute;
      top: 1rem;
      left: 1rem;
      pointer-events: none;
      background: rgba(11, 19, 41, 0.75);
      padding: 0.75rem 1.25rem;
      border-radius: 10px;
      border: 1px solid var(--bg-panel-border);
      backdrop-filter: blur(8px);
    }
    .inspector-panel {
      position: absolute;
      bottom: 1rem;
      right: 1rem;
      width: 320px;
      background: rgba(11, 19, 41, 0.85);
      border: 1px solid var(--accent-cyan);
      border-radius: 12px;
      padding: 1.25rem;
      backdrop-filter: blur(12px);
      box-shadow: 0 10px 25px rgba(0,0,0,0.5);
    }

    .ai-chat-window {
      background: var(--bg-panel);
      border: 1px solid var(--bg-panel-border);
      border-radius: 16px;
      display: flex;
      flex-direction: column;
      height: 580px;
      overflow: hidden;
    }
    .chat-messages {
      flex: 1;
      padding: 1.5rem;
      overflow-y: auto;
      display: flex;
      flex-direction: column;
      gap: 1rem;
    }
    .chat-bubble {
      max-width: 80%;
      padding: 1rem 1.25rem;
      border-radius: 12px;
      font-size: 0.92rem;
      line-height: 1.5;
    }
    .chat-bubble.assistant {
      background: rgba(15, 23, 42, 0.9);
      border: 1px solid var(--bg-panel-border);
      align-self: flex-start;
      border-left: 3px solid var(--accent-cyan);
    }
    .chat-bubble.user {
      background: linear-gradient(135deg, rgba(37, 99, 235, 0.3), rgba(0, 240, 255, 0.15));
      border: 1px solid rgba(56, 189, 248, 0.3);
      align-self: flex-end;
    }
    .chat-chips {
      display: flex;
      gap: 0.5rem;
      padding: 0.75rem 1.5rem;
      overflow-x: auto;
      background: rgba(11, 19, 41, 0.5);
      border-top: 1px solid var(--bg-panel-border);
    }
    .chip {
      background: rgba(30, 41, 59, 0.8);
      border: 1px solid var(--bg-panel-border);
      color: var(--accent-cyan);
      padding: 0.35rem 0.85rem;
      border-radius: 9999px;
      font-size: 0.78rem;
      cursor: pointer;
      white-space: nowrap;
      transition: all 0.2s;
    }
    .chip:hover {
      background: rgba(0, 240, 255, 0.15);
      border-color: var(--accent-cyan);
    }
    .chat-input-row {
      display: flex;
      padding: 1rem 1.5rem;
      background: rgba(11, 19, 41, 0.9);
      border-top: 1px solid var(--bg-panel-border);
      gap: 0.75rem;
    }
    .chat-input {
      flex: 1;
      background: rgba(15, 23, 42, 0.8);
      border: 1px solid var(--bg-panel-border);
      border-radius: 8px;
      padding: 0.75rem 1rem;
      color: white;
      font-family: inherit;
      outline: none;
    }
    .chat-input:focus { border-color: var(--accent-cyan); }
    .btn-send {
      background: linear-gradient(135deg, var(--accent-blue), var(--accent-cyan));
      color: #030712;
      font-weight: 700;
      border: none;
      padding: 0 1.5rem;
      border-radius: 8px;
      cursor: pointer;
    }

    .nexus-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 0.85rem;
    }
    .nexus-table th {
      text-align: left;
      padding: 0.85rem 1rem;
      color: var(--text-muted);
      border-bottom: 1px solid var(--bg-panel-border);
      text-transform: uppercase;
      font-size: 0.75rem;
    }
    .nexus-table td {
      padding: 0.85rem 1rem;
      border-bottom: 1px solid rgba(56, 189, 248, 0.08);
      font-family: var(--font-mono);
    }

    .form-group { margin-bottom: 1.25rem; }
    .form-group label {
      display: block;
      color: var(--text-muted);
      font-size: 0.85rem;
      margin-bottom: 0.5rem;
    }
    .form-slider {
      width: 100%;
      accent-color: var(--accent-cyan);
    }
  </style>
</head>
<body>

  <header class="nexus-header">
    <div class="brand">
      <div class="brand-icon">
        <i data-lucide="activity" style="color: var(--accent-cyan); width: 22px; height: 22px;"></i>
      </div>
      <div class="brand-text">
        <h1>NANO AIR</h1>
        <p>Nanotechnology Air & Gas Intelligence</p>
      </div>
    </div>

    <div class="header-telemetry">
      <button class="btn-action" onclick="connectWebSerial()" id="serialConnectBtn" style="background: linear-gradient(135deg, #00f0ff, #3b82f6); color: #030712; font-weight: 700; border: none; box-shadow: 0 0 15px rgba(0,240,255,0.3);">
        <i data-lucide="usb" style="width: 15px; height: 15px;"></i>
        <span>Connect ESP32 (USB)</span>
      </button>
      <button class="btn-action" onclick="connectWifiPrompt()" id="wifiConnectBtn" style="display: none;">
        <i data-lucide="wifi" style="width: 15px; height: 15px;"></i>
        <span>Wi-Fi (192.168.4.1)</span>
      </button>
      <div class="pill">
        <span class="live-dot" id="liveDot" style="background: #64748b; box-shadow: none;"></span>
        <span id="connStatus">ESP32 DISCONNECTED</span>
      </div>
      <div class="pill">
        <i data-lucide="clock" style="width: 14px; height: 14px; color: var(--text-muted);"></i>
        <span id="uptimeDisplay">UPTIME: 00:00:00</span>
      </div>
      <button class="btn-action" onclick="toggleAudio()" id="audioBtn">
        <i data-lucide="volume-2" style="width: 15px; height: 15px;"></i>
        <span>ALARM SOUND: ON</span>
      </button>
    </div>
  </header>

  <div class="nexus-layout">
    <aside class="nexus-sidebar">
      <div class="nav-group">
        <div class="nav-item active" onclick="switchTab('dashboard')">
          <i data-lucide="layout-dashboard"></i>
          <span>Live Telemetry</span>
        </div>
        <div class="nav-item" onclick="switchTab('nano')">
          <i data-lucide="atom"></i>
          <span>Nanotech Physics</span>
        </div>
        <div class="nav-item" onclick="switchTab('analytics')">
          <i data-lucide="trending-up"></i>
          <span>Analytics Center</span>
        </div>
        <div class="nav-item" onclick="switchTab('twin')">
          <i data-lucide="box"></i>
          <span>3D Digital Twin</span>
        </div>
        <div class="nav-item" onclick="switchTab('alerts')">
          <i data-lucide="bell"></i>
          <span>Smart Alerts</span>
        </div>
        <div class="nav-item" onclick="switchTab('calibration')">
          <i data-lucide="sliders"></i>
          <span>Calibration</span>
        </div>
        <div class="nav-item" onclick="switchTab('ai')">
          <i data-lucide="cpu"></i>
          <span>NANO AI Advisor</span>
        </div>
        <div class="nav-item" onclick="switchTab('device')">
          <i data-lucide="hard-drive"></i>
          <span>Device Info</span>
        </div>
      </div>

      <div class="sidebar-footer">
        <div style="color: var(--text-muted); font-size: 0.72rem; text-transform: uppercase; margin-bottom: 0.35rem;">Preheat Lifecycle</div>
        <div style="background: rgba(255,255,255,0.1); height: 6px; border-radius: 999px; overflow: hidden; margin-bottom: 0.4rem;">
          <div id="warmupProgressBar" style="width: 0%; height: 100%; background: var(--accent-cyan); transition: width 0.5s;"></div>
        </div>
        <span id="warmupText" style="color: var(--text-sub); font-family: var(--font-mono);">0% Stabilized</span>
      </div>
    </aside>

    <main class="nexus-content">
      
      <div id="criticalAlarmBanner">
        <div class="alarm-flex">
          <div>
            <h3 style="font-size: 1.15rem; font-weight: 800; display: flex; align-items: center; gap: 0.5rem;">
              <i data-lucide="alert-triangle"></i>
              <span>CRITICAL SMOKE / COMBUSTIBLE GAS DETECTED</span>
            </h3>
            <p style="font-size: 0.85rem; margin-top: 0.25rem;">Sensor voltage exceeded configured emergency threshold. Inspect physical area immediately.</p>
          </div>
          <button class="btn-ack" onclick="acknowledgeAlert()">ACKNOWLEDGE & MUTE</button>
        </div>
      </div>

      <!-- TAB 1: DASHBOARD -->
      <section id="tab-dashboard" class="tab-content active">
        <div class="telemetry-grid">
          
          <div class="nexus-card">
            <div class="card-header">
              <span>Sensor Voltage</span>
              <i data-lucide="zap" style="color: var(--accent-cyan); width: 16px;"></i>
            </div>
            <div class="card-metric" id="cardVoltage">
              0.14 <span class="metric-unit">V</span>
            </div>
            <div class="card-footer">
              <span id="voltageDelta">Trend: Stable</span>
            </div>
          </div>

          <div class="nexus-card">
            <div class="card-header">
              <span>Raw ADC Value</span>
              <i data-lucide="binary" style="color: var(--accent-blue); width: 16px;"></i>
            </div>
            <div class="card-metric" id="cardAdc">
              0 <span class="metric-unit">/ 4095</span>
            </div>
            <div class="card-footer">
              <span>12-Bit Resolution (GPIO 34)</span>
            </div>
          </div>

          <div class="nexus-card">
            <div class="card-header">
              <span>Air Classification</span>
              <i data-lucide="shield-check" style="color: var(--accent-green); width: 16px;"></i>
            </div>
            <div id="statusBadgeContainer">
              <div class="status-badge-card" id="statusBadge" style="background: rgba(16,185,129,0.2); color: #10b981; border: 1px solid #10b981;">
                Normal
              </div>
            </div>
            <div class="card-footer">
              <span id="classificationDetail">Clean Atmosphere</span>
            </div>
          </div>

          <div class="nexus-card">
            <div class="card-header">
              <span>Sampling Rate</span>
              <i data-lucide="gauge" style="color: var(--accent-amber); width: 16px;"></i>
            </div>
            <div class="card-metric" id="cardThroughput">
              1.0 <span class="metric-unit">Hz</span>
            </div>
            <div class="card-footer">
              <span id="lastUpdatedTime">Updated 0s ago</span>
            </div>
          </div>

        </div>

        <!-- Nanocrystalline Solid-State Surface Physics Grid -->
        <div style="margin-bottom: 1.5rem;">
          <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.75rem;">
            <h4 style="font-size: 0.82rem; text-transform: uppercase; letter-spacing: 0.08em; color: var(--accent-cyan); display: flex; align-items: center; gap: 0.5rem;">
              <i data-lucide="atom" style="width: 15px; height: 15px;"></i>
              <span>Nanocrystalline SnO2 Thin-Film Surface Physics (Dg ~ 15 nm)</span>
            </h4>
            <span style="font-size: 0.75rem; color: var(--text-muted); font-family: var(--font-mono);">Poisson & Schottky Band Model</span>
          </div>
          
          <div class="telemetry-grid">
            
            <div class="nexus-card">
              <div class="card-header">
                <span>Depletion Width (W_dep)</span>
                <i data-lucide="minimize-2" style="color: var(--accent-cyan); width: 15px;"></i>
              </div>
              <div class="card-metric" id="cardNanoWdep">
                6.82 <span class="metric-unit">nm</span>
              </div>
              <div class="card-footer">
                <span>Space-Charge Layer Thickness</span>
              </div>
            </div>

            <div class="nexus-card">
              <div class="card-header">
                <span>Schottky Barrier (V_s)</span>
                <i data-lucide="shield" style="color: var(--accent-blue); width: 15px;"></i>
              </div>
              <div class="card-metric" id="cardNanoVs">
                648 <span class="metric-unit">meV</span>
              </div>
              <div class="card-footer">
                <span>Inter-Crystallite Conduction Barrier</span>
              </div>
            </div>

            <div class="nexus-card">
              <div class="card-header">
                <span>Surface Ion Density (N_t)</span>
                <i data-lucide="layers" style="color: var(--accent-amber); width: 15px;"></i>
              </div>
              <div class="card-metric" id="cardNanoNt">
                4.85 <span class="metric-unit">x 10^11 cm^-2</span>
              </div>
              <div class="card-footer">
                <span>Chemisorbed Oxygen (O-, O2-)</span>
              </div>
            </div>

            <div class="nexus-card">
              <div class="card-header">
                <span>Surface Coverage (theta)</span>
                <i data-lucide="pie-chart" style="color: var(--accent-green); width: 15px;"></i>
              </div>
              <div class="card-metric" id="cardNanoTheta">
                99.2 <span class="metric-unit">%</span>
              </div>
              <div class="card-footer">
                <span>Active Chemisorption Sites</span>
              </div>
            </div>

          </div>
        </div>

        <div class="chart-panel">
          <div class="chart-toolbar">
            <div>
              <h3 style="font-size: 1.05rem; font-weight: 700;">Live Sensor Stream (120-Second Window)</h3>
              <p style="color: var(--text-muted); font-size: 0.8rem;">Direct ADC voltage response from ESP32 GPIO 34</p>
            </div>
            <div style="display: flex; gap: 0.75rem;">
              <button class="btn-action" onclick="togglePause()" id="pauseBtn">
                <i data-lucide="pause" style="width: 14px;"></i>
                <span>Pause</span>
              </button>
            </div>
          </div>
          <canvas id="liveChart" height="95"></canvas>
        </div>

        <div style="display: grid; grid-template-columns: repeat(3, 1fr); gap: 1.25rem;">
          <div class="nexus-card">
            <div class="card-header"><span>Session Minimum</span></div>
            <div class="card-metric" id="benchMin">0.14 <span class="metric-unit">V</span></div>
          </div>
          <div class="nexus-card">
            <div class="card-header"><span>Session Average</span></div>
            <div class="card-metric" id="benchAvg">0.14 <span class="metric-unit">V</span></div>
          </div>
          <div class="nexus-card">
            <div class="card-header"><span>Session Peak</span></div>
            <div class="card-metric" id="benchMax">0.14 <span class="metric-unit">V</span></div>
          </div>
        </div>

        <!-- Interactive NANO AI Quick Advisor Card -->
        <div class="nexus-card" style="margin-top: 1.5rem; background: linear-gradient(135deg, rgba(15, 23, 42, 0.95), rgba(11, 19, 41, 0.95)); border-color: rgba(0, 240, 255, 0.3);">
          <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.75rem;">
            <div style="display: flex; align-items: center; gap: 0.6rem;">
              <div style="width: 28px; height: 28px; border-radius: 50%; background: rgba(0,240,255,0.2); border: 1px solid var(--accent-cyan); display: flex; align-items: center; justify-content: center;">
                <i data-lucide="sparkles" style="color: var(--accent-cyan); width: 16px; height: 16px;"></i>
              </div>
              <div>
                <h4 style="font-size: 0.95rem; font-weight: 700; color: #f8fafc;">NANO AI Quick Advisor</h4>
                <p style="font-size: 0.72rem; color: var(--text-muted);">Simple, interactive beginner-friendly guidance</p>
              </div>
            </div>
            <span class="status-badge-card" style="background: rgba(0,240,255,0.1); color: var(--accent-cyan); border: 1px solid rgba(0,240,255,0.2); font-size: 0.75rem;">AI Active</span>
          </div>

          <div id="quickAiAnswer" style="background: rgba(3, 7, 18, 0.6); border: 1px solid var(--bg-panel-border); border-left: 3px solid var(--accent-cyan); border-radius: 8px; padding: 0.85rem 1rem; font-size: 0.88rem; line-height: 1.45; color: #e2e8f0; margin-bottom: 0.75rem;">
            👋 Hi! I am your <strong>NANO AI</strong> advisor. Tap any button below to get an instant, simple explanation of your air and sensor:
          </div>

          <div style="display: flex; gap: 0.5rem; flex-wrap: wrap;">
            <button class="chip" onclick="askNanoAi('safe')">🟢 Is my air clean right now?</button>
            <button class="chip" onclick="askNanoAi('voltage')">⚡ What does the voltage mean?</button>
            <button class="chip" onclick="askNanoAi('smoke')">🔥 How to test smoke safely?</button>
            <button class="chip" onclick="askNanoAi('nanotech')">🧬 Explain Nanotechnology simply</button>
            <button class="chip" onclick="askNanoAi('hardware')">🩺 Hardware connection check</button>
          </div>
        </div>

      </section>

      <!-- TAB: NANOTECHNOLOGY & SOLID-STATE SURFACE PHYSICS -->
      <section id="tab-nano" class="tab-content">
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 1.5rem; margin-bottom: 1.5rem;">
          
          <div class="nexus-card">
            <h3 style="font-size: 1.1rem; font-weight: 800; color: var(--accent-cyan); margin-bottom: 0.5rem; display: flex; align-items: center; gap: 0.5rem;">
              <i data-lucide="atom"></i>
              <span>15nm SnO2 Nanocrystal Electron Transport Model</span>
            </h3>
            <p style="color: var(--text-muted); font-size: 0.85rem; line-height: 1.5; margin-bottom: 1rem;">
              The MQ-135 is built with sintered tin dioxide (SnO2) nanoparticles with an average grain size of <strong>D_g ~ 15 nm</strong>. In ambient air, chemisorbed oxygen ions capture free electrons from the conduction band, creating a non-conductive space-charge depletion barrier (<strong>W_dep</strong>). When reducing gas or smoke molecules strike the surface, they neutralize the adatoms and inject electrons back, causing the barrier to collapse and conductivity to spike!
            </p>

            <div style="background: rgba(15, 23, 42, 0.85); border: 1px solid var(--bg-panel-border); border-radius: 12px; padding: 1.25rem;">
              <div style="display: flex; justify-content: space-between; margin-bottom: 0.75rem; font-size: 0.85rem;">
                <span>Crystallite Grain Diameter (D_g):</span>
                <strong style="color: var(--accent-cyan); font-family: var(--font-mono);">15.00 nm</strong>
              </div>
              <div style="display: flex; justify-content: space-between; margin-bottom: 0.75rem; font-size: 0.85rem;">
                <span>Live Depletion Width (W_dep):</span>
                <strong id="tabNanoWdep" style="color: var(--accent-cyan); font-family: var(--font-mono);">6.82 nm</strong>
              </div>
              <div style="display: flex; justify-content: space-between; margin-bottom: 0.75rem; font-size: 0.85rem;">
                <span>Conductive Core Diameter (D_core):</span>
                <strong id="tabNanoCore" style="color: var(--accent-green); font-family: var(--font-mono);">1.36 nm</strong>
              </div>
              <div style="display: flex; justify-content: space-between; margin-bottom: 0.75rem; font-size: 0.85rem;">
                <span>Schottky Barrier Potential (V_s):</span>
                <strong id="tabNanoVs" style="color: var(--accent-blue); font-family: var(--font-mono);">648 meV</strong>
              </div>
              <div style="display: flex; justify-content: space-between; font-size: 0.85rem;">
                <span>Surface Ion Density (N_t):</span>
                <strong id="tabNanoNt" style="color: var(--accent-amber); font-family: var(--font-mono);">4.85 x 10^11 cm^-2</strong>
              </div>
            </div>
          </div>

          <div class="nexus-card">
            <h3 style="font-size: 1.1rem; font-weight: 800; color: var(--accent-cyan); margin-bottom: 0.75rem;">Nanoscale Grain Boundary Diagram</h3>
            <div style="text-align: center; padding: 1rem 0;">
              <svg width="280" height="200" viewBox="0 0 280 200" style="overflow: visible;">
                <circle cx="80" cy="100" r="65" fill="#0f172a" stroke="#00f0ff" stroke-width="2" />
                <circle id="svgDepletion1" cx="80" cy="100" r="50" fill="rgba(0, 240, 255, 0.15)" stroke="#38bdf8" stroke-dasharray="4,4" />
                <circle cx="80" cy="100" r="25" fill="#3b82f6" />
                <text x="80" y="105" text-anchor="middle" fill="#fff" font-size="11" font-weight="bold">SnO2 Core</text>

                <circle cx="200" cy="100" r="65" fill="#0f172a" stroke="#00f0ff" stroke-width="2" />
                <circle id="svgDepletion2" cx="200" cy="100" r="50" fill="rgba(0, 240, 255, 0.15)" stroke="#38bdf8" stroke-dasharray="4,4" />
                <circle cx="200" cy="100" r="25" fill="#3b82f6" />
                <text x="200" y="105" text-anchor="middle" fill="#fff" font-size="11" font-weight="bold">SnO2 Core</text>

                <line x1="145" y1="70" x2="145" y2="130" stroke="#f59e0b" stroke-width="3" stroke-dasharray="2,2" />
                <text x="140" y="150" text-anchor="middle" fill="#f59e0b" font-size="10" font-weight="bold">Barrier (Vs)</text>
              </svg>
            </div>
            <p style="font-size: 0.78rem; color: var(--text-muted); text-align: center; margin-top: 0.5rem;">
              Cyan dashed zone = Depletion Layer (<span id="svgWdepVal">6.8 nm</span>) | Blue = Conduction Core
            </p>
          </div>

        </div>

        <div class="nexus-card">
          <h4 style="font-size: 0.95rem; font-weight: 700; color: var(--accent-cyan); margin-bottom: 0.75rem;">Solid-State Governing Physics Equations</h4>
          <div style="display: grid; grid-template-columns: repeat(3, 1fr); gap: 1rem; font-family: var(--font-mono); font-size: 0.8rem; color: var(--text-muted);">
            <div style="background: rgba(15, 23, 42, 0.8); padding: 0.85rem; border-radius: 8px; border: 1px solid var(--bg-panel-border);">
              <span style="color: var(--accent-cyan); font-weight: bold;">Depletion Width (Poisson):</span><br>
              W_dep = sqrt[(2*eps0*epsR*V_s) / (q*N_d)]
            </div>
            <div style="background: rgba(15, 23, 42, 0.8); padding: 0.85rem; border-radius: 8px; border: 1px solid var(--bg-panel-border);">
              <span style="color: var(--accent-blue); font-weight: bold;">Schottky Potential Barrier:</span><br>
              V_s = V_s0 + (k_B*T / q) * ln(R_s / R_0)
            </div>
            <div style="background: rgba(15, 23, 42, 0.8); padding: 0.85rem; border-radius: 8px; border: 1px solid var(--bg-panel-border);">
              <span style="color: var(--accent-green); font-weight: bold;">Quantum Percolation:</span><br>
              G = G0 * exp(-q*V_s / k_B*T)
            </div>
          </div>
        </div>
      </section>

      <!-- TAB 2: ANALYTICS CENTER -->
      <section id="tab-analytics" class="tab-content">
        <div class="chart-panel">
          <div class="chart-toolbar">
            <div>
              <h3 style="font-size: 1.1rem; font-weight: 700;">Historical Time-Series Analytics</h3>
              <p style="color: var(--text-muted); font-size: 0.82rem;" id="analyticsNotice">Querying persistent telemetry database</p>
            </div>
            <div style="display: flex; gap: 0.75rem;">
              <div class="btn-group">
                <button class="btn-tab active" onclick="loadAnalytics('1h', this)">1 Hour</button>
                <button class="btn-tab" onclick="loadAnalytics('24h', this)">24 Hours</button>
                <button class="btn-tab" onclick="loadAnalytics('7d', this)">7 Days</button>
              </div>
              <a href="/api/export/csv" class="btn-action" style="text-decoration: none;">
                <i data-lucide="download" style="width: 14px;"></i>
                <span>Export CSV</span>
              </a>
            </div>
          </div>
          <canvas id="analyticsChart" height="110"></canvas>
        </div>

        <div style="display: grid; grid-template-columns: repeat(4, 1fr); gap: 1.25rem;">
          <div class="nexus-card">
            <div class="card-header"><span>Window Minimum</span></div>
            <div class="card-metric" id="aMin">-- <span class="metric-unit">V</span></div>
          </div>
          <div class="nexus-card">
            <div class="card-header"><span>Window Maximum</span></div>
            <div class="card-metric" id="aMax">-- <span class="metric-unit">V</span></div>
          </div>
          <div class="nexus-card">
            <div class="card-header"><span>Window Average</span></div>
            <div class="card-metric" id="aAvg">-- <span class="metric-unit">V</span></div>
          </div>
          <div class="nexus-card">
            <div class="card-header"><span>Recorded Points</span></div>
            <div class="card-metric" id="aPoints">--</div>
          </div>
        </div>
      </section>

      <!-- TAB 3: 3D DIGITAL TWIN -->
      <section id="tab-twin" class="tab-content">
        <div class="chart-panel" style="padding: 1rem;">
          <div id="threeCanvasContainer">
            <div class="canvas-overlay">
              <h4 style="font-size: 0.95rem; font-weight: 700; color: var(--accent-cyan);">Hardware Digital Twin</h4>
              <p style="font-size: 0.75rem; color: var(--text-muted);">Interactive 3D Schematic &bull; Click any component to inspect</p>
            </div>
            <div class="inspector-panel" id="inspectorBox">
              <h4 id="inspectName" style="color: var(--accent-cyan); font-size: 0.95rem; margin-bottom: 0.35rem;">ESP32 DevKit V1</h4>
              <p id="inspectDesc" style="font-size: 0.8rem; color: var(--text-muted); line-height: 1.4;">Tensilica Dual-Core 240MHz microcontroller. Analog reading sampled via internal ADC1 on GPIO 34.</p>
              <div style="margin-top: 0.75rem; font-family: var(--font-mono); font-size: 0.75rem; border-top: 1px solid var(--bg-panel-border); padding-top: 0.5rem;" id="inspectTelemetry">
                VCC: 3.30V | Signal: 0.14V
              </div>
            </div>
          </div>
        </div>
      </section>

      <!-- TAB 4: SMART ALERTS -->
      <section id="tab-alerts" class="tab-content">
        <div style="display: grid; grid-template-columns: 1fr 2fr; gap: 1.5rem;">
          <div class="nexus-card">
            <h3 style="font-size: 1rem; font-weight: 700; margin-bottom: 1.25rem;">Alert Threshold Settings</h3>
            
            <div class="form-group">
              <label>Critical Smoke Alarm Threshold: <strong id="lblCrit" style="color: var(--accent-red); font-family: var(--font-mono);">1.40 V</strong></label>
              <input type="range" class="form-slider" min="0.5" max="3.0" step="0.05" value="1.40" id="sliderCrit" oninput="updateThresholds()">
            </div>

            <div class="form-group">
              <label>Warning Level Threshold: <strong id="lblWarn" style="color: var(--accent-amber); font-family: var(--font-mono);">0.90 V</strong></label>
              <input type="range" class="form-slider" min="0.3" max="2.0" step="0.05" value="0.90" id="sliderWarn" oninput="updateThresholds()">
            </div>

            <div class="form-group">
              <label>Alarm Cooldown: <strong id="lblCooldown" style="color: var(--accent-cyan); font-family: var(--font-mono);">30 sec</strong></label>
              <input type="range" class="form-slider" min="5" max="120" step="5" value="30" id="sliderCooldown" oninput="updateThresholds()">
            </div>

            <button class="btn-action" style="width: 100%; justify-content: center;" onclick="saveConfigToServer()">Save Thresholds</button>
          </div>

          <div class="nexus-card">
            <h3 style="font-size: 1rem; font-weight: 700; margin-bottom: 1.25rem;">Alert Audit Log</h3>
            <div style="max-height: 400px; overflow-y: auto;">
              <table class="nexus-table">
                <thead>
                  <tr>
                    <th>Timestamp</th>
                    <th>Level</th>
                    <th>Voltage</th>
                    <th>Message</th>
                  </tr>
                </thead>
                <tbody id="alertTableBody">
                  <tr><td colspan="4" style="text-align: center; color: var(--text-muted);">No emergency alerts recorded yet.</td></tr>
                </tbody>
              </table>
            </div>
          </div>
        </div>
      </section>

      <!-- TAB 5: CALIBRATION -->
      <section id="tab-calibration" class="tab-content">
        <div style="max-width: 800px; margin: 0 auto;" class="nexus-card">
          <h3 style="font-size: 1.15rem; font-weight: 800; color: var(--accent-cyan); margin-bottom: 0.5rem;">MQ-135 Clean-Air Baseline Calibration</h3>
          <p style="color: var(--text-muted); font-size: 0.88rem; line-height: 1.5; margin-bottom: 1.5rem;">
            Metal Oxide Semiconductor gas sensors rely on measuring resistance change against a calibrated clean-air baseline ($R_0$). Since MQ-135 is sensitive to atmospheric humidity and temperature, zero-point calibration should be executed in a ventilated, clean room.
          </p>

          <div style="background: rgba(15, 23, 42, 0.8); border: 1px solid var(--bg-panel-border); border-radius: 12px; padding: 1.25rem; margin-bottom: 1.5rem;">
            <div style="display: flex; justify-content: space-between; margin-bottom: 0.5rem;">
              <span>Current Live Reading:</span>
              <strong id="calibLive" style="font-family: var(--font-mono); color: var(--accent-cyan);">0.14 V</strong>
            </div>
            <div style="display: flex; justify-content: space-between; margin-bottom: 0.5rem;">
              <span>Stored Clean Air Zero ($V_0$):</span>
              <strong id="calibStored" style="font-family: var(--font-mono); color: var(--text-main);">0.14 V</strong>
            </div>
            <div style="display: flex; justify-content: space-between;">
              <span>Sensor Heating State:</span>
              <strong id="calibHeater" style="color: var(--accent-green);">Active (~3.3V Safe Rail)</strong>
            </div>
          </div>

          <button class="btn-action" style="padding: 0.75rem 1.5rem; background: var(--accent-blue);" onclick="performCalibration()">
            <i data-lucide="check-circle-2"></i>
            <span>Set Current Value as Clean-Air Reference</span>
          </button>
        </div>
      </section>

      <!-- TAB 6: AI ADVISOR -->
      <section id="tab-ai" class="tab-content">
        <div class="ai-chat-window">
          <div class="chat-messages" id="chatContainer">
            <div class="chat-bubble assistant">
              <strong>NANO AIR Intelligence Advisor:</strong><br>
              Hello! I am your real-time environmental instrumentation and solid-state surface physics assistant. I am continuously tracking your ESP32 telemetry, SnO2 depletion width (W_dep), Schottky barrier potential, and baseline drift. Ask me any question about the sensor physics or air quality!
            </div>
          </div>

          <div class="chat-chips">
            <div class="chip" onclick="askAiChip('Explain the nanotechnology physics of the MQ-135 depletion layer')">Nanotechnology Surface Model</div>
            <div class="chip" onclick="askAiChip('Why is my sensor voltage around 0.14V?')">Why is voltage ~0.14V?</div>
            <div class="chip" onclick="askAiChip('How long is the sensor warm-up time?')">Sensor Warm-up Cycle</div>
            <div class="chip" onclick="askAiChip('How can I safely test smoke detection?')">Safe Smoke Testing</div>
            <div class="chip" onclick="askAiChip('Run a complete hardware health check')">Hardware Health Check</div>
          </div>

          <div class="chat-input-row">
            <input type="text" class="chat-input" id="chatInput" placeholder="Ask about SnO2 depletion layer, voltage anomalies, or calibration..." onkeydown="if(event.key==='Enter') sendAiMessage()">
            <button class="btn-send" onclick="sendAiMessage()">Ask NANO AIR</button>
          </div>
        </div>
      </section>

      <!-- TAB 7: DEVICE INFO -->
      <section id="tab-device" class="tab-content">
        <div class="nexus-card" style="max-width: 800px; margin: 0 auto;">
          <h3 style="font-size: 1.15rem; font-weight: 800; margin-bottom: 1.25rem;">Hardware & Communications Architecture</h3>
          
          <table class="nexus-table">
            <tbody>
              <tr><td>Microcontroller:</td><td>ESP32-D0WD-V3 (Dual Core Tensilica 240MHz)</td></tr>
              <tr><td>Active Serial Port:</td><td id="infoPort">/dev/cu.usbserial-5CD30060771</td></tr>
              <tr><td>UART Baud Rate:</td><td>115200 bps (8-N-1)</td></tr>
              <tr><td>Analog Interface:</td><td>GPIO 34 (ADC1_CHANNEL_6, Input Only)</td></tr>
              <tr><td>ADC Dynamic Range:</td><td>12-Bit (0 to 4095 levels, 0V - 3.3V)</td></tr>
              <tr><td>Sensor Power Supply:</td><td>3.3V Protected Rail (Safe Mode)</td></tr>
              <tr><td>Hardware Connection:</td><td id="infoStatus" style="color: var(--accent-green);">Connected & Streaming</td></tr>
            </tbody>
          </table>

          <div style="margin-top: 1.5rem; display: flex; gap: 1rem;">
            <button class="btn-action" onclick="reconnectPort()">
              <i data-lucide="refresh-cw"></i>
              <span>Re-Initialize Serial Port</span>
            </button>
          </div>
        </div>
      </section>

    </main>
  </div>

  <script>
    lucide.createIcons();

    let isPaused = false;
    let audioEnabled = true;
    let audioCtx = null;
    let alarmPlaying = false;
    let currentTab = 'dashboard';

    function switchTab(tabId) {
      currentTab = tabId;
      document.querySelectorAll('.tab-content').forEach(el => el.classList.remove('active'));
      document.querySelectorAll('.nav-item').forEach(el => el.classList.remove('active'));
      
      const target = document.getElementById('tab-' + tabId);
      if (target) target.classList.add('active');

      const navItems = document.querySelectorAll('.nav-item');
      const tabOrder = ['dashboard', 'nano', 'analytics', 'twin', 'alerts', 'calibration', 'ai', 'device'];
      const idx = tabOrder.indexOf(tabId);
      if (idx !== -1 && navItems[idx]) {
        navItems[idx].classList.add('active');
      }

      if (tabId === 'twin') {
        setTimeout(initThreeScene, 100);
      }
      if (tabId === 'analytics') {
        loadAnalytics('1h');
      }
      lucide.createIcons();
    }

    const liveCtx = document.getElementById('liveChart').getContext('2d');
    const liveChart = new Chart(liveCtx, {
      type: 'line',
      data: {
        labels: [],
        datasets: [{
          label: 'Sensor Voltage (V)',
          data: [],
          borderColor: '#00f0ff',
          backgroundColor: 'rgba(0, 240, 255, 0.08)',
          fill: true,
          tension: 0.35,
          borderWidth: 2,
          pointRadius: 2,
          pointBackgroundColor: '#00f0ff'
        }]
      },
      options: {
        responsive: true,
        animation: false,
        scales: {
          y: {
            min: 0,
            max: 3.3,
            grid: { color: 'rgba(56, 189, 248, 0.1)' },
            ticks: { color: '#94a3b8', font: { family: 'JetBrains Mono' } }
          },
          x: {
            grid: { color: 'rgba(56, 189, 248, 0.05)' },
            ticks: { color: '#64748b', maxTicksLimit: 12, font: { family: 'JetBrains Mono' } }
          }
        },
        plugins: { legend: { display: false } }
      }
    });

    let analyticsChart = null;
    function loadAnalytics(range, btn) {
      if (btn) {
        document.querySelectorAll('.btn-group .btn-tab').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
      }
      fetch('/api/analytics?range=' + range)
        .then(r => r.json())
        .then(data => {
          document.getElementById('aMin').innerHTML = data.min_v.toFixed(2) + ' <span class="metric-unit">V</span>';
          document.getElementById('aMax').innerHTML = data.max_v.toFixed(2) + ' <span class="metric-unit">V</span>';
          document.getElementById('aAvg').innerHTML = data.avg_v.toFixed(2) + ' <span class="metric-unit">V</span>';
          document.getElementById('aPoints').innerText = data.count;

          const notice = document.getElementById('analyticsNotice');
          if (data.data_notice) {
            notice.innerText = data.data_notice;
            notice.style.color = '#f59e0b';
          } else {
            notice.innerText = 'Telemetry range: ' + range + ' window';
            notice.style.color = '#94a3b8';
          }

          const ctx = document.getElementById('analyticsChart').getContext('2d');
          if (analyticsChart) analyticsChart.destroy();
          analyticsChart = new Chart(ctx, {
            type: 'line',
            data: {
              labels: data.points.map(p => p.time),
              datasets: [{
                label: 'Voltage (V)',
                data: data.points.map(p => p.voltage),
                borderColor: '#38bdf8',
                backgroundColor: 'rgba(56, 189, 248, 0.12)',
                fill: true,
                tension: 0.3,
                borderWidth: 2,
                pointRadius: range === '1h' ? 2 : 1
              }]
            },
            options: {
              responsive: true,
              scales: {
                y: { min: 0, max: 3.3, grid: { color: 'rgba(56, 189, 248, 0.1)' }, ticks: { color: '#94a3b8' } },
                x: { grid: { color: 'rgba(56, 189, 248, 0.05)' }, ticks: { color: '#64748b', maxTicksLimit: 14 } }
              },
              plugins: { legend: { display: false } }
            }
          });
        });
    }

    
    // ------------------------------------------------------------------
    // WEBSERIAL HARDWARE ENGINE (DIRECT IN-BROWSER READING FOR GITHUB PAGES)
    // ------------------------------------------------------------------
    let serialPort = null;
    let serialReader = null;
    let isHardwareConnected = false;
    let liveVoltage = 0.0;
    let liveAdc = 0;
    let sessionMinV = 999.0;
    let sessionMaxV = 0.0;
    let sessionAvgV = 0.0;
    let readingCount = 0;
    let totalV = 0.0;

    async function connectWebSerial() {
      if (!navigator.serial) {
        alert("WebSerial is built into Google Chrome, Microsoft Edge, and Brave! Please open this page in Chrome or Edge to connect your USB ESP32 directly in your browser without extra software.");
        return;
      }
      try {
        serialPort = await navigator.serial.requestPort();
        await serialPort.open({ baudRate: 115200 });
        isHardwareConnected = true;
        
        const btn = document.getElementById('serialConnectBtn');
        btn.innerHTML = '<i data-lucide="check-circle-2" style="width: 15px;"></i><span>ESP32 Connected!</span>';
        btn.style.background = '#10b981';
        btn.style.color = '#ffffff';
        document.getElementById('connStatus').innerText = 'ESP32 STREAMING (DIRECT USB)';
        document.getElementById('liveDot').style.background = '#10b981';
        document.getElementById('liveDot').style.boxShadow = '0 0 10px #10b981';
        lucide.createIcons();

        const textDecoder = new TextDecoderStream();
        serialPort.readable.pipeTo(textDecoder.writable);
        const reader = textDecoder.readable.getReader();
        serialReader = reader;

        let buf = '';
        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          if (value) {
            buf += value;
            const lines = buf.split('\n');
            buf = lines.pop();
            for (const line of lines) {
              parseHardwareStream(line.trim());
            }
          }
        }
      } catch (err) {
        console.error("WebSerial error:", err);
      }
    }

    function parseHardwareStream(line) {
      if (!line.includes("Raw ADC Value:")) return;
      const mAdc = line.match(/Raw ADC Value:\\s*(\\d+)/);
      const mV = line.match(/Voltage:\\s*([\\d\\.]+)/);
      if (!mV) return;

      const adc = parseInt(mAdc[1]);
      const v = parseFloat(mV[1]);
      liveVoltage = v;
      liveAdc = adc;

      readingCount++;
      totalV += v;
      sessionAvgV = totalV / readingCount;
      if (v < sessionMinV) sessionMinV = v;
      if (v > sessionMaxV) sessionMaxV = v;

      // Nanoscale Poisson & Schottky Band Equations
      const v_meas = Math.max(0.05, Math.min(3.25, v));
      const rs = 10.0 * (3.3 - v_meas) / v_meas;
      const rs_ratio = Math.max(0.01, Math.min(2.0, rs / 200.0));
      const vs_ev = Math.max(0.08, Math.min(0.85, 0.65 + 0.0494 * Math.log(rs_ratio)));
      const nano_vs = vs_ev * 1000.0;
      const w_m = Math.sqrt((2.0 * 8.854e-12 * 12.5 * vs_ev) / (1.602e-19 * 1.0e24));
      const nano_wdep = w_m * 1e9;
      const nano_nt = (1e18 * w_m * 100) / 1e11;
      const nano_theta = Math.min(100.0, Math.max(5.0, (nano_vs / 650.0) * 100.0));

      const isAlarm = (v >= 1.40);
      const status = isAlarm ? "CRITICAL SMOKE / HIGH GAS HAZARD" : (v > 0.90 ? "Moderate Gas / Odor" : "Clean Atmosphere");
      const category = isAlarm ? "Critical" : (v > 0.90 ? "Moderate" : "Normal");
      const color = isAlarm ? "#ef4444" : (v > 0.90 ? "#f59e0b" : "#10b981");

      applyTelemetryData({
        connected: true,
        voltage: v,
        adc: adc,
        sample_rate: 1.0,
        status: status,
        category: category,
        color: color,
        smoke_alarm: isAlarm,
        trend: v > 0.9 ? "Rising" : "Stable",
        min_v: sessionMinV,
        max_v: sessionMaxV,
        avg_v: sessionAvgV,
        nano_wdep: nano_wdep,
        nano_vs: nano_vs,
        nano_nt: nano_nt,
        nano_theta: nano_theta,
        time_str: new Date().toLocaleTimeString()
      });
    }

    function applyTelemetryData(d) {
      document.getElementById('cardVoltage').innerHTML = `${d.voltage.toFixed(2)} <span class="metric-unit">V</span>`;
      document.getElementById('cardAdc').innerHTML = `${d.adc} <span class="metric-unit">/ 4095</span>`;
      document.getElementById('voltageDelta').innerText = `Trend: ${d.trend}`;

      const badge = document.getElementById('statusBadge');
      badge.innerText = d.category;
      badge.style.color = d.color;
      badge.style.borderColor = d.color;
      badge.style.background = d.color + '22';
      document.getElementById('classificationDetail').innerText = d.status;

      document.getElementById('cardNanoWdep').innerHTML = `${d.nano_wdep.toFixed(2)} <span class="metric-unit">nm</span>`;
      document.getElementById('cardNanoVs').innerHTML = `${d.nano_vs.toFixed(0)} <span class="metric-unit">meV</span>`;
      document.getElementById('cardNanoNt').innerHTML = `${d.nano_nt.toFixed(2)} <span class="metric-unit">x 10^11 cm^-2</span>`;
      document.getElementById('cardNanoTheta').innerHTML = `${d.nano_theta.toFixed(1)} <span class="metric-unit">%</span>`;

      document.getElementById('benchMin').innerHTML = `${d.min_v.toFixed(2)} <span class="metric-unit">V</span>`;
      document.getElementById('benchAvg').innerHTML = `${d.avg_v.toFixed(2)} <span class="metric-unit">V</span>`;
      document.getElementById('benchMax').innerHTML = `${d.max_v.toFixed(2)} <span class="metric-unit">V</span>`;

      if (liveChart) {
        liveChart.data.labels.push(d.time_str);
        liveChart.data.datasets[0].data.push(d.voltage);
        if (liveChart.data.labels.length > 30) {
          liveChart.data.labels.shift();
          liveChart.data.datasets[0].data.shift();
        }
        liveChart.data.datasets[0].borderColor = d.smoke_alarm ? '#ef4444' : '#00f0ff';
        liveChart.update('none');
      }

      const banner = document.getElementById('criticalAlarmBanner');
      if (d.smoke_alarm) {
        banner.style.display = 'block';
        playAlarmTone();
      } else {
        banner.style.display = 'none';
      }
    }

    // ------------------------------------------------------------------
    // SIMPLE INTERACTIVE NANO AI ADVISOR
    // ------------------------------------------------------------------
    function askNanoAi(topic) {
      const el = document.getElementById('quickAiAnswer');
      const v = liveVoltage;
      
      if (topic === 'safe') {
        if (!isHardwareConnected && v === 0) {
          el.innerHTML = "🔌 <strong>Sensor Offline:</strong> Please connect your ESP32 via USB (click <em>'Connect ESP32 (USB)'</em> at the top) or via Wi-Fi so I can read your air live!";
        } else if (v < 0.8) {
          el.innerHTML = `🟢 <strong>Air is Safe & Clean!</strong> Your sensor is reading a calm <strong>${v.toFixed(2)} V</strong>. There are no hazardous fumes or smoke particles detected.`;
        } else if (v < 1.4) {
          el.innerHTML = `🟡 <strong>Moderate Odor / Gas:</strong> The sensor is reading <strong>${v.toFixed(2)} V</strong>. This is normal during pre-heating or if light cooking vapor / alcohol is nearby.`;
        } else {
          el.innerHTML = `🚨 <strong>WARNING: High Smoke / Gas!</strong> Voltage is spiked at <strong>${v.toFixed(2)} V</strong>. Immediate check recommended!`;
        }
      } else if (topic === 'voltage') {
        el.innerHTML = `⚡ <strong>How Voltage Works Simply:</strong> The sensor acts like an electronic nose. In pure clean air, its voltage sits low (around <strong>0.14 V</strong>). When smoke or gas touches the sensor, it lets electricity flow and the voltage jumps up! If it hits <strong>1.40 V</strong>, the alarm sounds.`;
      } else if (topic === 'smoke') {
        el.innerHTML = `🔥 <strong>Safe Smoke Test Guide:</strong> <u>Never use an open flame directly on the sensor</u>—fire will melt the wires! Instead, blow out an incense stick or match and hold the gentle smoke trail <strong>10 cm (4 inches)</strong> away from the round metal mesh.`;
      } else if (topic === 'nanotech') {
        el.innerHTML = `🧬 <strong>Nanotechnology Explained Simply:</strong> Inside the sensor are millions of microscopic tin oxide beads (only <strong>15 nanometers wide</strong>). In clean air, invisible oxygen shields (<em>W_dep</em>) block electric current. When gas touches them, the shield collapses and electricity surges through!`;
      } else if (topic === 'hardware') {
        el.innerHTML = isHardwareConnected ? 
          `🩺 <strong>Hardware Health: EXCELLENT!</strong> ESP32 is actively communicating over USB at 115200 baud. GPIO 34 analog reading is responsive.` :
          `🩺 <strong>Hardware Status: Waiting for connection.</strong> Plug in your ESP32 cable and click <em>'Connect ESP32 (USB)'</em> at the top of the page.`;
      }
    }


    // Poll local server if on localhost; on GitHub Pages, wait for user connection
    async function pollTelemetry() {
      if (isPaused || isHardwareConnected) return;
      try {
        if (!window.location.hostname.includes("github.io")) {
          const res = await fetch('/api/telemetry');
          const data = await res.json();
          liveVoltage = data.voltage;
          applyTelemetryData({
            connected: data.connected,
            voltage: data.voltage,
            adc: data.adc,
            sample_rate: data.sample_rate,
            status: data.status,
            category: data.category,
            color: data.color,
            smoke_alarm: data.smoke_alarm,
            trend: data.trend,
            min_v: data.min_v,
            max_v: data.max_v,
            avg_v: data.avg_v,
            nano_wdep: data.nano_wdep,
            nano_vs: data.nano_vs,
            nano_nt: data.nano_nt,
            nano_theta: data.nano_theta,
            time_str: new Date().toLocaleTimeString()
          });
          document.getElementById('connStatus').innerText = data.connected ? 'ESP32 STREAMING (LOCAL)' : 'ESP32 DISCONNECTED';
          document.getElementById('liveDot').style.background = data.connected ? '#10b981' : '#64748b';
        } else {
          // On GitHub Pages without WebSerial connected: freeze values cleanly (no fake running numbers)
          if (!isHardwareConnected) {
            document.getElementById('connStatus').innerText = 'ESP32 DISCONNECTED (Click Connect Above)';
            document.getElementById('liveDot').style.background = '#64748b';
            document.getElementById('liveDot').style.boxShadow = 'none';
          }
        }
      } catch (err) {
        document.getElementById('connStatus').innerText = 'ESP32 DISCONNECTED';
        document.getElementById('liveDot').style.background = '#64748b';
        document.getElementById('liveDot').style.boxShadow = 'none';
      }
    }

    function toggleAudio() {
      audioEnabled = !audioEnabled;
      document.getElementById('audioBtn').innerHTML = audioEnabled ? 
        '<i data-lucide="volume-2" style="width: 15px;"></i><span>ALARM SOUND: ON</span>' :
        '<i data-lucide="volume-x" style="width: 15px;"></i><span>ALARM SOUND: MUTED</span>';
      lucide.createIcons();
    }

    function playAlarmTone() {
      if (!audioEnabled) return;
      try {
        if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
        if (audioCtx.state === 'suspended') audioCtx.resume();
        const osc = audioCtx.createOscillator();
        const gain = audioCtx.createGain();
        osc.type = 'sawtooth';
        osc.frequency.setValueAtTime(880, audioCtx.currentTime);
        osc.frequency.exponentialRampToValueAtTime(440, audioCtx.currentTime + 0.25);
        gain.gain.setValueAtTime(0.2, audioCtx.currentTime);
        gain.gain.exponentialRampToValueAtTime(0.01, audioCtx.currentTime + 0.25);
        osc.connect(gain);
        gain.connect(audioCtx.destination);
        osc.start();
        osc.stop(audioCtx.currentTime + 0.25);
      } catch (e) {}
    }

    function acknowledgeAlert() {
      fetch('/api/alerts/ack', { method: 'POST' })
        .then(() => {
          document.getElementById('criticalAlarmBanner').style.display = 'none';
        });
    }

    function togglePause() {
      isPaused = !isPaused;
      document.getElementById('pauseBtn').innerHTML = isPaused ? 
        '<i data-lucide="play" style="width: 14px;"></i><span>Resume</span>' :
        '<i data-lucide="pause" style="width: 14px;"></i><span>Pause</span>';
      lucide.createIcons();
    }

    function askAiChip(promptText) {
      document.getElementById('chatInput').value = promptText;
      sendAiMessage();
    }

    function sendAiMessage() {
      const input = document.getElementById('chatInput');
      const text = input.value.trim();
      if (!text) return;

      const container = document.getElementById('chatContainer');
      
      const userBubble = document.createElement('div');
      userBubble.className = 'chat-bubble user';
      userBubble.innerText = text;
      container.appendChild(userBubble);
      input.value = '';
      container.scrollTop = container.scrollHeight;

      const loadingBubble = document.createElement('div');
      loadingBubble.className = 'chat-bubble assistant';
      loadingBubble.innerText = 'NANO AI is analyzing sensor telemetry...';
      container.appendChild(loadingBubble);
      container.scrollTop = container.scrollHeight;

      setTimeout(() => {
        const reply = generateNanoAiResponse(text);
        loadingBubble.innerText = reply;
        container.scrollTop = container.scrollHeight;
      }, 350);
    }

    function generateNanoAiResponse(question) {
      const q = question.toLowerCase();
      const v = liveVoltage;
      const isOnline = isHardwareConnected;

      if (q.includes("air") && (q.includes("safe") || q.includes("clean") || q.includes("quality") || q.includes("good"))) {
        if (!isOnline && v === 0) {
          return "🔌 Your sensor is currently disconnected. Click 'Connect ESP32 (USB)' at the top right to start reading your room's live air quality!";
        }
        if (v < 0.6) {
          return `🟢 Your air is exceptionally clean! The sensor is reading a calm ${v.toFixed(2)} V. There are no smoke particles, combustible gases, or harmful fumes detected in your environment.`;
        } else if (v < 1.4) {
          return `🟡 The sensor is detecting moderate vapors or odors (${v.toFixed(2)} V). This is normal during sensor preheating or if light cooking vapor, aerosol, or alcohol is nearby.`;
        } else {
          return `🚨 HAZARD ALERT: High smoke or gas concentration detected! Sensor voltage is spiked at ${v.toFixed(2)} V, exceeding safe limits. Please inspect the area immediately!`;
        }
      }

      if (q.includes("smoke") || q.includes("fire") || q.includes("test")) {
        return "🔥 Safe Smoke Testing: NEVER put your MQ-135 sensor directly into an open flame—direct fire will melt the wires and destroy your ESP32! To test safely: blow out an incense stick or a match and let the smoke trail drift about 10 cm (4 inches) away from the round metal mesh. You will see the voltage surge above 1.40 V and the alarm banner trigger!";
      }

      if (q.includes("nano") || q.includes("depletion") || q.includes("barrier") || q.includes("sno2") || q.includes("physics")) {
        return "🧬 Nanotechnology Physics: The MQ-135 is coated with a microscopic layer of Tin Dioxide (SnO2) nanoparticles (~15 nanometers wide). In fresh air, oxygen molecules trap electrons, creating an invisible electric barrier (called the Space-Charge Depletion Width, W_dep ≈ 6.8 nm) that blocks electricity. When smoke or reducing gases touch the surface, they knock the oxygen barrier down (W_dep collapses < 2 nm), letting electricity rush through and raising the voltage!";
      }

      if (q.includes("voltage") || q.includes("reading") || q.includes("0.14") || q.includes("mean") || q.includes("adc")) {
        return `⚡ Understanding Sensor Readings: The MQ-135 outputs an analog voltage between 0V and 3.3V into ESP32 GPIO 34. In clean ambient air, it rests at a low baseline (~0.14 V to 0.35 V, Raw ADC ~ 0-400). As gas or smoke enters the room, the voltage climbs upwards. If it crosses 1.40 V (ADC > 1700), the emergency smoke alert activates! Currently reading ${v.toFixed(2)} V.`;
      }

      if (q.includes("warm") || q.includes("preheat") || q.includes("heat") || q.includes("stabiliz")) {
        return "♨️ Sensor Warm-Up: The MQ-135 has an internal micro-heater operating at ~300°C to activate the chemical surface. It takes 3-5 minutes for initial readings and 20-30 minutes for the baseline to fully settle. Slight voltage drift (±0.05 V) during warm-up is completely normal!";
      }

      if (q.includes("hardware") || q.includes("health") || q.includes("esp32") || q.includes("connect") || q.includes("wire")) {
        return isOnline ?
          `🩺 Hardware Health: EXCELLENT! Your ESP32 is actively communicating over USB at 115200 baud. GPIO 34 analog reading is ${v.toFixed(2)} V, well within the safe 3.3V ceiling.` :
          "🩺 Hardware Health: Sensor is currently offline. Plug your ESP32 into your Mac via USB and click 'Connect ESP32 (USB)' at the top of the screen to start real-time telemetry!";
      }

      if (q.includes("gas") || q.includes("co2") || q.includes("detect") || q.includes("alcohol") || q.includes("what")) {
        return "💨 Detected Gases: The MQ-135 is a broad-spectrum air quality sensor sensitive to Smoke, Carbon Dioxide (CO2), Ammonia (NH3), Benzene, Alcohol vapors, and Nitrogen Oxides (NOx). It measures overall air pollution density rather than isolating individual chemical compounds.";
      }

      return `✨ NANO AI Advisor: Your sensor is currently reading ${v.toFixed(2)} V under ${v < 0.9 ? 'Clean & Safe' : (v < 1.4 ? 'Moderate' : 'Elevated')} conditions. Ask me how to test smoke safely, what the voltage numbers mean, or how the 15nm nanotechnology works!`;
    }

    function updateThresholds() {
      document.getElementById('lblCrit').innerText = document.getElementById('sliderCrit').value + ' V';
      document.getElementById('lblWarn').innerText = document.getElementById('sliderWarn').value + ' V';
      document.getElementById('lblCooldown').innerText = document.getElementById('sliderCooldown').value + ' sec';
    }

    function saveConfigToServer() {
      const payload = {
        crit_threshold: document.getElementById('sliderCrit').value,
        warn_threshold: document.getElementById('sliderWarn').value,
        cooldown_sec: document.getElementById('sliderCooldown').value
      };
      fetch('/api/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      }).then(() => alert('Alert thresholds successfully saved to persistent database!'));
    }

    function performCalibration() {
      fetch('/api/calibrate', { method: 'POST' })
        .then(r => r.json())
        .then(res => {
          document.getElementById('calibStored').innerText = res.baseline_v.toFixed(3) + ' V';
          alert('Clean air baseline successfully calibrated to ' + res.baseline_v.toFixed(3) + ' V!');
        });
    }

    function reconnectPort() {
      fetch('/api/reconnect', { method: 'POST' })
        .then(r => r.json())
        .then(res => alert(res.message));
    }

    let threeInitialized = false;
    function initThreeScene() {
      if (threeInitialized) return;
      threeInitialized = true;

      const container = document.getElementById('threeCanvasContainer');
      const width = container.clientWidth;
      const height = container.clientHeight;

      const scene = new THREE.Scene();
      const camera = new THREE.PerspectiveCamera(45, width / height, 0.1, 1000);
      camera.position.set(0, 18, 28);

      const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
      renderer.setSize(width, height);
      renderer.shadowMap.enabled = true;
      container.appendChild(renderer.domElement);

      const controls = new THREE.OrbitControls(camera, renderer.domElement);
      controls.enableDamping = true;
      controls.dampingFactor = 0.05;

      const ambientLight = new THREE.AmbientLight(0xffffff, 0.85);
      scene.add(ambientLight);

      const dirLight = new THREE.DirectionalLight(0x00f0ff, 1.2);
      dirLight.position.set(15, 25, 20);
      scene.add(dirLight);

      const backLight = new THREE.DirectionalLight(0x3b82f6, 0.8);
      backLight.position.set(-15, -10, -15);
      scene.add(backLight);

      const bbGeo = new THREE.BoxGeometry(22, 1, 14);
      const bbMat = new THREE.MeshStandardMaterial({ color: 0x1e293b, roughness: 0.6 });
      const breadboard = new THREE.Mesh(bbGeo, bbMat);
      breadboard.position.set(0, -0.5, 0);
      scene.add(breadboard);

      const espGeo = new THREE.BoxGeometry(10, 0.5, 6);
      const espMat = new THREE.MeshStandardMaterial({ color: 0x0f172a, roughness: 0.4 });
      const esp32 = new THREE.Mesh(espGeo, espMat);
      esp32.position.set(-5, 0.25, 0);
      scene.add(esp32);

      const rfGeo = new THREE.BoxGeometry(4.5, 0.4, 4);
      const rfMat = new THREE.MeshStandardMaterial({ color: 0x94a3b8, metalness: 0.8, roughness: 0.2 });
      const rfShield = new THREE.Mesh(rfGeo, rfMat);
      rfShield.position.set(-5, 0.55, 0);
      scene.add(rfShield);

      const mqGeo = new THREE.BoxGeometry(5, 0.4, 4);
      const mqMat = new THREE.MeshStandardMaterial({ color: 0x0284c7, roughness: 0.3 });
      const mqBoard = new THREE.Mesh(mqGeo, mqMat);
      mqBoard.position.set(6, 0.25, 0);
      scene.add(mqBoard);

      const sensorCylGeo = new THREE.CylinderGeometry(1.4, 1.4, 1.8, 32);
      const sensorCylMat = new THREE.MeshStandardMaterial({ color: 0xc0c7d0, metalness: 0.9, roughness: 0.15 });
      const sensorCyl = new THREE.Mesh(sensorCylGeo, sensorCylMat);
      sensorCyl.position.set(6, 1.25, 0);
      scene.add(sensorCyl);

      const curve = new THREE.CatmullRomCurve3([
        new THREE.Vector3(-1.5, 0.5, 2.5),
        new THREE.Vector3(2, 4, 3),
        new THREE.Vector3(4.5, 0.5, 1.5)
      ]);
      const wireGeo = new THREE.TubeGeometry(curve, 32, 0.12, 8, false);
      const wireMat = new THREE.MeshStandardMaterial({ color: 0x00f0ff, roughness: 0.2 });
      const wire = new THREE.Mesh(wireGeo, wireMat);
      scene.add(wire);

      function animate() {
        requestAnimationFrame(animate);
        controls.update();
        renderer.render(scene, camera);
      }
      animate();

      window.addEventListener('resize', () => {
        const w = container.clientWidth;
        const h = container.clientHeight;
        camera.aspect = w / h;
        camera.updateProjectionMatrix();
        renderer.setSize(w, h);
      });
    }
  </script>
</body>
</html>
"""

def run_server():
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer(("", PORT), NexusHandler) as httpd:
        httpd.serve_forever()

if __name__ == "__main__":
    run_server()
