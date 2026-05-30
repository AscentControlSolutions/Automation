"""
GPU Stats Logger + Job Queue Broker v2 -- runs on rexharrison.
Logs nvidia-smi stats every 60 seconds, exposes HTTP API for dashboard,
and provides a centralized GPU job queue to coordinate Ollama, WhisperX, and Hermes.

Queue endpoints:
  POST /api/gpu/queue/submit      -- join queue (owner, priority, ttl)
  GET  /api/gpu/queue/my-turn     -- poll: is it my turn? (?owner=X)
  POST /api/gpu/queue/cancel      -- leave queue / release GPU (owner)
  GET  /api/gpu/queue/status      -- full queue state

Stats endpoints:
  GET  /api/gpu/current           -- current GPU stats + service status
  GET  /api/gpu/history/24h       -- last 24h stats buffer
  GET  /api/gpu/history/1h        -- last 1h stats buffer
  GET  /api/gpu/history/csv       -- full CSV file
  GET  /healthz                   -- health check

Priority levels:
  interactive (0) -- Hermes, manual use. Jumps to front of queue.
  automated (1)   -- n8n workflows, transcription, loom.

Key properties:
  - One entry per owner (dedup by owner name)
  - FIFO for automated, priority jump for interactive
  - Centralized teardown between jobs (unload Ollama + meeting-processor)
  - TTL auto-removes stale entries (current job and queued entries)
  - No preemption -- interactive waits for current job to finish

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
from urllib.parse import urlparse, parse_qs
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

# -- GPU Job Queue Broker v2 -----------------------------------------------
PRIORITY_LEVELS = {"interactive": 0, "automated": 1}

_lock = threading.Lock()

# Current job holding the GPU (or None)
_current_job = None  # {owner, priority, submitted_at, started_at, ttl, expires_at}

# Waiting queue -- ordered list, front = next to run
_queue = []  # [{owner, priority, submitted_at, ttl}]


def _now():
    return datetime.now(ET)


def _make_entry(owner, priority, ttl):
    now = _now()
    return {
        "owner": owner,
        "priority": priority,
        "submitted_at": now.isoformat(),
        "ttl": ttl,
        "expires_at": (now + timedelta(seconds=ttl)).isoformat(),
    }


def _is_expired(entry):
    if not entry or not entry.get("expires_at"):
        return False
    return _now() > datetime.fromisoformat(entry["expires_at"])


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
                print(f"[Queue] Unloading Ollama model: {name}")
                req.post(f"{OLLAMA_URL}/api/generate",
                         json={"model": name, "keep_alive": 0}, timeout=10)
        if models:
            print(f"[Queue] Unloaded {len(models)} Ollama model(s)")
    except Exception as e:
        print(f"[Queue] Ollama unload failed: {e}")

    # 2. Unload meeting-processor models (WhisperX + pyannote)
    try:
        resp = req.post(f"{MEETING_PROCESSOR_URL}/unload", timeout=10)
        if resp.status_code == 200:
            print(f"[Queue] Meeting-processor unloaded: {resp.json()}")
    except Exception as e:
        print(f"[Queue] Meeting-processor unload skipped: {e}")


def _promote_next():
    """Promote the next queued job to current. Caller must hold _lock.
    Returns the promoted entry or None. Teardown runs outside the lock."""
    global _current_job
    if _current_job is not None:
        return None
    # Purge expired queue entries
    _queue[:] = [e for e in _queue if not _is_expired(e)]
    if not _queue:
        return None
    entry = _queue.pop(0)
    now = _now()
    entry["started_at"] = now.isoformat()
    entry["expires_at"] = (now + timedelta(seconds=entry["ttl"])).isoformat()
    _current_job = entry
    print(f"[Queue] Promoted {entry['owner']} to current (priority={entry['priority']})")
    return entry


def _expire_current_if_needed():
    """Check TTL on current job, auto-cancel if expired. Caller must hold _lock."""
    global _current_job
    if _current_job and _is_expired(_current_job):
        print(f"[Queue] TTL expired for {_current_job['owner']} -- auto-canceling")
        _current_job = None
        return True
    return False


def queue_submit(owner, priority="automated", ttl=1800):
    """Submit a job to the GPU queue. Returns (status_code, response_dict).
    Deduplicates by owner -- if already queued or current, returns existing state."""
    global _current_job
    pri_level = PRIORITY_LEVELS.get(priority, 1)
    needs_teardown = False
    promoted = False

    with _lock:
        _expire_current_if_needed()

        # Already current? Extend TTL.
        if _current_job and _current_job["owner"] == owner:
            now = _now()
            _current_job["ttl"] = ttl
            _current_job["expires_at"] = (now + timedelta(seconds=ttl)).isoformat()
            return 200, {
                "status": "current",
                "message": f"{owner} already holds GPU (TTL extended)",
                "position": 0,
            }

        # Already in queue? Return position.
        for i, entry in enumerate(_queue):
            if entry["owner"] == owner:
                return 200, {
                    "status": "queued",
                    "message": f"{owner} already queued at position {i + 1}",
                    "position": i + 1,
                }

        # GPU is free -- become current immediately (no teardown; idle janitor handles stale models)
        if _current_job is None and len(_queue) == 0:
            entry = _make_entry(owner, priority, ttl)
            entry["started_at"] = entry["submitted_at"]
            _current_job = entry
            promoted = True
        else:
            # Add to queue
            entry = _make_entry(owner, priority, ttl)
            if pri_level == 0:  # interactive jumps to front
                _queue.insert(0, entry)
                pos = 1
            else:
                # Insert after any interactive entries, before other automated
                insert_idx = len(_queue)
                for i, e in enumerate(_queue):
                    if PRIORITY_LEVELS.get(e["priority"], 1) > pri_level:
                        insert_idx = i
                        break
                _queue.insert(insert_idx, entry)
                pos = insert_idx + 1
            return 200, {
                "status": "queued",
                "message": f"{owner} added to queue at position {pos}",
                "position": pos,
            }

    if promoted:
        return 200, {
            "status": "current",
            "message": f"{owner} acquired GPU (queue was empty)",
            "position": 0,
        }

    return 200, {"status": "queued", "message": f"{owner} queued"}


def queue_my_turn(owner):
    """Check if it's this owner's turn. Returns (is_your_turn, response_dict)."""
    with _lock:
        _expire_current_if_needed()

        # Check if current expired and we can promote
        if _current_job is None:
            # Try to promote -- but we need teardown first
            pass  # handled below

        if _current_job and _current_job["owner"] == owner:
            return True, {
                "your_turn": True,
                "position": 0,
                "message": f"{owner} holds GPU",
                "expires_at": _current_job["expires_at"],
            }

        # Check queue position
        for i, entry in enumerate(_queue):
            if entry["owner"] == owner:
                return False, {
                    "your_turn": False,
                    "position": i + 1,
                    "message": f"{owner} is at position {i + 1}",
                    "current_owner": _current_job["owner"] if _current_job else None,
                }

        return False, {
            "your_turn": False,
            "position": -1,
            "message": f"{owner} is not in queue -- call /submit first",
        }


def queue_cancel(owner):
    """Remove owner from queue or release GPU if current. Returns response_dict."""
    global _current_job
    needs_teardown = False
    promoted_owner = None
    result = None

    with _lock:
        # Cancel current job
        if _current_job and _current_job["owner"] == owner:
            prev_owner = _current_job["owner"]
            print(f"[Queue] {prev_owner} released GPU")
            _current_job = None
            # Promote next -- only teardown if switching to a different consumer
            promoted = _promote_next()
            if promoted:
                promoted_owner = promoted["owner"]
                if promoted_owner != prev_owner:
                    needs_teardown = True  # different consumer, clear VRAM
            # If queue is empty, skip teardown -- idle janitor handles it after 5 min
            result = (200, {
                "status": "released",
                "message": f"{owner} released GPU",
                "next": promoted_owner,
            })
        else:
            # Remove from queue
            for i, entry in enumerate(_queue):
                if entry["owner"] == owner:
                    _queue.pop(i)
                    print(f"[Queue] {owner} removed from queue (was position {i + 1})")
                    result = (200, {
                        "status": "removed",
                        "message": f"{owner} removed from queue",
                    })
                    break
            if result is None:
                result = (200, {
                    "status": "not_found",
                    "message": f"{owner} was not in queue",
                })

    # Teardown in background so HTTP response isn't blocked
    if needs_teardown:
        threading.Thread(target=_do_teardown, daemon=True).start()

    return result


def queue_status():
    """Full queue state snapshot."""
    with _lock:
        _expire_current_if_needed()
        # Also purge expired queue entries
        _queue[:] = [e for e in _queue if not _is_expired(e)]
        # Try to promote if current is empty
        if _current_job is None and _queue:
            pass  # promotion needs teardown, defer to next submit/my-turn

        return {
            "current": _current_job,
            "queue": list(_queue),
            "queue_length": len(_queue),
        }


# Background promoter -- checks for expired current jobs and promotes next
_last_job_ended = None  # timestamp when queue last became idle

def _queue_janitor():
    """Background thread that auto-expires stale jobs, promotes next,
    and runs idle cleanup if GPU sits unused for 5 minutes."""
    global _current_job, _last_job_ended
    IDLE_CLEANUP_SECS = 300  # 5 minutes

    while True:
        time.sleep(10)
        needs_teardown = False
        run_idle_cleanup = False

        with _lock:
            if _expire_current_if_needed():
                promoted = _promote_next()
                if promoted:
                    needs_teardown = True

            # Track when queue became idle
            if _current_job is None and len(_queue) == 0:
                if _last_job_ended is None:
                    _last_job_ended = _now()
                elif (_now() - _last_job_ended).total_seconds() >= IDLE_CLEANUP_SECS:
                    run_idle_cleanup = True
                    _last_job_ended = None  # reset so we don't spam teardowns
            else:
                _last_job_ended = None  # queue is active, reset idle timer

        if needs_teardown:
            _do_teardown()
        elif run_idle_cleanup:
            # Check if anything is actually loaded before tearing down
            import requests as req
            try:
                resp = req.get(f"{OLLAMA_URL}/api/ps", timeout=5)
                models = resp.json().get("models", [])
            except Exception:
                models = []
            if models:
                print(f"[Janitor] Idle cleanup -- {len(models)} Ollama model(s) still loaded")
                _do_teardown()
            else:
                print("[Janitor] Idle check -- GPU already clean")


# -- VRAM Per-Process ------------------------------------------------------

def _pid_to_name(pid):
    """Resolve PID to process name."""
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode == 0 and result.stdout.strip():
            name = result.stdout.strip().split(",")[0].strip('"')
            return name
    except Exception:
        pass
    return f"pid_{pid}"


def get_vram_processes():
    """Get top VRAM consumers via Windows GPU performance counters."""
    try:
        result = subprocess.run(
            ["powershell", "-Command",
             "Get-Counter '\\GPU Process Memory(*)\\Dedicated Usage' -ErrorAction SilentlyContinue "
             "| Select-Object -ExpandProperty CounterSamples "
             "| Where-Object { $_.CookedValue -gt 5000000 } "
             "| Sort-Object CookedValue -Descending "
             "| Select-Object -First 10 InstanceName, CookedValue "
             "| ForEach-Object { $_.InstanceName + '|' + [math]::Round($_.CookedValue/1MB) }"],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode != 0:
            return []

        processes = []
        for line in result.stdout.strip().split("\n"):
            line = line.strip()
            if not line or "|" not in line:
                continue
            instance, vram_mb = line.rsplit("|", 1)
            vram_mb = int(vram_mb)
            pid_match = instance.split("_")[1] if instance.startswith("pid_") else ""
            name = _pid_to_name(pid_match) if pid_match else instance
            processes.append({"name": name, "pid": pid_match, "vram_mb": vram_mb})
        return processes
    except Exception:
        return []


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
    """HTTP API for dashboard + GPU queue broker."""

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)

        if path == "/api/gpu/current":
            stats = get_gpu_stats()
            ollama = get_ollama_status()
            processor = get_meeting_processor_status()
            q_status = queue_status()
            vram_procs = get_vram_processes()
            self._json_response({
                "gpu": stats,
                "ollama": ollama,
                "meeting_processor": processor,
                "queue": q_status,
                "vram_processes": vram_procs,
            })

        elif path == "/api/gpu/queue/status":
            self._json_response(queue_status())

        elif path == "/api/gpu/queue/my-turn":
            owner = params.get("owner", [None])[0]
            if not owner:
                self._json_response({"error": "owner parameter required"}, 400)
                return
            is_turn, resp = queue_my_turn(owner)
            self._json_response(resp)

        elif path == "/api/gpu/history/24h":
            self._json_response(stats_buffer[-1440:])

        elif path == "/api/gpu/history/1h":
            self._json_response(stats_buffer[-60:])

        elif path.startswith("/api/gpu/history/csv"):
            if CSV_FILE.exists():
                self.send_response(200)
                self.send_header("Content-Type", "text/csv")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                with open(CSV_FILE, "rb") as f:
                    self.wfile.write(f.read())
            else:
                self._json_response({"error": "No data yet"})

        elif path == "/healthz":
            self._json_response({"status": "ok", "version": "2.0"})

        # Legacy endpoint -- redirect to queue status
        elif path == "/api/gpu/lock/status":
            self._json_response(queue_status())

        else:
            self._json_response({"error": "Not found"}, 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/gpu/queue/submit":
            body = self._read_body()
            owner = body.get("owner")
            if not owner:
                self._json_response({"error": "owner required"}, 400)
                return
            priority = body.get("priority", "automated")
            ttl = body.get("ttl", 1800)
            try:
                code, resp = queue_submit(owner, priority, ttl)
                self._json_response(resp, code)
            except Exception as e:
                import traceback
                traceback.print_exc()
                self._json_response({"error": str(e)}, 500)

        elif path == "/api/gpu/queue/cancel":
            body = self._read_body()
            owner = body.get("owner")
            if not owner:
                self._json_response({"error": "owner required"}, 400)
                return
            try:
                code, resp = queue_cancel(owner)
                self._json_response(resp, code)
            except Exception as e:
                import traceback
                traceback.print_exc()
                self._json_response({"error": str(e)}, 500)

        # Legacy endpoints -- map to queue equivalents
        elif path == "/api/gpu/lock/acquire":
            body = self._read_body()
            owner = body.get("owner", "unknown")
            priority = body.get("priority", "automated")
            ttl = body.get("ttl", 1800)
            code, resp = queue_submit(owner, priority, ttl)
            # Legacy callers expect {success, message, lock}
            is_current = resp.get("status") == "current"
            self._json_response({
                "success": is_current,
                "message": resp["message"],
                "lock": queue_status(),
            }, 200 if is_current else 423)

        elif path == "/api/gpu/lock/release":
            body = self._read_body()
            owner = body.get("owner", "unknown")
            code, resp = queue_cancel(owner)
            self._json_response({
                "success": True,
                "message": resp["message"],
                "lock": queue_status(),
            })

        else:
            self._json_response({"error": "Not found"}, 404)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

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
    print(f"GPU Logger + Queue Broker v2 starting on port {PORT}")
    print(f"CSV: {CSV_FILE}")

    log_thread = threading.Thread(target=log_stats, daemon=True)
    log_thread.start()

    janitor_thread = threading.Thread(target=_queue_janitor, daemon=True)
    janitor_thread.start()

    server = HTTPServer(("0.0.0.0", PORT), DashboardHandler)
    print(f"API: http://0.0.0.0:{PORT}/api/gpu/current")
    print(f"Queue: http://0.0.0.0:{PORT}/api/gpu/queue/status")
    server.serve_forever()
