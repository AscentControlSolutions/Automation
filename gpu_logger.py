"""
GPU Stats Logger + Lock Broker -- runs on rexharrison.
Logs nvidia-smi stats every 60 seconds, exposes HTTP API for dashboard,
and provides a centralized GPU lock to coordinate Ollama, WhisperX, and Hermes.

Endpoints:
  GET  /api/gpu/current           -- current GPU stats + service status
  GET  /api/gpu/history/24h       -- last 24h stats buffer
  GET  /api/gpu/history/1h        -- last 1h stats buffer
  GET  /api/gpu/history/csv       -- full CSV file
  GET  /api/gpu/lock/status       -- who holds the GPU lock
  POST /api/gpu/lock/acquire      -- acquire GPU lock (JSON: owner, priority, ttl)
  POST /api/gpu/lock/release      -- release GPU lock (JSON: owner)
  GET  /healthz                   -- health check

Priority levels:
  interactive (highest) -- Hermes, manual use. Preempts automated jobs.
  automated (default)   -- n8n workflows, transcription, loom.

Run: python gpu_logger.py
"""
import subprocess
import json
import time
import csv
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler
import threading

ET = timezone(timedelta(hours=-4))
LOG_DIR = Path("C:/gpu_logs") if os.name == "nt" else Path.home() / "logs" / "gpu"
LOG_DIR.mkdir(parents=True, exist_ok=True)
CSV_FILE = LOG_DIR / "gpu_stats.csv"
PORT = 8766

OLLAMA_URL = "http://localhost:11434"
MEETING_PROCESSOR_URL = "http://localhost:8765"

# Keep last 24h in memory for fast queries
stats_buffer = []
MAX_BUFFER = 1440  # 24 hours at 1/min

# -- GPU Lock Broker -------------------------------------------------------
PRIORITY_LEVELS = {"interactive": 0, "automated": 1}

_lock = threading.Lock()
_gpu_lock = {
    "held": False,
    "owner": None,
    "priority": None,
    "acquired_at": None,
    "ttl": None,
    "expires_at": None,
}


def _now():
    return datetime.now(ET)


def _lock_status():
    """Return current lock state, auto-releasing if TTL expired."""
    with _lock:
        if _gpu_lock["held"] and _gpu_lock["expires_at"]:
            if _now() > datetime.fromisoformat(_gpu_lock["expires_at"]):
                print(f"[Lock] TTL expired for {_gpu_lock['owner']} -- auto-releasing")
                _do_release(_gpu_lock["owner"])
        return dict(_gpu_lock)


def _do_release(owner):
    """Release the lock (caller must hold _lock)."""
    _gpu_lock["held"] = False
    prev_owner = _gpu_lock["owner"]
    _gpu_lock["owner"] = None
    _gpu_lock["priority"] = None
    _gpu_lock["acquired_at"] = None
    _gpu_lock["ttl"] = None
    _gpu_lock["expires_at"] = None
    print(f"[Lock] Released by {prev_owner or owner}")


def _do_teardown():
    """Centralized GPU teardown -- unload all models to free VRAM."""
    import requests as req

    # 1. Unload all Ollama models
    try:
        resp = req.get(f"{OLLAMA_URL}/api/ps", timeout=5)
        models = resp.json().get("models", [])
        for m in models:
            name = m.get("name", "")
            if name:
                print(f"[Lock] Unloading Ollama model: {name}")
                req.post(f"{OLLAMA_URL}/api/generate",
                         json={"model": name, "keep_alive": 0}, timeout=10)
        if models:
            print(f"[Lock] Unloaded {len(models)} Ollama model(s)")
    except Exception as e:
        print(f"[Lock] Ollama unload failed: {e}")

    # 2. Unload meeting-processor models (WhisperX + pyannote)
    try:
        resp = req.post(f"{MEETING_PROCESSOR_URL}/unload", timeout=10)
        if resp.status_code == 200:
            print(f"[Lock] Meeting-processor unloaded: {resp.json()}")
    except Exception as e:
        print(f"[Lock] Meeting-processor unload skipped: {e}")


def gpu_acquire(owner, priority="automated", ttl=1800):
    """Try to acquire the GPU lock. Returns (success, message)."""
    pri_level = PRIORITY_LEVELS.get(priority, 1)

    with _lock:
        # Check TTL expiry first
        if _gpu_lock["held"] and _gpu_lock["expires_at"]:
            if _now() > datetime.fromisoformat(_gpu_lock["expires_at"]):
                print(f"[Lock] TTL expired for {_gpu_lock['owner']} -- auto-releasing")
                _do_release(_gpu_lock["owner"])

        if not _gpu_lock["held"]:
            # Lock is free -- teardown old models, then grant
            pass  # teardown happens outside the lock below
        elif _gpu_lock["owner"] == owner:
            # Same owner re-acquiring -- extend TTL
            now = _now()
            _gpu_lock["ttl"] = ttl
            _gpu_lock["expires_at"] = (now + timedelta(seconds=ttl)).isoformat()
            return True, f"Lock extended for {owner} (ttl={ttl}s)"
        elif pri_level < PRIORITY_LEVELS.get(_gpu_lock["priority"], 1):
            # Higher priority preempts
            print(f"[Lock] {owner} (priority={priority}) preempts {_gpu_lock['owner']} (priority={_gpu_lock['priority']})")
            _do_release(_gpu_lock["owner"])
        else:
            # Lock is held by same or higher priority
            return False, f"GPU busy: held by {_gpu_lock['owner']} (priority={_gpu_lock['priority']}, since {_gpu_lock['acquired_at']})"

    # Teardown outside the lock (network calls are slow)
    _do_teardown()

    with _lock:
        # Double-check nobody grabbed it during teardown
        if _gpu_lock["held"] and _gpu_lock["owner"] != owner:
            return False, f"GPU claimed by {_gpu_lock['owner']} during teardown"

        now = _now()
        _gpu_lock["held"] = True
        _gpu_lock["owner"] = owner
        _gpu_lock["priority"] = priority
        _gpu_lock["acquired_at"] = now.isoformat()
        _gpu_lock["ttl"] = ttl
        _gpu_lock["expires_at"] = (now + timedelta(seconds=ttl)).isoformat()
        print(f"[Lock] Acquired by {owner} (priority={priority}, ttl={ttl}s)")
        return True, f"GPU acquired by {owner}"


def gpu_release(owner):
    """Release the GPU lock. Returns (success, message)."""
    with _lock:
        if not _gpu_lock["held"]:
            return True, "Lock was not held"
        if _gpu_lock["owner"] != owner:
            return False, f"Lock held by {_gpu_lock['owner']}, not {owner}"
        _do_release(owner)
        return True, f"Released by {owner}"


# -- GPU Stats -------------------------------------------------------------

def get_gpu_stats():
    """Query nvidia-smi for current GPU stats."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu,utilization.memory,memory.used,memory.total,temperature.gpu,power.draw,name",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode == 0:
            parts = [p.strip() for p in result.stdout.strip().split(",")]
            return {
                "timestamp": datetime.now(ET).isoformat(),
                "gpu_util": int(parts[0]),
                "mem_util": int(parts[1]),
                "mem_used_mb": int(parts[2]),
                "mem_total_mb": int(parts[3]),
                "temp_c": int(parts[4]),
                "power_w": float(parts[5]),
                "gpu_name": parts[6],
            }
    except Exception:
        pass
    return None


def get_ollama_status():
    """Check what Ollama is doing."""
    try:
        import requests
        resp = requests.get(f"{OLLAMA_URL}/api/ps", timeout=3)
        models = resp.json().get("models", [])
        return {
            "running": bool(models),
            "models": [{"name": m["name"], "vram_gb": round(m.get("size_vram", 0) / 1e9, 1)} for m in models],
        }
    except Exception:
        return {"running": False, "models": []}


def get_meeting_processor_status():
    """Check if meeting processor is running."""
    try:
        import requests
        resp = requests.get(f"{MEETING_PROCESSOR_URL}/healthz", timeout=3)
        return resp.json()
    except Exception:
        return {"status": "offline"}


def log_stats():
    """Log GPU stats to CSV every 60 seconds."""
    if not CSV_FILE.exists():
        with open(CSV_FILE, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["timestamp", "gpu_util", "mem_util", "mem_used_mb", "mem_total_mb", "temp_c", "power_w"])

    while True:
        stats = get_gpu_stats()
        if stats:
            stats_buffer.append(stats)
            if len(stats_buffer) > MAX_BUFFER:
                stats_buffer.pop(0)

            with open(CSV_FILE, "a", newline="") as f:
                writer = csv.writer(f)
                writer.writerow([
                    stats["timestamp"], stats["gpu_util"], stats["mem_util"],
                    stats["mem_used_mb"], stats["mem_total_mb"], stats["temp_c"], stats["power_w"],
                ])
        time.sleep(60)


# -- HTTP Server ------------------------------------------------------------

class DashboardHandler(BaseHTTPRequestHandler):
    """HTTP API for dashboard + GPU lock broker."""

    def do_GET(self):
        if self.path == "/api/gpu/current":
            stats = get_gpu_stats()
            ollama = get_ollama_status()
            processor = get_meeting_processor_status()
            lock = _lock_status()
            self._json_response({
                "gpu": stats,
                "ollama": ollama,
                "meeting_processor": processor,
                "lock": lock,
            })

        elif self.path == "/api/gpu/lock/status":
            self._json_response(_lock_status())

        elif self.path == "/api/gpu/history/24h":
            self._json_response(stats_buffer[-1440:])

        elif self.path == "/api/gpu/history/1h":
            self._json_response(stats_buffer[-60:])

        elif self.path.startswith("/api/gpu/history/csv"):
            if CSV_FILE.exists():
                self.send_response(200)
                self.send_header("Content-Type", "text/csv")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                with open(CSV_FILE, "rb") as f:
                    self.wfile.write(f.read())
            else:
                self._json_response({"error": "No data yet"})

        elif self.path == "/healthz":
            self._json_response({"status": "ok"})

        else:
            self._json_response({"error": "Not found"}, 404)

    def do_POST(self):
        if self.path == "/api/gpu/lock/acquire":
            body = self._read_body()
            owner = body.get("owner", "unknown")
            priority = body.get("priority", "automated")
            ttl = body.get("ttl", 1800)
            success, msg = gpu_acquire(owner, priority, ttl)
            code = 200 if success else 423
            self._json_response({"success": success, "message": msg, "lock": _lock_status()}, code)

        elif self.path == "/api/gpu/lock/release":
            body = self._read_body()
            owner = body.get("owner", "unknown")
            success, msg = gpu_release(owner)
            self._json_response({"success": success, "message": msg, "lock": _lock_status()})

        else:
            self._json_response({"error": "Not found"}, 404)

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        if length:
            return json.loads(self.rfile.read(length))
        return {}

    def _json_response(self, data, code=200):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def log_message(self, format, *args):
        pass  # Suppress request logs


if __name__ == "__main__":
    print(f"GPU Logger + Lock Broker starting on port {PORT}")
    print(f"CSV: {CSV_FILE}")

    log_thread = threading.Thread(target=log_stats, daemon=True)
    log_thread.start()

    server = HTTPServer(("0.0.0.0", PORT), DashboardHandler)
    print(f"API: http://0.0.0.0:{PORT}/api/gpu/current")
    print(f"Lock: http://0.0.0.0:{PORT}/api/gpu/lock/status")
    server.serve_forever()
