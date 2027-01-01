"""
TagTrail - SQLite storage layer.

Tables:
  devices   - every tag we know about (Google canonic id, name, map color)
  points    - location history (one row per decrypted report, duplicates ignored)
  places    - named places (Home, Office ...) that can also act as geofences
  presence  - is device X currently inside place Y (for enter/exit alerts)
  alerts    - enter / exit events produced by the collector
  settings  - key/value app settings (stop radius, retention, notify url ...)
  status    - collector heartbeat (last run, last error)
"""
import datetime
import json
import os
import sqlite3
import time
from contextlib import contextmanager

DB_PATH = os.environ.get("TAGTRAIL_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "tagtrail.db"))

PALETTE = ["#1f6feb", "#e8590c", "#2f9e44", "#ae3ec9", "#0c8599", "#c2255c", "#5c940d", "#f08c00"]

DEFAULT_SETTINGS = {
    "stop_radius_m": "60",        # points within this radius are one stop
    "stop_min_minutes": "10",     # must stay at least this long to count as a stop
    "retention_days": "90",       # older points are pruned
    "poll_seconds": "10",         # collector interval (seconds, minimum 10)
    "notify_url": "",             # optional: ntfy.sh topic URL or any webhook (POST text)
    "notify_token": "",           # access token for notify_url (the board's own ntfy, deploy/ntfy.sh)
    "notify_public": "",          # the phone's address of the board's own ntfy topic (via Funnel)
    "notify_url2": "",            # backup push address, used only when notify_url fails
    "notify_token2": "",          # its token, if it needs one
    "move_alert_m": "0",
    "path_max_speed_kmh": "120",  # path cleaning: faster jumps are treated as bad reports
    "path_max_accuracy_m": "200", # path cleaning: reports less accurate than this are ignored
    "path_gap_minutes": "30",     # path cleaning: no line across gaps longer than this          # anti-theft: alert when a tag moves more than this many metres (0 = off)
    "maps_api_key": "",           # optional: Google Maps Platform key (Map Tiles API)
    "my_phone": "",               # device id of the owner's own phone, used for "distance from your phone"
    "idle_poll_seconds": "300",   # adaptive polling: tags that have not moved are checked this often
    "silent_hours": "12",         # alert when a tag sends no report for this long (0 = off)
    "watch_radius_m": "150",      # Watch mode: alert when the tag moves farther than this from where it was parked
    "daily_summary": "1",         # send yesterday's summary every morning (1 = on)
    "summary_hour": "8",          # local hour for the daily summary
    "weekly_report": "1",         # last week's report once a week (1 = on)
    "weekly_day": "fri",          # which day it comes (mon..sun), at summary_hour
    "night_guard_start": "23",    # Night guard: Watch turns on by itself at this hour ...
    "night_guard_end": "7",       # ... and off again at this hour (for tags with Night guard on)
    "quiet_hours": "0",           # 1 = ordinary alerts arrive silently at night (theft alerts never do)
    "quiet_start": "23",
    "quiet_end": "7",
    "route_profile": "bike",      # road route on the map: bike, car or foot
    "road_measure": "1",          # 1 = where two fixes are far apart, and for a tag, count the length of the road between them
    "password_hint": "",          # shown on the login page after Cancel (keep it cryptic)
    "public_url": "",             # address people outside can open (Tailscale Funnel), used for share links
    "traccar_enabled": "0",       # GPS trackers: 1 = also collect from a Traccar server
    "traccar_url": "https://demo.traccar.org",   # the address you log in to
    "traccar_user": "",           # Traccar account email
    "traccar_pass": "",           # Traccar account password
    "gps_on_sec": "10",           # ... how often it should report while the engine runs (TIMER T1), seconds
    "traccar_poll_seconds": "30", # how often to ask Traccar for new positions
    "ignition_alert": "1",        # GPS trackers: alert when the engine is started or switched off
    "low_volt_alert": "0",        # GPS trackers: alert below this vehicle voltage (0 = off)
    "speed_alert_kmh": "0",       # GPS trackers: alert above this speed (0 = off)
    "report_speed_kmh": "60",     # Reports: speed counted as overspeed when no speed alert is set
    "notify_mute": "{}",          # (old form of notify_prefs, still read)
    "gsheet_url": "",             # Google Sheet share link of the bike log (Form Responses 1): new form answers come in
    "gsheet_script": "",          # Apps Script web app URL on that sheet: reads and also writes TagTrail entries
    "gsheet_secret": "",          # shared secret in that Apps Script (made by TagTrail)
    "gdrive_script": "",          # web app address of the owner's backup script (drive.py)
    "gdrive_key": "",             # the key inside that script (made by TagTrail, never shown on a page)
    "gdrive_client_id": "",       # the owner's own Google client for the Drive login (gdrive.py)
    "gdrive_client_secret": "",   # ... and its secret; never shown on a page
    "gdrive_token": "",           # the Drive login itself; never shown on a page
    "gdrive_limit_mb": "500",     # the most the backup may take in the Drive (drive.py)
    "gdrive_remote": "",          # rclone remote + folder for the Google Drive backup, e.g. gdrive:TagTrail
    "unusual_from": "1",          # rides starting between these hours count as unusual (theft alert)
    "unusual_to": "5",
    "unusual_alert": "1",         # alert when the bike moves at an hour it is almost never ridden
    "theft_mode": "",             # JSON {device, until, share} while theft mode is on
    "notify_prefs": "{}",         # JSON {device_id or "*": {alert group: on/off}} - only changed switches; see events.GROUPS
    "theft_sound": "0",           # 1 = theft alerts (events.THEFT_SOUND) with the normal notification tone; all others only vibrate
    "away_alert": "1",            # GPS: bike moving while the owner's phone is somewhere else -> possible theft
    "away_m": "500",              # ... counted as "not with you" beyond this distance
    "trip_alert": "1",            # GPS trackers: alert when the bike leaves its spot and when it stops somewhere new
    "trip_alert_m": "200",        # ... counted as "left" after moving this far from where it stood
    "device_alarm_alert": "1",    # GPS trackers: pass on the tracker's own alarms (power cut, SOS, shock)
    "traccar_port": "5023",       # the protocol port on your Traccar server (GT06 = 5023)
    "sms_alt_name": "TrackerKing",            # the maker's own platform, for the "switch back" SMS
    "sms_alt_server": "43.155.30.101,8305",   # its address and port
    "tee_public_server": "",      # public "host,port" of gt06-tee on the board (feeds Traccar + maker together)
    "default_device": "",         # which tracker the app opens on
    "dash_tiles": "today_km,top_speed,rides,updated",   # Today card tiles, in order
    "tank_l": "",                # litres from reserve to full; empty = learnt from the refuels (starts at 13.8)
    "fuel_kmpl": "",             # km/L typed by the owner; empty = worked out from the refuels
    "reserve_l": "2.2",            # what the reserve holds; never counted in the km left
    "meter_pct": "",             # the bike's meter counts so many % more than the road; empty = learnt from the readings
    "km_like_meter": "1",        # 1 = the km on every screen count like the bike's meter, 0 = the length of the road
    "bike_facts": "{}",          # JSON {reg, chassis, engine, model, owner, phone}: Emergency page, wins over the papers
    "show_nav_all": "0",         # 1 = Devices in the bottom menu too
    "show_me_links": "0",        # double entries hidden to keep the screens short; Settings > Extra items shows them again
    "show_me_alerts": "0",
    "show_last_fuel": "0",
    "show_garage_more": "0",
    "show_fleet_chart": "0",
    "show_address": "1",
    "auto_power_mode": "0",       # 1 = re-send the chosen power saving mode by itself when the tracker drops it
    "park_move_alert": "loud",    # bike moved while parked: loud (urgent) | quiet (low priority) | off
    "guard_enabled": "1",         # smart parked guard: poll WHERE# over the internet while the engine is off
    "guard_base_min": "60",       # parked and still: check every this many minutes
    "guard_settled_min": "180",   # still for a long time: back off to this many minutes
    "guard_settle_hours": "2",    # "a long time" = still for this many hours
    "guard_move_sec": "15",       # moving: check every this many seconds
    "guard_move_m": "40",         # a jump bigger than this between fixes counts as movement
    "guard_move_window_min": "3", # after movement, keep polling fast for this long
    "notify_backup": "1",         # main push address fails -> try notify_url2 (e.g. ntfy.sh)
    "auto_saver": "1",
    "auto_arm": "1",              # parked 10 min and the shock alarm not armed: arm it (DEFENSE,1# + SENALM,ON,0#)            # parked on its own cell: wake the tracker less as the battery empties
    "panic_min": "10",            # Panic button: keep locating fast this long
    "offline_alert_min": "30",    # GPS tracker off the internet this long -> alert (urgent while parked); 0 = off
    "red_on_ignition": "0",       # 1 = the tracker's 12 V wire is on the ignition line: own battery with the key off is normal
    "status_poll_minutes": "10",  # ask connected trackers for STATUS# (voltage, power mode) this often; 0 = never
    "clock_12h": "1",             # show times as 9:05 PM instead of 21:05          # look up the street address of the current position (OpenStreetMap)
    "other_trails": "0",          # 1 = also draw the trails of the devices you are not looking at
    "backup_tag": "",             # a Bluetooth tag hidden on the same bike: it tells the way while the GPS tracker is silent
    "backup_tags": "",            # which one it was since when (track.mate_chosen), written by the server
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    color       TEXT NOT NULL,
    hidden      INTEGER NOT NULL DEFAULT 0,
    created_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS points (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id   TEXT NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    ts          INTEGER NOT NULL,          -- unix seconds, time the tag was seen
    lat         REAL,
    lon         REAL,
    alt         REAL,
    accuracy    REAL,
    own_report  INTEGER NOT NULL DEFAULT 0, -- 1 = reported by my own phone
    semantic    TEXT,                       -- e.g. "Home" when Google gives a semantic location
    received_at INTEGER NOT NULL,
    UNIQUE(device_id, ts, lat, lon)
);
CREATE INDEX IF NOT EXISTS idx_points_dev_ts ON points(device_id, ts);
CREATE INDEX IF NOT EXISTS idx_points_received ON points(received_at);   -- "anything new?" is asked every 10 s
CREATE TABLE IF NOT EXISTS places (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    lat         REAL NOT NULL,
    lon         REAL NOT NULL,
    radius_m    REAL NOT NULL DEFAULT 150,
    alert       INTEGER NOT NULL DEFAULT 0  -- 1 = notify on enter/exit
);
CREATE TABLE IF NOT EXISTS presence (
    device_id   TEXT NOT NULL,
    place_id    INTEGER NOT NULL,
    inside      INTEGER NOT NULL,
    PRIMARY KEY (device_id, place_id)
);
CREATE TABLE IF NOT EXISTS alerts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id   TEXT NOT NULL,
    place_id    INTEGER,
    event       TEXT NOT NULL,              -- 'enter' | 'exit'
    ts          INTEGER NOT NULL,
    message     TEXT NOT NULL,
    seen        INTEGER NOT NULL DEFAULT 0,
    pushed      INTEGER NOT NULL DEFAULT 0   -- 1 = also sent to the phone
);
CREATE INDEX IF NOT EXISTS idx_alerts_dev_ts ON alerts(device_id, ts);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS shares (
    token       TEXT PRIMARY KEY,           -- secret part of the public link /s/<token>
    device_id   TEXT NOT NULL,
    created_at  INTEGER NOT NULL,
    expires_at  INTEGER NOT NULL
);
DROP TABLE IF EXISTS route_cache;           -- (what road_steps does now)
CREATE TABLE IF NOT EXISTS road_steps (
    key         TEXT PRIMARY KEY,           -- both ends of one step of a path (roads.py)
    metres      REAL,                       -- length of the road between them, NULL = no road found
    coords      TEXT NOT NULL DEFAULT '',   -- JSON [[lat, lon], ...] of that road
    created_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS road_days (
    device_id   TEXT NOT NULL,              -- finished days whose roads were all looked up and that are measured
    day         TEXT NOT NULL,
    PRIMARY KEY (device_id, day)
);
CREATE TABLE IF NOT EXISTS whole_days (
    device_id   TEXT NOT NULL,              -- days a tracker's server was asked for as a whole once more (gps.py)
    day         TEXT NOT NULL,
    asked       INTEGER NOT NULL,           -- when, the last time
    PRIMARY KEY (device_id, day)
);
CREATE TABLE IF NOT EXISTS own_km (
    device_id   TEXT NOT NULL,              -- days whose km the owner typed in Reports (track.set_own_km)
    day         TEXT NOT NULL,
    km          REAL NOT NULL,
    at          INTEGER NOT NULL,           -- when: what it rides later that same day is added
    auto        INTEGER NOT NULL DEFAULT 0, -- 1: by the bike's meter (garage.match_meter), -1: no, what was measured
    PRIMARY KEY (device_id, day)
);
CREATE TABLE IF NOT EXISTS day_cache (      -- the numbers of finished days (features.day_item), dropped by track.forget
    device_id TEXT, day TEXT, data TEXT, PRIMARY KEY (device_id, day)
);
CREATE TABLE IF NOT EXISTS report_cache (   -- the same for the Reports tab
    device_id TEXT, day TEXT, data TEXT, PRIMARY KEY (device_id, day)
);
CREATE TABLE IF NOT EXISTS tracker_replies (
    device_id   TEXT NOT NULL,
    ts          INTEGER NOT NULL,           -- when the tracker answered
    text        TEXT NOT NULL,              -- its reply, as it sent it
    via         TEXT NOT NULL DEFAULT 'net', -- 'net' (internet, through Traccar) or 'sms' (forwarded by the phone app)
    UNIQUE(device_id, ts, text)
);
CREATE TABLE IF NOT EXISTS addresses (
    key         TEXT PRIMARY KEY,           -- lat,lon rounded to about 11 m
    text        TEXT NOT NULL,              -- street address from OpenStreetMap
    created_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS accounts (
    id          TEXT PRIMARY KEY,           -- extra Google accounts (accounts.py); the main one is not listed
    email       TEXT NOT NULL,
    label       TEXT NOT NULL DEFAULT '',
    added       INTEGER NOT NULL,
    error       TEXT NOT NULL DEFAULT '',
    last_run    INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS status (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")   # collector + server can use the DB at the same time
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")  # safe with WAL, and far fewer slow flushes to the SD card
    return conn


@contextmanager
def session():
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init():
    with session() as c:
        c.executescript(SCHEMA)
        for k, v in DEFAULT_SETTINGS.items():
            c.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))
        c.execute("DELETE FROM settings WHERE key='poll_minutes'")   # replaced by poll_seconds
        # migrate: old provider server address → new one
        c.execute("UPDATE settings SET value='43.155.30.101,8305' WHERE key='sms_alt_server' AND value='39.109.70.77,8011'")
        # once: phone alerts back to the new default - only "moved while parked" and "engine
        # started" ring the phone; switches changed earlier would otherwise keep the old mix
        if not c.execute("SELECT 1 FROM settings WHERE key='notify_defaults_v2'").fetchone():
            c.execute("UPDATE settings SET value='{}' WHERE key IN ('notify_prefs', 'notify_mute')")
            c.execute("INSERT INTO settings(key, value) VALUES ('notify_defaults_v2', '1')")
        # once more: riding without you, tracker alarms, went silent and TagTrail problems are now
        # on by default (the last three without sound) - forget any older "off" for these four
        if not c.execute("SELECT 1 FROM settings WHERE key='notify_defaults_v3'").fetchone():
            row = c.execute("SELECT value FROM settings WHERE key='notify_prefs'").fetchone()
            try:
                prefs = json.loads(row[0]) if row and row[0] else {}
            except ValueError:
                prefs = {}
            for dev in list(prefs):
                for g in ("away", "alarm", "offline", "system"):
                    (prefs[dev] or {}).pop(g, None)
                if not prefs[dev]:
                    del prefs[dev]
            c.execute("UPDATE settings SET value=? WHERE key='notify_prefs'", (json.dumps(prefs),))
            c.execute("UPDATE settings SET value='1' WHERE key='away_alert'")
            c.execute("INSERT INTO settings(key, value) VALUES ('notify_defaults_v3', '1')")
        # once (Dec 2026, "switch off the unnecessary notifications"): extra kinds switched on earlier
        # go back to off. Kinds the owner switched OFF stay off.
        if not c.execute("SELECT 1 FROM settings WHERE key='notify_defaults_v4'").fetchone():
            import events
            row = c.execute("SELECT value FROM settings WHERE key='notify_prefs'").fetchone()
            try:
                prefs = json.loads(row[0]) if row and row[0] else {}
            except ValueError:
                prefs = {}
            prefs = {dev: {g: v for g, v in (gs or {}).items() if not v or g in events.DEFAULT_ON}
                     for dev, gs in prefs.items()}
            c.execute("UPDATE settings SET value=? WHERE key='notify_prefs'",
                      (json.dumps({d: gs for d, gs in prefs.items() if gs}),))
            c.execute("INSERT INTO settings(key, value) VALUES ('notify_defaults_v4', '1')")
        # the tank size was a fixed 13.8 for a day: now it is learnt unless another number was typed
        if not c.execute("SELECT 1 FROM settings WHERE key='tank_auto_v1'").fetchone():
            c.execute("UPDATE settings SET value='' WHERE key='tank_l' AND value='13.8'")
            c.execute("INSERT INTO settings(key, value) VALUES ('tank_auto_v1', '1')")
        if "auto" not in [r[1] for r in c.execute("PRAGMA table_info(own_km)")]:
            c.execute("ALTER TABLE own_km ADD COLUMN auto INTEGER NOT NULL DEFAULT 0")
        cols = [r[1] for r in c.execute("PRAGMA table_info(devices)")]
        if "removed" not in cols:
            c.execute("ALTER TABLE devices ADD COLUMN removed INTEGER NOT NULL DEFAULT 0")
        if "last_error" not in cols:
            c.execute("ALTER TABLE devices ADD COLUMN last_error TEXT NOT NULL DEFAULT ''")
        for col, ddl in (("watch_on", "INTEGER NOT NULL DEFAULT 0"), ("watch_lat", "REAL"), ("watch_lon", "REAL"),
                         ("watch_radius", "REAL"), ("watch_since", "INTEGER"), ("watch_alerted", "INTEGER NOT NULL DEFAULT 0"),
                         ("silent_alerted", "INTEGER"), ("name_custom", "INTEGER NOT NULL DEFAULT 0"),
                         ("night_guard", "INTEGER NOT NULL DEFAULT 0"), ("watch_auto", "INTEGER NOT NULL DEFAULT 0"),
                         ("archived", "INTEGER NOT NULL DEFAULT 0"), ("archived_at", "INTEGER"),
                         ("account", "TEXT NOT NULL DEFAULT ''")):      # '' = the main Google account
            if col not in cols:
                c.execute(f"ALTER TABLE devices ADD COLUMN {col} {ddl}")
        if "archived" not in cols:          # "Hide" was replaced by Archive: hidden tags become archived
            c.execute("UPDATE devices SET archived=1, archived_at=?, hidden=0 WHERE hidden=1", (int(time.time()),))
        acols = [r[1] for r in c.execute("PRAGMA table_info(alerts)")]
        for col in ("lat", "lon"):
            if col not in acols:
                c.execute(f"ALTER TABLE alerts ADD COLUMN {col} REAL")
        scols = [r[1] for r in c.execute("PRAGMA table_info(shares)")]
        if "paused" not in scols:
            c.execute("ALTER TABLE shares ADD COLUMN paused INTEGER NOT NULL DEFAULT 0")
        if "pinned" not in acols:
            c.execute("ALTER TABLE alerts ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")
        if "pushed" not in acols:
            c.execute("ALTER TABLE alerts ADD COLUMN pushed INTEGER NOT NULL DEFAULT 0")
        if "last_result" not in cols:
            c.execute("ALTER TABLE devices ADD COLUMN last_result TEXT NOT NULL DEFAULT ''")
        if "last_check" not in cols:
            c.execute("ALTER TABLE devices ADD COLUMN last_check INTEGER")
        rcols = [r[1] for r in c.execute("PRAGMA table_info(tracker_replies)")]
        if rcols and "via" not in rcols:
            c.execute("ALTER TABLE tracker_replies ADD COLUMN via TEXT NOT NULL DEFAULT 'net'")
        if "icon" not in cols:
            c.execute("ALTER TABLE devices ADD COLUMN icon TEXT NOT NULL DEFAULT 'dot'")
        # GPS trackers (Traccar) live in the same tables as the tags
        for col, ddl in (("source", "TEXT NOT NULL DEFAULT 'tag'"),      # 'tag' | 'gps'
                         ("gps_status", "TEXT NOT NULL DEFAULT ''"),     # Traccar's own online/offline
                         ("gps_heard", "INTEGER"),                       # when Traccar last got anything from it
                         ("phone", "TEXT NOT NULL DEFAULT ''"),          # the SIM in the tracker, for SMS commands
                         ("power_mode", "TEXT NOT NULL DEFAULT ''"),     # 'awake' | 'save' - last mode sent from TagTrail
                         ("state", "TEXT NOT NULL DEFAULT ''"),          # JSON: the tracker's last STATUS# reply, parsed
                         ("config", "TEXT NOT NULL DEFAULT ''"),         # JSON: its settings, as it last reported them
                         ("notify", "TEXT NOT NULL DEFAULT ''")):        # phone alerts: '1' on, '0' off, '' = default
            if col not in cols:
                c.execute(f"ALTER TABLE devices ADD COLUMN {col} {ddl}")
        # once (26 Dec 2026, the owner's list): only the important kinds reach the phone, and all of those do.
        # Every switch goes back to its default, and the checks behind the important kinds are on.
        if not c.execute("SELECT 1 FROM settings WHERE key='notify_defaults_v5'").fetchone():
            c.execute("UPDATE settings SET value='{}' WHERE key IN ('notify_prefs', 'notify_mute')")
            c.execute("UPDATE settings SET value='1' WHERE key IN ('away_alert', 'ignition_alert', 'device_alarm_alert', 'unusual_alert')")
            c.execute("UPDATE settings SET value='loud' WHERE key='park_move_alert' AND value='off'")
            c.execute("UPDATE devices SET notify='' WHERE notify='0' AND id LIKE 'gps:%'")
            c.execute("INSERT INTO settings(key, value) VALUES ('notify_defaults_v5', '1')")
        pcols = [r[1] for r in c.execute("PRAGMA table_info(points)")]
        for col, ddl in (("speed", "REAL"),      # km/h, GPS only
                         ("course", "REAL"),     # heading in degrees, GPS only
                         ("extra", "TEXT")):     # JSON: power, battery, sat, ignition ...
            if col not in pcols:
                c.execute(f"ALTER TABLE points ADD COLUMN {col} {ddl}")

    with session() as c:                   # Garage: bike costs, reminders, papers, files
        import garage
        garage.init(c)

    try:                                   # fill in tracker settings from replies kept before the parser existed
        with session() as c:
            import gps
            gps.backfill_from_replies(c)
    except Exception as e:                 # never block start-up on this
        print(f"[db] backfill skipped: {e}")


# ---------------------------------------------------------------- settings
def get_settings(c):
    return {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM settings")}


def set_settings(c, values):
    for k, v in values.items():
        if k in DEFAULT_SETTINGS:
            c.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)", (k, str(v).strip()))


def setting_float(c, key):
    try:
        return float(get_settings(c).get(key, DEFAULT_SETTINGS[key]))
    except ValueError:
        return float(DEFAULT_SETTINGS[key])


# ---------------------------------------------------------------- status
def set_status(c, **kv):
    # the main collector clears these flags; the collectors of extra accounts go by the time instead
    for flag, req in (("locate_now", "locate_req"), ("refresh_devices", "refresh_req")):
        if kv.get(flag) == "1":
            kv[req] = time.time()
    for k, v in kv.items():
        c.execute("INSERT OR REPLACE INTO status(key, value) VALUES (?, ?)", (k, str(v)))


def get_status(c):
    return {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM status")}


# ---------------------------------------------------------------- devices
def upsert_device(c, device_id, name, source="tag", icon=None, account=""):
    row = c.execute("SELECT id FROM devices WHERE id=?", (device_id,)).fetchone()
    if row:   # keep a name the owner set in TagTrail; otherwise follow the name in Find Hub / Traccar
        c.execute("UPDATE devices SET name=? WHERE id=? AND name_custom=0", (name, device_id))
        c.execute("UPDATE devices SET source=? WHERE id=?", (source, device_id))
        return
    n = c.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
    c.execute("INSERT INTO devices(id, name, color, created_at, source, icon, account) VALUES (?,?,?,?,?,?,?)",
              (device_id, name, PALETTE[n % len(PALETTE)], int(time.time()), source, icon or "dot", account))


def set_device_check(c, device_id, error="", result=""):
    """Remember when the collector last asked Google for this tag and what came back:
    result = "ok <reports> <new>" | "noanswer" | "error"."""
    c.execute("UPDATE devices SET last_check=?, last_error=?, last_result=? WHERE id=?",
              (int(time.time()), (error or "")[:300], result, device_id))


def list_devices(c):
    rows = c.execute("""
        SELECT d.*, (SELECT MAX(ts) FROM points p WHERE p.device_id=d.id) AS last_ts,
               (SELECT COUNT(*) FROM points p WHERE p.device_id=d.id) AS n_points
        FROM devices d WHERE d.removed=0 AND d.archived=0
        ORDER BY (d.source='gps') DESC, d.created_at          -- live trackers first, then the tags
    """).fetchall()
    import livestate
    out, st, settings = [], get_status(c), get_settings(c)
    try:                                         # when Traccar last told us who is connected
        net_checked = int(float(st.get("conn_checked") or 0))
    except ValueError:
        net_checked = 0
    for r in rows:
        d = dict(r)
        last = c.execute("SELECT ts, lat, lon, accuracy, semantic, own_report, received_at, speed, course, extra "
                         "FROM points WHERE device_id=? ORDER BY ts DESC LIMIT 1", (r["id"],)).fetchone()
        d["last"] = _point(last) if last else None
        # the newest position the GPS itself marked as a fix (not an old spot or a tower guess)
        # newest first and stop at the first good one (MAX() read every point the device ever sent)
        fix = c.execute("SELECT ts, lat, lon, accuracy, extra FROM points WHERE device_id=? AND lat IS NOT NULL "
                        "AND (extra IS NULL OR extra NOT LIKE '%\"valid\":false%') ORDER BY ts DESC LIMIT 1",
                        (r["id"],)).fetchone()
        d["last_fix"] = fix["ts"] if fix else None
        for k in ("state", "config"):
            try:
                d[k] = json.loads(d[k]) if d.get(k) else None
            except ValueError:
                d[k] = None
        # best estimate from the latest reports (same rule as the UI); None when nothing in 6 h
        import analysis
        if d.get("source") == "gps" and fix:         # where it stands or rides, however old: a parked bike stays put
            import track
            here = track.standing(c, r["id"]) or dict(_point(fix), ts_end=fix["ts"])
            d["estimate"] = analysis.best_estimate([dict(here, ts=here["ts_end"])])
        else:
            d["estimate"] = analysis.best_estimate(get_points(c, r["id"], int(time.time()) - 6 * 3600)) if last else None
        if d.get("source") == "gps":
            d["security"] = _security(c, r["id"])
            d["net_checked"] = net_checked
            d["where"] = json.loads(st.get(f"where_{r['id']}") or "null")     # its last answer to WHERE# (gps._where_point)
        d["now"] = livestate.now(c, d, st, settings)       # what every label on every page says (livestate.py)
        out.append(d)
    return out


THEFT_EVENTS = ("parkmove", "parkmovelow", "alarm", "ignition", "watch", "watchmove", "backup", "offline")


def _security(c, device_id):
    """What the bike card shows about anti-theft: where it was parked and how far it is now,
    the last theft signal, how many in 24 h, when the tracker last answered."""
    st = get_status(c)
    out = {}
    try:
        spot = json.loads(st.get(f"park_spot_{device_id}") or "{}")
    except ValueError:
        spot = {}
    if spot.get("lat") is not None:
        out["spot"] = {"lat": spot["lat"], "lon": spot["lon"], "ts": spot.get("ts")}
        fix = c.execute("SELECT lat, lon, ts FROM points WHERE device_id=? AND lat IS NOT NULL "
                        "AND (extra IS NULL OR extra NOT LIKE '%\"valid\":false%') ORDER BY ts DESC LIMIT 1",
                        (device_id,)).fetchone()
        if fix:
            import analysis                             # a far fix that the guard has already judged to be a stray counts as here
            out["away_m"] = round(analysis.haversine(spot["lat"], spot["lon"], fix["lat"], fix["lon"])) if fix["ts"] > (spot.get("ts") or 0) else 0
    for k, key in (("moved_ts", "moved_"), ("guard_ask_ts", "guard_ask_")):
        try:
            v = int(float(st.get(key + device_id) or 0))
        except ValueError:
            v = 0
        if v:
            out[k] = v
    q = ",".join("?" * len(THEFT_EVENTS))
    last = c.execute(f"SELECT ts, event, message FROM alerts WHERE device_id=? AND event IN ({q}) ORDER BY ts DESC LIMIT 1",
                     (device_id, *THEFT_EVENTS)).fetchone()
    if last:
        out["last_signal"] = dict(last)
    out["signals_24h"] = c.execute(f"SELECT COUNT(*) FROM alerts WHERE device_id=? AND event IN ({q}) AND ts>?",
                                   (device_id, *THEFT_EVENTS, int(time.time()) - 86400)).fetchone()[0]
    out["last_reply"] = c.execute("SELECT MAX(ts) FROM tracker_replies WHERE device_id=?", (device_id,)).fetchone()[0]
    out["battery_eta"] = _battery_eta(c, device_id)
    out["saver"] = st.get(f"saver_{device_id}") or ""
    return out


def _battery_eta(c, device_id, hours=12):
    """How long the tracker's own cell may last at the rate it is falling now: a straight line
    through the STATUS# voltages ('Only battery:3.72V') of the last `hours`, measured only
    while it was on its own cell. Rough - a Li-ion cell does not fall evenly - but it tells
    hours from days. None until there are 3+ readings over 1+ hour that show a drop."""
    import re as _re
    since = int(time.time()) - hours * 3600
    pts = []
    for r in c.execute("SELECT ts, text FROM tracker_replies WHERE device_id=? AND ts>? ORDER BY ts", (device_id, since)):
        m = _re.search(r"Only battery:\s*([\d.]+)\s*V", r["text"] or "", _re.I)
        if m:
            pts.append((r["ts"], float(m.group(1))))
        elif _re.search(r"Charging:", r["text"] or "", _re.I):
            pts = []                       # back on bike power: the fall starts again from here
    if len(pts) < 3 or pts[-1][0] - pts[0][0] < 3600:
        return None
    n = len(pts)
    mt = sum(t for t, _ in pts) / n
    mv = sum(v for _, v in pts) / n
    den = sum((t - mt) ** 2 for t, _ in pts)
    slope = sum((t - mt) * (v - mv) for t, v in pts) / den if den else 0   # V per second
    per_h = -slope * 3600
    v_now = pts[-1][1]
    if per_h < 0.002:                      # flat (or rising): no sensible estimate yet
        return {"rate_v_h": round(per_h, 4), "hours": None, "volts": v_now, "span_h": round((pts[-1][0] - pts[0][0]) / 3600, 1)}
    left = max(0.0, (v_now - 3.5) / per_h)
    return {"rate_v_h": round(per_h, 4), "hours": round(left, 1), "volts": v_now,
            "span_h": round((pts[-1][0] - pts[0][0]) / 3600, 1)}


ICONS = ("dot", "person", "bicycle", "motorbike", "car", "bag", "key", "pet")


def device_notifies(c, device_id):
    """The device's master switch for phone alerts: on unless the owner switched it off.
    Which kinds ring is decided per kind (events.muted) - by default only the security ones."""
    if not device_id or device_id == "*":
        return True
    r = c.execute("SELECT notify FROM devices WHERE id=?", (device_id,)).fetchone()
    return not (r and r["notify"] == "0")


def update_device(c, device_id, name=None, color=None, hidden=None, icon=None, night_guard=None, phone=None,
                  power_mode=None, notify=None):
    if notify is not None:
        c.execute("UPDATE devices SET notify=? WHERE id=?", ("1" if notify else "0", device_id))
    if power_mode in ("awake", "save", ""):
        c.execute("UPDATE devices SET power_mode=? WHERE id=?", (power_mode, device_id))
    if phone is not None:
        c.execute("UPDATE devices SET phone=? WHERE id=?", ("".join(ch for ch in phone if ch.isdigit() or ch == "+")[:20], device_id))
    if night_guard is not None:
        c.execute("UPDATE devices SET night_guard=? WHERE id=?", (1 if night_guard else 0, device_id))
    if icon in ICONS:
        c.execute("UPDATE devices SET icon=? WHERE id=?", (icon, device_id))
    if name is not None:
        c.execute("UPDATE devices SET name=?, name_custom=1 WHERE id=?", (name.strip()[:60] or "Tag", device_id))
    if color is not None:
        c.execute("UPDATE devices SET color=? WHERE id=?", (color, device_id))
    if hidden is not None:
        c.execute("UPDATE devices SET hidden=? WHERE id=?", (1 if hidden else 0, device_id))


def list_removed_devices(c):
    return [dict(r) for r in c.execute("SELECT id, name, color FROM devices WHERE removed=1 ORDER BY name")]


def remove_device(c, device_id):
    c.execute("DELETE FROM points WHERE device_id=?", (device_id,))
    c.execute("DELETE FROM alerts WHERE device_id=?", (device_id,))
    c.execute("DELETE FROM presence WHERE device_id=?", (device_id,))
    c.execute("DELETE FROM own_km WHERE device_id=?", (device_id,))
    c.execute("UPDATE devices SET removed=1 WHERE id=?", (device_id,))


def restore_device(c, device_id):
    c.execute("UPDATE devices SET removed=0, hidden=0 WHERE id=?", (device_id,))


def is_removed(c, device_id):
    """True when the tag is not tracked: removed (history deleted) or archived (history kept)."""
    r = c.execute("SELECT removed, archived FROM devices WHERE id=?", (device_id,)).fetchone()
    return bool(r and (r["removed"] or r["archived"]))


# ---------------------------------------------------------------- archive
def set_archived(c, device_id, on):
    """Archive: stop tracking a tag and hide it, its alerts and warnings everywhere; keep its history."""
    if on:
        c.execute("UPDATE devices SET archived=1, archived_at=?, watch_on=0, watch_auto=0 WHERE id=?",
                  (int(time.time()), device_id))
    else:
        c.execute("UPDATE devices SET archived=0, archived_at=NULL WHERE id=?", (device_id,))


def list_archived_devices(c):
    return [dict(r) for r in c.execute(
        "SELECT d.id, d.name, d.color, d.icon, d.archived_at, (SELECT COUNT(*) FROM points p WHERE p.device_id=d.id) AS n_points, "
        "(SELECT MAX(ts) FROM points p WHERE p.device_id=d.id) AS last_ts, "
        "(SELECT COUNT(*) FROM alerts a WHERE a.device_id=d.id) AS n_alerts "
        "FROM devices d WHERE d.archived=1 AND d.removed=0 ORDER BY d.archived_at DESC")]


# ---------------------------------------------------------------- points
def insert_points(c, device_id, points):
    """points: iterable of dicts (ts, lat, lon, alt, accuracy, own_report, semantic)
    and, for GPS trackers, (speed, course, extra).
    Returns the list of points that were actually new (duplicates are skipped)."""
    now = int(time.time())
    new = []
    for p in sorted(points, key=lambda x: x["ts"]):
        if p.get("lat") is None:  # semantic-only report: NULLs never collide in UNIQUE, so check by hand
            if c.execute("SELECT 1 FROM points WHERE device_id=? AND ts=? AND lat IS NULL", (device_id, int(p["ts"]))).fetchone():
                continue
        extra = p.get("extra")
        if isinstance(extra, dict):
            extra = json.dumps(extra, separators=(",", ":"))
        cur = c.execute(
            "INSERT OR IGNORE INTO points(device_id, ts, lat, lon, alt, accuracy, own_report, semantic, "
            "received_at, speed, course, extra) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (device_id, int(p["ts"]), p.get("lat"), p.get("lon"), p.get("alt"), p.get("accuracy"),
             1 if p.get("own_report") else 0, p.get("semantic"), now,
             p.get("speed"), p.get("course"), extra))
        if cur.rowcount:
            new.append(p)
    import garage
    import gps
    import tagpath
    import track
    today = track.midnight(datetime.date.today())
    late = [int(p["ts"]) for p in new if p["ts"] < today]
    seen = next((int(p["ts"]) for p in new if p.get("lat") is not None), None)
    tracker = gps.is_gps(device_id)
    if seen and (not tracker or device_id == garage.gps_device(c) and get_settings(c).get("backup_tag")):
        last = [r["ts"] for r in c.execute("SELECT ts FROM points WHERE device_id=? AND lat IS NOT NULL AND ts<? ORDER BY ts DESC LIMIT ?",
                                           (device_id, seen, tagpath.TAIL))][::-1]
        # only now is it known what a tag did since it was seen before, and the bike while its tracker was silent
        since = next((a for a, b in zip(last, last[1:] + [seen]) if not tracker or b - a > track.QUIET_S), today)
        late += range(since, min(today, seen), 86400)
    if late:                                     # an earlier day got new reports: measure it again
        track.forget(c, device_id, late)
    return new


def get_points(c, device_id, since_ts, until_ts=None):
    until_ts = until_ts or int(time.time()) + 60
    rows = c.execute(
        "SELECT ts, lat, lon, alt, accuracy, own_report, semantic, received_at, speed, course, extra FROM points "
        "WHERE device_id=? AND ts>=? AND ts<=? ORDER BY ts", (device_id, since_ts, until_ts)).fetchall()
    return [_point(r) for r in rows]


def points_around(c, device_id, ts, n):
    """The n real GPS fixes from `ts` on, or for n < 0 the -n newest ones before it. Oldest first."""
    rows = c.execute(
        "SELECT ts, lat, lon, alt, accuracy, own_report, semantic, received_at, speed, course, extra FROM points "
        f"WHERE device_id=? AND ts{'<' if n < 0 else '>='}? AND lat IS NOT NULL AND (extra IS NULL OR extra NOT LIKE '%\"valid\":false%') "
        f"ORDER BY ts {'DESC' if n < 0 else 'ASC'} LIMIT ?", (device_id, ts, abs(n))).fetchall()
    return [_point(r) for r in (reversed(rows) if n < 0 else rows)]


def _point(row):
    """Row -> dict, with the GPS extras unpacked from JSON."""
    p = dict(row)
    raw = p.pop("extra", None)
    if raw:
        try:
            p["extra"] = json.loads(raw)
        except ValueError:
            pass
    return p


def prune(c):
    days = setting_float(c, "retention_days")
    if days <= 0:
        return 0
    cutoff = int(time.time() - days * 86400)
    # Alerts are the security log: kept for at least a year, however short the position
    # history is set. Kept (pinned) alerts are never deleted automatically.
    alert_cutoff = int(time.time() - max(days, 365) * 86400)
    c.execute("DELETE FROM alerts WHERE ts < ? AND pinned=0", (alert_cutoff,))
    c.execute("DELETE FROM tracker_replies WHERE ts < ?", (cutoff,))
    c.execute("DELETE FROM road_steps WHERE created_at < ?", (cutoff - 30 * 86400,))
    return c.execute("DELETE FROM points WHERE ts < ?", (cutoff,)).rowcount


# ---------------------------------------------------------------- places
def list_places(c):
    return [dict(r) for r in c.execute("SELECT * FROM places ORDER BY name")]


def add_place(c, name, lat, lon, radius_m=150, alert=0):
    cur = c.execute("INSERT INTO places(name, lat, lon, radius_m, alert) VALUES (?,?,?,?,?)",
                    (name.strip()[:60] or "Place", float(lat), float(lon), float(radius_m), 1 if alert else 0))
    return cur.lastrowid


def update_place(c, place_id, **kv):
    for k in ("name", "lat", "lon", "radius_m", "alert"):
        if k in kv and kv[k] is not None:
            v = kv[k]
            if k == "alert":
                v = 1 if v else 0
            c.execute(f"UPDATE places SET {k}=? WHERE id=?", (v, place_id))


def delete_place(c, place_id):
    c.execute("DELETE FROM places WHERE id=?", (place_id,))
    c.execute("DELETE FROM presence WHERE place_id=?", (place_id,))


# ---------------------------------------------------------------- alerts
def add_alert(c, device_id, place_id, event, ts, message, lat=None, lon=None, seen=0):
    return c.execute("INSERT INTO alerts(device_id, place_id, event, ts, message, lat, lon, seen) VALUES (?,?,?,?,?,?,?,?)",
                     (device_id, place_id, event, ts, message, lat, lon, seen)).lastrowid


def set_alert_pushed(c, alert_id):
    c.execute("UPDATE alerts SET pushed=1 WHERE id=?", (alert_id,))


def list_alerts(c, limit=300, before_id=None):
    """Kept (pinned) alerts first, then the newest. With `before_id`: the next older page of
    unkept alerts, so older ones are never out of reach (they used to drop off the list)."""
    hide = "device_id NOT IN (SELECT id FROM devices WHERE archived=1)"
    if before_id:
        return [dict(r) for r in c.execute(f"SELECT * FROM alerts WHERE {hide} AND pinned=0 AND id<? "
                                           "ORDER BY id DESC LIMIT ?", (int(before_id), limit))]
    return [dict(r) for r in c.execute(f"SELECT * FROM alerts WHERE {hide} ORDER BY pinned DESC, id DESC LIMIT ?", (limit,))]


def count_alerts(c):
    return c.execute("SELECT COUNT(*) FROM alerts WHERE device_id NOT IN (SELECT id FROM devices WHERE archived=1)").fetchone()[0]


def mark_alerts_seen(c, ids=None):
    if ids is None:
        c.execute("UPDATE alerts SET seen=1 WHERE seen=0 AND device_id NOT IN (SELECT id FROM devices WHERE archived=1)")
    else:
        c.executemany("UPDATE alerts SET seen=1 WHERE id=?", [(int(i),) for i in ids])


def update_alert(c, alert_id, seen=None, pinned=None):
    if seen is not None:
        c.execute("UPDATE alerts SET seen=? WHERE id=?", (1 if seen else 0, alert_id))
    if pinned is not None:
        c.execute("UPDATE alerts SET pinned=?, seen=1 WHERE id=?", (1 if pinned else 0, alert_id))


def delete_alert(c, alert_id):
    c.execute("DELETE FROM alerts WHERE id=?", (alert_id,))


def delete_read_alerts(c):
    """Clear everything already read, except alerts the owner chose to keep."""
    return c.execute("DELETE FROM alerts WHERE seen=1 AND pinned=0 AND device_id NOT IN (SELECT id FROM devices WHERE archived=1)").rowcount


# ---------------------------------------------------------------- watch mode
def set_watch(c, device_id, on, lat=None, lon=None, radius=None):
    if on:
        c.execute("UPDATE devices SET watch_on=1, watch_lat=?, watch_lon=?, watch_radius=?, watch_since=?, "
                  "watch_alerted=0 WHERE id=?", (lat, lon, radius, int(time.time()), device_id))
    else:
        c.execute("UPDATE devices SET watch_on=0, watch_alerted=0, watch_auto=0 WHERE id=?", (device_id,))


def get_device(c, device_id):
    r = c.execute("SELECT * FROM devices WHERE id=?", (device_id,)).fetchone()
    return dict(r) if r else None


# ---------------------------------------------------------------- share links
def add_share(c, token, device_id, hours):
    now = int(time.time())
    c.execute("INSERT INTO shares(token, device_id, created_at, expires_at) VALUES (?,?,?,?)",
              (token, device_id, now, now + int(hours * 3600)))


def list_shares(c):
    c.execute("DELETE FROM shares WHERE expires_at < ?", (int(time.time()) - 86400,))
    return [dict(r) for r in c.execute(
        "SELECT s.*, d.name FROM shares s JOIN devices d ON d.id = s.device_id "
        "WHERE s.expires_at > ? AND d.archived=0 ORDER BY s.created_at DESC", (int(time.time()),))]


def get_share(c, token):
    """A link that still exists (paused or not). Paused links are refused by the server."""
    r = c.execute("SELECT s.* FROM shares s JOIN devices d ON d.id = s.device_id WHERE s.token=? AND s.expires_at > ? "
                  "AND d.archived=0 AND d.removed=0", (token, int(time.time()))).fetchone()
    return dict(r) if r else None


def pause_share(c, token, paused):
    c.execute("UPDATE shares SET paused=? WHERE token=?", (1 if paused else 0, token))


def delete_all_shares(c, device_id=None):
    if device_id:
        return c.execute("DELETE FROM shares WHERE device_id=?", (device_id,)).rowcount
    return c.execute("DELETE FROM shares").rowcount


def pause_all_shares(c, paused):
    c.execute("UPDATE shares SET paused=? WHERE expires_at > ?", (1 if paused else 0, int(time.time())))


def delete_share(c, token):
    c.execute("DELETE FROM shares WHERE token=?", (token,))
