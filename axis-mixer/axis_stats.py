"""
AXIS 4K Vision Mixer - box health, sampled every 2 s in its own thread.

Everything here is read from /proc and /sys (no extra packages) so it costs
next to nothing: CPU load, the hottest temperature sensor, whether the CPU is
being slowed down by heat, memory, how much the box is sending over its
network links (the stream), whether belacoder is running, the guardian's
status, and this box's Tailscale name and address.
"""
import glob
import json
import os
import subprocess
import threading
import time

INTERVAL = 2.0
GUARDIAN_FILES = ["/opt/belaUI/public/belabox-guardian.json"]


def find_guardian_file():
    """belaUI's folder can differ between BELABOX images: ask systemd."""
    try:
        d = subprocess.run(["systemctl", "show", "-p", "WorkingDirectory", "--value", "belaUI"],
                           capture_output=True, text=True, timeout=3).stdout.strip()
        if d:
            GUARDIAN_FILES.insert(0, os.path.join(d, "public", "belabox-guardian.json"))
    except (OSError, subprocess.SubprocessError):
        pass


def _read(path, default=""):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def cpu_times():
    parts = _read("/proc/stat").split("\n", 1)[0].split()[1:]
    vals = [int(x) for x in parts[:8]] if parts else [0] * 8
    idle = vals[3] + vals[4]
    return sum(vals), idle


def temperatures(sysfs="/sys"):
    temps = {}
    for z in glob.glob(os.path.join(sysfs, "class/thermal/thermal_zone*")):
        t = _read(os.path.join(z, "temp"))
        if t.lstrip("-").isdigit():
            name = _read(os.path.join(z, "type"), os.path.basename(z))
            temps[name.replace("-thermal", "").replace("_thermal", "")] = round(int(t) / 1000, 1)
    return temps


def cpu_slowed(sysfs="/sys"):
    """True if the big cores run well below their top speed (heat/power)."""
    worst = None
    for c in glob.glob(os.path.join(sysfs, "devices/system/cpu/cpu[0-9]*/cpufreq")):
        cur, mx = _read(os.path.join(c, "scaling_cur_freq")), _read(os.path.join(c, "scaling_max_freq"))
        hw = _read(os.path.join(c, "cpuinfo_max_freq"))
        if cur.isdigit() and hw.isdigit() and int(hw) > 0:
            # a lowered *limit* (scaling_max < hardware max) is what heat throttling does
            limit = int(mx) if mx.isdigit() else int(hw)
            r = limit / int(hw)
            worst = r if worst is None else min(worst, r)
    return worst is not None and worst < 0.85


def mem_used_pct():
    info = {}
    for line in _read("/proc/meminfo").splitlines():
        k, _, v = line.partition(":")
        info[k] = int(v.split()[0]) if v.split() else 0
    total = info.get("MemTotal", 0)
    if not total:
        return None
    return round(100 * (1 - info.get("MemAvailable", total) / total))


def tx_bytes(sysfs="/sys"):
    """Bytes sent on the links that carry the stream (not lo/tailscale/docker)."""
    total = 0
    for d in glob.glob(os.path.join(sysfs, "class/net/*")):
        name = os.path.basename(d)
        if name == "lo" or name.startswith(("tailscale", "docker", "l4tbr", "veth")):
            continue
        v = _read(os.path.join(d, "statistics/tx_bytes"), "0")
        total += int(v) if v.isdigit() else 0
    return total


def process_running(name):
    for pid in os.listdir("/proc"):
        if pid.isdigit() and _read(f"/proc/{pid}/comm") == name:
            return True
    return False


def tailscale_info():
    try:
        out = subprocess.run(["tailscale", "status", "--self", "--peers=false", "--json"],
                             capture_output=True, text=True, timeout=4).stdout
        st = json.loads(out)
    except (OSError, subprocess.SubprocessError, ValueError):
        return {"installed": _which("tailscale"), "online": False}
    me = st.get("Self") or {}
    return {
        "installed": True,
        "online": bool(me.get("Online")) and st.get("BackendState") == "Running",
        "state": st.get("BackendState", ""),
        "name": (me.get("DNSName") or "").rstrip("."),
        "ip": next((a for a in me.get("TailscaleIPs") or [] if "." in a), ""),
    }


def _which(cmd):
    return any(os.access(os.path.join(p, cmd), os.X_OK) for p in os.environ.get("PATH", "").split(":"))


class Stats:
    def __init__(self, sw, sysfs="/sys"):
        self.sw = sw
        self.sysfs = sysfs
        self.data = {}
        self._ts = {}
        self._ts_at = 0.0
        find_guardian_file()
        threading.Thread(target=self._loop, daemon=True, name="stats").start()

    def _loop(self):
        prev_cpu = cpu_times()
        prev_tx = tx_bytes(self.sysfs)
        prev_t = time.monotonic()
        prev_frames = self.sw.out["count"]
        cam_prev = {}
        while True:
            time.sleep(INTERVAL)
            try:
                now = time.monotonic()
                dt = max(0.001, now - prev_t)
                tot, idle = cpu_times()
                d_tot, d_idle = tot - prev_cpu[0], idle - prev_cpu[1]
                cpu = round(100 * (1 - d_idle / d_tot)) if d_tot > 0 else None
                tx = tx_bytes(self.sysfs)
                send_mbps = round(max(0, tx - prev_tx) * 8 / dt / 1e6, 1)
                out = self.sw.out
                frames = out["count"]
                fps = round((frames - prev_frames) / dt, 1)
                if now - out["last_t"] > 1.0:
                    fps = 0.0
                prev_cpu, prev_tx, prev_t, prev_frames = (tot, idle), tx, now, frames
                for src in list(self.sw.sources):
                    n = src.frames["video"]
                    if src.index in cam_prev and src.video_ok:
                        f = (n - cam_prev[src.index]) / dt
                        src.fps = round(f, 1) if now - src.last_data["video"] < 1.0 else 0.0
                    else:
                        src.fps = None
                    cam_prev[src.index] = n
                temps = temperatures(self.sysfs)
                if now - self._ts_at > 30 or (not self._ts.get("online") and now - self._ts_at > 10):
                    self._ts, self._ts_at = tailscale_info(), now
                guardian = None
                for g in GUARDIAN_FILES:
                    txt = _read(g)
                    if txt:
                        try:
                            guardian = json.loads(txt)
                        except ValueError:
                            pass
                        break
                self.data = {
                    "cpu": cpu,
                    "temp": max(temps.values()) if temps else None,
                    "temps": temps,
                    "slowed": cpu_slowed(self.sysfs),
                    "mem": mem_used_pct(),
                    "load": _read("/proc/loadavg").split(" ")[0],
                    "out_fps": fps,
                    "stutters": out["stutters"],
                    "stalls": out["stalls"],
                    "last_problem": out["last_problem"],
                    "send_mbps": send_mbps,
                    "belacoder": process_running("belacoder"),
                    "guardian": guardian,
                    "tailscale": self._ts,
                    "uptime_s": int(now - self.sw.started),
                }
            except Exception as e:     # never let stats take anything down
                self.data = dict(self.data, error=repr(e))
