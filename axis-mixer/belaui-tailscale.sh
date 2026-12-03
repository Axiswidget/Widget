#!/bin/sh
# Keep Tailscale out of BELABOX's bonding.
#
# belaUI bonds every network interface that has an address, except a few it
# knows about (lo, docker...). Tailscale's tailscale0 has an address too, so
# belaUI would offer it as a stream connection. It can't carry the stream
# (it is a private tunnel that itself runs over your real connections), so
# this adds tailscale* to belaUI's skip list. One line changes, with a backup.
#
#   sudo ./belaui-tailscale.sh            # skip tailscale in bonding
#   sudo ./belaui-tailscale.sh --revert   # undo
set -e
if [ "$(id -u)" != 0 ]; then echo "Please run with sudo"; exit 1; fi
UI=$(systemctl show -p WorkingDirectory --value belaUI 2>/dev/null || true)
[ -f "$UI/belaUI.js" ] || UI=/opt/belaUI
JS="$UI/belaUI.js"
[ -f "$JS" ] || { echo "belaUI.js not found - nothing changed"; exit 1; }

rc=0
python3 - "$JS" "${1:-}" <<'PY' || rc=$?
import re, shutil, sys
js, arg = sys.argv[1], sys.argv[2]
src = open(js).read()
ADD = " || name.match('^tailscale')"
if arg == "--revert":
    if ADD not in src:
        print("   belaUI: not patched"); sys.exit(3)
    open(js, "w").write(src.replace(ADD, "", 1))
    print("   belaUI: tailscale patch removed"); sys.exit(0)
if ADD in src:
    print("   belaUI already skips tailscale"); sys.exit(3)
m = re.search(r"if \(name == 'lo'[^\n]*?name\.match\('\^l4tbr'\)", src)
if not m:
    if re.search(r"tailscale", src):
        print("   this belaUI already handles tailscale"); sys.exit(3)
    print("   this belaUI version looks different - nothing changed (Tailscale may show as a connection; it's harmless)")
    sys.exit(4)
shutil.copyfile(js, js + ".before-tailscale-patch")
open(js, "w").write(src[:m.end()] + ADD + src[m.end():])
print("   belaUI: tailscale0 is no longer used for bonding")
PY
case $rc in
  0) echo "   (takes effect when belaUI restarts)"; exit 0 ;;
  3) exit 0 ;;
  *) exit $rc ;;
esac
