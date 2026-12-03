"""
AXIS 4K Vision Mixer - WebSocket control channel (Python standard library only).

Protocol (JSON text frames):

  iPhone -> box
    {"t": "cmd", "id": "<unique>", "cmd": "fade"|"cut"|"duration"|"mode"|
                                         "previews"|"audio"|"output", "args": {...},
     "deadline": <box time in ms; refused if it arrives later>}
    {"t": "ping", "ts": <ms>}                 (the pong carries the box's clock,
                                               so commands can carry a deadline)
  box -> iPhone
    {"t": "hello", "server": "<boot id>", "state": {...}}
    {"t": "ack", "id": "<same id>", "ok": true|false, "error": "...", "ms": <time to run>}
    {"t": "state", "state": {...}}          (on change, and at least every 2 s)
    {"t": "pong", "ts": <echo>, "now": <box time in ms>}

Reliability:
  * Commands run on the mixer's own main loop the moment they arrive; a fade
    then runs entirely on the box. Nothing in the video path waits for a
    phone, so a phone that disconnects, locks or loses signal can't affect
    the stream.
  * Every command has a unique id. The box remembers recent ids, so a command
    the phone re-sends after a reconnect (because the ack was lost) is
    confirmed again without being run twice.
  * Each phone connection has its own thread and socket timeouts; a dead
    connection is dropped, others are unaffected.
"""
import base64
import collections
import hashlib
import json
import socket
import struct
import threading
import time
import uuid

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_FRAME = 64 * 1024
MAX_CLIENTS = 16
IDLE_TIMEOUT = 45          # s without anything from the phone -> drop it
STATE_EVERY = 2.0          # push full state at least this often
STATE_POLL = 0.25          # check for changes this often


class Hub:
    def __init__(self, run_command, get_state, log=print):
        """run_command(cmd, args) -> None or raises; called from client threads
        (it should hand the work to the mixer's main loop and wait).
        get_state() -> dict."""
        self.run_command = run_command
        self.get_state = get_state
        self.log = log
        self.server_id = uuid.uuid4().hex[:12]
        self.clients = set()
        self.lock = threading.Lock()
        self.done = collections.OrderedDict()     # command id -> ack (dedupe)
        self.done_lock = threading.Lock()
        self.cmd_lock = threading.Lock()          # one command at a time, in order
        self.stats = {"commands": 0, "duplicates": 0, "connects": 0}
        threading.Thread(target=self._broadcaster, daemon=True).start()

    # ------------------------------------------------------------ handshake
    def handle(self, handler, hello_extra=None):
        """Take over a BaseHTTPRequestHandler connection that asked to upgrade."""
        key = handler.headers.get("Sec-WebSocket-Key")
        if not key or "websocket" not in (handler.headers.get("Upgrade") or "").lower():
            handler.send_error(400, "WebSocket upgrade expected")
            return
        with self.lock:
            if len(self.clients) >= MAX_CLIENTS:
                handler.send_error(503, "too many control connections")
                return
        accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
        handler.send_response(101, "Switching Protocols")
        handler.send_header("Upgrade", "websocket")
        handler.send_header("Connection", "Upgrade")
        handler.send_header("Sec-WebSocket-Accept", accept)
        handler.end_headers()
        handler.wfile.flush()
        handler.close_connection = True
        c = Client(handler.connection, handler.client_address[0])
        with self.lock:
            self.clients.add(c)
        self.stats["connects"] += 1
        try:
            c.send(dict(hello_extra or {}, t="hello", server=self.server_id, state=self.get_state()))
            self._serve(c)
        finally:
            with self.lock:
                self.clients.discard(c)
            c.close()

    # ---------------------------------------------------------- client loop
    def _serve(self, c):
        c.sock.settimeout(IDLE_TIMEOUT)
        while True:
            msg = c.recv()
            if msg is None:
                return
            try:
                m = json.loads(msg)
            except ValueError:
                continue
            t = m.get("t")
            if t == "ping":
                c.send({"t": "pong", "ts": m.get("ts"), "now": int(time.time() * 1000)})
            elif t == "cmd":
                c.send(self.command(m))

    def command(self, m):
        cid = str(m.get("id") or "")[:64]
        with self.done_lock:
            if cid and cid in self.done:
                self.stats["duplicates"] += 1
                return dict(self.done[cid], dup=True)
        t0 = time.monotonic()
        with self.cmd_lock:
            with self.done_lock:               # a twin may have finished meanwhile
                if cid and cid in self.done:
                    self.stats["duplicates"] += 1
                    return dict(self.done[cid], dup=True)
            deadline = m.get("deadline")
            try:
                # A command that was stuck on a bad connection and arrives
                # after its deadline is refused instead of switching late.
                if isinstance(deadline, (int, float)) and time.time() * 1000 > deadline:
                    raise ValueError("arrived too late - not done (tap again)")
                self.run_command(str(m.get("cmd")), m.get("args") or {})
                ack = {"t": "ack", "id": cid, "ok": True}
            except Exception as e:             # report, never crash the channel
                ack = {"t": "ack", "id": cid, "ok": False, "error": str(e)[:200]}
            ack["ms"] = round((time.monotonic() - t0) * 1000, 1)
            self.stats["commands"] += 1
            if cid:
                with self.done_lock:
                    self.done[cid] = ack
                    while len(self.done) > 2000:
                        self.done.popitem(last=False)
        self._push_now = True
        return ack

    # ---------------------------------------------------------- broadcaster
    _push_now = False

    def _broadcaster(self):
        last, last_t = None, 0.0
        while True:
            time.sleep(STATE_POLL)
            with self.lock:
                clients = list(self.clients)
            if not clients:
                continue
            try:
                st = self.get_state()
                body = json.dumps(st, sort_keys=True)
            except Exception as e:
                self.log(f"control: state error {e!r}")
                continue
            now = time.monotonic()
            if body != last or self._push_now or now - last_t >= STATE_EVERY:
                self._push_now = False
                last, last_t = body, now
                frame = encode_frame(json.dumps({"t": "state", "state": st}).encode())
                for c in clients:
                    if not c.send_raw(frame):
                        with self.lock:
                            self.clients.discard(c)
                        c.close()

    def info(self):
        with self.lock:
            n = len(self.clients)
        return dict(self.stats, connected=n, server=self.server_id)


# ------------------------------------------------------------------ framing

def encode_frame(payload, opcode=0x1):
    n = len(payload)
    if n < 126:
        head = struct.pack("!BB", 0x80 | opcode, n)
    elif n < 65536:
        head = struct.pack("!BBH", 0x80 | opcode, 126, n)
    else:
        head = struct.pack("!BBQ", 0x80 | opcode, 127, n)
    return head + payload


class Client:
    def __init__(self, sock, addr):
        self.sock = sock
        self.addr = addr
        self.wlock = threading.Lock()
        self.closed = False

    def _read(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("closed")
            buf += chunk
        return buf

    def recv(self):
        """Next text message, or None when the connection is gone."""
        data = b""
        try:
            while True:
                b1, b2 = self._read(2)
                fin, op = b1 & 0x80, b1 & 0x0F
                n = b2 & 0x7F
                if n == 126:
                    n = struct.unpack("!H", self._read(2))[0]
                elif n == 127:
                    n = struct.unpack("!Q", self._read(8))[0]
                if n > MAX_FRAME:
                    return None
                mask = self._read(4) if b2 & 0x80 else None
                payload = self._read(n) if n else b""
                if mask:
                    payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
                if op == 0x8:                                   # close
                    self.send_raw(encode_frame(payload[:2], 0x8))
                    return None
                if op == 0x9:                                   # ping -> pong
                    self.send_raw(encode_frame(payload, 0xA))
                    continue
                if op == 0xA:                                   # pong
                    continue
                data += payload
                if fin:
                    return data.decode("utf-8", "replace")
        except (OSError, ConnectionError, ValueError, struct.error):
            return None

    def send(self, obj):
        return self.send_raw(encode_frame(json.dumps(obj).encode()))

    def send_raw(self, frame):
        if self.closed:
            return False
        try:
            with self.wlock:
                self.sock.settimeout(5)       # a stalled phone can't block the box
                self.sock.sendall(frame)
                self.sock.settimeout(IDLE_TIMEOUT)
            return True
        except OSError:
            self.closed = True
            return False

    def close(self):
        self.closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
