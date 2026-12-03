#!/bin/sh
# AXIS 4K Vision Mixer - install on the BELABOX (Rock 5T).   Run:  sudo ./install.sh
#
#   1. installs the mixer as a service (starts at boot, restarts itself)
#   2. keeps Tailscale out of BELABOX's bonding, and makes sure Tailscale
#      starts at boot
#   3. prints the address to open on your iPhone
#
# Your settings in /etc/axis-mixer.json are kept on re-install.
# Undo everything:  sudo ./uninstall.sh
set -e
cd "$(dirname "$0")"
if [ "$(id -u)" != 0 ]; then echo "Please run with sudo"; exit 1; fi
PORT=8181

echo "== 1. Mixer"
# the old switcher (belaswitch) used the same cameras: remove it
if [ -f /etc/systemd/system/belaswitch.service ] || [ -d /opt/belaswitch ]; then
  systemctl disable --now belaswitch 2>/dev/null || true
  rm -rf /opt/belaswitch /etc/systemd/system/belaswitch.service /var/lib/belaswitch /tmp/belaswitch*
  find / -xdev -path '*/custom/multicam_switcher' -delete 2>/dev/null || true
  echo "   removed the old switcher"
fi
if ! python3 -c 'import gi; gi.require_version("Gst", "1.0"); from gi.repository import Gst' 2>/dev/null; then
  echo "   installing GStreamer's Python bindings"
  apt-get install -y python3-gi gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0 >/dev/null
fi
mkdir -p /opt/axis-mixer/web /var/lib/axis-mixer
cp axis_mixer.py axis_ws.py axis_stats.py probe.py /opt/axis-mixer/
cp web/* /opt/axis-mixer/web/
if [ ! -f /etc/axis-mixer.json ]; then
  cat > /etc/axis-mixer.json <<JSON
{
  "output": {"width": 3840, "height": 2160, "fps": 30},
  "cameras": "auto",
  "audio_source": "usb",
  "transition": {"type": "fade", "duration_ms": 800},
  "web": {"port": $PORT, "allow": "local"}
}
JSON
  echo "   wrote /etc/axis-mixer.json (every camera you plug in; USB audio, switchable to HDMI)"
else
  echo "   keeping your /etc/axis-mixer.json"
  PORT=$(python3 -c "import json;print(json.load(open('/etc/axis-mixer.json')).get('web',{}).get('port',8181))" 2>/dev/null || echo 8181)
fi
cp axis-mixer.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable axis-mixer >/dev/null 2>&1
systemctl restart axis-mixer
echo "   running; starts by itself at boot"

echo "== 2. Tailscale"
./belaui-tailscale.sh || echo "   (skipped - see the message above)"
TSNAME=""; TSIP=""
if command -v tailscale >/dev/null 2>&1; then
  systemctl enable tailscaled >/dev/null 2>&1 || true
  systemctl start tailscaled 2>/dev/null || true
  sleep 1
  eval "$(tailscale status --self --peers=false --json 2>/dev/null | python3 -c '
import json, sys
try:
    s = json.load(sys.stdin)
except ValueError:
    s = {}
me = s.get("Self") or {}
ok = s.get("BackendState") == "Running"
name = (me.get("DNSName") or "").rstrip(".") if ok else ""
ip = next((a for a in me.get("TailscaleIPs") or [] if "." in a), "") if ok else ""
state = s.get("BackendState", "?")
print(f"TSNAME={name!r}; TSIP={ip!r}; TSSTATE={state!r}")
' 2>/dev/null || echo 'TSSTATE=unknown')"
  if [ -n "$TSIP" ]; then
    echo "   connected as $TSNAME ($TSIP); starts by itself at boot"
  else
    echo "   installed but not connected (state: ${TSSTATE:-?}). Run:  sudo tailscale up"
  fi
else
  echo "   Tailscale is not installed. Install it with:"
  echo "      curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up"
  echo "   then run this installer again."
fi

echo "== 3. Checking the mixer answers"
i=0
until python3 -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:$PORT/api/state',timeout=2)" 2>/dev/null; do
  i=$((i+1)); [ $i -ge 15 ] && { echo "   not answering yet - see: journalctl -u axis-mixer -n 50"; break; }
  sleep 1
done
[ $i -lt 15 ] && echo "   OK"

systemctl restart belaUI 2>/dev/null || true
echo
echo "Done."
echo
echo "On your iPhone (Tailscale app switched on), open in Safari:"
if [ -n "$TSNAME" ]; then
  echo "      http://$TSNAME:$PORT"
  echo "   or http://$TSIP:$PORT"
else
  echo "      http://<the box's Tailscale address>:$PORT"
fi
echo "Then Share > Add to Home Screen, for a one-tap AXIS button."
echo
echo "In belaUI pick the pipeline  custom/axis_mixer_4k  and press Start."
