#!/usr/bin/env python3
"""GT06 TCP tee: the tracker connects to :5023, every byte is copied to Traccar
AND to the provider server. Traccar's replies go back to the tracker; the provider's
replies are read and dropped. Lets one GT06 tracker feed two platforms at once.
See ORACLE_TRACCAR_SETUP.md."""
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

def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)

def connect(addr):
    s = socket.create_connection(addr, timeout=10)
    s.settimeout(None)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    return s

def close_all(socks):
    for s in socks:
        try: s.shutdown(socket.SHUT_RDWR)
        except Exception: pass
        try: s.close()
        except Exception: pass

def handle(client, addr):
    log("tracker connected", addr)
    try:
        primary = connect(PRIMARY)
    except Exception as e:
        log("Traccar not reachable:", e); client.close(); return
    mirrors = []
    for m in MIRRORS:
        try: mirrors.append(connect(m)); log("  mirror ok", m)
        except Exception as e: log("  mirror failed", m, e)
    all_socks = [client, primary] + mirrors
    dead = threading.Event()

    def up():                       # tracker -> everyone
        try:
            while True:
                d = client.recv(4096)
                if not d: break
                primary.sendall(d)
                for m in list(mirrors):
                    try: m.sendall(d)
                    except Exception:
                        mirrors.remove(m); log("  mirror dropped")
        except Exception: pass
        dead.set()

    def down():                     # Traccar -> tracker
        try:
            while True:
                d = primary.recv(4096)
                if not d: break
                client.sendall(d)
        except Exception: pass
        dead.set()

    def drain(m):                   # provider replies: read and throw away
        try:
            while m.recv(4096): pass
        except Exception: pass

    threading.Thread(target=up, daemon=True).start()
    threading.Thread(target=down, daemon=True).start()
    for m in mirrors:
        threading.Thread(target=drain, args=(m,), daemon=True).start()
    dead.wait()
    close_all(all_socks)
    log("tracker disconnected", addr)

def main():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(LISTEN); srv.listen(20)
    log("GT06 tee on", LISTEN, "->", PRIMARY, "+", MIRRORS)
    while True:
        c, a = srv.accept()
        threading.Thread(target=handle, args=(c, a), daemon=True).start()

if __name__ == "__main__":
    main()
