#!/bin/sh
# Remove the AXIS 4K Vision Mixer.   Run:  sudo ./uninstall.sh
# (Tailscale itself is left installed and running.)
cd "$(dirname "$0")"
if [ "$(id -u)" != 0 ]; then echo "Please run with sudo"; exit 1; fi
systemctl disable --now axis-mixer 2>/dev/null || true
rm -rf /opt/axis-mixer /etc/systemd/system/axis-mixer.service /var/lib/axis-mixer /tmp/axis-mixer.*
find / -xdev -path '*/custom/axis_mixer_4k' -delete 2>/dev/null || true
systemctl daemon-reload
./belaui-tailscale.sh --revert || true
systemctl restart belaUI 2>/dev/null || true
echo "Removed. /etc/axis-mixer.json was kept (delete it if you like)."
echo "In belaUI, pick one of the normal pipelines again (HDMI 4K or USB 4K)."
