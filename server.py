"""
TagTrail - web server + JSON API.

    python server.py                  -> http://localhost:8080
    TAGTRAIL_PORT=9000 python server.py
    TAGTRAIL_PASSWORD=secret python server.py   (asks for a password, use this on a VPS)
"""
import csv
import hmac
import io
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
import urllib.request
from functools import wraps
from xml.sax.saxutils import escape

from flask import Flask, Response, jsonify, request, send_from_directory

import analysis
import db
import livestate
import track

HERE = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, static_folder=os.path.join(HERE, "static"), static_url_path="/static")
PASSWORD = os.environ.get("TAGTRAIL_PASSWORD", "")
MAX_HOURS = 24 * 90


# ---------------------------------------------------------------- speed: gzip + caching
# The page (~400 KB), Leaflet (~150 KB) and the track JSON went out uncompressed on every
# open. Through the tunnel / mobile data that was most of the waiting. Text compresses 4-6x.
import gzip as _gzip

_GZ_TYPES = ("text/html", "text/css", "application/javascript", "text/javascript",
             "application/json", "image/svg+xml", "text/plain", "text/csv")
_GZ_MIN = 1024                 # smaller answers are not worth it
_gz_static = {}                # (path, etag) -> compressed bytes, so a file is packed only once


@app.after_request
def _speed(r):
    p = request.path
    if p.startswith("/static/vendor/"):
        r.headers["Cache-Control"] = "public, max-age=2592000"     # Leaflet never changes: keep 30 days
    if (r.status_code != 200 or "Content-Encoding" in r.headers
            or "gzip" not in request.headers.get("Accept-Encoding", "")
            or (r.mimetype or "") not in _GZ_TYPES):
        return r
    r.headers.add("Vary", "Accept-Encoding")
    if r.direct_passthrough:                      # a file from send_from_directory
        key = (p, r.headers.get("ETag"))
        packed = _gz_static.get(key)
        if packed is None:
            r.direct_passthrough = False
            raw = r.get_data()
            if len(raw) < _GZ_MIN:
                return r
            packed = _gzip.compress(raw, 6)
            if key[1]:
                _gz_static[key] = packed
                for k in [k for k in _gz_static if k[0] == p and k != key]:
                    _gz_static.pop(k, None)       # an updated file: forget the old copy
        else:
            r.direct_passthrough = False
    elif r.is_streamed:
        return r
    else:
        raw = r.get_data()
        if len(raw) < _GZ_MIN:
            return r
        packed = _gzip.compress(raw, 4)   # light on the board CPU, almost as small
    r.set_data(packed)
    r.headers["Content-Encoding"] = "gzip"
    r.headers["Content-Length"] = str(len(packed))
    r.headers.pop("Accept-Ranges", None)          # byte ranges of the packed body make no sense
    return r


# ---------------------------------------------------------------- auth
MAX_FAILS = 5                 # wrong passwords allowed per address ...
FAIL_WINDOW_S = 15 * 60       # ... within this time; then that address is locked
LOCK_S = 15 * 60
_fails = {}                   # client address -> [timestamps of wrong passwords]
_locked = {}                  # client address -> unix time the lock ends
_auth_lock = threading.Lock()


def client_ip():
    """Real client address. Tailscale Funnel / Serve proxies from 127.0.0.1 and adds X-Forwarded-For."""
    ip = request.remote_addr or "?"
    if ip in ("127.0.0.1", "::1") and request.headers.get("X-Forwarded-For"):
        ip = request.headers["X-Forwarded-For"].split(",")[0].strip()
    return ip


def _wrong_password(ip):
    now = time.time()
    with _auth_lock:
        recent = [t for t in _fails.get(ip, []) if now - t < FAIL_WINDOW_S] + [now]
        _fails[ip] = recent
        if len(recent) < MAX_FAILS:
            return False
        _locked[ip] = now + LOCK_S
        _fails.pop(ip, None)
    try:                      # tell the owner; never let this break the request
        import events
        with db.session() as c:
            events.emit(c, "*", None, "system", int(now),
                        f"Someone typed a wrong TagTrail password {MAX_FAILS} times from {ip}. That address is blocked for "
                        f"{LOCK_S // 60} minutes. If it was not you, change the password.")
    except Exception as e:
        print(f"[auth] could not send the alert: {e}")
    return True


def _login_page(status, message):
    """Plain page shown when the browser's password box is cancelled or the address is locked.
    Shows the owner's password hint, if one is set."""
    try:
        with db.session() as c:
            hint = db.get_settings(c).get("password_hint", "").strip()
    except Exception:
        hint = ""
    html = ('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><title>TagTrail</title>'
            '<body style="font-family:system-ui,sans-serif;display:grid;place-items:center;min-height:90vh;margin:0;'
            'background:#f1f5f2;color:#14302b"><div style="text-align:center;padding:24px;max-width:360px">'
            f'<h1 style="font-size:22px;margin:0 0 8px">TagTrail</h1><p style="margin:0 0 14px">{escape(message)}</p>'
            + (f'<p style="background:#e6eee9;border-radius:10px;padding:10px 14px;margin:0 0 16px">Password hint: '
               f'<b>{escape(hint)}</b></p>' if hint else "")
            + ('<a href="/" style="display:inline-block;background:#0e7c66;color:#fff;border-radius:999px;padding:10px 20px;'
               'text-decoration:none;font-weight:600">Try again</a>' if status == 401 else "")
            + '</div></body>')
    headers = {"WWW-Authenticate": 'Basic realm="TagTrail"'} if status == 401 else {}
    return Response(html, status, headers, mimetype="text/html")


def protected(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        if PASSWORD:
            ip = client_ip()
            with _auth_lock:
                until = _locked.get(ip, 0)
            if until > time.time():
                mins = int((until - time.time()) // 60) + 1
                r = _login_page(429, f"Too many wrong passwords. Try again in {mins} minute{'s' if mins > 1 else ''}.")
                r.headers["Retry-After"] = str(int(until - time.time()))
                return r
            auth = request.authorization
            given = (auth.password or "") if auth else ""
            if not auth or not hmac.compare_digest(given.encode(), PASSWORD.encode()):
                if auth:                                   # no credentials yet is not a wrong password
                    _wrong_password(ip)
                return _login_page(401, "Password required. Any user name works; only the password is checked.")
            with _auth_lock:
                _fails.pop(ip, None)
        return fn(*a, **kw)
    return wrapper


def body():
    return request.get_json(silent=True) or {}


def time_window():
    """?hours=72  or  ?from=<unix>&to=<unix>"""
    now = int(time.time())
    if request.args.get("from"):
        since = int(float(request.args["from"]))
        until = int(float(request.args.get("to", now)))
    else:
        hours = min(float(request.args.get("hours", 24)), MAX_HOURS)
        since, until = int(now - hours * 3600), now + 60
    return since, until


# ---------------------------------------------------------------- pages
@app.get("/")
@protected
def index():
    # always revalidate: after an update the browser and the phone app must get the new page
    r = send_from_directory(app.static_folder, "index.html")
    r.headers["Cache-Control"] = "no-cache, must-revalidate"
    return r


@app.get("/classic")
@protected
def classic():
    """The previous interface, kept as a fallback while the new one settles in."""
    r = send_from_directory(app.static_folder, "classic.html")
    r.headers["Cache-Control"] = "no-cache, must-revalidate"
    return r


_VERSION = {}
_AUTO = {}                     # is the update timer running? asked from systemd at most every 10 minutes


def _version():
    """The code this process is running: commit, its date and title. Read once per process,
    so an update that has not restarted it yet shows as the old version."""
    if not _VERSION:
        import subprocess
        here = os.path.dirname(os.path.abspath(__file__))
        try:
            out = subprocess.run(["git", "-C", here, "log", "-1", "--format=%h%x1f%ct%x1f%s"],
                                 capture_output=True, text=True, timeout=5).stdout.strip().split("\x1f")
            _VERSION.update(commit=out[0], date=int(out[1]), title=out[2])
        except Exception:
            _VERSION.update(commit="", date=0, title="")
    return dict(_VERSION)


@app.get("/api/version")
@protected
def api_version():
    """What is running, and whether the board updates itself from GitHub (deploy/auto-update.sh,
    every 2 minutes). Pages poll this and reload themselves when the commit changes."""
    import subprocess
    v = _version()
    auto, at = _AUTO.get("v"), _AUTO.get("at", 0)
    if os.name != "nt" and time.time() - at > 600:      # asked every minute by every open page
        try:
            auto = subprocess.run(["systemctl", "is-active", "tagtrail-update.timer"],
                                  capture_output=True, text=True, timeout=5).stdout.strip() == "active"
        except Exception:
            auto = None
        _AUTO.update(v=auto, at=time.time())
    v["auto_update"] = auto
    return jsonify(v)


# ---------------------------------------------------------------- devices
@app.get("/api/devices")
@protected
def api_devices():
    with db.session() as c:
        return jsonify(db.list_devices(c))


@app.patch("/api/devices/<device_id>")
@protected
def api_device_update(device_id):
    b = body()
    with db.session() as c:
        db.update_device(c, device_id, b.get("name"), b.get("color"), b.get("hidden"), b.get("icon"),
                         b.get("night_guard"), b.get("phone"), b.get("power_mode"), b.get("notify"))
        return jsonify(db.list_devices(c))


@app.delete("/api/devices/<device_id>")
@protected
def api_device_remove(device_id):
    with db.session() as c:
        db.remove_device(c, device_id)
        return jsonify(db.list_devices(c))


@app.get("/api/devices/archived")
@protected
def api_devices_archived():
    with db.session() as c:
        return jsonify(db.list_archived_devices(c))


@app.post("/api/devices/<device_id>/archive")
@protected
def api_device_archive(device_id):
    """archived: true -> stop tracking and hide everything about it (history kept); false -> bring it back."""
    on = bool(body().get("archived", True))
    with db.session() as c:
        db.set_archived(c, device_id, on)
        if not on:
            db.set_status(c, locate_now="1")       # check it right away
        return jsonify({"devices": db.list_devices(c), "archived": db.list_archived_devices(c)})


# ---------------------------------------------------------------- extra Google accounts
@app.get("/api/accounts")
@protected
def api_accounts():
    import accounts
    with db.session() as c:
        return jsonify(accounts.listing(c))


@app.post("/api/accounts")
@protected
def api_account_add():
    """{login: <the login file's JSON>, label, consent: true}. The login is stored on the board only."""
    import accounts
    b = body()
    if b.get("consent") is not True:
        return jsonify({"error": "Confirm that it is your account, or that its owner agreed."}), 400
    with db.session() as c:
        try:
            acc = accounts.add(c, b.get("login"), b.get("label"))
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"id": acc, "accounts": accounts.listing(c)})


@app.post("/api/accounts/phone")
@protected
def api_account_phone():
    """Sign-in on the phone, first half: {code: Google's one-time code, consent: true} -> {id, email, url}."""
    import phone_login
    b = body()
    if b.get("consent") is not True:
        return jsonify({"error": "Confirm that it is your account, or that its owner agreed."}), 400
    try:
        return jsonify(phone_login.begin(b.get("code")))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.post("/api/accounts/phone/<pid>")
@protected
def api_account_phone_finish(pid):
    """Second half: {keys: what Google's screen lock page gave, label}. The account is then added."""
    import phone_login
    b = body()
    with db.session() as c:
        try:
            acc, email, tags = phone_login.finish(c, pid, b.get("keys"), b.get("label"))
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
    return jsonify({"id": acc, "email": email, "tags": tags})


@app.post("/api/accounts/<acc>/main")
@protected
def api_account_main(acc):
    """{replace: bool}. This account becomes the main one; the old main one stays as an extra account, or with
    replace is removed (its tags go to the archive with their history). The new login is tried first."""
    import accounts
    import phone_login
    with db.session() as c:
        if not c.execute("SELECT 1 FROM accounts WHERE id=?", (acc,)).fetchone():
            return jsonify({"error": "no such account"}), 404
    try:
        phone_login.check(acc)
        with db.session() as c:
            old = accounts.make_main(c, acc)
            if body().get("replace") is True:
                accounts.remove(c, old)
            return jsonify({"accounts": accounts.listing(c), "devices": db.list_devices(c)})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.delete("/api/accounts/<acc>")
@protected
def api_account_remove(acc):
    import accounts
    with db.session() as c:
        if not accounts.remove(c, acc):
            return jsonify({"error": "no such account"}), 404
        return jsonify({"accounts": accounts.listing(c), "devices": db.list_devices(c)})


@app.get("/api/accounts/login-tool")
@protected
def api_account_tool():
    """The small program that signs in on a PC and makes the login file."""
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in ("google_login.py", "start-login.bat", "start-login.sh"):
            z.write(os.path.join(HERE, "login-tool", name), f"tagtrail-login/{name}")
        z.write(os.path.join(HERE, "chrome_fix.py"), "tagtrail-login/chrome_fix.py")
    return Response(buf.getvalue(), mimetype="application/zip",
                    headers={"Content-Disposition": "attachment; filename=tagtrail-login.zip"})


MANUALS = {"bn": "TagTrail-manual.pdf", "en": "TagTrail-manual-en.pdf"}


@app.get("/api/manual")
@app.get("/api/manual/<lang>")
@protected
def api_manual(lang="bn"):
    """The user guide PDF (docs/, built by docs/manual/build.sh), opened from Me > Help and how to.
    The app shows it straight from GitHub; this copy is for downloads and for when GitHub cannot be reached."""
    if lang not in MANUALS:
        return jsonify({"error": "no guide in that language"}), 404
    return send_from_directory(os.path.join(HERE, "docs"), MANUALS[lang], mimetype="application/pdf", max_age=0,
                               as_attachment=request.args.get("download") == "1")


@app.get("/api/glance")
@protected
def api_glance():
    """The bike in two short lines: the Monitor card and the phone's home screen widget."""
    import features
    with db.session() as c:
        return jsonify(features.glance(c, request.args.get("device")))


@app.get("/api/devices/removed")
@protected
def api_devices_removed():
    with db.session() as c:
        return jsonify(db.list_removed_devices(c))


@app.post("/api/devices/<device_id>/restore")
@protected
def api_device_restore(device_id):
    with db.session() as c:
        db.restore_device(c, device_id)
        return jsonify(db.list_devices(c))


@app.post("/api/devices/refresh")
@protected
def api_devices_refresh():
    with db.session() as c:
        db.set_status(c, refresh_devices="1")
    return jsonify({"ok": True})


# ---------------------------------------------------------------- track
PATH_KEYS = ("ts", "ts_end", "left", "speed", "course", "accuracy", "gap_before", "by", "seen", "own_report", "tag")


def build_track(c, device_id, since, until):
    import roads
    s = db.get_settings(c)
    radius = float(request.args.get("radius", s["stop_radius_m"]))
    minutes = float(request.args.get("min", s["stop_min_minutes"]))
    j = track.journey(c, device_id, since, until, s, radius, minutes)
    places = db.list_places(c)
    for st in j["stops"]:
        st["place"] = analysis.label_place(st["lat"], st["lon"], places)
    # hundreds of points a day: only what `points` does not say already
    path = [{**{k: p[k] for k in PATH_KEYS if p.get(k) is not None}, "lat": round(p["lat"], 6), "lon": round(p["lon"], 6),
             "m": round(p["m"], 1), **({"via": json.loads(p["via"])} if p["via"] else {})} for p in j["path"]]
    roads.want(c, device_id, j["missing"])
    summary = analysis.summarize(j["points"], j["stops"])
    summary.update(distance_m=round(j["m"]), filled_m=round(j["filled_m"]), with_m=round(j["with_m"]), tag_m=round(j["tag_m"]), missing=len(j["missing"]))
    return {"device": device_id, "from": since, "to": until, "points": j["points"], "clean": path, "stops": j["stops"],
            "summary": summary, "params": {"radius_m": radius, "min_minutes": minutes}}


@app.get("/api/track")
@protected
def api_track():
    device_id = request.args.get("device", "")
    since, until = time_window()
    with db.session() as c:
        return jsonify(build_track(c, device_id, since, until))


@app.get("/api/route")
@protected
def api_route():
    """The track of one device with its path along roads, step by step with times (`legs`). For a tag the roads that
    are not known yet are asked for first, which may take some seconds."""
    import gps
    import roads
    device_id = request.args.get("device", "")
    since, until = time_window()
    if not gps.is_gps(device_id):
        try:
            roads.fill(device_id, since, until)
        except Exception as e:                          # no internet, or the road service is busy: later (roads.py)
            print(f"[route] {e}")
    with db.session() as c:
        out = build_track(c, device_id, since, until)
    path = out["clean"]
    out["legs"] = [{"a": a.get("left", a["ts_end"]), "b": b["ts"], "routed": bool(b.get("via")) or not b["gap_before"] and b.get("by") != "line",
                    "gap": b["gap_before"] and not b.get("via"), "coords": [[a["lat"], a["lon"]], *b.get("via", []), [b["lat"], b["lon"]]]}
                   for a, b in zip(path, path[1:])]
    return jsonify(out)


@app.get("/api/points")          # kept for the old UI / scripts
@protected
def api_points():
    return api_track()


# ---------------------------------------------------------------- export
@app.get("/api/export")
@protected
def api_export():
    import gps
    device_id = request.args.get("device", "")
    fmt = request.args.get("format", "csv").lower()
    since, until = time_window()
    with db.session() as c:
        row = c.execute("SELECT name FROM devices WHERE id=?", (device_id,)).fetchone()
        name = row["name"] if row else "tag"
        points = db.get_points(c, device_id, since, until)
    stamp = time.strftime("%Y%m%d-%H%M")
    safe = "".join(ch if ch.isalnum() else "_" for ch in name)

    if fmt == "gpx":
        iso = lambda ts: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))
        pts = "\n".join(
            f'      <trkpt lat="{p["lat"]:.7f}" lon="{p["lon"]:.7f}">'
            + (f'<ele>{p["alt"]}</ele>' if p.get("alt") else "")
            + f'<time>{iso(p["ts"])}</time></trkpt>'
            for p in (track.good_fixes(points) if gps.is_gps(device_id) else analysis.geo_points(points)))
        gpx = ('<?xml version="1.0" encoding="UTF-8"?>\n'
               '<gpx version="1.1" creator="TagTrail" xmlns="http://www.topografix.com/GPX/1/1">\n'
               f'  <trk><name>{escape(name)}</name>\n    <trkseg>\n{pts}\n    </trkseg>\n  </trk>\n</gpx>\n')
        return Response(gpx, mimetype="application/gpx+xml",
                        headers={"Content-Disposition": f"attachment; filename=tagtrail_{safe}_{stamp}.gpx"})

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["time_local", "unix_ts", "lat", "lon", "altitude", "accuracy_m", "own_report", "semantic",
                "speed_kmh", "course", "volts", "satellites", "ignition"])   # last five: GPS trackers only
    for p in points:
        x = p.get("extra") or {}
        w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(p["ts"])), p["ts"],
                    p["lat"], p["lon"], p["alt"], p["accuracy"], p["own_report"], p["semantic"] or "",
                    p.get("speed", ""), p.get("course", ""),
                    x.get("power", ""), x.get("sat", ""), x.get("ignition", "")])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=tagtrail_{safe}_{stamp}.csv"})


# ---------------------------------------------------------------- backup
@app.get("/api/backup")
@protected
def api_backup():
    """A consistent copy of the whole database (history, places, alerts, settings)."""
    import sqlite3
    import tempfile
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        src, dst = db.connect(), sqlite3.connect(tmp)
        src.backup(dst)
        dst.close()
        src.close()
        with open(tmp, "rb") as f:
            data = f.read()
    finally:
        os.unlink(tmp)
    name = f"tagtrail-backup-{time.strftime('%Y%m%d-%H%M')}.db"
    return Response(data, mimetype="application/octet-stream",
                    headers={"Content-Disposition": f"attachment; filename={name}"})


# ---------------------------------------------------------------- places
@app.get("/api/places")
@protected
def api_places():
    with db.session() as c:
        return jsonify(db.list_places(c))


@app.post("/api/places")
@protected
def api_place_add():
    b = body()
    try:
        with db.session() as c:
            db.add_place(c, b.get("name", "Place"), b["lat"], b["lon"], b.get("radius_m", 150), b.get("alert", 0))
            return jsonify(db.list_places(c))
    except (KeyError, ValueError):
        return jsonify({"error": "name, lat and lon are required"}), 400


@app.patch("/api/places/<int:place_id>")
@protected
def api_place_update(place_id):
    with db.session() as c:
        db.update_place(c, place_id, **body())
        return jsonify(db.list_places(c))


@app.delete("/api/places/<int:place_id>")
@protected
def api_place_delete(place_id):
    with db.session() as c:
        db.delete_place(c, place_id)
        return jsonify(db.list_places(c))


# ---------------------------------------------------------------- alerts
@app.get("/api/alerts")
@protected
def api_alerts():
    with db.session() as c:
        before = request.args.get("before")
        if before:      # older page: {alerts, more}
            page = db.list_alerts(c, limit=200, before_id=int(before))
            return jsonify({"alerts": page, "more": len(page) == 200})
        return jsonify(db.list_alerts(c))


@app.get("/api/alerts/count")
@protected
def api_alerts_count():
    with db.session() as c:
        return jsonify({"total": db.count_alerts(c)})


@app.post("/api/alerts/seen")
@protected
def api_alerts_seen():
    """Mark alerts as read: the ids given (alerts the owner has seen), or all of them."""
    ids = body().get("ids")
    with db.session() as c:
        db.mark_alerts_seen(c, ids if isinstance(ids, list) else None)
        return jsonify(db.list_alerts(c))


@app.patch("/api/alerts/<int:alert_id>")
@protected
def api_alert_update(alert_id):
    b = body()
    with db.session() as c:
        db.update_alert(c, alert_id, b.get("seen"), b.get("pinned"))
        return jsonify(db.list_alerts(c))


@app.delete("/api/alerts/<int:alert_id>")
@protected
def api_alert_delete(alert_id):
    with db.session() as c:
        db.delete_alert(c, alert_id)
        return jsonify(db.list_alerts(c))


@app.post("/api/alerts/clear-read")
@protected
def api_alerts_clear_read():
    with db.session() as c:
        n = db.delete_read_alerts(c)
        return jsonify({"deleted": n, "alerts": db.list_alerts(c)})


@app.post("/api/alerts/test")
@protected
def api_alerts_test():
    import events
    with db.session() as c:
        s = db.get_settings(c)
    url = s.get("notify_url", "")
    if not url:
        return jsonify({"ok": False, "error": "Add a notification URL first"}), 400
    msg = "Phone alerts are set up. You will get a message here when a tag needs attention."
    ok = events.send_notification(url, "TagTrail works", msg, token=s.get("notify_token", ""),
                                  silent=True)
    why = (events.LAST_FAIL or {}).get("why", "") if not ok else ""
    out = {"ok": ok, "main": ok, "error": "" if ok else f"Main address failed: {why or 'no answer'}"}
    if s.get("notify_url2") and s.get("notify_url2") != url:
        ok2 = events.send_notification(s["notify_url2"], "TagTrail works (backup)", msg, token=s.get("notify_token2", ""),
                                       silent=True)
        out["backup"] = ok2
        out["ok"] = ok or ok2
    return jsonify(out)


# ---------------------------------------------------------------- settings / status
@app.get("/api/settings")
@protected
def api_settings():
    with db.session() as c:
        return jsonify(_safe_settings(db.get_settings(c)))


def _safe_settings(s):
    """The Traccar password never leaves the server; the app only needs to know it is set."""
    s = dict(s)
    s["traccar_pass"] = "********" if s.get("traccar_pass") else ""
    for k in ("gdrive_key", "gdrive_client_id", "gdrive_client_secret", "gdrive_token"):
        s.pop(k, None)                               # the Drive's key and login never leave the server
    for k in ("notify_token", "notify_token2"):      # ntfy access tokens stay on the board too
        s[k] = "********" if s.get(k) else ""
    return s


@app.post("/api/settings")
@protected
def api_settings_save():
    with db.session() as c:
        values = body()
        for k in ("traccar_pass", "notify_token", "notify_token2"):
            if values.get(k) in ("********",):              # left untouched in the form
                values.pop(k)
        old = db.get_settings(c)
        values.pop("backup_tags", None)
        if values.get("backup_tag", old.get("backup_tag")) != old.get("backup_tag"):
            values["backup_tags"] = track.mate_chosen(old, values["backup_tag"])
        db.set_settings(c, values)
        changed = [k for k, v in values.items() if str(v) != old.get(k)]
        if any(k.startswith(("stop_", "path_", "road_", "backup_tag")) for k in changed):
            track.forget_all(c)                             # distances are computed with these ...
        elif "route_profile" in changed:
            track.forget_all(c, tags_only=True)             # ... and those of the tags with this
        if "gdrive_limit_mb" in changed:
            db.set_status(c, gdrive_date="", gdrive_try=0)  # the next round (about a minute) already keeps to it
        return jsonify(_safe_settings(db.get_settings(c)))


# ---------------------------------------------------------------- GPS trackers (Traccar)
@app.post("/api/gps/test")
@protected
def api_gps_test():
    """Try the Traccar details the user just typed and list what is on that account."""
    import gps
    b = body()
    with db.session() as c:
        s = db.get_settings(c)
    url = (b.get("url") or s.get("traccar_url", "")).strip()
    user = (b.get("user") or s.get("traccar_user", "")).strip()
    # an empty password field means "keep the saved one", so the user never has to retype it
    pw = b.get("password")
    if pw in (None, ""):
        pw = s.get("traccar_pass", "")
    try:
        found = gps.test(url, user, pw)
    except gps.TraccarError as e:
        return jsonify({"ok": False, "error": str(e)}), 200
    except Exception as e:                       # noqa: BLE001 - never 500 on a typo
        return jsonify({"ok": False, "error": str(e) or e.__class__.__name__}), 200
    return jsonify({"ok": True, "devices": found})


@app.post("/api/gps/sync")
@protected
def api_gps_sync():
    """Fetch from Traccar right now instead of waiting for the next round. ?device=<id>: only the new
    positions of that tracker, one small request (Live track asks this every few seconds)."""
    import events
    import gps
    device = request.args.get("device", "")
    with db.session() as c:
        if not gps.config(c)["enabled"]:
            return jsonify({"ok": False, "error": "Switch GPS trackers on first."}), 200
        news = lambda did, name, pts: events.handle_new_points(c, did, name, pts)
        try:
            if gps.known(device):
                return jsonify({"ok": True, "devices": 1, "new": gps.follow(c, on_new=news, device=device)})
            checked, new = gps.poll(c, on_new=news)
        except gps.TraccarError as e:
            db.set_status(c, gps_last_error=str(e))
            return jsonify({"ok": False, "error": str(e)}), 200
        db.set_status(c, gps_last_run=int(time.time()), gps_last_error="", gps_devices=checked)
        return jsonify({"ok": True, "devices": checked, "new": new})


@app.get("/api/day")
@protected
def api_day():
    """One device on one day: distance, engine time, rides, speeds, battery, every engine
    and power change. ?device=<id>&date=YYYY-MM-DD (today when left out)."""
    import features
    with db.session() as c:
        try:
            return jsonify(features.day_summary(c, request.args.get("device", ""), request.args.get("date") or None))
        except ValueError:
            return jsonify({"error": "Bad date, use YYYY-MM-DD."}), 400


@app.route("/api/day/km", methods=["GET", "POST"])
@protected
def api_day_km():
    """The km of one day of a GPS tracker. GET ?device=<id>&date=YYYY-MM-DD: see features.day_km.
    POST {"device", "date", "km": 31.5}: corrected by hand; km null: what the GPS measured again."""
    import datetime
    import features
    import garage
    import gps
    b = request.args if request.method == "GET" else body()
    did, km = str(b.get("device") or ""), b.get("km")
    try:
        day = datetime.date.fromisoformat(str(b.get("date") or ""))
    except ValueError:
        return jsonify({"error": "Bad date, use YYYY-MM-DD."}), 400
    if day > datetime.date.today():
        return jsonify({"error": "That day has not come yet."}), 400
    try:
        km = None if km is None else round(float(km), 2)
        if km is not None and not 0 <= km <= 2000:
            raise ValueError
    except (TypeError, ValueError):
        return jsonify({"error": "Write the km as a number between 0 and 2000, for example 31.5"}), 400
    with db.session() as c:
        if not gps.is_gps(did) or not db.get_device(c, did):
            return jsonify({"error": "Only the km of a GPS tracker can be changed."}), 400
        if request.method == "POST":
            track.set_own_km(c, did, day, km)
            garage.match_meter(c)                           # (the other days that the tracker was silent on)
        return jsonify(features.day_km(c, did, day))


@app.get("/api/address")
@protected
def api_address():
    """Street address for a position (see address.py)."""
    import address
    try:
        lat, lon = float(request.args["lat"]), float(request.args["lon"])
    except (KeyError, ValueError):
        return jsonify({"error": "lat and lon are needed"}), 400
    return jsonify({"text": address.lookup(lat, lon)})


@app.get("/api/calendar")
@protected
def api_calendar():
    """?device=<id>&month=YYYY-MM: distance and engine time for every day of the month."""
    import features
    with db.session() as c:
        try:
            return jsonify(features.calendar(c, request.args.get("device", ""), request.args.get("month") or None))
        except ValueError:
            return jsonify({"error": "Bad month, use YYYY-MM."}), 400


@app.get("/api/day/all")
@protected
def api_day_all():
    """Distance of every device on one day, GPS tracker and tags side by side."""
    import features
    with db.session() as c:
        try:
            return jsonify(features.day_overview(c, request.args.get("date") or None))
        except ValueError:
            return jsonify({"error": "Bad date, use YYYY-MM-DD."}), 400


@app.get("/api/gps/sms")
@protected
def api_gps_sms():
    """The SMS command list, with the server addresses already filled in from Settings.
    The phone sends these, not the server, so they also work when the tracker has no data."""
    import gps
    with db.session() as c:
        return jsonify({"commands": gps.sms_catalogue(c)})


@app.post("/api/devices/<device_id>/text")
@protected
def api_device_text(device_id):
    """Send an SMS-style command over the data link (through Traccar). When the tracker is
    offline this answers ok=false with sms=true, and the app offers to send it by SMS."""
    import gps
    if not gps.is_gps(device_id):
        return jsonify({"ok": False, "error": "This is a Bluetooth tag, not a GPS tracker."}), 200
    text = (body().get("text") or "").strip()
    with db.session() as c:
        try:
            gps.send_text(c, device_id, text)
        except gps.BlockedCommand as e:                 # no SMS fallback for these, ever
            return jsonify({"ok": False, "blocked": True, "sms": False, "error": str(e)}), 200
        except gps.TraccarError as e:
            return jsonify({"ok": False, "sms": True, "error": str(e)}), 200
    return jsonify({"ok": True})


@app.post("/api/sms-in")
@protected
def api_sms_in():
    """An SMS from a tracker, forwarded by the TagTrail phone app as it arrives.
    Body: {"from": "+8801...", "text": "...", "ts": <unix>}. The sender is matched to a
    tracker by the SIM number saved for it (last 10 digits, so 01..., 8801... and +8801...
    all match). The reply is then read exactly like one that came over the internet:
    STATUS# fills in voltage / power source / power mode / engine, WHERE# adds a position."""
    import events
    import gps
    b = body()
    digits = "".join(ch for ch in str(b.get("from", "")) if ch.isdigit())[-10:]
    text = str(b.get("text", ""))[:600]
    ts = int(float(b.get("ts") or time.time()))
    if len(digits) < 8 or not text:
        return jsonify({"ok": False, "error": "from and text are needed"}), 400
    with db.session() as c:
        row = next((r for r in c.execute("SELECT id, name, phone FROM devices WHERE phone != '' AND removed=0")
                    if "".join(ch for ch in r["phone"] if ch.isdigit())[-10:] == digits), None)
        if not row:
            return jsonify({"ok": False, "error": "No tracker has this SIM number."}), 200
        st, wp = gps.record_reply(c, row["id"], ts, text, "sms")
        added = db.insert_points(c, row["id"], [wp]) if wp else []
        if added:
            events.handle_new_points(c, row["id"], row["name"], added)
    return jsonify({"ok": True, "device": row["id"], "status": bool(st), "position": bool(added)})


@app.get("/api/devices/<device_id>/replies")
@protected
def api_device_replies(device_id):
    """What the tracker answered to commands sent over the internet, newest first.
    ?since=<unix> returns only newer ones (the app asks this while waiting for an answer)."""
    since = int(float(request.args.get("since", 0) or 0))
    with db.session() as c:
        rows = c.execute("SELECT ts, text, via FROM tracker_replies WHERE device_id=? AND ts>? ORDER BY ts DESC LIMIT 30",
                         (device_id, since)).fetchall()
    return jsonify([dict(r) for r in rows])


@app.post("/api/devices/<device_id>/locate")
@protected
def api_device_locate(device_id):
    """Wake the GPS if it sleeps and ask for the position. The app then waits for a fix."""
    import gps
    with db.session() as c:
        try:
            return jsonify({"ok": True, **gps.locate(c, device_id)})
        except gps.TraccarError as e:
            return jsonify({"ok": False, "error": str(e)}), 200


@app.post("/api/devices/<device_id>/locate/done")
@protected
def api_device_locate_done(device_id):
    import gps
    with db.session() as c:
        try:
            return jsonify({"ok": True, "restored": gps.locate_done(c, device_id)})
        except gps.TraccarError as e:
            return jsonify({"ok": False, "error": str(e)}), 200


@app.post("/api/devices/<device_id>/command")
@protected
def api_device_command(device_id):
    """Send a tracker one of the commands in gps.COMMANDS (position, engine, alarm)."""
    import gps
    if not gps.is_gps(device_id):
        return jsonify({"ok": False, "error": "This is a Bluetooth tag, not a GPS tracker."}), 200
    key = (body().get("command") or "").strip()
    with db.session() as c:
        try:
            label = gps.send_command(c, device_id, key)
        except gps.TraccarError as e:
            return jsonify({"ok": False, "error": str(e)}), 200
    return jsonify({"ok": True, "sent": label})


@app.get("/api/status")
@protected
def api_status():
    with db.session() as c:
        st = db.get_status(c)
        unseen = c.execute("SELECT COUNT(*) FROM alerts WHERE seen=0 AND device_id NOT IN (SELECT id FROM devices WHERE archived=1)").fetchone()[0]
        newest = c.execute("SELECT MAX(received_at) FROM points").fetchone()[0]
        last_alert = c.execute("SELECT MAX(id) FROM alerts").fetchone()[0]
        state = livestate.signature(c)
    return jsonify({"server_time": int(time.time()), "collector": st, "state": state,
                    "unseen_alerts": unseen, "last_alert": last_alert, "newest_received": newest})


# ---------------------------------------------------------------- watch mode
@app.post("/api/devices/<device_id>/watch")
@protected
def api_device_watch(device_id):
    """Park & watch: remember where the tag is now; the collector alerts when it leaves."""
    b = body()
    with db.session() as c:
        if b.get("on"):
            import features
            features.arm_watch(c, device_id, b.get("radius"))
            db.set_status(c, locate_now="1")            # check it right away and keep checking often
        else:
            db.set_watch(c, device_id, False)
        return jsonify(db.list_devices(c))


@app.post("/api/devices/<device_id>/panic")
@protected
def api_device_panic(device_id):
    """One tap when the bike is gone or something is wrong: Watch on where it is now, ask the
    tracker for a fresh position and its status, and keep asking fast for `panic_min` minutes.
    The UI then opens the share sheet with the live link."""
    import events, features, gps
    now = int(time.time())
    with db.session() as c:
        dev = db.get_device(c, device_id)
        if not dev:
            return jsonify({"error": "no such device"}), 404
        if not dev.get("watch_on"):
            features.arm_watch(c, device_id, None)
        minutes = db.setting_float(c, "panic_min") or 10
        db.set_status(c, **{f"panic_until_{device_id}": now + int(minutes * 60), "locate_now": "1"})
        asked = []
        if gps.is_gps(device_id):
            gps.mark_moved(c, device_id, now)
            for cmd in ("WHERE#", "STATUS#"):
                try:
                    gps.send_text(c, device_id, cmd)
                    asked.append(cmd)
                except Exception as e:
                    print(f"[panic] {cmd}: {e}")
        last = c.execute("SELECT lat, lon, ts FROM points WHERE device_id=? AND lat IS NOT NULL ORDER BY ts DESC LIMIT 1",
                         (device_id,)).fetchone()
        events.emit(c, device_id, None, "panic", now, f"Panic pressed for {dev['name']} - watching and locating fast",
                    last["lat"] if last else None, last["lon"] if last else None)
        return jsonify({"ok": True, "asked": asked, "minutes": minutes,
                        "last": dict(last) if last else None, "devices": db.list_devices(c)})


# ---------------------------------------------------------------- play sound (done by the collector, it holds the Google login)
@app.post("/api/devices/<device_id>/sound")
@protected
def api_device_sound(device_id):
    start = bool(body().get("start", True))
    with db.session() as c:
        db.set_status(c, sound_cmd=f"{'start' if start else 'stop'}:{device_id}", sound_result="", sound_at=0)
    return jsonify({"ok": True})


# ---------------------------------------------------------------- insights
@app.get("/api/stats")
@protected
def api_stats():
    import features
    days = int(min(max(float(request.args.get("days", 30)), 7), 90))
    with db.session() as c:
        return jsonify(features.stats(c, request.args.get("device", ""), days))


@app.post("/api/me/location")
@protected
def api_me_location():
    """This phone's own position: from the page while it is open, and from the app by itself when the
    engine is started or the parked bike moves (Whereabouts.java). So the board can tell 'the bike is riding without you'
    (possible theft). `age`: how many seconds old the position is."""
    import events
    b = request.get_json(silent=True) or {}
    try:
        lat, lon = float(b["lat"]), float(b["lon"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "lat and lon needed"}), 400
    try:
        acc, age = float(b.get("acc") or 50), min(3600.0, max(0.0, float(b.get("age") or 0)))
    except (TypeError, ValueError):
        return jsonify({"error": "bad acc or age"}), 400
    with db.session() as c:
        db.set_status(c, me_loc=json.dumps({"lat": lat, "lon": lon, "acc": round(acc), "ts": int(time.time() - age)}))
        events.phone_located(c)
    return jsonify({"ok": True})


@app.get("/api/guard")
@protected
def api_guard():
    """Asked by the phone app every 15 minutes: no answer, or ok=false, means nobody watches the bike."""
    import features
    with db.session() as c:
        return jsonify(features.guard_state(c))


@app.get("/api/report")
@protected
def api_report():
    """Reports tab. ?device=<id>&from=YYYY-MM-DD&to=YYYY-MM-DD[&limit=km/h][&format=csv]"""
    import features
    lim = request.args.get("limit")
    with db.session() as c:
        try:
            r = features.report(c, request.args.get("device", ""), request.args.get("from") or None,
                                request.args.get("to") or None, float(lim) if lim else None)
        except ValueError:
            return jsonify({"error": "Bad date, use YYYY-MM-DD."}), 400
        name = (db.get_device(c, r["device"]) or {}).get("name") or r["device"]
    if request.args.get("format") != "csv":
        return jsonify(r)
    buf = io.StringIO()
    w = csv.writer(buf)

    def seen(d):        # km of road: as the GPS measured them, and what only the backup tag told while that was silent
        km, told = d.get("gps_km", d.get("km")), d.get("tag_km") or 0
        road, part = d.get("road_km", km), told / km if told else 0
        return [round(road * (1 - part), 2), round(road * part, 2)] if r["gps"] else []
    w.writerow(["date", "km", "rides", "engine_min", "moving_min", "parked_min", "stops",
                "max_speed_kmh", "avg_speed_kmh", f"overspeed_over_{int(r['limit'])}", "volts_min", "volts_max"]
               + ["gps_km", "backup_tag_km"] * r["gps"])
    for d in r["days"]:
        w.writerow([d["date"], d.get("km"), len(d.get("rides") or []), d.get("engine_min"), d.get("moving_min"),
                    d.get("parked_min"), d.get("stops"), d.get("max_speed"), d.get("avg_speed"),
                    len(d.get("overspeed") or []), d.get("volts_min"), d.get("volts_max")] + seen(d))
    t = r["totals"]
    w.writerow(["TOTAL", t["km"], t["rides"], t["engine_min"], t["moving_min"], t["parked_min"], t["stops"],
                t["max_speed"], t["avg_speed"], t["overspeed"], t["volts_min"], t["volts_max"]]
               + [round(sum(x or 0 for x in part), 1) for part in zip(*map(seen, r["days"]))])
    fn = f"tagtrail-report-{name}-{r['from']}-to-{r['to']}.csv".replace(" ", "_")
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={fn}"})


# ---------------------------------------------------------------- check now
@app.post("/api/locate-now")
@protected
def api_locate_now():
    with db.session() as c:
        db.set_status(c, locate_now="1")
    return jsonify({"ok": True})


# ---------------------------------------------------------------- share links (public, read-only, expiring)
@app.get("/api/shares")
@protected
def api_shares():
    with db.session() as c:
        return jsonify(db.list_shares(c))


@app.post("/api/shares")
@protected
def api_share_create():
    b = body()
    try:
        hours = 24 * 365 * 50 if b.get("hours") == "forever" else min(max(float(b.get("hours") or 24), 0.25), 24 * 30)
    except (TypeError, ValueError):
        return jsonify({"error": "Pick how long the link should work"}), 400
    with db.session() as c:
        if not db.get_device(c, b.get("device", "")):
            return jsonify({"error": "Unknown tag"}), 400
        token = secrets.token_urlsafe(16)
        db.add_share(c, token, b["device"], hours)
        return jsonify({"token": token, "shares": db.list_shares(c)})


@app.patch("/api/shares/<token>")
@protected
def api_share_pause(token):
    """Pause / resume one link. A paused link stays the same link but shows nothing."""
    with db.session() as c:
        db.pause_share(c, token, bool(body().get("paused")))
        return jsonify(db.list_shares(c))


@app.post("/api/shares/pause-all")
@protected
def api_shares_pause_all():
    with db.session() as c:
        db.pause_all_shares(c, bool(body().get("paused", True)))
        return jsonify(db.list_shares(c))


@app.post("/api/shares/delete-all")
@protected
def api_shares_delete_all():
    """End every link (of one tag, or all tags) for good, e.g. before handing out new ones."""
    with db.session() as c:
        n = db.delete_all_shares(c, body().get("device") or None)
        return jsonify({"deleted": n, "shares": db.list_shares(c)})


@app.delete("/api/shares/<token>")
@protected
def api_share_delete(token):
    with db.session() as c:
        db.delete_share(c, token)
        return jsonify(db.list_shares(c))


@app.get("/s/<token>")
def share_page(token):
    """Public page for a share link. No password: the random token is the key."""
    return send_from_directory(app.static_folder, "share.html")


@app.get("/s/<token>/data")
def share_data(token):
    import gps
    with db.session() as c:
        sh = db.get_share(c, token)
        if not sh:
            return jsonify({"error": "This link has expired or was stopped."}), 404
        if sh.get("paused"):
            return jsonify({"error": "Sharing is paused by the owner.", "paused": True}), 403
        d = db.get_device(c, sh["device_id"])
        now, since = int(time.time()), int(time.time()) - 6 * 3600
        last = c.execute("SELECT ts, lat, lon, accuracy, own_report FROM points WHERE device_id=? AND lat IS NOT NULL "
                         "ORDER BY ts DESC LIMIT 1", (sh["device_id"],)).fetchone()
        places = db.list_places(c)
        if gps.is_gps(sh["device_id"]):              # the measured path and the spot where it stands, no stray fixes
            here = track.standing(c, sh["device_id"])
            est = analysis.best_estimate([dict(here, ts=here["ts_end"])] if here else [])
            path = track.journey(c, sh["device_id"], since, now + 60)["path"]
            while path and path[-1].get("tag"):      # where only the backup tag was seen since is the owner's to know
                path.pop()
            trail = track.line(path)
        else:
            pts = db.get_points(c, sh["device_id"], since)
            est, trail = analysis.best_estimate(pts), [[p["lat"], p["lon"], p["ts"]] for p in analysis.geo_points(pts)][-300:]
    est = est or (dict(last) | {"radius": last["accuracy"] or 50} if last else None)
    return jsonify({"name": d["name"], "color": d["color"], "icon": d.get("icon"), "expires_at": sh["expires_at"],
                    "last": dict(last) if last else None, "estimate": est,
                    "place": analysis.label_place(est["lat"], est["lon"], places) if est else None,
                    "trail": trail, "now": now})


# ---------------------------------------------------------------- phone alerts, summary, suggestions
@app.post("/api/notify/setup")
@protected
def api_notify_setup():
    """Create a private ntfy.sh topic for this TagTrail (random name = only you know it)."""
    topic = "tagtrail-" + secrets.token_hex(6)
    url = f"https://ntfy.sh/{topic}"
    with db.session() as c:
        s = db.get_settings(c)
        if s.get("notify_token"):     # the main address is the board's own ntfy: this becomes the backup
            db.set_settings(c, {"notify_url2": url})
        else:
            db.set_settings(c, {"notify_url": url})
        return jsonify({"url": url, "topic": topic, "settings": db.get_settings(c)})


@app.get("/api/notify/app")
@protected
def api_notify_app():
    """For the TagTrail phone app's own alerts: every address an alert may go to, in the order
    events.deliver() tries them, with the token to read it. The app listens to all of them, so no
    ntfy app is needed. Only behind the TagTrail login; the app keeps it on the phone."""
    with db.session() as c:
        s = db.get_settings(c)
    found = []
    if s.get("notify_token") and s.get("notify_public"):          # the board's own ntfy, by its internet address
        found.append((s["notify_public"], s["notify_token"]))
    elif (s.get("notify_url") or "").startswith("https://ntfy.sh/"):
        found.append((s["notify_url"], s.get("notify_token") or ""))
    if s.get("notify_backup", "1") == "1" and (s.get("notify_url2") or "").startswith("https://ntfy.sh/"):
        found.append((s["notify_url2"], s.get("notify_token2") or ""))
    sources = []
    for url, token in found:
        server, _, topic = url.rstrip("/").rpartition("/")
        src = {"server": server, "topic": topic, "token": token}
        if server.count("/") == 2 and topic and src not in sources:
            sources.append(src)
    if not sources:
        return jsonify({"ok": False, "error": "the board has no alert address yet - Settings, Phone alerts"}), 400
    return jsonify({"ok": True, "sources": sources, **sources[0]})   # the first one also flat, for app 1.10 and older


@app.post("/api/summary/send")
@protected
def api_summary_send():
    import features
    with db.session() as c:
        text = features.daily_summary(c, force=True)
    return jsonify({"ok": True, "text": text})


@app.post("/api/weekly/send")
@protected
def api_weekly_send():
    import features
    with db.session() as c:
        text = features.weekly_report(c, force=True)
    return jsonify({"ok": True, "text": text})


@app.get("/api/places/suggest")
@protected
def api_places_suggest():
    import features
    with db.session() as c:
        return jsonify(features.suggest_places(c))


@app.post("/api/places/suggest/dismiss")
@protected
def api_places_suggest_dismiss():
    import features
    with db.session() as c:
        features.dismiss_place(c, body().get("key", ""))
        return jsonify(features.suggest_places(c))


# ---------------------------------------------------------------- health
GFMT_DIR = os.environ.get("GFMT_DIR", os.path.join(HERE, "GoogleFindMyTools"))


def _run(*cmd):
    try:
        r = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True, timeout=5)
        return r.stdout.strip() if r.returncode == 0 else None
    except Exception:
        return None


@app.get("/api/health")
@protected
def api_health():
    """Everything the 'System' page needs to say in plain words what is wrong and how to fix it.
    Returns facts only; the UI turns them into sentences (Bangla or English)."""
    now = int(time.time())
    with db.session() as c:
        st = db.get_status(c)
        poll = db.setting_float(c, "poll_seconds")
        devices = db.list_devices(c)
        n_points = c.execute("SELECT COUNT(*) FROM points").fetchone()[0]
        db_settings = db.get_settings(c)
    du = shutil.disk_usage(HERE)
    head = _run("git", "rev-parse", "--short", "HEAD")
    upstream = _run("git", "rev-parse", "--short", "@{u}")
    return jsonify({
        "now": now,
        "mode": st.get("mode", ""),
        "collector": {"last_run": int(st.get("last_run") or 0), "alive": int(st.get("alive") or 0),
                      "last_error": st.get("last_error", ""),
                      "poll_seconds": poll, "can_restart": os.name != "nt"},
        "tags": [{"id": d["id"], "name": d["name"], "last_ts": d["last_ts"], "last_check": d.get("last_check"),
                  "last_error": d.get("last_error") or "", "last_result": d.get("last_result") or "",
                  "n_points": d["n_points"]} for d in devices],
        "login": {"gfmt": os.path.isdir(GFMT_DIR),
                  "secrets": os.path.isfile(os.path.join(GFMT_DIR, "Auth", "secrets.json"))},
        "disk": {"free_mb": du.free // 2**20, "total_mb": du.total // 2**20},
        "db": {"size_mb": round(os.path.getsize(db.DB_PATH) / 2**20, 1) if os.path.exists(db.DB_PATH) else 0,
               "points": n_points},
        "version": {"commit": head, "date": _run("git", "log", "-1", "--format=%ct", "HEAD"),
                    "upstream": upstream,
                    "auto_update": _run("systemctl", "is-active", "tagtrail-update.timer")},
        "refresh": {"result": st.get("refresh_result", ""), "at": int(st.get("refresh_at") or 0)},
        "notify": bool(db_settings.get("notify_url")),
        "notify_fail": (lambda v: json.loads(v) if v else None)(st.get("notify_fail")),
        "notify_ok": int(st.get("notify_ok") or 0),
        "notify_via": st.get("notify_via", ""),
        "notify_selfhosted": bool(db_settings.get("notify_token")),
        "notify_backup": bool(db_settings.get("notify_url2")) and db_settings.get("notify_backup", "1") == "1",
        "gps": {"enabled": db_settings.get("traccar_enabled") == "1",
                "url": db_settings.get("traccar_url", ""),
                "configured": bool(db_settings.get("traccar_url") and db_settings.get("traccar_user")),
                "last_run": int(st.get("gps_last_run") or 0),
                "last_error": st.get("gps_last_error", ""),
                "devices": int(st.get("gps_devices") or 0),
                "interval": db_settings.get("traccar_poll_seconds", "30")},
        "board": _board(),
        "backup": {"at": int(st.get("backup_at") or 0), "count": len(__import__("features").list_backups()),
                   "drive": any(db_settings.get(k) for k in ("gdrive_token", "gdrive_script", "gdrive_remote")), "drive_at": int(st.get("gdrive_at") or 0),
                   "drive_error": st.get("gdrive_error", ""),
                   "drive_full": st.get("gdrive_full", "") if db_settings.get("gdrive_token") or db_settings.get("gdrive_script") else ""},
        "started": int(st.get("started") or 0),
    })


def _board():
    """Temperature and uptime on Linux boards (Tinker Board, Raspberry Pi). None elsewhere."""
    temp = up = None
    try:
        temps = []
        for z in os.listdir("/sys/class/thermal"):
            if z.startswith("thermal_zone"):
                with open(f"/sys/class/thermal/{z}/temp") as f:
                    temps.append(int(f.read().strip()) / 1000)
        temp = round(max(temps), 1) if temps else None
    except Exception:
        pass
    try:
        with open("/proc/uptime") as f:
            up = int(float(f.read().split()[0]))
    except Exception:
        pass
    return {"temp_c": temp, "uptime_s": up}


@app.get("/api/backups")
@protected
def api_backups():
    import features
    return jsonify(features.list_backups())


@app.post("/api/backups")
@protected
def api_backup_now():
    import features
    with db.session() as c:
        features.daily_backup(c, force=True)
    return jsonify(features.list_backups())


@app.get("/api/backups/<name>")
@protected
def api_backup_file(name):
    import features
    if not (name.startswith("tagtrail-") and name.endswith(".db")) or "/" in name or ".." in name:
        return jsonify({"error": "Unknown backup"}), 404
    return send_from_directory(features.BACKUP_DIR, name, as_attachment=True)


@app.get("/api/heat")
@protected
def api_heat():
    import features
    days = int(min(max(float(request.args.get("days", 30)), 1), 365))
    with db.session() as c:
        return jsonify(features.heat(c, request.args.get("device", ""), days))


@app.post("/api/collector/restart")
@protected
def api_collector_restart():
    with db.session() as c:
        db.set_status(c, restart_collector="1")
    return jsonify({"ok": True})


# ---------------------------------------------------------------- Google Maps Platform tiles
_tile_sessions = {}  # map type -> (session, expiry)


# ---------------------------------------------------------------- Garage (bike care)
def _gerr(e, code=400):
    return jsonify({"error": str(e).strip("'\"")}), code


@app.get("/api/garage")
@protected
def api_garage():
    """Everything the Garage page shows first: summary, what is due, rules, papers, files."""
    import drive, garage
    with db.session() as c:
        st = db.get_status(c)
        return jsonify({"summary": garage.summary(c), "rules": garage.list_rules(c), "docs": garage.list_docs(c),
                        "doc_kinds": garage.doc_kinds(c), "files_mb": garage.files_size_mb(),
                        "sheet": {"url": db.get_settings(c).get("gsheet_url", ""), "script": db.get_settings(c).get("gsheet_script", ""),
                                  "at": int(st.get("gsheet_at") or 0), "error": st.get("gsheet_error", ""),
                                  "last": json.loads(st.get("gsheet_last") or "{}")},
                        "drive": {"old": drive.old_folder(c), "remote": db.get_settings(c).get("gdrive_remote", ""), "script": db.get_settings(c).get("gdrive_script", ""),
                                  "login": bool(db.get_settings(c).get("gdrive_token")), "client": bool(db.get_settings(c).get("gdrive_client_id")),
                                  "account": st.get("gdrive_account", ""), "mb": st.get("gdrive_mb", ""), "at": int(st.get("gdrive_at") or 0),
                                  "error": st.get("gdrive_error", ""), "full": st.get("gdrive_full", ""),
                                  "used": st.get("gdrive_used", ""), "every": int(st.get("gdrive_every") or 1), "days": int(st.get("gdrive_days") or 30), "rclone": bool(__import__("shutil").which("rclone"))}})


@app.get("/api/garage/log")
@protected
def api_garage_log():
    import garage
    with db.session() as c:
        return jsonify(garage.list_log(c, request.args.get("q", ""), request.args.get("cat", ""), request.args.get("year", "")))


@app.post("/api/garage/reserve")
@protected
def api_garage_reserve():
    """{"on": true}: the bike went on reserve just now, or at "odo". {"on": false}: it is not on reserve."""
    import garage
    with db.session() as c:
        try:
            garage.set_reserve(c, body().get("on") is True, garage._num(body().get("odo")))
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"ok": True})


@app.get("/api/garage/odo")
@protected
def api_garage_odo():
    """The odometer on ?date=, for an entry written down later."""
    import garage
    with db.session() as c:
        return jsonify({"odo": garage.odo_on(c, request.args.get("date"))})


@app.post("/api/garage/log")
@protected
def api_garage_log_add():
    import garage
    try:
        with db.session() as c:
            eid = garage.add_entry(c, body())
            said = _after_reading(c, eid)
    except ValueError as e:
        return _gerr(e)
    _sheet_soon()
    return jsonify({"ok": True, "id": eid, **said})


def _after_reading(c, eid):
    """What a reading typed with this entry changed, and how it compares with the GPS."""
    import garage
    garage.match_meter(c)
    fixed, last = garage.put_right(c, eid), garage.meter_ratio(c)["last"]
    return {"fixed": fixed, "check": last if last and last["id"] == eid else None}


def _sheet_soon():
    """Send a new entry to the Google Sheet right away (in the background), if the Apps Script is set."""
    import garage, threading

    def run():
        try:
            with db.session() as c:
                if (db.get_settings(c).get("gsheet_script") or "").strip():
                    garage.push_sheet(c)
        except Exception as e:
            print(f"[sheet] push: {e}")
    threading.Thread(target=run, daemon=True).start()


@app.post("/api/garage/sheet")
@protected
def api_garage_sheet_sync():
    """Sync with the Google Sheet now: send new TagTrail entries, read new / changed form answers."""
    import garage
    with db.session() as c:
        r = garage.sync_sheet(c, force=True)
    if r is None:
        return _gerr("Add the sheet link or the Apps Script URL first")
    return jsonify(r)


@app.get("/api/garage/sheet/script")
@protected
def api_garage_sheet_script():
    import garage
    with db.session() as c:
        return Response(garage.apps_script(c), mimetype="text/plain")


@app.patch("/api/garage/log/<int:eid>")
@protected
def api_garage_log_edit(eid):
    import garage
    try:
        with db.session() as c:
            garage.update_entry(c, eid, body())
            return jsonify({"ok": True, **_after_reading(c, eid)})
    except (ValueError, KeyError) as e:
        return _gerr(e)


@app.delete("/api/garage/log/<int:eid>")
@protected
def api_garage_log_delete(eid):
    import garage
    with db.session() as c:
        garage.delete_entry(c, eid)
        garage.match_meter(c)
        return jsonify({"ok": True})


@app.post("/api/garage/import")
@protected
def api_garage_import():
    """Upload the Google Form sheet (.xlsx) or a CSV. Entries already there are skipped."""
    import garage
    f = request.files.get("file")
    if not f:
        return _gerr("Choose a file")
    try:
        with db.session() as c:
            return jsonify({"ok": True, **garage.import_rows(c, f.filename, f.read(), request.form.get("replace") == "1")})
    except ValueError as e:
        return _gerr(e)
    except Exception as e:
        return _gerr(f"Could not read that file: {e}")


@app.get("/api/garage/export")
@protected
def api_garage_export():
    import garage
    day = time.strftime("%Y-%m-%d")
    with db.session() as c:
        if request.args.get("format") == "xlsx":
            data = garage.export_xlsx(c)
            if data:
                return Response(data, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                headers={"Content-Disposition": f'attachment; filename="bike-log-{day}.xlsx"'})
        return Response(garage.export_csv(c), mimetype="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="bike-log-{day}.csv"'})


@app.post("/api/garage/rules")
@app.patch("/api/garage/rules/<int:rid>")
@protected
def api_garage_rule(rid=None):
    import garage
    try:
        with db.session() as c:
            garage.save_rule(c, body(), rid)
            return jsonify(garage.list_rules(c))
    except (ValueError, TypeError) as e:
        return _gerr(e)


@app.delete("/api/garage/rules/<int:rid>")
@protected
def api_garage_rule_delete(rid):
    import garage
    with db.session() as c:
        garage.delete_rule(c, rid)
        return jsonify(garage.list_rules(c))


@app.get("/api/garage/docs")
@protected
def api_garage_docs():
    """The Documents tab: every paper with its files, and the kinds to pick from (built-in + custom)."""
    import garage
    with db.session() as c:
        return jsonify({"docs": garage.list_docs(c), "kinds": garage.doc_kinds(c), "files_mb": garage.files_size_mb(),
                        "joyride_dates": garage.joyride_dates(c)})


@app.post("/api/garage/docs")
@app.patch("/api/garage/docs/<int:did>")
@protected
def api_garage_doc(did=None):
    import garage
    try:
        with db.session() as c:
            new = garage.save_doc(c, body(), did)
            return jsonify({"id": new, "docs": garage.list_docs(c)})
    except (ValueError, TypeError) as e:
        return _gerr(e)


@app.post("/api/garage/docs/upload")
@protected
def api_garage_doc_upload():
    """Documents tab: one PDF / photo for a document (doc_id) or for a new one (no doc_id). A PDF is
    read and fills the document; replace=1 makes it the current version (older files are kept)."""
    import garage
    f = request.files.get("file")
    if not f:
        return _gerr("Choose a file")
    did = request.form.get("doc_id", "")
    try:
        with db.session() as c:
            r = garage.doc_from_file(c, f.filename, f.stream, f.mimetype, int(did) if did.isdigit() else None,
                                     request.form.get("replace") == "1", request.form.get("fill") == "empty")
            return jsonify({"ok": True, **r, "docs": garage.list_docs(c)})
    except ValueError as e:
        return _gerr(e)


@app.delete("/api/garage/docs/<int:did>")
@protected
def api_garage_doc_delete(did):
    import garage
    with db.session() as c:
        garage.delete_doc(c, did)
        return jsonify(garage.list_docs(c))


@app.get("/api/garage/files")
@protected
def api_garage_files():
    import garage
    with db.session() as c:
        return jsonify(garage.list_files(c))


@app.post("/api/garage/files")
@protected
def api_garage_file_upload():
    """One or more files (field 'file'), optionally for a log entry (log_id) or a paper (doc_id)."""
    import garage
    files = request.files.getlist("file")
    if not files:
        return _gerr("Choose a file")
    num = lambda k: int(request.form[k]) if (request.form.get(k) or "").isdigit() else None
    try:
        with db.session() as c:
            ids = [garage.save_file(c, f.filename, f.stream, f.mimetype, num("log_id"), num("doc_id"), request.form.get("note", ""))
                   for f in files]
            return jsonify({"ok": True, "ids": ids, "files": garage.list_files(c)})
    except ValueError as e:
        return _gerr(e)


@app.get("/api/garage/files/<int:fid>")
@protected
def api_garage_file(fid):
    import garage
    with db.session() as c:
        f = garage.get_file(c, fid)
    if not f:
        return _gerr("No such file", 404)
    inline = request.args.get("download") != "1"
    return send_from_directory(garage.FILES_DIR, f["stored"], as_attachment=not inline, download_name=f["name"],
                               mimetype=f["mime"] or None, max_age=86400)


@app.patch("/api/garage/files/<int:fid>")
@protected
def api_garage_file_edit(fid):
    import garage
    with db.session() as c:
        garage.update_file(c, fid, body())
        return jsonify(garage.list_files(c))


@app.delete("/api/garage/files/<int:fid>")
@protected
def api_garage_file_delete(fid):
    import garage
    with db.session() as c:
        garage.delete_file(c, fid)
        return jsonify(garage.list_files(c))


@app.post("/api/garage/check")
@protected
def api_garage_check():
    """Run the reminder check now (normally once a day after 9 am)."""
    import garage
    with db.session() as c:
        garage.update_gps_km(c)
        return jsonify({"sent": garage.reminder_check(c, force=True), "due": garage.due_items(c)})


@app.get("/api/drive/script")
@protected
def api_drive_script():
    import drive
    with db.session() as c:
        return Response(drive.script(c), mimetype="text/plain")


@app.post("/api/drive/connect")
@protected
def api_drive_connect():
    """{"url": web app address}: checked first, saved only when the script answers. Empty = disconnect."""
    import drive
    url = (body().get("url") or "").strip()
    with db.session() as c:
        k = drive.key(c)
    try:
        who = drive.hello(url, k) if url else {}
    except Exception as e:
        return _gerr(e)
    with db.session() as c:
        db.set_settings(c, {"gdrive_script": url})
        if not db.get_settings(c).get("gdrive_token"):      # the Google login goes first: its state is what the page shows
            db.set_status(c, gdrive_error="", gdrive_account=who.get("account", ""), gdrive_try=0, gdrive_date="")
    return jsonify({"ok": True, "account": who.get("account", "")})


@app.post("/api/drive/login")
@protected
def api_drive_login():
    """Start a Google login: {"client_id", "client_secret"}, both empty = the ones already saved. Gives the code to type at Google."""
    import gdrive
    b = body()
    cid, secret = (b.get("client_id") or "").strip(), (b.get("client_secret") or "").strip()
    with db.session() as c:
        s = db.get_settings(c)
    if not cid and not secret:
        cid, secret = s.get("gdrive_client_id", ""), s.get("gdrive_client_secret", "")
    try:
        j = gdrive.start(cid, secret)
    except (ValueError, OSError, KeyError) as e:
        return _gerr(e)
    with db.session() as c:
        db.set_status(c, gdrive_login=json.dumps({**j, "id": cid, "secret": secret, "next": 0}))
    return jsonify({k: j[k] for k in ("user_code", "url", "wait", "until")})


@app.post("/api/drive/login/check")
@protected
def api_drive_login_check():
    """Has the owner typed the code and allowed it? {"state": "none" | "waiting" | "done"}"""
    import gdrive
    with db.session() as c:
        p = json.loads(db.get_status(c).get("gdrive_login") or "{}")
    now = time.time()
    if not p:
        return jsonify({"state": "none"})
    if now > p["until"]:
        with db.session() as c:
            db.set_status(c, gdrive_login="")
        return _gerr("The code is too old. Start again.")
    if now < p["next"]:
        return jsonify({"state": "waiting"})
    try:
        r = gdrive.finish(p["id"], p["secret"], p["device_code"])
        if r is None or r == "slow":
            p["wait"] += 5 if r else 0
            p["next"] = now + p["wait"] - 1
            with db.session() as c:
                db.set_status(c, gdrive_login=json.dumps(p))
            return jsonify({"state": "waiting", "wait": p["wait"]})
        new = {"gdrive_client_id": p["id"], "gdrive_client_secret": p["secret"], "gdrive_token": r["refresh_token"]}
        account = gdrive.Login(new, r.get("access_token")).account()
    except OSError:
        return jsonify({"state": "waiting"})          # no internet for a moment
    except ValueError as e:
        with db.session() as c:
            db.set_status(c, gdrive_login="")
        return _gerr(e)
    with db.session() as c:
        db.set_settings(c, new)
        db.set_status(c, gdrive_login="", gdrive_error="", gdrive_account=account, gdrive_try=0, gdrive_date="")
    return jsonify({"state": "done", "account": account})


@app.delete("/api/drive/login")
@protected
def api_drive_logout():
    """Log out of Google. The copies stay in Drive; a script connected before takes over again."""
    import gdrive
    with db.session() as c:
        token = gdrive.forget(c)
        db.set_status(c, gdrive_login="", gdrive_error="", gdrive_account="", gdrive_try=0, gdrive_date="")
    if token:
        gdrive.revoke(token)
    return jsonify({"ok": True})


@app.post("/api/garage/drive")
@protected
def api_garage_drive():
    """Back up everything to Google Drive now. {"fresh": true}: without counting on the script's old folder (drive.py)."""
    import garage, features
    fresh = bool(body().get("fresh"))
    with db.session() as c:
        db.set_status(c, gdrive_busy=int(time.time()), gdrive_error="")

    def run():                       # minutes for the first copy: the page asks how it goes (GET below)
        try:
            with db.session() as c:
                path = features.daily_backup(c, force=True)
                c.commit()
                r = garage.drive_backup(c, path, force=True, fresh=fresh)
                if not r.get("ok"):
                    db.set_status(c, gdrive_error=str(r.get("error") or r.get("why") or "failed")[:300])
        except Exception as e:
            with db.session() as c:
                db.set_status(c, gdrive_error=str(e)[:300])
        finally:
            with db.session() as c:
                db.set_status(c, gdrive_busy=0)
    threading.Thread(target=run, daemon=True).start()
    return jsonify({"started": True})


@app.get("/api/garage/drive")
@protected
def api_garage_drive_state():
    with db.session() as c:
        st = db.get_status(c)
    return jsonify({"busy": time.time() - float(st.get("gdrive_busy") or 0) < 3600, "at": int(st.get("gdrive_at") or 0),
                    "error": st.get("gdrive_error", ""), "full": st.get("gdrive_full", ""), "mb": st.get("gdrive_mb", "")})


# ---------------------------------------------------------------- theft mode
@app.get("/api/theft")
@protected
def api_theft():
    import features
    with db.session() as c:
        return jsonify({"mode": features.theft_mode(c)})


@app.post("/api/theft")
@protected
def api_theft_set():
    """{"device": id, "hours": 12} starts theft mode, {"on": false} stops it."""
    import features
    b = body()
    with db.session() as c:
        if b.get("on") is False:
            features.stop_theft_mode(c, keep_link=bool(b.get("keep_link")))
            return jsonify({"mode": None, "devices": db.list_devices(c)})
        try:
            m = features.start_theft_mode(c, b.get("device") or "", b.get("hours") or 12)
        except KeyError:
            return _gerr("Pick the bike first", 404)
        return jsonify({"mode": m, "devices": db.list_devices(c), "shares": db.list_shares(c)})


@app.get("/api/tiles/<kind>")
@protected
def api_tiles(kind):
    """If a Maps Platform key is set, create (and cache) a Map Tiles API session
    and return an official tile URL template. Otherwise the UI uses the free tiles."""
    if kind not in ("roadmap", "satellite", "hybrid"):
        return jsonify({"error": "unknown map type"}), 400
    with db.session() as c:
        key = db.get_settings(c).get("maps_api_key", "")
    if not key:
        return jsonify({"url": None})
    cached = _tile_sessions.get((key, kind))
    if not cached or cached[1] - 300 < time.time():
        payload = {"mapType": "satellite" if kind != "roadmap" else "roadmap", "language": "en-US", "region": "BD"}
        if kind == "hybrid":
            payload["layerTypes"] = ["layerRoadmap"]
        req = urllib.request.Request(f"https://tile.googleapis.com/v1/createSession?key={key}",
                                     data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            res = json.loads(urllib.request.urlopen(req, timeout=10).read())
        except Exception as e:
            return jsonify({"url": None, "error": f"Map Tiles API session failed: {e}"})
        cached = (res["session"], int(res.get("expiry", time.time() + 86400)))
        _tile_sessions[(key, kind)] = cached
    return jsonify({"url": f"https://tile.googleapis.com/v1/2dtiles/{{z}}/{{x}}/{{y}}?session={cached[0]}&key={key}",
                    "attribution": "Map data &copy; Google"})


if __name__ == "__main__":
    db.init()
    port = int(os.environ.get("TAGTRAIL_PORT", 8080))
    host = os.environ.get("TAGTRAIL_HOST", "0.0.0.0")
    print(f"TagTrail running on http://localhost:{port}" + ("  (password protected)" if PASSWORD else ""))
    app.run(host=host, port=port, debug=False, threaded=True)
