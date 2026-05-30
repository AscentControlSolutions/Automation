"""
DNVZombie Stats Logger — logs CPU, RAM, disk every minute to CSV.
Run as cron: * * * * * python3 /home/johndhuffman/projects/dashboard/zombie_logger.py
"""
import os
import csv
from datetime import datetime, timezone, timedelta
from pathlib import Path

ET = timezone(timedelta(hours=-4))
LOG_FILE = Path.home() / "logs" / "claude" / "zombie_stats.csv"


def log():
    # CPU
    with open("/proc/loadavg") as f:
        parts = f.read().split()
        load_1m = float(parts[0])

    cpu_count = os.cpu_count() or 1
    cpu_pct = round(load_1m / cpu_count * 100, 1)

    # RAM
    with open("/proc/meminfo") as f:
        mem = {}
        for line in f:
            p = line.split()
            if p[0] in ("MemTotal:", "MemAvailable:"):
                mem[p[0].rstrip(":")] = int(p[1])
    total = mem.get("MemTotal", 1)
    avail = mem.get("MemAvailable", 0)
    ram_pct = round((total - avail) / total * 100, 1)

    # Disk
    stat = os.statvfs("/")
    disk_pct = round((1 - stat.f_bavail / stat.f_blocks) * 100, 1)

    # Write
    new_file = not LOG_FILE.exists()
    with open(LOG_FILE, "a", newline="") as f:
        writer = csv.writer(f)
        if new_file:
            writer.writerow(["timestamp", "cpu_pct", "ram_pct", "disk_pct"])
        writer.writerow([datetime.now(ET).isoformat(), cpu_pct, ram_pct, disk_pct])


if __name__ == "__main__":
    log()
