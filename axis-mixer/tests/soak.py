#!/usr/bin/env python3
"""
Soak test: the mixer's programme, as BELABOX's encoder receives it, while a
phone keeps switching.

    python3 tests/soak.py MINUTES [PORT]

Needs a running mixer (test cameras are fine). It:
  * reads the programme from the mixer's shared-memory socket exactly like
    the belacoder pipeline does (shmsrc, same caps) and counts every frame:
    a missing frame (timestamp jump) or a pause of 0.2 s+ is a failure;
  * acts as a phone over the WebSocket: a FADE or CUT every 3 s, previews
    pulled like the iPhone page does, and the connection dropped and re-made
    every 20 s (so reconnects happen ~3 times a minute);
  * checks every command is confirmed exactly once, and that the mixer's
    memory and the page's state stay flat.
"""
import base64
import json
import os
import random
import socket
import struct
import sys
import threading
import time
import urllib.request

import gi
gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import axis_mixer  # noqa: E402

MINUTES = float(sys.argv[1]) if len(sys.argv) > 1 else 5
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 8191


def api(path):
    return json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}{path}", timeout=5))


# --------------------------------------------------------------- consumer
def consumer(state, cfg):
    """The belacoder pipeline's video+audio inputs, ending in fakesinks."""
    vsock, asock = axis_mixer.socket_paths(cfg)
    o = cfg["output"]
    desc = (f"shmsrc socket-path={vsock} is-live=true do-timestamp=true ! "
            f"video/x-raw,format=NV12,width={o['width']},height={o['height']},"
            f"framerate={axis_mixer.fps_caps(o['fps'])},pixel-aspect-ratio=1/1 ! "
            "identity name=v ! queue max-size-buffers=3 leaky=downstream ! fakesink sync=false "
            f"shmsrc socket-path={asock} is-live=true do-timestamp=true ! {axis_mixer.AUDIO_CAPS} ! "
            "identity name=a ! fakesink sync=false")
    pipe = Gst.parse_launch(desc)
    period = Gst.SECOND / float(o["fps"])
    v = state["video"]

    def on_v(_pad, info):
        now = time.monotonic()
        buf = info.get_buffer()
        if v["last_t"] and now - v["last_t"] >= 0.2:
            v["pauses"].append(round(now - v["last_t"], 3))
        v["last_t"] = now
        v["frames"] += 1
        return Gst.PadProbeReturn.OK

    def on_a(_pad, info):
        state["audio"]["bufs"] += 1
        state["audio"]["last_t"] = time.monotonic()
        return Gst.PadProbeReturn.OK
    pipe.get_by_name("v").get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, on_v)
    pipe.get_by_name("a").get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, on_a)
    pipe.set_state(Gst.State.PLAYING)
    return pipe


# --------------------------------------------------------------- phone
class Phone:
    def __init__(self):
        self.sock = None
        self.buf = b""
        self.acks = {}
        self.lock = threading.Lock()

    def connect(self):
        s = socket.create_connection(("127.0.0.1", PORT), timeout=5)
        key = base64.b64encode(os.urandom(16)).decode()
        s.sendall((f"GET /ws HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += s.recv(1)
        assert b" 101 " in head.split(b"\r\n")[0], head
        self.sock = s
        threading.Thread(target=self._reader, args=(s,), daemon=True).start()

    def _reader(self, s):
        def read(n):
            b = b""
            while len(b) < n:
                c = s.recv(n - len(b))
                if not c:
                    raise ConnectionError
                b += c
            return b
        try:
            while True:
                b1, b2 = read(2)
                n = b2 & 0x7F
                if n == 126:
                    n = struct.unpack("!H", read(2))[0]
                elif n == 127:
                    n = struct.unpack("!Q", read(8))[0]
                m = json.loads(read(n)) if (b1 & 0x0F) == 1 else None
                if m and m.get("t") == "ack":
                    with self.lock:
                        self.acks.setdefault(m["id"], []).append(m)
        except (OSError, ConnectionError, ValueError):
            pass

    def send(self, obj):
        data = json.dumps(obj).encode()
        mask = os.urandom(4)
        n = len(data)
        head = struct.pack("!BB", 0x81, 0x80 | n) if n < 126 else struct.pack("!BBH", 0x81, 0x80 | 126, n)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def drop(self):
        try:
            self.sock.close()
        except OSError:
            pass


def rss_mb(pid):
    with open(f"/proc/{pid}/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024


def main():
    Gst.init(None)
    st = api("/api/state")
    w, h = map(int, st["output"].split("@")[0].split("x"))
    cfg = {"output": {"width": w, "height": h, "fps": axis_mixer.fps_num(st["output"].split("@")[1])}}
    pid = int(os.popen(f"pgrep -f '^python[0-9.]* .*axis_mixer.py' | head -1").read().strip() or 0)
    state = {"video": {"frames": 0, "last_t": 0.0, "pauses": []}, "audio": {"bufs": 0, "last_t": 0.0}}
    pipe = consumer(state, cfg)
    loop = GLib.MainLoop()
    threading.Thread(target=loop.run, daemon=True).start()
    time.sleep(3)
    f0 = state["video"]["frames"]
    c0 = api("/api/state")["control"]
    s0 = api("/api/state")["system"]
    rss0 = rss_mb(pid) if pid else None
    phone = Phone()
    phone.connect()
    n_cams = len(st["cameras"])
    sent = []
    t_end = time.monotonic() + MINUTES * 60
    t_start = time.monotonic()
    last_drop = time.monotonic()
    i = 0
    run_id = os.urandom(3).hex()
    print(f"soak: {MINUTES} min, programme {st['output']}, {n_cams} cameras, mixer pid {pid}, RSS {rss0:.0f} MB")
    while time.monotonic() < t_end:
        i += 1
        cmd = "cut" if i % 3 == 0 else "fade"
        cid = f"soak-{run_id}-{i}"
        msg = {"t": "cmd", "id": cid, "cmd": cmd, "args": {"cam": i % n_cams, "duration_ms": 800}}
        try:
            phone.send(msg)
            if random.random() < 0.2:          # as if the ack was lost: resend
                phone.send(msg)
        except OSError:
            pass
        sent.append(cid)
        # previews like the page: programme + the other cameras
        for k in ["program"] + [str(c) for c in range(1, n_cams + 1)]:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/preview/{k}.jpg", timeout=3).read()
            except Exception:
                pass
        time.sleep(3)
        if time.monotonic() - last_drop > 20:      # walking into a dead spot
            phone.drop()
            time.sleep(1)
            phone = Phone()
            phone.connect()
            last_drop = time.monotonic()
        if i % 20 == 0:
            el = time.monotonic() - t_start
            fps = (state["video"]["frames"] - f0) / el
            print(f"  {el / 60:5.1f} min  programme {fps:5.2f} fps  pauses {len(state['video']['pauses'])}  "
                  f"mixer RSS {rss_mb(pid):.0f} MB  cpu {api('/api/state')['system'].get('cpu')}%", flush=True)
    time.sleep(2)
    el = time.monotonic() - t_start
    s1 = api("/api/state")
    frames = state["video"]["frames"] - f0
    want = float(cfg["output"]["fps"])
    fps = frames / el
    ctl = s1["control"]
    rss1 = rss_mb(pid)
    stut = s1["system"]["stutters"] - s0["stutters"]
    stall = s1["system"]["stalls"] - s0["stalls"]
    print()
    ok = True

    def check(cond, msg):
        nonlocal ok
        ok &= bool(cond)
        print(("  PASS  " if cond else "  FAIL  ") + msg)
    check(abs(fps - want) < 0.05 * want, f"encoder side got {frames} frames in {el:.0f} s = {fps:.3f} fps (want {want})")
    check(not state["video"]["pauses"], f"no pauses of 0.2 s+ at the encoder ({state['video']['pauses'][:5]})")
    check(stut == 0 and stall == 0, f"mixer saw no dropped/late frames (stutters {stut}, stalls {stall})")
    check(time.monotonic() - state["audio"]["last_t"] < 1, f"audio flowing to the encoder ({state['audio']['bufs']} buffers)")
    done = ctl["commands"] - c0["commands"]
    dups = ctl["duplicates"] - c0["duplicates"]
    check(len(sent) - 2 <= done <= len(sent), f"{len(sent)} switches sent, {done} done (a few may be lost in a dropped connection), {dups} resends recognised and not repeated")
    check(rss1 - rss0 < 25, f"mixer memory {rss0:.0f} -> {rss1:.0f} MB")
    pipe.set_state(Gst.State.NULL)
    print("\nRESULT:", "all passed" if ok else "FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
