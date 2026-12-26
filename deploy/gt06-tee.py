#!/usr/bin/env python3
"""GT06 TCP tee: the tracker connects to :5023, every byte is copied to Traccar
AND to the provider server. Traccar's replies go back to the tracker; the provider's
replies are read and dropped. Lets one GT06 tracker feed two platforms at once.

If the provider link drops while the tracker stays connected, the tee reconnects
by itself and sends the tracker's login packet again, so the provider app does not
stay offline until the tracker happens to reconnect.
See ORACLE_TRACCAR_SETUP.md and TEE_ON_BOARD_SETUP.md."""
import os, socket, threading, time

# Settings can be changed from the systemd service with Environment= lines.
LISTEN = ("0.0.0.0", int(os.environ.get("GT06_LISTEN_PORT", "5023")))
# Traccar - answers the tracker. GT06_TRACCAR="host:port" (e.g. demo.traccar.org:5023 when the
# tee runs on the board), otherwise a Traccar on this machine at GT06_TRACCAR_PORT.
_t = os.environ.get("GT06_TRACCAR", "").strip()
PRIMARY = ((_t.rsplit(":", 1)[0], int(_t.rsplit(":", 1)[1])) if _t
           else ("127.0.0.1", int(os.environ.get("GT06_TRACCAR_PORT", "5024"))))
# provider(s) - get a copy only. "host:port" or "host:port,host:port"
MIRRORS = [(h.strip(), int(p)) for h, p in
           (x.rsplit(":", 1) for x in os.environ.get("GT06_PROVIDER", "43.155.30.101:8305").split(",") if x.strip())]
RETRY_MAX = int(os.environ.get("GT06_MIRROR_RETRY_MAX", "60"))   # seconds between provider retries, at most


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def connect(addr):
    s = socket.create_connection(addr, timeout=10)
    s.settimeout(None)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    return s


def close(s):
    if s is None:
        return
    try: s.shutdown(socket.SHUT_RDWR)
    except Exception: pass
    try: s.close()
    except Exception: pass


def login_packet(data):
    """The GT06 login packet (78 78 len 01 IMEI ...) if this chunk starts with one."""
    if len(data) >= 5 and data[:2] == b"\x78\x78" and data[3] == 0x01:
        n = data[2] + 5
        if len(data) >= n:
            return bytes(data[:n])
    return None


class Mirror:
    """One copy-only link to a provider. Never blocks or breaks the tracker's own link."""

    def __init__(self, addr, session):
        self.addr, self.session = addr, session
        self.sock = None
        self.lock = threading.Lock()
        self.reconnecting = False

    def start(self):
        self._open(first=True)

    def _open(self, first=False):
        try:
            s = connect(self.addr)
            if not first and self.session.login:
                s.sendall(self.session.login)      # provider sees the tracker log in again
        except Exception as e:
            log("  mirror failed", self.addr, e)
            return False
        with self.lock:
            self.sock = s
        log("  mirror ok" if first else "  mirror back", self.addr)
        threading.Thread(target=self._drain, args=(s,), daemon=True).start()
        return True

    def _drain(self, s):                           # provider replies: read and throw away
        try:
            while s.recv(4096): pass
        except Exception: pass
        self._lost(s)

    def _lost(self, s):
        with self.lock:
            if self.sock is not s:
                return
            self.sock = None
        close(s)
        if not self.session.dead.is_set():
            log("  mirror dropped", self.addr)
            self._retry()

    def _retry(self):
        with self.lock:
            if self.reconnecting:
                return
            self.reconnecting = True

        def loop():
            wait = 5
            while not self.session.dead.wait(wait):
                if self._open():
                    break
                wait = min(wait * 2, RETRY_MAX)
            with self.lock:
                self.reconnecting = False
        threading.Thread(target=loop, daemon=True).start()

    def send(self, data):
        with self.lock:
            s = self.sock
        if s is None:
            self._retry()                          # data while down is skipped, like a gap in coverage
            return
        try:
            s.sendall(data)
        except Exception:
            self._lost(s)

    def stop(self):
        with self.lock:
            s, self.sock = self.sock, None
        close(s)


class Session:
    def __init__(self, client, addr):
        self.client, self.addr = client, addr
        self.dead = threading.Event()
        self.login = None

    def run(self):
        log("tracker connected", self.addr)
        try:
            primary = connect(PRIMARY)
        except Exception as e:
            log("Traccar not reachable:", e); close(self.client); return
        mirrors = [Mirror(m, self) for m in MIRRORS]
        for m in mirrors:
            m.start()

        def up():                                  # tracker -> everyone
            try:
                while True:
                    d = self.client.recv(4096)
                    if not d: break
                    if self.login is None:
                        self.login = login_packet(d)
                    primary.sendall(d)
                    for m in mirrors:
                        m.send(d)
            except Exception: pass
            self.dead.set()

        def down():                                # Traccar -> tracker
            try:
                while True:
                    d = primary.recv(4096)
                    if not d: break
                    self.client.sendall(d)
            except Exception: pass
            self.dead.set()

        threading.Thread(target=up, daemon=True).start()
        threading.Thread(target=down, daemon=True).start()
        self.dead.wait()
        for m in mirrors:
            m.stop()
        close(self.client); close(primary)
        log("tracker disconnected", self.addr)


def main():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(LISTEN); srv.listen(20)
    log("GT06 tee on", LISTEN, "->", PRIMARY, "+", MIRRORS)
    while True:
        c, a = srv.accept()
        threading.Thread(target=Session(c, a).run, daemon=True).start()


if __name__ == "__main__":
    main()
