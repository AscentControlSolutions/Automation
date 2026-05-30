"""
Ascent AI Dashboard — web app on dnvzombie showing GPU stats, job history, and queue status.

Run: python3 app.py
Open: http://localhost:8080
"""
import json
import requests
from datetime import datetime, timezone, timedelta
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler

ET = timezone(timedelta(hours=-4))

N8N_API = "https://n8n.ascentcontrolsolutions.com/api/v1"
N8N_KEY = "***REMOVED-SECRET-T46***"
GPU_LOGGER = "http://192.168.0.195:8766"
PORT = 8080

WORKFLOWS = {
    "MrqSMFeipspgWIX4": "Core Dispatcher",
    "ns6dxWR5EjFbpvGc": "Email Ingest",
    "5JkNNRZHaAKobHOG": "Historian Writer",
    "RMkMHoLHUtwVq4LS": "Meeting Ingest",
    "w5WM4HpGFquydh5M": "Meeting Upload",
    "bAsmM9dQ3ePKBqZb": "Meeting Status",
    "BU2x8S8EWIzIBF5Q": "GPU Transcription Forwarder",
    "x0rshtQ3YQWwjM7e": "Lookups Builder",
    "eDL7aDKfgs7ncYN2": "Contact Manager",
    "o7nJ43VQohIYdfLA": "Voice Memo Ingest",
    "ikjWRcKUcloTo2ov": "Calendar Ingest",
    "koXjHuf9AWT4dZKL": "Claudius Maximus",
    "556k5g6eBOuHTSUp": "Voice Clerk",
    "4L7XQrWB3ZpHdnKf": "Contact Manager Backup",
    "8IuSewpQFS4B8tf9": "Email Ingest Backup",
    "KGOdVi9Uo9zpQ5O2": "Meeting Ingest Backup",
    "LTaeOOoBAlr7vY3r": "Voice Memo Backup",
    "ZxcHVD6FGmxKRLgu": "Historian Writer Backup",
    "iIrN2Lsd5GqZXtF7": "Core Dispatcher Backup",
    "pQ8w7qsETsa1k8xK": "Lookups Builder Backup",
    "pnxvEEXTwypQR5iG": "Calendar Ingest Backup",
    "GtNQQ7AqQck9v4OG": "My workflow",
    "MCN3HLRM7EmSxrke": "My workflow 2",
    "754EM8wvpPtjYc2p": "2026.05.02",
    "87aFEOjY2c06nbLA": "2026.05.05",
    "ZlXB5tCaUUke0byr": "2026.05.05b",
    "U9FbVhZz6h9TGvIx": "2026.05.06",
}

HTML = """<!DOCTYPE html>
<html><head>
<title>Ascent AI Dashboard</title>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
* { margin: 0; padding: 0; box-sizing: border-box; }
body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, monospace; background: #0a0a0a; color: #e0e0e0; padding: 20px; }
h1 { color: #4fc3f7; margin-bottom: 20px; font-size: 24px; }
h2 { color: #81c784; margin: 20px 0 10px; font-size: 18px; border-bottom: 1px solid #333; padding-bottom: 5px; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 15px; margin-bottom: 20px; }
.card { background: #1a1a1a; border: 1px solid #333; border-radius: 8px; padding: 15px; }
.card h3 { color: #90caf9; font-size: 14px; margin-bottom: 10px; }
.metric { font-size: 32px; font-weight: bold; }
.metric.green { color: #4caf50; }
.metric.yellow { color: #ff9800; }
.metric.red { color: #f44336; }
.metric.blue { color: #2196f3; }
.sub { color: #888; font-size: 12px; margin-top: 5px; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th { text-align: left; color: #90caf9; padding: 8px 12px; border-bottom: 2px solid #333; }
td { padding: 6px 12px; border-bottom: 1px solid #222; }
tr:hover { background: #1a1a2a; }
.status-success { color: #4caf50; }
.status-error { color: #f44336; }
.status-running { color: #ff9800; }
.bar { height: 8px; background: #333; border-radius: 4px; overflow: hidden; margin-top: 5px; }
.bar-fill { height: 100%; border-radius: 4px; transition: width 0.5s; }
.bar-fill.green { background: #4caf50; }
.bar-fill.yellow { background: #ff9800; }
.bar-fill.red { background: #f44336; }
.chart { width: 100%; height: 80px; display: flex; align-items: end; gap: 1px; }
.chart-bar { flex: 1; background: #4fc3f7; min-width: 2px; border-radius: 1px 1px 0 0; }
.tag { display: inline-block; padding: 2px 8px; border-radius: 4px; font-size: 11px; margin-right: 4px; }
.tag-online { background: #1b5e20; color: #a5d6a7; }
.tag-offline { background: #b71c1c; color: #ef9a9a; }
.timestamp { color: #666; font-size: 11px; }
</style>
</head><body>
<div style="display:flex;align-items:center;gap:15px;margin-bottom:20px"><img src="/static/logo.png" style="height:50px" alt="Ascent"><h1 style="margin:0">AI Dashboard</h1><span id="clock" style="margin-left:auto;color:#666;font-size:14px"></span></div>
<div id="content">Loading...</div>
<script>
// Shared chart helpers (defined once, outside load)
const W = 700, H = 110, PAD = 20;
function drawTrend(values, color, ticks) {
    if (!values || values.length < 2) return '<div class="sub">No data yet</div>';
    const cW = W, cH = H + PAD;
    const points = values.map((v, i) => {
        const x = (i / (values.length - 1)) * cW;
        const y = H - (v / 100) * H;
        return x + ',' + y;
    }).join(' ');
    const area = '0,' + H + ' ' + points + ' ' + cW + ',' + H;
    let svg = '<svg width="' + cW + '" height="' + cH + '" style="display:block">';
    [20,50,80].forEach(pct => {
        const y = H - (pct / 100) * H;
        svg += '<line x1="0" y1="' + y + '" x2="' + cW + '" y2="' + y + '" stroke="#333" stroke-dasharray="4"/>';
        svg += '<text x="' + (cW - 3) + '" y="' + (y - 3) + '" text-anchor="end" fill="#555" font-size="9">' + pct + '%</text>';
    });
    svg += '<polygon points="' + area + '" fill="' + color + '" opacity="0.15"/>';
    svg += '<polyline points="' + points + '" fill="none" stroke="' + color + '" stroke-width="1.5"/>';
    if (ticks) {
        ticks.forEach(t => {
            const x = t.pos * cW;
            svg += '<line x1="' + x + '" y1="' + H + '" x2="' + x + '" y2="' + (H + 4) + '" stroke="#555"/>';
            svg += '<text x="' + x + '" y="' + (H + 14) + '" text-anchor="middle" fill="#666" font-size="9">' + t.label + '</text>';
        });
    }
    svg += '</svg>';
    return svg;
}
function make24hTicks() {
    const now = new Date(), ticks = [];
    for (let h = 0; h <= 24; h += 6) {
        const d = new Date(now - h * 3600000);
        ticks.push({ pos: 1 - h / 24, label: d.getHours() + ':00' });
    }
    return ticks;
}
function make30dTicks(timestamps) {
    const ticks = [];
    if (!timestamps || timestamps.length < 2) return ticks;
    const start = new Date(timestamps[0]), end = new Date(timestamps[timestamps.length - 1]);
    const totalMs = end - start;
    if (totalMs <= 0) return ticks;
    let d = new Date(start); d.setHours(0,0,0,0);
    while (d.getDay() !== 1) d.setDate(d.getDate() + 1);
    while (d <= end) {
        ticks.push({ pos: (d - start) / totalMs, label: (d.getMonth()+1) + '/' + d.getDate() });
        d.setDate(d.getDate() + 7);
    }
    return ticks;
}

const safeFetch = (url, type) => fetch(url).then(r => type === 'text' ? r.text() : r.json()).catch(() => null);

async function load() {
    // Fetch ALL data in parallel -- no sequential blocking
    const [gpu, hist24, csvText, breakdown, zombie, zombieHist, backlogs, jobs] = await Promise.all([
        safeFetch('GPU_LOGGER_URL/api/gpu/current', 'json'),
        safeFetch('GPU_LOGGER_URL/api/gpu/history/24h', 'json'),
        safeFetch('GPU_LOGGER_URL/api/gpu/history/csv', 'text'),
        safeFetch('/api/time_breakdown', 'json'),
        safeFetch('/api/dnvzombie', 'json'),
        safeFetch('/api/dnvzombie/history', 'json'),
        safeFetch('/api/backlogs', 'json'),
        safeFetch('/api/jobs', 'json'),
    ]);

    // Now render everything synchronously -- no awaits, no flicker
    let html = '';

    // GPU Stats
    if (gpu) {
        const g = gpu.gpu || {};
        const utilClass = g.gpu_util > 80 ? 'red' : g.gpu_util > 40 ? 'yellow' : 'green';
        html += '<h2>GPU — ' + (g.gpu_name || 'Unknown') + '</h2>';
        html += '<div class="grid">';
        html += '<div class="card"><h3>GPU Now</h3><div class="metric ' + utilClass + '">' + (g.gpu_util || 0) + '%</div><div class="sub">VRAM: ' + ((g.mem_used_mb || 0) / 1024).toFixed(1) + ' / ' + ((g.mem_total_mb || 0) / 1024).toFixed(1) + ' GB | Temp: ' + (g.temp_c || 0) + '°C | Power: ' + (g.power_w || 0).toFixed(0) + 'W</div></div>';

        const o = gpu.ollama || {};
        html += '<div class="card"><h3>Ollama</h3>';
        if (o.running && o.models && o.models.length) {
            html += '<span class="tag tag-online">ONLINE</span>';
            o.models.forEach(m => { html += '<div class="sub">' + m.name + ' (' + m.vram_gb + 'GB VRAM)</div>'; });
        } else { html += '<span class="tag tag-offline">OFFLINE</span>'; }
        html += '</div>';

        const mp = gpu.meeting_processor || {};
        html += '<div class="card"><h3>Meeting Processor</h3>';
        html += mp.status === 'ok' ? '<span class="tag tag-online">ONLINE</span><div class="sub">' + (mp.device || '') + '</div>' : '<span class="tag tag-offline">OFFLINE</span>';
        html += '</div>';

        // Current Task -- show running n8n executions
        html += '<div class="card"><h3>Current Task</h3>';
        const running = jobs ? jobs.filter(j => j.status === 'running') : [];
        if (running.length > 0) {
            running.forEach(j => {
                html += '<span class="tag tag-online">' + j.workflow + '</span>';
                html += '<div class="sub">Started: ' + j.time + (j.duration ? ' (' + j.duration + ')' : '') + '</div>';
            });
        } else {
            html += '<span class="tag" style="background:#333;color:#888">IDLE</span>';
        }
        html += '</div>';

        const q = gpu.queue || {};
        html += '<div class="card"><h3>GPU Queue</h3>';
        if (q.current) {
            html += '<span class="tag tag-online">' + q.current.owner.toUpperCase() + '</span>';
            html += '<div class="sub">Priority: ' + q.current.priority + ' | Since: ' + (q.current.started_at || '').slice(11, 19) + '</div>';
        } else { html += '<span class="tag" style="background:#333;color:#888">FREE</span>'; }
        if (q.queue_length > 0) { html += '<div class="sub" style="margin-top:5px">Waiting: ' + q.queue.map(e => e.owner).join(', ') + '</div>'; }
        html += '</div></div>';

        const vp = gpu.vram_processes || [];
        if (vp.length > 0) {
            html += '<div class="card" style="margin-bottom:15px"><h3>VRAM by Process</h3><table><tr><th>Process</th><th style="text-align:right">VRAM</th></tr>';
            vp.forEach(p => {
                const gb = (p.vram_mb / 1024).toFixed(1);
                const color = p.vram_mb > 2048 ? '#f44336' : p.vram_mb > 512 ? '#ff9800' : '#888';
                html += '<tr><td>' + p.name + ' <span style="color:#555;font-size:11px">(PID ' + p.pid + ')</span></td><td style="text-align:right;color:' + color + '">' + gb + ' GB</td></tr>';
            });
            html += '</table></div>';
        }

        // GPU trends
        html += '<div class="grid">';
        if (hist24 && hist24.length > 0) {
            const vals = hist24.map(h => h.gpu_util || 0);
            const avg = (vals.reduce((s,v) => s+v, 0) / vals.length).toFixed(0);
            html += '<div class="card" style="grid-column:span 2"><h3>GPU Utilization — Last 24 Hours (avg ' + avg + '%)</h3>' + drawTrend(vals, '#4fc3f7', make24hTicks()) + '</div>';
        }
        if (csvText) {
            const lines = csvText.trim().split('\\n').slice(1);
            if (lines.length > 60) {
                const step = Math.max(1, Math.floor(lines.length / 720));
                const vals = [], timestamps = [];
                for (let i = 0; i < lines.length; i += step) {
                    const cols = lines[i].split(',');
                    vals.push(parseInt(cols[1]) || 0);
                    timestamps.push(cols[0]);
                }
                const avg = (vals.reduce((s,v) => s+v, 0) / vals.length).toFixed(0);
                html += '<div class="card" style="grid-column:span 2"><h3>GPU Utilization — Last 30 Days (avg ' + avg + '%)</h3>' + drawTrend(vals, '#81c784', make30dTicks(timestamps)) + '</div>';
            }
        }
        html += '</div>';
    } else {
        html += '<div class="card"><h3>GPU</h3><span class="tag tag-offline">UNREACHABLE</span></div>';
    }

    // Workflow Time Breakdown
    if (breakdown) {
        const total = breakdown.reduce((s, b) => s + b.seconds, 0);
        const colors = ['#4fc3f7','#81c784','#ff9800','#f44336','#ce93d8','#4db6ac','#ffb74d','#90a4ae','#e57373','#64b5f6','#aed581','#ffd54f'];
        if (total > 0) {
            html += '<h2>GPU Time by Workflow — Last 24h</h2>';
            html += '<div class="grid"><div class="card" style="grid-column: span 2">';
            html += '<div style="display:flex;align-items:center;gap:30px"><svg width="200" height="200" viewBox="-1 -1 2 2" style="transform:rotate(-90deg);flex-shrink:0">';
            let cumulative = 0;
            breakdown.forEach((b, i) => {
                if (b.seconds <= 0) return;
                const pct = b.seconds / total;
                const startX = Math.cos(2 * Math.PI * cumulative);
                const startY = Math.sin(2 * Math.PI * cumulative);
                cumulative += pct;
                const endX = Math.cos(2 * Math.PI * cumulative);
                const endY = Math.sin(2 * Math.PI * cumulative);
                const largeArc = pct > 0.5 ? 1 : 0;
                html += '<path d="M ' + startX + ' ' + startY + ' A 1 1 0 ' + largeArc + ' 1 ' + endX + ' ' + endY + ' L 0 0" fill="' + colors[i % colors.length] + '"/>';
            });
            html += '</svg><div>';
            breakdown.forEach((b, i) => {
                if (b.seconds <= 0) return;
                const pct = (b.seconds / total * 100).toFixed(1);
                const mins = (b.seconds / 60).toFixed(0);
                html += '<div style="margin:3px 0;font-size:12px"><span style="display:inline-block;width:12px;height:12px;background:' + colors[i % colors.length] + ';border-radius:2px;margin-right:6px;vertical-align:middle"></span>' + b.workflow + ': ' + mins + 'm (' + pct + '%)</div>';
            });
            html += '</div></div></div></div>';
        }
    }

    // DNVZombie Health
    html += '<h2>DNVZombie (Brain)</h2>';
    if (zombie) {
        const cpuClass = zombie.cpu_pct > 80 ? 'red' : zombie.cpu_pct > 40 ? 'yellow' : 'green';
        const ramClass = zombie.ram_pct > 80 ? 'red' : zombie.ram_pct > 60 ? 'yellow' : 'green';
        const diskClass = zombie.disk_pct > 80 ? 'red' : zombie.disk_pct > 60 ? 'yellow' : 'green';
        html += '<div class="grid">';
        html += '<div class="card"><h3>CPU Load</h3><div class="metric ' + cpuClass + '">' + zombie.cpu_pct + '%</div><div class="bar"><div class="bar-fill ' + cpuClass + '" style="width:' + zombie.cpu_pct + '%"></div></div><div class="sub">' + zombie.cpu_load_1m + ' / ' + zombie.cpu_load_5m + ' / ' + zombie.cpu_load_15m + ' (1m/5m/15m) — ' + zombie.cpu_count + ' cores</div></div>';
        html += '<div class="card"><h3>RAM</h3><div class="metric ' + ramClass + '">' + zombie.ram_used_gb + ' / ' + zombie.ram_total_gb + ' GB</div><div class="bar"><div class="bar-fill ' + ramClass + '" style="width:' + zombie.ram_pct + '%"></div></div></div>';
        html += '<div class="card"><h3>Disk</h3><div class="metric ' + diskClass + '">' + zombie.disk_used_gb + ' / ' + zombie.disk_total_gb + ' GB</div><div class="bar"><div class="bar-fill ' + diskClass + '" style="width:' + zombie.disk_pct + '%"></div></div></div>';
        html += '<div class="card"><h3>Uptime</h3><div class="metric green">' + zombie.uptime + '</div></div>';
        html += '</div>';

        if (zombieHist) {
            const allData = zombieHist.data || [];
            if (allData.length > 0) {
                const d24 = allData.slice(-1440);
                const cpu24 = d24.map(d => d.cpu_pct), ram24 = d24.map(d => d.ram_pct);
                const ticks24 = make24hTicks();
                const cpuAvg24 = (cpu24.reduce((s,v) => s+v, 0) / cpu24.length).toFixed(0);
                const ramAvg24 = (ram24.reduce((s,v) => s+v, 0) / ram24.length).toFixed(0);

                let cpu30, ram30, ticks30, cpuAvg30, ramAvg30;
                if (allData.length > 1440) {
                    const step = Math.max(1, Math.floor(allData.length / 720));
                    cpu30 = []; ram30 = []; const ts30 = [];
                    for (let i = 0; i < allData.length; i += step) {
                        cpu30.push(allData[i].cpu_pct); ram30.push(allData[i].ram_pct); ts30.push(allData[i].timestamp);
                    }
                    ticks30 = make30dTicks(ts30);
                    cpuAvg30 = (cpu30.reduce((s,v) => s+v, 0) / cpu30.length).toFixed(0);
                    ramAvg30 = (ram30.reduce((s,v) => s+v, 0) / ram30.length).toFixed(0);
                }
                html += '<div style="display:grid;grid-template-columns:1fr 1fr;gap:1rem">';
                html += '<div class="card"><h3>CPU — Last 24 Hours (avg ' + cpuAvg24 + '%)</h3>' + drawTrend(cpu24, '#ff9800', ticks24) + '</div>';
                if (cpu30) { html += '<div class="card"><h3>CPU — Last 30 Days (avg ' + cpuAvg30 + '%)</h3>' + drawTrend(cpu30, '#ff9800', ticks30) + '</div>'; }
                html += '</div>';
                html += '<div style="display:grid;grid-template-columns:1fr 1fr;gap:1rem">';
                html += '<div class="card"><h3>RAM — Last 24 Hours (avg ' + ramAvg24 + '%)</h3>' + drawTrend(ram24, '#ce93d8', ticks24) + '</div>';
                if (ram30) { html += '<div class="card"><h3>RAM — Last 30 Days (avg ' + ramAvg30 + '%)</h3>' + drawTrend(ram30, '#ce93d8', ticks30) + '</div>'; }
                html += '</div>';
            }
        }
    } else { html += '<div class="card"><span class="tag tag-offline">ERROR</span></div>'; }

    // Backlogs
    if (backlogs) {
        html += '<h2>Backlogs</h2><div class="grid">';
        html += '<div class="card"><h3>Emails Pending</h3><div class="metric ' + (backlogs.emails_pending > 10 ? 'yellow' : backlogs.emails_pending > 0 ? 'blue' : 'green') + '">' + backlogs.emails_pending + '</div><div class="sub">Unprocessed threads</div></div>';
        html += '<div class="card"><h3>Recordings Pending</h3><div class="metric ' + (backlogs.recordings_pending > 5 ? 'yellow' : backlogs.recordings_pending > 0 ? 'blue' : 'green') + '">' + backlogs.recordings_pending + '</div><div class="sub">Staged for transcription</div></div>';
        html += '<div class="card"><h3>Meeting Sanitization</h3><div class="metric blue">' + backlogs.meetings_sanitized + ' / ' + backlogs.meetings_total + '</div><div class="sub">' + backlogs.meetings_remaining + ' remaining</div></div>';
        html += '<div class="card"><h3>Loom Topics</h3><div class="metric green">' + backlogs.topics_with_narratives + ' / ' + backlogs.topics_active + '</div><div class="sub">Active topics with narratives</div></div>';
        html += '<div class="card"><h3>Historian Entries</h3><div class="metric blue">' + backlogs.entries_assigned + ' / ' + backlogs.entries_total + '</div><div class="sub">' + backlogs.entries_orphaned + ' orphaned</div></div>';
        html += '</div>';
    }

    // n8n Job History
    html += '<h2>Recent AI Jobs</h2>';
    html += '<table><tr><th>Time</th><th>Workflow</th><th>Status</th><th>Duration</th></tr>';
    if (jobs) {
        jobs.filter(j => j.workflow !== 'Meeting Status').forEach(j => {
            const statusClass = j.status === 'success' ? 'status-success' : j.status === 'error' ? 'status-error' : 'status-running';
            html += '<tr><td class="timestamp">' + j.time + '</td><td>' + j.workflow + '</td><td class="' + statusClass + '">' + j.status + '</td><td>' + j.duration + '</td></tr>';
        });
    } else { html += '<tr><td colspan="4">Failed to load</td></tr>'; }
    html += '</table>';

    document.getElementById('content').innerHTML = html;
    lastUpdate = new Date();
    tickClock();
}
let lastUpdate = null;
function tickClock() {
    const el = document.getElementById('clock');
    const now = new Date();
    const time = now.toLocaleTimeString('en-US', {hour:'numeric',minute:'2-digit',second:'2-digit'});
    if (lastUpdate) {
        const ago = Math.round((now - lastUpdate) / 1000);
        el.textContent = time + (ago > 1 ? ' (' + ago + 's ago)' : '');
    } else {
        el.textContent = time;
    }
}
load();
setInterval(load, 15000);
setInterval(tickClock, 1000);
</script>
</body></html>""".replace("GPU_LOGGER_URL", GPU_LOGGER)


class DashboardHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/" or self.path == "/index.html":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(HTML.encode())

        elif self.path == "/api/jobs":
            jobs = self._get_jobs()
            self._json(jobs)

        elif self.path == "/api/dnvzombie":
            stats = self._get_dnvzombie_stats()
            self._json(stats)

        elif self.path.startswith("/api/dnvzombie/history"):
            history = self._get_dnvzombie_history()
            self._json(history)

        elif self.path.startswith("/static/"):
            # Serve static files
            filepath = Path(__file__).parent / self.path.lstrip("/")
            if filepath.exists():
                self.send_response(200)
                ct = "image/png" if filepath.suffix == ".png" else "image/svg+xml" if filepath.suffix == ".svg" else "application/octet-stream"
                self.send_header("Content-Type", ct)
                self.send_header("Cache-Control", "max-age=86400")
                self.end_headers()
                self.wfile.write(filepath.read_bytes())
            else:
                self.send_response(404)
                self.end_headers()

        elif self.path == "/api/time_breakdown":
            breakdown = self._get_time_breakdown()
            self._json(breakdown)

        elif self.path == "/api/backlogs":
            backlogs = self._get_backlogs()
            self._json(backlogs)

        else:
            self.send_response(404)
            self.end_headers()

    def _get_jobs(self):
        """Fetch recent n8n executions across all workflows."""
        jobs = []
        try:
            resp = requests.get(
                f"{N8N_API}/executions?limit=30",
                headers={"X-N8N-API-KEY": N8N_KEY},
                timeout=10,
            )
            for e in resp.json().get("data", []):
                wf_id = e.get("workflowId", "")
                wf_name = WORKFLOWS.get(wf_id, wf_id[:12])
                # Convert UTC to Eastern
                from datetime import datetime as dt
                s = dt.fromisoformat(e.get("startedAt", "").replace("Z", "+00:00"))
                s_et = s.astimezone(ET)
                started = s_et.strftime("%Y-%m-%d %H:%M:%S")
                duration = ""
                if e.get("stoppedAt"):
                    f = dt.fromisoformat(e["stoppedAt"].replace("Z", "+00:00"))
                    secs = (f - s).total_seconds()
                    if secs < 60:
                        duration = f"{secs:.0f}s"
                    else:
                        duration = f"{secs/60:.1f}m"
                jobs.append({
                    "time": started,
                    "workflow": wf_name,
                    "status": e.get("status", "?"),
                    "duration": duration,
                })
        except Exception as ex:
            jobs.append({"time": "now", "workflow": "Error", "status": str(ex)[:50], "duration": ""})
        return jobs

    def _get_dnvzombie_stats(self):
        """Get dnvzombie system health metrics."""
        import subprocess
        result = {}
        try:
            # CPU load
            with open("/proc/loadavg") as f:
                parts = f.read().split()
                result["cpu_load_1m"] = float(parts[0])
                result["cpu_load_5m"] = float(parts[1])
                result["cpu_load_15m"] = float(parts[2])

            # CPU count for percentage
            import os
            cpu_count = os.cpu_count() or 1
            result["cpu_count"] = cpu_count
            result["cpu_pct"] = round(result["cpu_load_1m"] / cpu_count * 100, 1)

            # Memory
            with open("/proc/meminfo") as f:
                mem = {}
                for line in f:
                    parts = line.split()
                    if parts[0] in ("MemTotal:", "MemAvailable:", "MemFree:", "Buffers:", "Cached:"):
                        mem[parts[0].rstrip(":")] = int(parts[1])
                total = mem.get("MemTotal", 0)
                avail = mem.get("MemAvailable", 0)
                used = total - avail
                result["ram_total_gb"] = round(total / 1024 / 1024, 1)
                result["ram_used_gb"] = round(used / 1024 / 1024, 1)
                result["ram_pct"] = round(used / total * 100, 1) if total else 0

            # Disk
            stat = os.statvfs("/")
            total_disk = stat.f_frsize * stat.f_blocks
            free_disk = stat.f_frsize * stat.f_bavail
            used_disk = total_disk - free_disk
            result["disk_total_gb"] = round(total_disk / 1e9, 1)
            result["disk_used_gb"] = round(used_disk / 1e9, 1)
            result["disk_pct"] = round(used_disk / total_disk * 100, 1) if total_disk else 0

            # Uptime
            with open("/proc/uptime") as f:
                uptime_secs = float(f.read().split()[0])
                days = int(uptime_secs // 86400)
                hours = int((uptime_secs % 86400) // 3600)
                result["uptime"] = f"{days}d {hours}h"
                result["uptime_secs"] = uptime_secs

        except Exception as e:
            result["error"] = str(e)
        return result

    def _get_dnvzombie_history(self):
        """Read zombie_stats.csv for trend data."""
        import csv as csvmod
        csv_file = Path.home() / "logs" / "claude" / "zombie_stats.csv"
        if not csv_file.exists():
            return {"data": []}
        rows = []
        with open(csv_file) as f:
            reader = csvmod.DictReader(f)
            for row in reader:
                rows.append({
                    "timestamp": row.get("timestamp", ""),
                    "cpu_pct": float(row.get("cpu_pct", 0)),
                    "ram_pct": float(row.get("ram_pct", 0)),
                    "disk_pct": float(row.get("disk_pct", 0)),
                })
        return {"data": rows}

    def _get_time_breakdown(self):
        """Calculate time spent per workflow in the last 24 hours."""
        from collections import defaultdict
        from datetime import datetime as dt
        totals = defaultdict(float)
        total_time = 0
        cutoff = datetime.now(ET) - timedelta(hours=24)

        try:
            resp = requests.get(
                f"{N8N_API}/executions?limit=200",
                headers={"X-N8N-API-KEY": N8N_KEY},
                timeout=15,
            )
            for e in resp.json().get("data", []):
                if not e.get("stoppedAt") or not e.get("startedAt"):
                    continue
                s = dt.fromisoformat(e["startedAt"].replace("Z", "+00:00"))
                if s.astimezone(ET) < cutoff:
                    continue
                f = dt.fromisoformat(e["stoppedAt"].replace("Z", "+00:00"))
                secs = (f - s).total_seconds()
                if secs < 0 or secs > 7200:
                    continue  # Skip bogus entries
                wf_id = e.get("workflowId", "")
                wf_name = WORKFLOWS.get(wf_id, wf_id[:12])
                totals[wf_name] += secs
                total_time += secs
        except Exception:
            pass

        # Add idle time (24h minus total active)
        idle = max(0, 86400 - total_time)
        result = [{"workflow": k, "seconds": round(v, 1)} for k, v in sorted(totals.items(), key=lambda x: -x[1])]
        result.append({"workflow": "Idle", "seconds": round(idle, 1)})
        return result

    def _get_backlogs(self):
        """Get backlog counts from Notion, Gmail, and staging."""
        result = {
            "meetings_total": 0, "meetings_sanitized": 0, "meetings_remaining": 0,
            "topics_active": 0, "topics_with_narratives": 0,
            "entries_total": 0, "entries_assigned": 0, "entries_orphaned": 0,
            "emails_pending": 0,
            "recordings_pending": 0,
        }
        NOTION_API = "https://api.notion.com/v1"
        HEADERS = {
            "Authorization": "Bearer ***REMOVED-SECRET-T46***",
            "Notion-Version": "2022-06-28",
            "Content-Type": "application/json",
        }
        try:
            # Meetings
            all_m = []
            has_more = True
            cursor = None
            while has_more:
                body = {"page_size": 100}
                if cursor:
                    body["start_cursor"] = cursor
                resp = requests.post(f"{NOTION_API}/databases/2fef22c1-0bd1-80ee-971c-c0b82d0fd3ba/query",
                                     headers=HEADERS, json=body, timeout=15)
                data = resp.json()
                all_m.extend(data.get("results", []))
                has_more = data.get("has_more", False)
                cursor = data.get("next_cursor")
            san = sum(1 for m in all_m if m["properties"].get("Sanitized", {}).get("checkbox", False))
            result["meetings_total"] = len(all_m)
            result["meetings_sanitized"] = san
            result["meetings_remaining"] = len(all_m) - san
        except Exception:
            pass

        try:
            # Topics
            topics = []
            has_more = True
            cursor = None
            while has_more:
                body = {"filter": {"property": "Status", "select": {"does_not_equal": "Closed"}}, "page_size": 100}
                if cursor:
                    body["start_cursor"] = cursor
                resp = requests.post(f"{NOTION_API}/databases/93f3a063-0ac5-4ed6-a768-ca6c02e64c2d/query",
                                     headers=HEADERS, json=body, timeout=15)
                data = resp.json()
                topics.extend(data.get("results", []))
                has_more = data.get("has_more", False)
                cursor = data.get("next_cursor")
            has_narrative = sum(1 for t in topics if t["properties"].get("Ball in Court", {}).get("rich_text", []))
            result["topics_active"] = len(topics)
            result["topics_with_narratives"] = has_narrative
        except Exception:
            pass

        try:
            # Emails -- count Gmail threads without "logged" label (unprocessed)
            resp = requests.get(
                f"{N8N_API}/executions?workflowId=MrqSMFeipspgWIX4&status=success&limit=1&includeData=true",
                headers={"X-N8N-API-KEY": N8N_KEY}, timeout=10)
            execs = resp.json().get("data", [])
            if execs:
                run_data = execs[0].get("data", {}).get("resultData", {}).get("runData", {})
                # Core_Dispatcher's Gmail node returns unprocessed threads
                for node_name, node_runs in run_data.items():
                    if "gmail" in node_name.lower() or "fetch" in node_name.lower():
                        for run in node_runs:
                            items = run.get("data", {}).get("main", [[]])[0]
                            if items:
                                result["emails_pending"] = len(items)
                                break
        except Exception:
            pass

        try:
            # Recordings -- count pending sessions in staging dir
            import subprocess
            r = subprocess.run(
                ["docker", "exec", "n8n", "sh", "-c",
                 "ls -d /data/staging/*/metadata.json 2>/dev/null | wc -l"],
                capture_output=True, text=True, timeout=5)
            result["recordings_pending"] = int(r.stdout.strip()) if r.stdout.strip() else 0
        except Exception:
            pass

        return result

    def _json(self, data):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def log_message(self, format, *args):
        pass


if __name__ == "__main__":
    print(f"Ascent AI Dashboard: http://localhost:{PORT}")
    server = HTTPServer(("0.0.0.0", PORT), DashboardHandler)
    server.serve_forever()
