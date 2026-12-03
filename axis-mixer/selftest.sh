#!/bin/sh
# Check the AXIS mixer on the BELABOX.   Run:  sudo ./selftest.sh
# Best run twice: once before streaming and once WHILE streaming with the
# custom/axis_mixer_4k pipeline. Changes nothing.
if [ "$(id -u)" != 0 ]; then echo "Please run with sudo"; exit 1; fi
P=0; F=0; W=0
pass() { echo "  PASS  $1"; P=$((P+1)); }
fail() { echo "  FAIL  $1"; F=$((F+1)); }
warn() { echo "  WARN  $1"; W=$((W+1)); }
info() { echo "  info  $1"; }
PORT=$(python3 -c "import json;print(json.load(open('/etc/axis-mixer.json')).get('web',{}).get('port',8181))" 2>/dev/null || echo 8181)

echo "== Service"
systemctl is-active --quiet axis-mixer && pass "mixer is running" || fail "mixer is not running (journalctl -u axis-mixer -n 50)"
systemctl is-enabled --quiet axis-mixer && pass "mixer starts at boot" || fail "mixer is not enabled at boot"
systemctl show -p StartLimitIntervalUSec --value axis-mixer 2>/dev/null | grep -qE '^0|infinity' \
  && pass "mixer is restarted forever if it ever stops" || warn "restart limit not removed (re-run install.sh)"
R=$(systemctl show -p NRestarts --value axis-mixer 2>/dev/null)
[ "${R:-0}" = 0 ] && pass "no crashes since it started" || warn "mixer restarted $R time(s) (journalctl -u axis-mixer)"

echo "== Mixer"
python3 - "$PORT" <<'PY'
import json, sys, time, urllib.request
port = sys.argv[1]
def get():
    return json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=3))
def out(kind, msg):
    print(f"  {kind:<5} {msg}")
try:
    s = get()
except Exception as e:
    out("FAIL", f"control page not answering on port {port}: {e}"); sys.exit()
out("PASS", f"control page answers on port {port}")
time.sleep(4.5)                      # let the stats refresh
s = get(); sy = s.get("system", {})
cams = s["cameras"]
out("PASS" if cams else "WARN", f"{len(cams)} camera(s): " + ", ".join(
    f"{c['name']} ({'online ' + (c['input'] or '') if c['online'] else 'waiting: ' + (c['error'] or '?')})" for c in cams))
want = float(s["output_key"].split("@")[1])
fps = sy.get("out_fps") or 0
out("PASS" if fps >= want * 0.98 else "FAIL", f"programme {s['output']} at {fps} fps")
bad = (sy.get("stutters") or 0) + (sy.get("stalls") or 0)
out("PASS" if not bad else "WARN", f"dropped/late programme frames since start: {bad}" + (f" (last at {sy.get('last_problem')})" if bad else ""))
t = sy.get("temp")
if t is not None:
    out("PASS" if t < 75 else "WARN", f"temperature {t} C" + (" (hot - add cooling)" if t >= 75 else ""))
out("PASS" if not sy.get("slowed") else "WARN", "CPU at full speed" if not sy.get("slowed") else "CPU slowed down by heat")
c = sy.get("cpu")
if c is not None:
    out("PASS" if c < 85 else "WARN", f"CPU load {c}%")
if s.get("encoder_connected"):
    out("PASS", "BELABOX encoder is taking the programme (streaming)")
elif sy.get("belacoder"):
    out("WARN", "BELABOX is streaming but NOT with the mixer: pick custom/axis_mixer_4k in belaUI")
else:
    out("info", "not streaming: press Start in belaUI (pipeline custom/axis_mixer_4k) and run this again")
ts = sy.get("tailscale") or {}
if ts.get("online"):
    out("PASS", f"Tailscale connected: open http://{ts.get('name') or ts.get('ip')}:{port} on your iPhone")
elif ts.get("installed"):
    out("FAIL", "Tailscale installed but not connected: run  sudo tailscale up")
else:
    out("FAIL", "Tailscale not installed (see README)")
PY

echo "== Tailscale"
systemctl is-enabled --quiet tailscaled 2>/dev/null && pass "Tailscale starts at boot" || warn "tailscaled is not enabled at boot (sudo systemctl enable tailscaled)"
UI=$(systemctl show -p WorkingDirectory --value belaUI 2>/dev/null); [ -f "$UI/belaUI.js" ] || UI=/opt/belaUI
grep -q "name.match('^tailscale')" "$UI/belaUI.js" 2>/dev/null && pass "Tailscale is kept out of BELABOX bonding" \
  || warn "belaUI may offer tailscale0 as a connection (re-run install.sh)"

echo "== Pipeline"
F2=$(find / -xdev -path '*/custom/axis_mixer_4k' 2>/dev/null | head -1)
[ -n "$F2" ] && pass "pipeline custom/axis_mixer_4k is in belaUI's list ($F2)" || fail "pipeline file not found"

echo
echo "RESULT: $P passed, $F failed, $W warnings (plus the Mixer checks above)"
