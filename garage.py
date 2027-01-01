"""
TagTrail - Garage: everything about looking after the bike.

  log        every cost: fuel, engine oil, servicing, parts, wash, papers ... (with odometer)
  summary    the numbers the owner used to keep in a spreadsheet: last / previous fuel,
             mileage (km per litre), engine oil and service status, totals, cost per km
  reminders  service rules by km and / or days, measured with the GPS odometer
  documents  papers with an expiry date (JoyRide card, tax token, fitness, insurance, licence)
  files      receipts, photos and papers kept on the board (attached to a log entry or a document)
  odometer   last odometer the owner wrote down + the distance the GPS tracker drove since

Imports the Google Form sheet ("Form Responses 1": Date, Purpose, Cost, Odometer, Note,
Uploads, Rate per litre, Next servicing date) and plain CSV.
"""
import csv
import datetime
import functools
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import uuid

import db
import track

HERE = os.path.dirname(os.path.abspath(__file__))
FILES_DIR = os.environ.get("TAGTRAIL_FILES", os.path.join(HERE, "files"))
MAX_FILE_MB = 25

# Kinds of entry. Imported "Purpose" text is matched to these (several per entry are fine,
# e.g. "Engine Oil, Paid - Hero - Servicing Center"); words that are not a kind go to the note.
CATEGORIES = [
    "Fuel", "Engine Oil", "Servicing", "JoyRide Card-Service", "Hero - Servicing Center",
    "Paid - Hero - Servicing Center", "Parts", "Mechanic", "Tyre", "Battery", "Wash", "Flemingo",
    "Accessories", "Papers & tax", "Insurance", "Buy", "Bike Registration", "EMI", "Police Case",
    "Odometer", "Other",
]
RUNNING = {"Fuel", "Engine Oil", "Servicing", "JoyRide Card-Service", "Hero - Servicing Center",
           "Paid - Hero - Servicing Center", "Parts", "Mechanic", "Tyre", "Battery", "Wash", "Flemingo",
           "Accessories"}          # what it costs to keep it running (cost per km); not the purchase, EMI, papers
SERVICE = {"Servicing", "JoyRide Card-Service", "Hero - Servicing Center", "Paid - Hero - Servicing Center"}
_ALIASES = [
    (r"^emi\b", "EMI"), (r"\bann?e[dx]\b|booster", "Other"), (r"\bfuel\b|octane|octen|petrol", "Fuel"), (r"engine oil|mobil", "Engine Oil"),
    (r"^paid\s*-\s*hero", "Paid - Hero - Servicing Center"), (r"^hero\s*-\s*servic", "Hero - Servicing Center"),
    (r"joy\s*ride", "JoyRide Card-Service"), (r"^servic", "Servicing"), (r"^parts?$", "Parts"),
    (r"^mechanic$", "Mechanic"), (r"^wash$", "Wash"), (r"^flemingo$", "Flemingo"), (r"^buy$", "Buy"),
    (r"registration|brta", "Bike Registration"), (r"police", "Police Case"), (r"^tyre|^tire", "Tyre"),
    (r"helmet|visor|accessor|seat cover|binding rope", "Accessories"),
    (r"light|bulb|shocker|brake|chain|clutch|gasket|plug|cable|piston|racer|filter|mudguard|lock|horn|mirror", "Parts"), (r"insurance", "Insurance"), (r"tax token|fitness", "Papers & tax"),
]

# The Documents tab offers these first; any other name the owner types is kept as its own kind.
DOC_KINDS = ["Tax token", "Registration", "Driving licence", "Insurance", "Fitness", "JoyRide card", "Route permit", "Other"]

# Service rules offered out of the box. Engine oil and servicing are on; the rest wait for the owner.
DEFAULT_RULES = [
    # name, log kind that resets it, every km, every days, on
    ("Engine oil (Mobil) change", "Engine Oil", 2000, 0, 1),
    ("Servicing", "SERVICE", 0, 90, 1),
    ("Chain clean & lube", "Chain", 500, 0, 0),
    ("Air filter", "Air filter", 6000, 0, 0),
    ("Spark plug", "Spark plug", 10000, 0, 0),
    ("Brake pads check", "Brake", 5000, 0, 0),
    ("Tyre check / change", "Tyre", 15000, 0, 0),
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS garage_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,                 -- YYYY-MM-DD
    cats TEXT NOT NULL DEFAULT '',      -- kinds, comma separated
    cost REAL,                          -- taka
    odo REAL,                           -- odometer km when it happened
    note TEXT NOT NULL DEFAULT '',
    litres REAL,                        -- fuel
    rate REAL,                          -- fuel price per litre
    full INTEGER NOT NULL DEFAULT 0,    -- fuel: filled to full
    next_date TEXT,                     -- next servicing date written on the card
    link TEXT NOT NULL DEFAULT '',      -- receipt somewhere else (Google Drive link from the form)
    created INTEGER,
    src TEXT NOT NULL DEFAULT 'app',    -- app | import
    at INTEGER                          -- unix time it happened (form timestamp / when saved), for the odometer
);
CREATE INDEX IF NOT EXISTS idx_garage_log_date ON garage_log(date);
CREATE TABLE IF NOT EXISTS garage_gone (         -- deleted in TagTrail, still in the Google Sheet: a sync leaves it out
    fts INTEGER, date TEXT, cats TEXT, cost REAL, odo REAL
);
CREATE TABLE IF NOT EXISTS garage_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, stored TEXT NOT NULL, mime TEXT, size INTEGER, ts INTEGER,
    log_id INTEGER, doc_id INTEGER, note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS garage_docs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', number TEXT NOT NULL DEFAULT '',
    issue TEXT, expiry TEXT, remind_days INTEGER NOT NULL DEFAULT 30, note TEXT NOT NULL DEFAULT '',
    created INTEGER
);
CREATE TABLE IF NOT EXISTS garage_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, match TEXT NOT NULL DEFAULT '', every_km REAL NOT NULL DEFAULT 0,
    every_days INTEGER NOT NULL DEFAULT 0, remind_km REAL NOT NULL DEFAULT 150,
    remind_days INTEGER NOT NULL DEFAULT 7, active INTEGER NOT NULL DEFAULT 1,
    last_date TEXT, last_odo REAL       -- set by hand when it was done outside the log
);
CREATE TABLE IF NOT EXISTS garage_reserve (      -- the owner's reserve button: on = went on reserve, off = not on it
    id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, odo REAL, is_on INTEGER NOT NULL,
    typed INTEGER                                -- 0 = odo is the GPS estimate of that moment, 1 = typed by the owner
);
CREATE TABLE IF NOT EXISTS garage_km (           -- km per finished day: the GPS's, or what the owner typed for it
    day TEXT PRIMARY KEY, km REAL NOT NULL,
    v INTEGER NOT NULL DEFAULT 0,                -- measured by this track.VERSION; minus: not well (older than GOOD_V), and
                                                 -- its positions are gone; anything else: measure it again
    gps REAL,                                    -- what the GPS measured, where km was typed (track.set_own_km)
    est REAL, dark REAL, doubt REAL              -- so many of these km are an estimate because the tracker was silent, for so
);                                               -- many hours; it may be off by so many km (tagpath.unsure)
"""


def init(c):
    c.executescript(SCHEMA)
    cols = [r[1] for r in c.execute("PRAGMA table_info(garage_log)")]
    if "at" not in cols:
        c.execute("ALTER TABLE garage_log ADD COLUMN at INTEGER")
    if "pushed" not in cols:          # 1 = already in the Google Sheet (or came from it)
        c.execute("ALTER TABLE garage_log ADD COLUMN pushed INTEGER NOT NULL DEFAULT 0")
        c.execute("UPDATE garage_log SET pushed=1")     # only entries made from now on are sent
    if "fts" not in cols:             # the Google Form Timestamp of that answer: how a sheet row is matched
        c.execute("ALTER TABLE garage_log ADD COLUMN fts INTEGER")
    if "edited" not in cols:          # 1 = changed in TagTrail: a sheet sync does not overwrite it
        c.execute("ALTER TABLE garage_log ADD COLUMN edited INTEGER NOT NULL DEFAULT 0")
    if "meter" not in cols:           # 1 = read off the bike's meter, 0 = the GPS estimate was left as it was
        c.execute("ALTER TABLE garage_log ADD COLUMN meter INTEGER")
    if "day_part" not in cols:        # how much of that day's GPS km (0-1) was ridden before it was written
        c.execute("ALTER TABLE garage_log ADD COLUMN day_part REAL")
    if "typed" not in [r[1] for r in c.execute("PRAGMA table_info(garage_reserve)")]:
        c.execute("ALTER TABLE garage_reserve ADD COLUMN typed INTEGER")
    if "v" not in [r[1] for r in c.execute("PRAGMA table_info(garage_km)")]:
        c.execute("ALTER TABLE garage_km ADD COLUMN v INTEGER NOT NULL DEFAULT 0")
    for col in ("gps", "est", "dark", "doubt"):
        if col not in [r[1] for r in c.execute("PRAGMA table_info(garage_km)")]:
            c.execute(f"ALTER TABLE garage_km ADD COLUMN {col} REAL")
    if "details" not in [r[1] for r in c.execute("PRAGMA table_info(garage_docs)")]:
        # facts read off the document PDF or typed in: {"Chassis no.": "...", "Blood group": "..."}
        c.execute("ALTER TABLE garage_docs ADD COLUMN details TEXT NOT NULL DEFAULT '{}'")
    if "replaced" not in [r[1] for r in c.execute("PRAGMA table_info(garage_files)")]:
        # when a newer PDF / photo of the same document came in (kept as an older version)
        c.execute("ALTER TABLE garage_files ADD COLUMN replaced INTEGER")
    if not c.execute("SELECT 1 FROM garage_rules LIMIT 1").fetchone():
        for name, match, km, days, on in DEFAULT_RULES:
            c.execute("INSERT INTO garage_rules(name, match, every_km, every_days, active) VALUES (?,?,?,?,?)",
                      (name, match, km, days, on))
    if not c.execute("SELECT 1 FROM settings WHERE key='fuel_reread_v1'").fetchone():      # once: with the better rules
        refresh_sheet_fuel(c)
        c.execute("INSERT INTO settings(key, value) VALUES ('fuel_reread_v1', '1')")
    if not c.execute("SELECT 1 FROM settings WHERE key='day_part_v' AND value=?", (str(track.VERSION),)).fetchone():
        kept = db.setting_float(c, "retention_days")      # a better way of measuring: work them out again, where the positions still exist
        c.execute("UPDATE garage_log SET day_part=NULL WHERE at>=?", (time.time() - kept * 86400 if kept > 0 else 0,))
        c.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('day_part_v', ?)", (str(track.VERSION),))
    os.makedirs(FILES_DIR, exist_ok=True)


# ---------------------------------------------------------------- helpers
def _today():
    return datetime.date.today()


def _d(s):
    try:
        return datetime.date.fromisoformat(str(s)[:10]) if s else None
    except ValueError:
        return None


def _num(v):
    if v is None or v == "":
        return None
    try:
        return float(str(v).replace(",", "").strip())
    except ValueError:
        return None


def _cats(c_):
    return [x for x in (c_ or "").split(",") if x]


def _row(r):
    e = dict(r)
    e["cats"] = _cats(e["cats"])
    e["no_full"] = e.get("full") == -1
    e["full"] = 1 if e.get("full") == 1 else 0
    return e


def parse_purpose(text):
    """'Engine Oil, Paid - Hero - Servicing Center' -> (['Engine Oil', 'Paid - ...'], '').
    Words that are no kind ('Head gasket, tank rubber') come back as extra note text."""
    cats, extra = [], []
    for part in [p.strip() for p in str(text or "").replace("\n", ",").split(",") if p.strip()]:
        low = part.lower()
        hit = next((k for k in CATEGORIES if k.lower() == low), None)
        if not hit:
            hit = next((cat for rx, cat in _ALIASES if re.search(rx, low)), None)
        if hit and hit not in cats:
            cats.append(hit)
            if hit.lower() != low and hit not in ("EMI", "Fuel"):
                extra.append(part)          # keep the owner's words, e.g. "Left shocker Change warranty"
            elif hit == "EMI" and low != "emi":
                extra.append(part)
        elif not hit:
            extra.append(part)
    if not cats:
        cats = ["Other"]
    return cats, ", ".join(extra)


_LITRE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:l\b|ltr|liter|litre)", re.I)


def fuel_litres(cost, rate, note):
    """Litres of a fill: cost / price per litre; without a price the litres written in the note ('12.4 L').
    (A note like '9L + 14.29' or 'previous 4.5L' names only a part, so the price wins.)"""
    if cost and rate:
        return round(cost / rate, 2)
    m = _LITRE.search(note or "")
    return round(float(m.group(1)), 2) if m else None


def refresh_sheet_fuel(c):
    """Litres and the full-tank mark of the refuels that came from the sheet, read again as one history: the
    old ones have no price, and their notes say 'Joybangla 7.97' or nothing. A number in the note is taken
    as litres when the price it gives fits the refuels around it (a row of two refuels often names only one
    of them); else the litres follow from that price. Rows edited in TagTrail are never touched."""
    rows = [dict(r) for r in c.execute("SELECT id, cost, rate, note, litres, full, src, edited FROM garage_log "
                                       "WHERE ',' || cats || ',' LIKE '%,Fuel,%' ORDER BY date, COALESCE(at, 0), id")]
    for r in rows:
        r["mine"] = r["src"] in ("import", "sheet") and not r["edited"]
        said = [float(x) for x in re.findall(r"\d+\.\d+", r["note"] or "") + _LITRE.findall(r["note"] or "")]
        r["said"] = [x for x in said if x and r["cost"] and 70 <= r["cost"] / x <= 250]
        r["price"] = r["rate"] or (None if r["mine"] or not (r["cost"] and r["litres"]) else r["cost"] / r["litres"])
    for r in rows:                       # a bottle of booster is not a refuel
        if r["mine"] and not r["rate"] and (r["cost"] or 0) <= 100 and re.search(r"booster", r["note"] or "", re.I):
            c.execute("UPDATE garage_log SET cats='Other', litres=NULL WHERE id=?", (r["id"],))
            r["mine"], r["said"], r["price"] = False, [], None
    guess = [r["price"] or (r["cost"] / r["said"][0] if r["said"] else None) for r in rows]
    for i, r in enumerate(rows):
        if not r["mine"]:
            continue
        near = sorted([p for p in guess[:i] if p][-3:] + [p for p in guess[i:] if p][:3])
        usual = near[len(near) // 2] if near else None
        if r["rate"] and r["cost"]:
            litres = round(r["cost"] / r["rate"], 2)
        elif usual and r["cost"]:
            fit = [x for x in r["said"] if abs(r["cost"] / x / usual - 1) <= 0.1]
            litres = fit[0] if fit else round(r["cost"] / usual, 2)
        else:
            litres = r["litres"]
        full = -1 if re.search(r"\bnot full\b", r["note"] or "", re.I) else 1 if _is_full(r["note"]) else 0
        if litres != r["litres"] or full != r["full"]:
            c.execute("UPDATE garage_log SET litres=?, full=? WHERE id=?", (litres, full, r["id"]))


def _is_full(note):
    return bool(re.search(r"\b(?<!not )(full|fuol) ?(tank)?\b", note or "", re.I))


def _at_for(date_iso, given=None):
    """When an entry happened: the time given (form timestamp, the app's clock), if it is on that
    date; today's entries default to now; an older date without a time to the end of that day."""
    d = _d(date_iso)
    if not d:
        return None
    if given:
        try:
            g = int(given)
            if datetime.date.fromtimestamp(g) == d:
                return g
        except (TypeError, ValueError, OSError):
            pass
    if d == _today():
        return int(time.time())
    return int(datetime.datetime.combine(d, datetime.time(23, 59)).timestamp())


# ---------------------------------------------------------------- log
def list_log(c, q="", cat="", year=""):
    sql, args = "SELECT * FROM garage_log WHERE 1=1", []
    if cat:
        sql += " AND (',' || cats || ',') LIKE ?"
        args.append(f"%,{cat},%")
    if year:
        sql += " AND date LIKE ?"
        args.append(f"{year}-%")
    if q:
        sql += " AND (note LIKE ? OR cats LIKE ?)"
        args += [f"%{q}%", f"%{q}%"]
    rows = [_row(r) for r in c.execute(sql + " ORDER BY date DESC, id DESC", args)]
    files = {}
    for f in c.execute("SELECT id, name, mime, log_id FROM garage_files WHERE log_id IS NOT NULL"):
        files.setdefault(f["log_id"], []).append({"id": f["id"], "name": f["name"], "mime": f["mime"]})
    for r in rows:
        r["files"] = files.get(r["id"], [])
    return rows


def _clean_entry(b, old=None):
    e = dict(old or {})
    if "date" in b:
        d = _d(b.get("date"))
        if not d:
            raise ValueError("Date is needed (YYYY-MM-DD)")
        e["date"] = d.isoformat()
    if "cats" in b:
        cats = b.get("cats")
        if isinstance(cats, str):
            cats = [x.strip() for x in cats.split(",")]
        cats = [x for x in (cats or []) if x and "," not in x][:6]
        e["cats"] = ",".join(cats) or "Other"
    for k in ("cost", "odo", "litres", "rate"):
        if k in b:
            v = _num(b.get(k))
            if v is not None and v < 0:
                raise ValueError(f"{k} cannot be negative")
            e[k] = v
    if "meter" in b:                       # the page says whether the odometer was typed or is the GPS estimate
        e["meter"] = None if b["meter"] is None or not e.get("odo") else 1 if b["meter"] else 0
    elif old and e.get("odo") != old.get("odo"):
        e["meter"] = None
    for k in ("note", "link"):
        if k in b:
            e[k] = str(b.get(k) or "")[:2000]
    if "full" in b:
        e["full"] = -1 if b["full"] == "no" else 1 if b.get("full") else 0       # -1: the owner says it was not full
    if "next_date" in b:
        e["next_date"] = _d(b.get("next_date")).isoformat() if _d(b.get("next_date")) else None
    if "at" in b or "date" in b:
        if b.get("at") or not old or (old.get("date") != e.get("date")):
            e["at"] = _at_for(e.get("date"), b.get("at"))
            e["day_part"] = None
    if "Fuel" in _cats(e.get("cats")) and not e.get("litres"):
        e["litres"] = fuel_litres(e.get("cost"), e.get("rate"), e.get("note"))
    return e


def add_entry(c, b, src="app"):
    e = _clean_entry(b)
    e.setdefault("cats", "Other")
    if "date" not in e:
        e["date"] = _today().isoformat()
    cols = ["date", "cats", "cost", "odo", "note", "litres", "rate", "full", "next_date", "link", "at", "meter"]
    e["at"] = e.get("at") or _at_for(e["date"])
    vals = [e.get(k) if k not in ("note", "link") else (e.get(k) or "") for k in cols]
    vals[cols.index("full")] = e.get("full") or 0
    cur = c.execute(f"INSERT INTO garage_log({','.join(cols)}, created, src) VALUES ({','.join('?' * len(cols))}, ?, ?)",
                    vals + [int(time.time()), src])
    return cur.lastrowid


def update_entry(c, eid, b):
    old = c.execute("SELECT * FROM garage_log WHERE id=?", (eid,)).fetchone()
    if not old:
        raise KeyError("No such entry")
    e = _clean_entry(b, dict(old))
    keys = ["date", "cats", "cost", "odo", "note", "litres", "rate", "full", "next_date", "link", "at", "meter", "day_part"]
    c.execute(f"UPDATE garage_log SET {', '.join(k + '=?' for k in keys)}, edited=1 WHERE id=?", [e.get(k) for k in keys] + [eid])


def delete_entry(c, eid):
    for f in c.execute("SELECT id FROM garage_files WHERE log_id=?", (eid,)).fetchall():
        delete_file(c, f["id"])
    c.execute("INSERT INTO garage_gone SELECT CASE WHEN src='app' THEN at ELSE fts END, date, cats, cost, odo "
              "FROM garage_log WHERE id=? AND pushed=1", (eid,))
    c.execute("DELETE FROM garage_log WHERE id=?", (eid,))


# ---------------------------------------------------------------- import / export
def _ensure_openpyxl():
    try:
        import openpyxl  # noqa: F401
        return True
    except ImportError:
        pass
    try:            # pure Python, small: install it on the board the first time it is needed
        subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q", "openpyxl"],
                       check=True, timeout=300)
        import openpyxl  # noqa: F401
        return True
    except Exception:
        return False


def _rows_from_upload(filename, data):
    """Header + rows from .xlsx (the Form Responses sheet) or .csv."""
    name = (filename or "").lower()
    if name.endswith((".xlsx", ".xlsm")):
        if not _ensure_openpyxl():
            raise ValueError("Excel import needs the openpyxl package. On the board run: .venv/bin/pip install openpyxl - or save the sheet as CSV and import that.")
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=False)
        ws = next((w for w in wb.worksheets if w.title.lower().startswith("form responses")), None)
        if ws is None:          # any sheet whose first row has Date + Purpose
            ws = next((w for w in wb.worksheets
                       if {"date", "purpose"} <= {str(v or "").strip().lower() for v in next(w.iter_rows(max_row=1, values_only=True), ())}),
                      wb.worksheets[0])
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        extra = _docs_from_summary(wb)
        return rows, extra
    text = data.decode("utf-8-sig", errors="replace")
    return [r for r in csv.reader(io.StringIO(text))], []


def _docs_from_summary(wb):
    """The owner's Summary sheet lists 'Joy Ride 1 Issue' / 'Joy Ride 1 Expaire' dates (some as
    =C13+117 formulas). Bring those cards in as documents."""
    if "Summary" not in wb.sheetnames:
        return []
    ws = wb["Summary"]
    cells = {}
    for r in range(1, ws.max_row + 1):
        lab, val = ws.cell(r, 1).value, ws.cell(r, 3).value
        cells[r] = (str(lab or "").strip(), val)

    def value(r, depth=0):
        lab, v = cells.get(r, ("", None))
        if isinstance(v, datetime.datetime):
            return v.date()
        if isinstance(v, datetime.date):
            return v
        m = re.fullmatch(r"=C(\d+)\+(\d+)", str(v or "").replace(" ", ""))
        if m and depth < 10:
            base = value(int(m.group(1)), depth + 1)
            return base + datetime.timedelta(days=int(m.group(2))) if base else None
        return None

    cards = {}
    for r, (lab, _) in cells.items():
        m = re.match(r"joy\s*ride\s*(\d+)\s*(issue|expa?ire|expiry)", lab, re.I)
        if m:
            d = value(r)
            if d:
                cards.setdefault(m.group(1), {})["issue" if m.group(2).lower() == "issue" else "expiry"] = d.isoformat()
    return [{"kind": "JoyRide card", "title": f"JoyRide card {n}", **v} for n, v in sorted(cards.items())]


_MON = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _parse_dt(v):
    """A date or date-time from a cell: datetime objects, ISO text, the Google Form's
    '12/6/2026 16:13:32' (month first) or '6-Dec-2026'. Returns a datetime or None."""
    if isinstance(v, datetime.datetime):
        return v
    if isinstance(v, datetime.date):
        return datetime.datetime.combine(v, datetime.time())
    t = str(v or "").strip()
    if not t:
        return None
    try:
        return datetime.datetime.fromisoformat(t.replace("Z", ""))
    except ValueError:
        pass
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?", t)
    if m:
        mo, dd, y, hh, mi, ss = m.groups()
        try:
            return datetime.datetime(int(y), int(mo), int(dd), int(hh or 0), int(mi or 0), int(ss or 0))
        except ValueError:
            return None
    m = re.fullmatch(r"(\d{1,2})[- ]([A-Za-z]{3})[a-z]*[- ](\d{4})", t)
    if m and m.group(2).lower() in _MON:
        return datetime.datetime(int(m.group(3)), _MON[m.group(2).lower()], int(m.group(1)))
    return None


def import_rows(c, filename, data, replace=False):
    rows, docs = _rows_from_upload(filename, data)
    return import_table(c, rows, docs, replace=replace, src="import")


def import_table(c, rows, docs=(), replace=False, src="import"):
    """Rows with a header like the Google Form sheet. A row is matched to one already here by
    its form Timestamp (to the second), else by date + kind + cost + odometer. A sheet row that
    changed in the sheet is updated here, unless it was edited in TagTrail. An entry deleted in TagTrail
    does not come back with the next sync (it does when the file is imported by hand)."""
    if not rows:
        raise ValueError("The file is empty")
    head = [str(h or "").strip().lower() for h in rows[0]]

    def col(*names):
        for n in names:
            for i, h in enumerate(head):
                if h == n or h.startswith(n):
                    return i
        return None
    ix = {"date": col("date"), "purpose": col("purpose", "category", "cats"), "cost": col("cost", "amount"),
          "odo": col("odometer", "odo"), "note": col("note"), "link": col("uploads", "link", "receipt"),
          "rate": col("rate"), "next": col("next servicing", "next"), "litres": col("litres", "liters", "in liter"),
          "ts": col("timestamp")}
    if ix["date"] is None or ix["purpose"] is None:
        raise ValueError("Could not find the Date and Purpose columns in the first row")
    if replace:
        c.execute("DELETE FROM garage_log WHERE src IN ('import', 'sheet')")
    def ident(r):
        return r["date"], r["cats"], r["cost"], r["odo"] or None

    def around(t):                   # Google and TagTrail may round the seconds differently
        return (t, t - 1, t + 1, t - 2, t + 2) if t else ()
    cols = "id, at, fts, src, edited, pushed, date, cats, cost, odo, note, rate, litres, next_date, link"
    seen = {ident(r) for r in c.execute("SELECT date, cats, cost, odo FROM garage_log")}
    by_at = {}                       # form timestamp -> rows here with it (usually one)
    for r in c.execute(f"SELECT {cols} FROM garage_log WHERE fts IS NOT NULL OR (src='app' AND at IS NOT NULL)"):
        by_at.setdefault(r["fts"] or r["at"], []).append(dict(r))   # a TagTrail entry comes back with its own time
    gone = [dict(r) for r in c.execute("SELECT * FROM garage_gone")] if src == "sheet" else []
    gone_at, gone_as = {r["fts"] for r in gone if r["fts"]}, {ident(r) for r in gone if not r["fts"]}
    added = skipped = updated = 0
    read = []                        # entries that brought an odometer
    answers, told = [], {}           # the sheet's rows; form timestamp -> what the sheet has for it
    for r in rows[1:]:
        if not r or all(v in (None, "") for v in r):
            continue
        get = lambda k: r[ix[k]] if ix[k] is not None and ix[k] < len(r) else None
        tsd = _parse_dt(get("ts"))
        dd = _parse_dt(get("date"))
        d = dd.date() if dd else (tsd.date() if tsd else None)
        if not d:
            skipped += 1
            continue
        cats, extra = parse_purpose(get("purpose"))
        note = str(get("note") or "").strip()
        if extra:
            note = (extra + (" - " + note if note else "")).strip()
        nd = _parse_dt(get("next"))
        at = int(tsd.timestamp()) if tsd else None
        b = {"date": d.isoformat(), "cats": cats, "cost": _num(get("cost")),
             "odo": _num(get("odo")) or None,          # 0 in the form means "not written"
             "note": note, "rate": _num(get("rate")), "litres": _num(get("litres")), "link": str(get("link") or ""),
             "next_date": nd.date().isoformat() if nd else None, "full": "Fuel" in cats and _is_full(note), "at": at}
        key = ident({**b, "cats": ",".join(cats)})
        near = next((t for t in around(at) if t in by_at), at)
        answers.append((b, near, key))
        told.setdefault(near, []).append(key)
    for b, near, key in answers:
        at, cands = b["at"], by_at.get(near, []) if near else []
        hit = next((h for h in cands if ident(h) == key), None)
        if hit is None and cands:
            # same time, other contents: the entry that looks like nothing in the sheet any more was changed,
            # there or here (one made in TagTrail is in the sheet only after it was sent)
            left = [h for h in cands if not h.get("met") and ident(h) not in told[near] and (h["src"] != "app" or h["pushed"])]
            alone = len(left) == 1 and sum(k not in map(ident, cands) for k in told[near]) == 1
            hit = left[0] if alone else next((h for h in left if (h["date"], h["cats"]) == key[:2]), None)
        if hit:
            # the same form answer: refresh it if it changed in the sheet (not if edited here)
            hit["met"] = True
            if not hit["edited"] and (hit["src"] != "app" or ident(hit) != key):
                now = (*key, b["note"], b["rate"], b["next_date"], b["link"])
                old = (hit["date"], hit["cats"], hit["cost"], hit["odo"], hit["note"], hit["rate"], hit["next_date"], hit["link"])
                if now != old:
                    litres = b["litres"] or (fuel_litres(b["cost"], b["rate"], b["note"]) if "Fuel" in b["cats"] else None)
                    if hit["src"] == "app" and (b["cost"], b["rate"]) == (hit["cost"], hit["rate"]):
                        litres = hit["litres"]           # typed in TagTrail; the sheet has no litres
                    moved = b["date"] != hit["date"]
                    c.execute("UPDATE garage_log SET date=?, cats=?, cost=?, odo=?, note=?, rate=?, next_date=?, link=?, litres=?, "
                              "meter=CASE WHEN odo IS ? THEN meter ELSE 1 END, at=?, day_part=CASE WHEN ? THEN NULL ELSE day_part END "
                              "WHERE id=?", (*now, litres, b["odo"], _at_for(b["date"], at) if moved else hit["at"], moved, hit["id"]))
                    updated += 1
                    read.append(hit["id"])
            skipped += 1
            continue
        if key in gone_as or any(t in gone_at for t in around(at)):
            skipped += 1
            continue
        if key in seen:
            if at:              # imported before the time was kept: add the exact times now
                c.execute("UPDATE garage_log SET at=?, fts=? WHERE date=? AND cats=? AND cost IS ? AND odo IS ? "
                          "AND src IN ('import','sheet') AND fts IS NULL", (_at_for(b["date"], at), at, *key))
            skipped += 1
            continue
        eid = add_entry(c, b, src=src)
        c.execute("UPDATE garage_log SET pushed=1, fts=? WHERE id=?", (at, eid))   # from the sheet: never sent back
        seen.add(key)
        read.append(eid)
        if at:
            by_at.setdefault(near, []).append(dict(c.execute(f"SELECT {cols} FROM garage_log WHERE id=?", (eid,)).fetchone()))
        added += 1
    if read:
        match_meter(c)
    for eid in read:
        put_right(c, eid)
    docs_added = 0
    for dct in docs:
        if not c.execute("SELECT 1 FROM garage_docs WHERE title=?", (dct["title"],)).fetchone():
            save_doc(c, dct)
            docs_added += 1
    refresh_sheet_fuel(c)
    return {"added": added, "skipped": skipped, "updated": updated, "documents": docs_added}


def export_csv(c):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Date", "Purpose", "Cost", "Odometer-Total (KM)", "Note", "Litres", "Rate in Taka (Per Liter)",
                "Full tank", "Next Servicing Date", "Uploads"])
    for e in reversed(list_log(c)):
        w.writerow([e["date"], ", ".join(e["cats"]), e["cost"] if e["cost"] is not None else "",
                    e["odo"] if e["odo"] is not None else "", e["note"], e["litres"] or "", e["rate"] or "",
                    "yes" if e["full"] else "", e["next_date"] or "", e["link"]])
    return out.getvalue()


def export_xlsx(c):
    """The log as an Excel file with a Summary sheet (needs openpyxl)."""
    if not _ensure_openpyxl():
        return None
    import openpyxl
    from openpyxl.styles import Font
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Log"
    ws.append(["Date", "Purpose", "Cost (Tk)", "Odometer (km)", "Note", "Litres", "Rate (Tk/L)", "Full tank",
               "Next servicing", "Receipt link"])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for e in reversed(list_log(c)):
        ws.append([_d(e["date"]), ", ".join(e["cats"]), e["cost"], e["odo"], e["note"], e["litres"], e["rate"],
                   "yes" if e["full"] else "", _d(e["next_date"]), e["link"]])
    for col, wdt in zip("ABCDEFGHIJ", (12, 30, 10, 13, 45, 8, 10, 9, 13, 40)):
        ws.column_dimensions[col].width = wdt
    s = summary(c)
    ws2 = wb.create_sheet("Summary")
    for k, v in _summary_lines(s):
        ws2.append([k, v])
    ws2.column_dimensions["A"].width = 32
    ws2.column_dimensions["B"].width = 30
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _summary_lines(s):
    f, f2, oil, sv = s["fuel"]["last"] or {}, s["fuel"]["prev"] or {}, s["oil"], s["service"]
    return [
        ("Odometer now (km)", s["odo"]["now"]),
        ("Last fuel (km)", f.get("odo")), ("Last fuel date", f.get("date")), ("Last fuel cost (Tk)", f.get("cost")),
        ("Last fuel litres", f.get("litres")),
        ("Previous fuel (km)", f2.get("odo")), ("Previous fuel date", f2.get("date")),
        ("Mileage now (km/L)", s["fuel"]["mileage_now"]), ("Average mileage (km/L)", s["fuel"]["mileage_avg"]),
        ("Engine oil changed at (km)", oil.get("odo")), ("Engine oil date", oil.get("date")),
        ("Km on this oil", oil.get("km_since")),
        ("Last servicing", sv.get("date")), ("JoyRide services done", sv.get("joyride_count")),
        ("Next servicing", sv.get("next_date")),
        ("Total spent (Tk)", s["totals"]["all"]), ("Fuel spent (Tk)", s["totals"]["fuel"]),
        ("Running cost per km (Tk)", s["totals"]["per_km"]),
    ]


# ---------------------------------------------------------------- odometer (log + GPS)
def gps_device(c):
    r = c.execute("SELECT id FROM devices WHERE id LIKE 'gps:%' AND COALESCE(hidden,0)=0 ORDER BY created_at LIMIT 1").fetchone()
    return r["id"] if r else None


def keep_day_km(c, d):
    """Measure one finished day and store its kilometres. (Positions are pruned after a while; the daily km
    are kept for the odometer.)"""
    dev, a, z = gps_device(c), track.midnight(d), track.midnight(d + datetime.timedelta(days=1))
    old = c.execute("SELECT km, v, gps, est, dark, doubt FROM garage_km WHERE day=?", (d.isoformat(),)).fetchone()
    own = track.own_km(c, dev, a, a).get(d)
    if old and not track.whole_day(c, dev, d):
        gps = old["km"] if old["gps"] is None else old["gps"]
        km = gps if not own else own[0] if own[1] >= z else old["km"]      # (typed that same day: with what it rode later)
        v, unsure = track.VERSION if old["v"] >= GOOD_V or not gps else -track.VERSION, tuple(old)[3:]
    else:
        j = track.journey(c, dev, a, z - 1, road=True)
        km, gps, v, unsure = j["m"] / 1000, j["gps_m"] / 1000, track.VERSION, _unsure(c, dev, a, z, j)
    c.execute("INSERT OR REPLACE INTO garage_km(day, km, v, gps, est, dark, doubt) VALUES (?,?,?,?,?,?,?)",
              (d.isoformat(), round(km, 3), v, round(gps, 3) if own else None, *unsure))


def _unsure(c, dev, a, z, j=None):
    """tagpath.unsure() for this day, or from a to z of it: (km, hours, km it may be off by)."""
    import tagpath
    j = j or track.journey(c, dev, a, z, road=True)
    tag = track.mates(db.get_settings(c))(datetime.date.fromtimestamp(a))
    return tuple(round(x, 2) for x in tagpath.unsure(c, dev, tag, j["path"], a, z))


def update_gps_km(c, days_back=60, since=None):
    """Store the GPS tracker's distance for every finished day not stored yet. Days from the date `since` on
    that need measuring again (track.forget, a better way of measuring) are done now too; the rest of those
    is worked off in the background (roads.py)."""
    dev = gps_device(c)
    first = c.execute("SELECT MIN(ts) FROM points WHERE device_id=?", (dev,)).fetchone()[0] if dev else None
    if not first:
        return 0
    have = {r["day"]: abs(r["v"]) == track.VERSION for r in c.execute("SELECT day, v FROM garage_km")}
    d = max(datetime.date.fromtimestamp(first), _today() - datetime.timedelta(days=days_back))
    n = 0
    while d < _today():
        iso = d.isoformat()
        if iso not in have or (since and d >= since and not have[iso]):
            keep_day_km(c, d)
            n += 1
        d += datetime.timedelta(days=1)
    return n


def odo_on(c, date_iso):
    """The odometer at the end of a past day, from the GPS, for an entry written down later. None for a day
    before the tracker."""
    d, o = _d(date_iso), odometer(c)
    dev = gps_device(c)
    if not d or o["now"] is None or d >= _today() or not dev:
        return o["now"]
    if d.isoformat() < (c.execute("SELECT MIN(day) FROM garage_km").fetchone()[0] or ""):
        return None
    end = int(datetime.datetime.combine(d + datetime.timedelta(days=1), datetime.time()).timestamp()) - 1
    return max(0, round(o["now"] - _meter_km_since(c, dev, end, o["meter"])))


def _km_since(c, dev, at):
    """What the bike rode from unix time `at` until now: (km the GPS measured, km of the days that were put right by hand or
    by the meter, so much of the first that is an estimate, because the tracker was silent)."""
    today, at_day, now = _today(), datetime.date.fromtimestamp(at), int(time.time()) + 60

    def rode(a, b):
        j = track.journey(c, dev, a, b, road=True)
        return (j["m"] - j["own_m"]) / 1000, j["own_m"] / 1000, 0 if j["own"] else j["tag_m"] / 1000
    if at_day >= today:
        return rode(at, now)
    try:
        update_gps_km(c, since=at_day)
    except Exception as e:
        print(f"[garage] gps km: {e}")
    km, own, est = c.execute(f"SELECT COALESCE(SUM(g.km),0), COALESCE(SUM(o.km),0), COALESCE(SUM(CASE WHEN o.km IS NULL THEN g.est END),0) "
                             f"FROM {DAYS} WHERE g.day > ? AND g.day < ?", (dev, at_day.isoformat(), today.isoformat())).fetchone()
    parts = (rode(at, track.midnight(at_day + datetime.timedelta(days=1)) - 1), (km - own, own, est),      # the rest of that day,
             rode(track.midnight(today), now))                                                             # the days after it, today
    return tuple(map(sum, zip(*parts)))


DAYS = "garage_km g LEFT JOIN own_km o ON o.device_id=? AND o.day=g.day AND o.auto>=0"      # o.km: the km typed for that day


def _meter_km_since(c, dev, at, meter):
    """The same as the bike's own meter counts it. Km typed by the owner are that meter's already."""
    gps, own, _ = _km_since(c, dev, at)
    return gps * meter["x"] + own


def odometer(c):
    """The odometer now: the newest reading written in the log (the sheet's last fuel, an oil
    change, or a meter reading) plus what the GPS tracker drove from that very moment on:
    the rest of that day from the positions, every full day after it from the stored daily km,
    and today so far. The bike's own meter counts those km a little differently: see meter_ratio."""
    # the newest reading wins (a correction written today may be lower than an old typo)
    r = c.execute("SELECT date, odo, at FROM garage_log WHERE odo IS NOT NULL AND odo > 0 "
                  "ORDER BY COALESCE(at, 0) DESC, date DESC, id DESC LIMIT 1").fetchone()
    newest_date = c.execute("SELECT MAX(date) FROM garage_log WHERE odo IS NOT NULL AND odo > 0").fetchone()[0]
    if r and newest_date and r["date"] < newest_date:      # an undated older row must not beat a newer date
        r = c.execute("SELECT date, odo, at FROM garage_log WHERE odo IS NOT NULL AND odo > 0 AND date=? "
                      "ORDER BY COALESCE(at, 0) DESC, id DESC LIMIT 1", (newest_date,)).fetchone()
    dev = gps_device(c)
    if not r:
        return {"now": None, "logged": None, "logged_date": None, "logged_at": None, "gps_km": 0.0, "own_km": 0.0, "est_km": 0.0, "add_km": 0.0,
                "has_gps": dev is not None, "meter": meter_ratio(c)}
    base, day = r["odo"], _d(r["date"])
    at = r["at"] or int(datetime.datetime.combine(day, datetime.time(23, 59)).timestamp())
    gps_km, own_km, est = _km_since(c, dev, at) if dev else (0.0, 0.0, 0.0)
    meter = meter_ratio(c)
    add = gps_km * meter["x"] + own_km
    return {"now": round(base + add), "logged": base, "logged_date": r["date"], "logged_at": at, "gps_km": round(gps_km, 1),
            "own_km": round(own_km, 1), "est_km": round(est * meter["x"], 1), "add_km": round(add, 1), "has_gps": dev is not None, "meter": meter}


# ---------------------------------------------------------------- the bike's own meter against the GPS
# The GPS measures the road. A bike's meter counts a few per cent more (or less), and that meter is what the owner
# looks at. So the difference is learnt from the readings they type. The odometer here always uses it, and so do the
# km on every screen unless Settings > "Km like the bike's meter" is off. What is stored is what the GPS measured.
READ = "COALESCE(meter, src <> 'app' OR cats = 'Odometer')"      # read off the meter (an answer of the form always is)
READ_KM, FORM_KM = .4, 2.5      # how far off a reading may be: typed in the Odometer window, or with a refuel (often some km later)
GPS_KM, GPS_PART = .3, .01      # ... and the km of the GPS between two of them
USUAL = .05                     # nothing is known yet: most meters are not farther off than this
LOW, HIGH = .93, 1.1            # and none is farther off than this
LAST_KM = 1500                  # older readings count no more, so a new tyre is noticed
GOOD_V = 3                      # days that this track.VERSION measured are still good enough to compare with the meter


def _gps_count(c, dev, x=None, auto=True):
    """The km as one running count, like an odometer: what the bike's meter counts when that is `x` for one km of the GPS;
    without `x` just what the GPS measured, also on days whose km the owner typed. `auto`: with the days that match_meter()
    put right; it asks without them, and for days of this very track.VERSION. Returns a function: log row -> (the count when
    it was written, days not measured well before that day, the same with that day), None where it cannot say."""
    try:
        update_gps_km(c)
    except Exception as e:
        print(f"[garage] gps km: {e}")
    days, total, bad, prev, typed = {}, 0.0, 0, None, set()
    for r in c.execute(f"SELECT g.day, g.km, g.v, g.gps, o.km AS own, o.auto FROM {DAYS} ORDER BY g.day", (dev,)).fetchall():
        d, own = _d(r["day"]), r["own"]
        if r["auto"] and not auto:
            typed.add(d)
            km = (r["km"] if r["gps"] is None else r["gps"]) * (x or 1)
        elif own is None:
            km = r["km"] * (x or 1)
        else:
            typed.add(d)
            km = (r["km"] - own) * x + own if x else r["km"] if r["gps"] is None else r["gps"]
        bad += prev is not None and (d - prev).days > 1                 # days in between were never stored
        days[d] = (total, km, bad, bad + (r["v"] < (GOOD_V if auto else track.VERSION) and km > 0))
        total, bad, prev = total + km, days[d][3], d

    def until(d, at):
        j = track.journey(c, dev, track.midnight(d), at, road=True)
        plain = not x or j["by_meter"] and not auto
        return (j["gps_m"] * (x or 1) if plain else (j["m"] - j["own_m"]) * x + j["own_m"]) / 1000

    def count(e, timed=False, keep=True):
        d = datetime.date.fromtimestamp(e["at"])
        if d == _today():
            return total + until(d, e["at"]), bad, bad
        if d not in days:
            return None                                                 # before the tracker
        before, km, bad0, bad1 = days[d]
        if timed and km > 2 and datetime.datetime.fromtimestamp(e["at"]).time() == datetime.time(23, 59):
            return None                                                 # only the date is known, and it was ridden that day
        part = 0.0 if not km else None if d in typed else e["day_part"]
        if part is None:
            if track.pruned(c, d) or d not in typed and not track.whole_day(c, dev, d):
                return None
            part = round(min(1.0, until(d, e["at"]) / km), 4)
            if keep and bad0 == bad1 and d not in typed:                # for when the positions are deleted
                c.execute("UPDATE garage_log SET day_part=? WHERE id=?", (part, e["id"]))
        return before + part * km, bad0, bad1
    return count


_learnt = {}                    # {database: (what the ratio was learnt from, meter_ratio())}


def _learnt_from(c):
    """Changes when anything does that the ratio is learnt from."""
    one = lambda q, *a: tuple(c.execute(q, a).fetchone())
    log = one("SELECT MAX(at), COUNT(*), TOTAL(id), TOTAL(odo), TOTAL(odo * (id % 1009)), TOTAL(at), TOTAL(COALESCE(meter, 2) + 4 * (cats = 'Odometer') + "
              "8 * (src = 'app')) FROM garage_log WHERE odo > 0 AND at IS NOT NULL")
    today = (log[0] or 0) >= track.midnight(_today())               # read today: the ride of today counts, too
    return (_today(), db.get_settings(c).get("meter_pct"), log, one("SELECT COUNT(*), TOTAL(km), TOTAL(v), TOTAL(gps) FROM garage_km"),
            one("SELECT COUNT(*), TOTAL(km), TOTAL(at), TOTAL(auto) FROM own_km"), gps_device(c),
            one("SELECT (SELECT MAX(id) FROM points), (SELECT MAX(rowid) FROM road_steps)") if today else None)


def meter_ratio(c):
    """How many km the bike's meter counts for one km of road: {"x": 1.02, "pct": 2.0, "err": x may be off by this part,
    "km": learnt over so many GPS km, "own": typed by the owner, "last": _last_check()}. 1 until something is known. Every
    screen asks for it, so it is kept in memory."""
    kept = _learnt.get(db.DB_PATH)
    if not kept or kept[0] != _learnt_from(c):
        out = _learn(c)
        kept = _learnt[db.DB_PATH] = (_learnt_from(c), out)
    return dict(kept[1])


def like_meter(c, s=None):
    """What one km measured by the GPS counts on the screens: like on the bike's meter, or 1 for the real road (Settings)."""
    s = db.get_settings(c) if s is None else s
    return meter_ratio(c)["x"] if s.get("km_like_meter", "1") == "1" else 1.0


def _readings(c):
    """The newest readings of the bike's meter, oldest first. `err`: one may be off by so many km."""
    return c.execute(f"SELECT id, odo, at, day_part, CASE cats WHEN 'Odometer' THEN {READ_KM} ELSE {FORM_KM} END AS err FROM garage_log "
                     f"WHERE odo > 0 AND at IS NOT NULL AND {READ} ORDER BY at DESC, id DESC LIMIT 60").fetchall()[::-1]


def _silent_days(c, dev, until):
    """The days on which the tracker was silent: {date: (km that are an estimate, hours, km it may be off by)}; today up
    to `until`."""
    out = {_d(r["day"]): (r["est"], r["dark"], r["doubt"]) for r in c.execute("SELECT day, est, dark, doubt FROM garage_km WHERE doubt > 0")}
    a = track.midnight(_today())
    if until >= a:
        out[_today()] = _unsure(c, dev, a, until)
    return {d: x for d, x in out.items() if x[2]}


def _learn(c):
    own = _num(db.get_settings(c).get("meter_pct"))
    out, dev = {"x": 1.0, "pct": 0.0, "err": USUAL, "km": 0, "own": own is not None, "last": None}, gps_device(c)
    if own is not None:
        own = max(-15.0, min(15.0, own))
        out.update(x=1 + own / 100, pct=round(own, 1), err=GPS_PART)
    rows = _readings(c)
    if not dev or len(rows) < 2:
        return out
    count = _gps_count(c, dev)
    silent, own_km = _silent_days(c, dev, rows[-1]["at"]), track.own_km(c, dev, rows[0]["at"], rows[-1]["at"])
    typed = [track.midnight(d) for d, x in own_km.items() if not x[2]]     # (not those that match_meter() put right: it asks for this ratio)
    guess = {track.midnight(d): x[2] ** 2 for d, x in silent.items()}
    reads = [(r, b) for r in rows for b in [count(r, timed=True)] if b]
    out["last"] = _last_check(reads, silent, {d for d, x in own_km.items() if x[2]})
    if own is not None:
        return out
    runs, last, doubt = [], None, 0.0                                   # readings with neither a ride missing nor a mistake between them
    for r, b in reads:
        if last:
            (r1, b1), err = last, 2 * math.hypot(last[0]["err"], r["err"])
            meter, gps = r["odo"] - r1["odo"], b[0] - b1[0]
            by_hand = any(r1["at"] - 86400 < d <= r["at"] for d in typed)       # the owner says that the GPS was wrong there
            doubt += sum(sq for d, sq in guess.items() if r1["at"] - 86400 < d <= r["at"])
        if not last or b[2] != b1[1] or by_hand or not LOW * gps - err <= meter <= HIGH * gps + err:
            runs.append([])
        if reads[-1][1][0] - b[0] <= LAST_KM:
            runs[-1].append((r["odo"], b[0], r["err"], doubt))
        last = r, b
    # Any two readings of a run say something, and more so the farther apart they are. The one in the middle of all that
    # counts: a reading that was typed late, or wrong, then changes little. And as long as they say little, so does it.
    pairs, known = [], 0.0
    for run in runs:
        sure = [0.0]
        for i, (odo, km, err, sq) in enumerate(run):
            for odo2, km2, err2, sq2 in run[i + 1:]:
                gps = km2 - km
                if gps >= 1:
                    sure.append(gps ** 2 / (err ** 2 + err2 ** 2 + GPS_KM ** 2 + (GPS_PART * gps) ** 2 + sq2 - sq))
                    pairs.append(((odo2 - odo) / gps, sure[-1]))
        known += max(sure)
    if not pairs:
        return out
    x, half = 1.0, sum(w for _, w in pairs) / 2
    for x, w in sorted(pairs):
        half -= w
        if half <= 0:
            break
    x = 1 + (max(LOW, min(HIGH, x)) - 1) * known / (known + USUAL ** -2)
    return {**out, "x": round(x, 4), "pct": round((x - 1) * 100, 1), "err": round(math.hypot(GPS_PART, (known + USUAL ** -2) ** -.5), 4),
            "km": round(sum(run[-1][1] - run[0][1] for run in runs if run))}


def _last_check(reads, silent, matched):
    """The two newest readings: what the meter counted between them and what the GPS measured, for the owner to compare.
    `missed`: no meter counts that much more than the road, so the tracker did not see all of this way (no network, no
    power), or one of the readings is a mistake. "est": so many of these km are an estimate, because the tracker was
    silent; "matched": the days that were put right with these readings (match_meter)."""
    if len(reads) < 2:
        return None
    (r1, b1), (r2, b2) = reads[-2:]
    meter, gps = r2["odo"] - r1["odo"], b2[0] - b1[0]
    if meter <= 0 or b2[2] != b1[1]:
        return None
    there = lambda d: r1["at"] - 86400 < track.midnight(d) <= r2["at"]
    return {"id": r2["id"], "from": r1["at"], "to": r2["at"], "meter": round(meter), "gps": round(gps, 1),
            "missed": meter > HIGH * gps + 2 * math.hypot(r1["err"], r2["err"]),
            "est": round(sum(x[0] for d, x in silent.items() if there(d)), 1), "matched": sorted(d.isoformat() for d in matched if there(d))}


# Where the tracker was silent, the km are an estimate: what the backup tag tells, or the shortest road. Two readings of the
# bike's meter around it say what it really rode.
LEAST_KM = .5           # a day is not changed for less than this, or twice as much when it had no such km
LATE_KM = 8             # a reading with a refuel is often written down some km later, now and then many
TOP_KMH = 45            # no bike is faster than this all the time


def match_meter(c):
    """Put the days right on which the tracker was silent, with the readings of the bike's meter: what it counted between
    two of them, less what the GPS measured, was ridden in the silence. The estimate and the meter count by how sure each
    is. Such a day is kept like one whose km the owner typed (track.set_own_km, `auto`). Days that were measured all
    through are never touched, nor those that the owner set. Worked out from scratch each time: a reading that is
    corrected, or positions that come late, change it or take it back. Returns the dates that changed."""
    dev, rows = gps_device(c), _readings(c)
    if not dev:
        return []
    own = {_d(r["day"]): r for r in c.execute("SELECT day, km, at, auto FROM own_km WHERE device_id=?", (dev,))}
    silent = _silent_days(c, dev, rows[-1]["at"]) if rows else {}
    if not silent and not any(r["auto"] == 1 for r in own.values()):
        return []
    ratio, one = meter_ratio(c), datetime.timedelta(days=1)
    count, x = _gps_count(c, dev, ratio["x"], auto=False), ratio["x"]
    reads = [(r, b) for r in rows for b in [count(r, timed=True)] if b]

    def days(p, q):
        """The silent days between two readings: {date: (km of the estimate, hours, its square error)}"""
        out = {}
        for d, part in silent.items():
            a, z = max(p[0]["at"], track.midnight(d)), min(q[0]["at"], track.midnight(d + one) - 1)
            if a < z and not (d in own and own[d]["auto"] == 0):        # (else: not between them, or the owner knows better)
                est, dark, doubt = part if z - a == 86399 or track.pruned(c, d) else _unsure(c, dev, a, z)
                if doubt:
                    out[d] = est * x, dark, doubt ** 2
        return out

    @functools.lru_cache(None)
    def off(i, j):
        """(km that the meter counted more than TagTrail between two readings, the square error of that, and of the estimate,
        those days)"""
        p, q = reads[i], reads[j]
        gone, km = days(p, q), q[1][0] - p[1][0]
        err = [LATE_KM if r["err"] > READ_KM else READ_KM for r in (p[0], q[0])] + [GPS_KM, ratio["err"] * max(0, km - sum(v[0] for v in gone.values()))]
        return q[0]["odo"] - p[0]["odo"] - km, sum(e * e for e in err), sum(v[2] for v in gone.values()), gone

    def odd(i, j):
        """Over 9: this cannot be chance. (But in the silence it may well have ridden far more than anybody saw.)"""
        o, err, doubt, gone = off(i, j)
        return min(6 if gone and o > 0 else math.inf, o * o / (err + doubt))
    good = list(range(len(reads)))
    while len(good) > 2:                                                # a reading without which the others agree is a mistake
        gain, i = max((odd(a, b) + odd(b, z) - odd(a, z), b) for a, b, z in zip(good, good[1:], good[2:]))
        if gain < 9:
            break
        good.remove(i)
    more, wait = {}, set()
    for i, j, k in zip(good, good[1:], good[2:] + [None]):
        o, err, doubt, gone = off(i, j)
        if gone and reads[j][1][2] != reads[i][1][1]:                   # a day between them is not measured yet
            wait |= set(gone)
            continue
        est, hours, wild = sum(v[0] for v in gone.values()), sum(v[1] for v in gone.values()), o * o > 9 * (err + doubt)
        if not gone or o < -est - 3 * err ** .5 or o + est > TOP_KMH * hours or wild and (k is None or odd(j, k) > 9):
            continue                                                    # a mistake, or so much that the next reading has to confirm it
        o = max(-est, o * (1 - err / (o * o if wild else err + doubt)))
        for d, (km, _, sq) in gone.items():
            more[d] = more.get(d, 0) + o * (km / est if o < 0 else sq / doubt)
    changed = []
    for d in sorted({*more, *(d for d, r in own.items() if r["auto"] == 1)} - wait):
        old, a = own.get(d), track.midnight(d)
        if old and old["auto"] != 1 or d < _today() and not track.whole_day(c, dev, d):
            continue                                                    # set by the owner; or it stays as it was stored
        km, at = None, track.midnight(d + one) if d < _today() else rows[-1]["at"]
        if abs(more.get(d, 0)) >= LEAST_KM * (1 if silent.get(d, (0,))[0] >= .5 else 2):
            r = c.execute("SELECT km, gps FROM garage_km WHERE day=?", (d.isoformat(),)).fetchone() if d < _today() else None
            km = (r["km"] if r["gps"] is None else r["gps"]) if r else track.journey(c, dev, a, at, road=True)["gps_m"] / 1000
            km = round(km * x + more[d], 1)
        if old and (km is None or abs(old["km"] - km) > .05 or old["at"] != at) or not old and km is not None:
            track.set_own_km(c, dev, d, km, at, auto=True)
            changed.append(d)
    return changed


def day_by_meter(c, d):
    """The km of this day by the bike's own meter, when it was read before the first ride and after the last one (that may
    have been the evening before and the next morning): {"km", "from", "to"} with the two readings, else None. A ride
    before the first or after the last of them is added from the GPS."""
    dev, a, z = gps_device(c), track.midnight(d), track.midnight(d + datetime.timedelta(days=1)) - 1
    rows = c.execute(f"SELECT id, odo, at, day_part FROM garage_log WHERE odo > 0 AND at > ? AND at < ? AND {READ} ORDER BY at, id",
                     (a - 3 * 86400, z + 3 * 86400)).fetchall()
    if not dev or len(rows) < 2:
        return None
    count = _gps_count(c, dev)
    start, end = (count({"id": None, "at": t, "day_part": None}, keep=False) for t in (a, min(z, int(time.time()))))
    if not start or not end:
        return None
    reads = [(r, b[0]) for r in rows for b in [count(r, timed=True)] if b]
    reads = ([x for x in reads if x[0]["at"] < a and x[1] > start[0] - .3][-1:] + [x for x in reads if a <= x[0]["at"] <= z]
             + [x for x in reads if x[0]["at"] > z and x[1] < end[0] + .3][:1])
    if len(reads) < 2 or reads[-1][0]["odo"] < reads[0][0]["odo"]:
        return None
    (r1, b1), (r2, b2) = reads[0], reads[-1]
    km = r2["odo"] - r1["odo"] + max(0, b1 - start[0]) + max(0, end[0] - b2)
    return {"km": round(km, 1), "from": {"odo": r1["odo"], "at": r1["at"]}, "to": {"odo": r2["odo"], "at": r2["at"]}}


def put_right(c, eid, sides=(-1, 1)):
    """The meter was read for this entry. The GPS estimates written between it and the readings before and after it are
    worked out again from both ends, so the km between two refuels, and with them the mileage, are right; those
    written since the newest reading start from it. Returns how many entries changed."""
    rows = c.execute(f"SELECT id, at, odo, meter, day_part, {READ} AS was_read FROM garage_log WHERE odo > 0 AND at IS NOT NULL "
                     "ORDER BY at, id").fetchall()
    i = next((k for k, r in enumerate(rows) if r["id"] == eid and r["was_read"]), None)
    dev = gps_device(c)
    if i is None or not dev:
        return 0
    todo, n = [], 0
    for step in sides:
        j = i + step
        while 0 <= j < len(rows) and rows[j]["meter"] == 0:
            j += step
        if j < 0:
            continue
        part, newest = rows[min(i, j):max(i, j) + 1], j == len(rows)
        marks = c.execute("SELECT id, at, NULL AS day_part FROM garage_reserve WHERE typed=0 AND at > ? AND at < ?",
                          (part[0]["at"], int(time.time()) + 60 if newest else part[-1]["at"])).fetchall()
        if len(part) > (1 if newest else 2) or marks:
            todo.append((part, marks, newest))
    count = _gps_count(c, dev, meter_ratio(c)["x"]) if todo else None
    for part, marks, newest in todo:
        a, *mid = [count(r) for r in part]
        b = mid[-1] if mid else a
        if None in (a, *mid) or b[2] != a[1]:
            continue
        x = 1.0
        if not newest:
            if b[0] <= a[0]:
                continue
            x = (part[-1]["odo"] - part[0]["odo"]) / (b[0] - a[0])
            if not .85 <= x <= 1.2:                                     # a typing mistake, or the tracker was off
                continue
        for r, g in zip(part[1:] if newest else part[1:-1], mid):
            odo = round(part[0]["odo"] + (g[0] - a[0]) * x)
            if odo != r["odo"]:
                c.execute("UPDATE garage_log SET odo=?, edited=1 WHERE id=?", (odo, r["id"]))
                n += 1
        for m in marks:                                                 # "On reserve" was pressed on the same estimate
            g = count(m, keep=False)
            if g and g[2] == a[1]:
                c.execute("UPDATE garage_reserve SET odo=? WHERE id=?", (round(part[0]["odo"] + (g[0] - a[0]) * x), m["id"]))
    return n


def put_right_day(c, d):
    """The km of this day are no longer what they were (typed by the owner, or positions came late): the GPS estimates
    written on it, and after it up to the next reading of the meter, are worked out again."""
    reads = c.execute(f"SELECT id, at FROM garage_log WHERE odo > 0 AND at < ? AND {READ} ORDER BY at, id",
                      (track.midnight(d + datetime.timedelta(days=1)),)).fetchall()
    before = sum(1 for r in reads if r["at"] < track.midnight(d))
    return sum(put_right(c, r["id"], (1,)) for r in reads[max(0, before - 1):])


def measure_again(c, days):
    """Positions of these days (dates) came late. The day after is measured from where the bike then stood, so it changes too."""
    for d in days:
        for x in (d, d + datetime.timedelta(days=1)):
            if x < _today():
                keep_day_km(c, x)
    match_meter(c)
    for d in days:
        put_right_day(c, d)


# ---------------------------------------------------------------- fuel: how far to the next refuel
def _fuel_line(run):
    """(km/L, litres in the tank just before the last fill) from fills of any size.

    How full the tank was at each fill is unknown, but the fuel burnt up to a fill can never be more
    than what went in before it. So the straight line 'litres burnt by km' must stay under the points
    (odometer, litres put in before this fill), and it touches them where the tank was lowest. That
    line is one edge of the lower hull; its slope is the mileage and the gap above it is the fuel that
    was still there, counted from the lowest level the owner refuels at."""
    pts, put = [], 0.0
    for e in run:
        pts.append((e["odo"], put))
        put += e["litres"] or 0
    hull = []
    for p in pts:
        while len(hull) >= 2 and (hull[-1][0] - hull[-2][0]) * (p[1] - hull[-2][1]) <= \
                (hull[-1][1] - hull[-2][1]) * (p[0] - hull[-2][0]):
            hull.pop()
        hull.append(p)
    mid = sum(x for x, _ in pts) / len(pts)
    (x1, y1), (x2, y2) = next((q for q in zip(hull, hull[1:]) if q[0][0] <= mid <= q[1][0]), (hull[0], hull[-1]))
    if x2 <= x1 or y2 <= y1:
        return None, 0.0
    slope = (y2 - y1) / (x2 - x1)
    return 1 / slope, max(0.0, pts[-1][1] - (y1 + slope * (pts[-1][0] - x1)))


def _fuel_level(run, cap):
    """(km/L, litres above reserve just before the last fill) from the fills in `run`, oldest first.

    The owner refuels when the bike goes on reserve, so the usual fill burns exactly what was put in
    before it. The median of those gives the normal mileage, untouched by one odd fill. A gap far longer
    than the fuel could take the bike means a refuel was not written down: counting starts again there."""
    gaps = sorted((b["odo"] - a["odo"]) / a["litres"] for a, b in zip(run, run[1:]) if b["odo"] > a["odo"])
    gaps = [g for g in gaps if 15 <= g <= 100]
    if not gaps:
        return None, 0.0
    usual = gaps[len(gaps) // 2] if len(gaps) % 2 else (gaps[len(gaps) // 2 - 1] + gaps[len(gaps) // 2]) / 2
    level, start = 0.0, 0
    for i in range(1, len(run)):
        level = min(cap, level + run[i - 1]["litres"]) - (run[i]["odo"] - run[i - 1]["odo"]) / usual
        if level < -max(3, 0.8 * run[i - 1]["litres"]):
            start = i                                     # more km than fuel: a fill is missing here
        level = max(0.0, level)
    kmpl, left = _fuel_line(run[start:]) if len(run) - start >= 2 else (usual, 0.0)
    if not kmpl or abs(kmpl / usual - 1) > 0.35:
        kmpl, left = usual, level
    return kmpl, left


def set_reserve(c, on, odo=None):
    """The reserve button; `odo` corrects the reading at which it went on reserve. Only marks since the last refuel count; a new refuel ends the reserve by itself."""
    fills = [e for e in list_log(c) if "Fuel" in e["cats"]]
    since = max((e["at"] or _at_for(e["date"]) or 0 for e in fills), default=0)
    now = odometer(c)["now"]
    if on and odo is not None:
        start = max((e["odo"] for e in fills if e["odo"]), default=0)
        if now is None or not start <= odo <= now:
            raise ValueError(f"Write a reading between {start:.0f} and {now or 0:.0f} km")
    c.execute("DELETE FROM garage_reserve WHERE at >= ?", (since,))
    c.execute("INSERT INTO garage_reserve(at, odo, is_on, typed) VALUES (?,?,?,?)",
              (int(time.time()), now if odo is None else odo, 1 if on else 0, 0 if odo is None else 1))


FULL_PART = 0.9        # this much of (reserve to full) in one go can only be a full tank, marked or not


def _tank_history(fills, marks, cap, reserve):
    """Follow the tank through all refuels. Two moments are known exactly: a full tank, and the moment the
    owner pressed the reserve button. Between two of them
        km/L = km ridden / (litres at the first + litres put in between - litres at the second)
    which for full tank to full tank is simply km / litres put in - also when part of it ran on reserve,
    because that refuel filled the reserve up again.
    -> (km/L, litres in the whole tank right after the last refuel, {fill id: its own full-to-full}, {ids of full tanks})"""
    size = cap + reserve
    big = lambda e: FULL_PART * cap <= (e["litres"] or 0) <= size + 0.5 and not e.get("no_full")

    def follow(full_ids, maybe=None, usual=None):
        events = sorted([(e["odo"] or 0, 1, e) for e in fills if e["odo"]] + [(m, 0, None) for m in marks], key=lambda x: x[:2])
        level, at, put, segs, own, litres, since = None, None, 0.0, [], {}, 0.0, None
        for odo, _, e in events:
            if e is not None and not e["litres"]:
                level = since = None                      # amount unknown: nothing can be counted across it
                continue
            if e is None:
                known = reserve
            else:
                put += e["litres"]
                litres += e["litres"]
                if maybe and e["id"] in maybe and since is not None and litres > 2 \
                        and abs((odo - since) / litres / usual - 1) <= maybe[e["id"]]:
                    full_ids.add(e["id"])             # it put back just what was burnt: the tank is full again
                known = size if e["id"] in full_ids else None
            if known is None:
                continue
            if level is not None and odo - at >= 60 and level + put - known > 1:
                segs.append((odo - at, level + put - known))
            if e is not None:
                if since is not None and odo - since >= 30:
                    own[e["id"]] = {"km": round(odo - since), "l": round(litres, 2), "kmpl": round((odo - since) / litres, 1)}
                since, litres = odo, 0.0
            level, at, put = known, odo, 0.0
        segs = [x for x in segs if 15 <= x[0] / x[1] <= 100]
        if not segs:
            return None, own
        # what is normal: from full tanks when there are any - a reserve button pressed early must not sway it
        ks = sorted([v["km"] / v["l"] for v in own.values() if 15 <= v["kmpl"] <= 100][-9:] or [km / l for km, l in segs[-9:]])
        usual = ks[len(ks) // 2] if len(ks) % 2 else (ks[len(ks) // 2 - 1] + ks[len(ks) // 2]) / 2
        ok = lambda k: abs(k / usual - 1) <= 0.25              # far off = a refuel not written down
        tanks = [v["km"] / v["l"] for v in own.values() if 15 <= v["kmpl"] <= 100 and ok(v["km"] / v["l"])]
        if tanks:
            near = [v for v in own.values() if 15 <= v["kmpl"] <= 100 and ok(v["km"] / v["l"])][-3:]
            own["last3"] = sum(v["km"] for v in near) / sum(v["l"] for v in near)
            return tanks[-1], own                             # always the newest full tank to full tank
        good = [x for x in segs if ok(x[0] / x[1])][-3:] or segs[-1:]
        return sum(x[0] for x in good) / sum(x[1] for x in good), own

    full = {e["id"] for e in fills if big(e)}
    kmpl, _ = follow(full)
    marked = {e["id"] for e in fills if e["full"]} - full
    if not kmpl:
        full |= marked
        kmpl, _ = follow(full)
    if kmpl:        # small refuels: full when the litres agree with the km since the last full tank
        maybe = {e["id"]: 0.25 if e["full"] else 0.1 for e in fills if e["id"] not in full and not e.get("no_full")}
        follow(full, maybe, kmpl)
    kmpl, own = follow(full)
    return kmpl, size, own, full, own.pop("last3", kmpl)


TANK_L = 13.8          # reserve to full, until the refuels have shown it


def learn_tank(fills, marks, kmpl, own, full):
    """Litres from reserve to full, learnt from the reserve button: from a full tank to the press exactly that
    much was burnt (plus what was added on the way). The middle of the last five, so one early or late press
    does not count for much; a single press only moves it half way. -> (litres or None, presses used)"""
    f = sorted((e for e in fills if e["odo"]), key=lambda e: e["odo"])
    got = []
    for m in marks:
        start = next((i for i in range(len(f) - 1, -1, -1) if f[i]["odo"] <= m and f[i]["id"] in full), None)
        if start is None:
            continue
        later = [e for e in f[start + 1:] if e["odo"] <= m]
        end = next((e for e in f[start + 1:] if e["id"] in full), None)
        k = own[end["id"]]["kmpl"] if end and end["id"] in own and 15 <= own[end["id"]]["kmpl"] <= 100 else kmpl
        litres = (m - f[start]["odo"]) / k - sum(e["litres"] or 0 for e in later)
        if TANK_L * 0.7 <= litres <= TANK_L * 1.3:
            got.append(litres)
    got = sorted(got[-5:])
    if not got:
        return None, 0
    n = len(got)
    mid = got[n // 2] if n % 2 else (got[n // 2 - 1] + got[n // 2]) / 2
    return round((mid + TANK_L) / 2 if n == 1 else mid, 1), n


def _level_after(fills, marks, last, kmpl, size, reserve, full):
    """Litres in the whole tank right after the refuel `last`; None when no full tank or reserve press is known."""
    events = sorted([(e["odo"], 1, e) for e in fills if e["odo"] and e["odo"] <= last["odo"]]
                    + [(m, 0, None) for m in marks if m <= last["odo"]], key=lambda x: x[:2])
    level = at = None
    for odo, _, e in events:
        if level is not None:
            level = max(0.0, level - (odo - at) / kmpl)
        if e is None:
            level = reserve
        elif e["id"] in full:
            level = size
        elif not e["litres"]:
            level = None
        elif level is not None:
            level = min(size, level + e["litres"])
        at = odo
    return level


def recent_fills(fills, own, full, kmpl):
    """Every refuel, newest first: km since the one before, and its mileage. A full tank has an exact one
    (km since the last full tank / litres put in since); a part refuel shows the mileage known at that time."""
    out, known, prev = [], None, None
    for e in sorted(fills, key=lambda e: (e["date"], e["at"] or 0, e["id"])):
        o = own.get(e["id"])
        if o and 15 <= o["kmpl"] <= 100:
            known = o["kmpl"]
        gap = round(e["odo"] - prev["odo"]) if prev and prev["odo"] and e["odo"] and e["odo"] > prev["odo"] else None
        out.append({**{k: e[k] for k in ("id", "date", "odo", "cost", "litres", "rate")}, "full": e["id"] in full, "gap": gap,
                    "km": o["km"] if o else None, "l": o["l"] if o else None,
                    "kmpl": o["kmpl"] if o else None, "approx": None if o else known or (round(kmpl, 1) if kmpl else None)})
        prev = e
    return out[::-1]


def fuel_average(fills, full):
    """All refuels so far: km ridden / litres they burnt. From the first full tank to the last one when there
    are two; else from the first refuel to the last, whose fuel is still in the tank."""
    f = sorted((e for e in fills if e["odo"]), key=lambda e: e["odo"])
    ends = [i for i, e in enumerate(f) if e["id"] in full]
    exact = len(ends) >= 2
    a, b = (ends[0], ends[-1]) if exact else (0, len(f) - 1)
    out = {"kmpl": None, "km": None, "l": None, "since": None, "all_l": round(sum(e["litres"] or 0 for e in fills), 1),
           "cost": round(sum(e["cost"] or 0 for e in fills)), "n": len(fills)}
    if b <= a:
        return out
    litres = sum(e["litres"] or 0 for e in (f[a + 1:b + 1] if exact else f[a:b]))
    km = f[b]["odo"] - f[a]["odo"]
    if litres > 0 and km > 0:
        out.update(kmpl=round(km / litres, 1), km=round(km), l=round(litres, 1), since=f[a]["date"])
    return out


def fuel_range(c, log, odo):
    """Km driven since the last refuel and km left until the bike goes on reserve, whatever amount is put in.

    All litres here are above reserve: the reserve itself is never counted.
    fuel now = what was still above reserve at the last refuel + what was added - km since / (km/L)
    `log` is oldest first. None when there is no fuel entry at all; `need` says what is missing."""
    fills = [e for e in log if "Fuel" in e["cats"]]
    if not fills:
        return None
    s = db.get_settings(c)
    typed = _num(s.get("tank_l"))
    cap = max(1.0, typed or TANK_L)                        # reserve to full: typed by the owner, else learnt below
    last = max(fills, key=lambda e: (e["date"], e["at"] or 0, e["id"]))
    out = {"date": last["date"], "odo": last["odo"], "cost": last["cost"], "used_km": None, "left_km": None, "total_km": None,
           "kmpl": None, "left_l": None, "pct": None, "next_odo": None, "next_date": None, "status": "unknown", "need": None,
           "has_gps": odo["has_gps"], "carried_l": 0.0, "tank_l": cap, "reserve_l": _num(s.get("reserve_l")) or 0, "litres": None, "kmpl_own": False, "kmpl_left": None, "tank_presses": 0,
           "reserve_km": None, "reserve": {"on": False, "manual": False, "used_km": 0, "since_odo": None, "left_km": None}}
    if last["odo"] and odo["now"] is not None:
        out["used_km"] = max(0, round(odo["now"] - last["odo"]))
    elif odo["has_gps"]:                      # the odometer was not written at the pump: GPS km since then
        out["used_km"] = round(_meter_km_since(c, gps_device(c), last["at"] or _at_for(last["date"]), odo["meter"]))
        if odo["now"] is not None:
            last = {**last, "odo": odo["now"] - out["used_km"]}
    rate = next((e["rate"] for e in reversed(fills) if e.get("rate")), None)
    litres = last["litres"] or (last["cost"] / rate if last["cost"] and rate else None)
    out["litres"] = round(litres, 2) if litres else None

    reserve = out["reserve_l"]
    fills = [last if e["id"] == last["id"] else e for e in fills]
    if litres and not last["litres"]:
        last = {**last, "litres": litres}
        fills = [last if e["id"] == last["id"] else e for e in fills]
    marks = c.execute("SELECT at, odo, is_on FROM garage_reserve ORDER BY at").fetchall()
    presses = [m["odo"] for m in marks if m["is_on"] and m["odo"]]
    exact, size, own_seg, full, steady = _tank_history(fills, presses, cap, reserve)
    if exact and not typed:
        learnt, n = learn_tank(fills, presses, steady, own_seg, full)
        if learnt:
            cap, out["tank_presses"] = learnt, n
    # the most the owner ever got into it in one refuel written in the app: the tank is at least that big
    most = max([e["litres"] or 0 for e in fills if e["id"] in full and e.get("src") == "app" and (e["litres"] or 0) <= 1.2 * size] or [0])
    if not typed and most > cap + reserve:
        cap = round(most - reserve, 1)
    size = cap + reserve
    out["tank_l"], out["tank_typed"] = cap, bool(typed)
    out["fills"] = recent_fills(fills, own_seg, full, None)
    out["method"] = "full" if exact else "usual"
    out["avg"] = fuel_average(fills, full)

    # no full tank on record: the newest fills in a row that have both odometer and litres, the last one at the end
    run = [last] if last["odo"] else []
    for e in sorted((e for e in fills if e["id"] != last["id"]), key=lambda e: (e["date"], e["at"] or 0, e["id"]), reverse=True):
        if not run or not e["odo"] or not e["litres"] or e["odo"] > run[0]["odo"] or len(run) == 20:
            break
        run.insert(0, e)
    kmpl, left = _fuel_level(run, cap) if len(run) >= 2 else (None, 0.0)
    if exact:
        kmpl = exact
    # the km still to come: the last three full tanks together foretell the next one better than the last alone
    # (his 2024-26 refuels: typically 4.9 % off against 5.9 %)
    run_k = steady if exact else kmpl
    mark = next((m for m in reversed(marks) if m["at"] >= (last["at"] or _at_for(last["date"]) or 0)), None)
    pressed = bool(mark and mark["is_on"])
    if pressed and odo["now"] is not None:        # known even before the mileage is
        out["reserve"] = {"on": True, "manual": True, "used_km": max(0, round(odo["now"] - (mark["odo"] or odo["now"]))),
                          "since_odo": mark["odo"], "left_km": None}
    own = _num(s.get("fuel_kmpl"))
    if own and 5 <= own <= 150:                # typed by the owner: wins over the calculation
        kmpl, out["kmpl_own"] = own, True
        run_k = own
    out["fills"] = recent_fills(fills, own_seg, full, kmpl)
    if not kmpl:
        out["need"] = "mileage"               # needs two fills with odometer and litres
        return out
    out["kmpl"], out["kmpl_left"] = round(kmpl, 1), round(run_k, 1)
    kmpl = run_k
    if not litres:
        out["need"] = "litres"
        return out
    # litres above reserve right after the last refuel
    tank = _level_after(fills, presses, last, kmpl, size, reserve, full) if last["odo"] else None
    level = tank - reserve if tank is not None else min(max(cap, litres), left + litres)
    out["full"] = last["id"] in full
    out["carried_l"] = round(max(0.0, level + reserve - litres), 1) if tank is not None else round(level - litres, 1)
    out["total_km"] = round(level * kmpl)
    if out["used_km"] is None:
        out["need"] = "odometer"
        return out
    out["left_km"] = out["total_km"] - out["used_km"]
    out["left_l"] = round(max(0.0, out["left_km"] / kmpl), 1)
    out["pct"] = max(0, min(100, round(100 * out["left_km"] / kmpl / cap)))
    if odo["now"] is not None:
        out["next_odo"] = odo["now"] + out["left_km"]
    out["status"] = "soon" if out["left_km"] <= 40 else "ok"
    rkm = out["reserve_l"] * kmpl
    out["reserve_km"] = round(rkm)
    if not pressed and out["left_km"] <= 0 and not (mark and not mark["is_on"]):      # the fuel is used up: reserve by itself
        out["reserve"] = {"on": True, "manual": False, "used_km": -out["left_km"], "since_odo": out["next_odo"]}
    if out["reserve"]["on"]:
        out["reserve"]["left_km"] = max(0, round(rkm - out["reserve"]["used_km"]))
        if out["total_km"] <= 0 and not pressed:              # a small refuel that did not even fill the reserve
            out["reserve"].update(since_odo=None, used_km=out["used_km"])
        out.update(status="due", left_km=min(0, out["left_km"]), left_l=0.0, pct=0)
    else:
        out["left_km"] = max(0, out["left_km"])                 # "not on reserve": the bike went further than expected
    # at the pace of the last two weeks, on which day?
    since = (_today() - datetime.timedelta(days=14)).isoformat()
    n, km = c.execute("SELECT COUNT(*), COALESCE(SUM(km),0) FROM garage_km WHERE day >= ?", (since,)).fetchone()
    if n >= 5 and km / n >= 1 and out["left_km"] > 0:
        out["km_day"] = round(km / n, 1)
        out["next_date"] = (_today() + datetime.timedelta(days=int(out["left_km"] / (km / n)))).isoformat()
    return out


# ---------------------------------------------------------------- summary
def _has(e, kind):
    if kind == "SERVICE":
        return bool(SERVICE & set(e["cats"]))
    if kind in CATEGORIES:
        return kind in e["cats"]
    return kind.lower() in (e["note"] or "").lower() or kind.lower() in ",".join(e["cats"]).lower()


def summary(c):
    log = list(reversed(list_log(c)))            # oldest first
    odo = odometer(c)
    fuels = [e for e in log if "Fuel" in e["cats"] and e["odo"]]
    fuels.sort(key=lambda e: (e["odo"], e["date"]))
    last, prev = (fuels[-1] if fuels else None), (fuels[-2] if len(fuels) > 1 else None)
    pick = lambda e: {k: e[k] for k in ("id", "date", "odo", "cost", "litres", "rate", "full", "note")} if e else None

    # mileage now: km since the previous fill / litres put in then (the spreadsheet's method)
    mileage_now = None
    if last and prev and prev.get("litres") and last["odo"] > prev["odo"]:
        mileage_now = round((last["odo"] - prev["odo"]) / prev["litres"], 1)
    # full tank to full tank: the most exact way when fills are marked full
    full_mileage = None
    fulls = [i for i, e in enumerate(fuels) if e["full"]]
    if len(fulls) >= 2:
        i, j = fulls[-2], fulls[-1]
        litres = sum((fuels[k]["litres"] or 0) for k in range(i + 1, j + 1))
        if litres > 0 and fuels[j]["odo"] > fuels[i]["odo"]:
            full_mileage = round((fuels[j]["odo"] - fuels[i]["odo"]) / litres, 1)
    # average over everything: distance / fuel burnt (the last fill is still in the tank)
    mileage_avg = None
    known = [e for e in fuels if e.get("litres")]
    if len(known) >= 2:
        burnt = sum(e["litres"] for e in known[:-1])
        if burnt > 0 and known[-1]["odo"] > known[0]["odo"]:
            mileage_avg = round((known[-1]["odo"] - known[0]["odo"]) / burnt, 1)
    # mileage history: one point per fill (for the chart)
    hist = []
    for a, b in zip(known, known[1:]):
        if a["litres"] and b["odo"] - a["odo"] >= 50:
            v = (b["odo"] - a["odo"]) / a["litres"]
            if 10 <= v <= 120:             # skip half-written entries
                hist.append({"date": b["date"], "kmpl": round(v, 1)})
    # a top-up a few km after the last fill would give nonsense (3 km/L): use the newest
    # believable fill-to-fill value instead
    if mileage_now is None or not (10 <= mileage_now <= 120) or (last and prev and last["odo"] - prev["odo"] < 50):
        mileage_now = hist[-1]["kmpl"] if hist else None
    rate = next((e["rate"] for e in reversed(fuels) if e.get("rate")), None)
    # full tank to full tank wins over all of the above
    rng = fuel_range(c, log, odo)
    exact = [f for f in reversed(rng["fills"]) if f["kmpl"] and 15 <= f["kmpl"] <= 100] if rng else []
    if exact:
        mileage_now = full_mileage = exact[-1]["kmpl"]
        mileage_avg = rng["avg"]["kmpl"] or mileage_avg
        if len(exact) > 2:
            hist = [{"date": f["date"], "kmpl": f["kmpl"]} for f in exact]

    oil = next((e for e in reversed(log) if "Engine Oil" in e["cats"]), None)
    oil_out = {"date": oil["date"], "odo": oil["odo"], "note": oil["note"]} if oil else {}
    if oil and oil.get("odo") and odo["now"]:
        oil_out["km_since"] = round(odo["now"] - oil["odo"])
    oils = [e for e in log if "Engine Oil" in e["cats"] and e["odo"]]
    oil_gaps = [b["odo"] - a["odo"] for a, b in zip(oils, oils[1:]) if b["odo"] > a["odo"]]
    oil_out["usual_km"] = round(sorted(oil_gaps)[len(oil_gaps) // 2]) if oil_gaps else None

    svc = [e for e in log if SERVICE & set(e["cats"])]
    last_svc = svc[-1] if svc else None
    jr = [e for e in log if "JoyRide Card-Service" in e["cats"]]
    nd = next((e["next_date"] for e in reversed(log) if e.get("next_date")), None)
    # the date written on the service card wins; otherwise 90 days after the last service
    next_date = None
    if last_svc:
        next_date = (_d(last_svc["date"]) + datetime.timedelta(days=90)).isoformat()
    if nd and (not last_svc or nd > last_svc["date"]):
        next_date = nd
    service = {"date": last_svc["date"] if last_svc else None, "odo": last_svc["odo"] if last_svc else None,
               "what": ", ".join(last_svc["cats"]) if last_svc else None, "note": last_svc["note"] if last_svc else "",
               "joyride_count": len(jr), "joyride_last": jr[-1]["date"] if jr else None, "next_date": next_date}

    total = sum(e["cost"] or 0 for e in log)
    fuel_total = sum(e["cost"] or 0 for e in log if "Fuel" in e["cats"])
    running = sum(e["cost"] or 0 for e in log if RUNNING & set(e["cats"]))
    odos = [e["odo"] for e in log if e["odo"]]
    span = (max(odos) - min(odos)) if len(odos) > 1 else 0
    if odo["now"] and odos:
        span = odo["now"] - min(odos)
    by_cat = {}
    for e in log:
        k = e["cats"][0] if e["cats"] else "Other"
        if k in ("Hero - Servicing Center", "Paid - Hero - Servicing Center", "JoyRide Card-Service"):
            k = "Servicing"
        by_cat[k] = by_cat.get(k, 0) + (e["cost"] or 0)
    months = {}
    for e in log:
        if RUNNING & set(e["cats"]):
            months[e["date"][:7]] = months.get(e["date"][:7], 0) + (e["cost"] or 0)
    m_keys = []
    d = _today().replace(day=1)
    for _ in range(12):
        m_keys.append(d.strftime("%Y-%m"))
        d = (d - datetime.timedelta(days=1)).replace(day=1)
    this_year = str(_today().year)
    return {
        "odo": odo,
        "fuel": {"last": pick(last), "prev": pick(prev), "mileage_now": mileage_now, "mileage_full": full_mileage,
                 "mileage_avg": mileage_avg, "history": hist[-30:], "rate": rate, "fills": len(fuels),
                 "litres_total": round(sum(e["litres"] or 0 for e in fuels), 1),
                 "range": rng,
                 "km_since_fill": round(odo["now"] - last["odo"]) if last and odo["now"] else None},
        "oil": oil_out, "service": service,
        "totals": {"all": round(total), "fuel": round(fuel_total), "running": round(running),
                   "per_km": round(running / span, 2) if span > 0 else None, "km": round(span),
                   "year": round(sum(e["cost"] or 0 for e in log if e["date"].startswith(this_year) and RUNNING & set(e["cats"]))),
                   "entries": len(log), "since": log[0]["date"] if log else None},
        "by_cat": sorted(({"cat": k, "tk": round(v)} for k, v in by_cat.items() if v), key=lambda x: -x["tk"]),
        "months": [{"month": k, "tk": round(months.get(k, 0))} for k in reversed(m_keys)],
        "due": due_items(c, odo=odo, log=log),
        "categories": CATEGORIES,
    }


# ---------------------------------------------------------------- reminders
def list_rules(c):
    return [dict(r) for r in c.execute("SELECT * FROM garage_rules ORDER BY active DESC, id")]


def save_rule(c, b, rid=None):
    keys = {"name": str, "match": str, "every_km": float, "every_days": int, "remind_km": float,
            "remind_days": int, "active": int, "last_date": str, "last_odo": float}
    vals = {}
    for k, t in keys.items():
        if k in b:
            v = b[k]
            if v in ("", None):
                vals[k] = None if k in ("last_date", "last_odo") else (0 if t is not str else "")
            else:
                vals[k] = t(v) if t is not str else str(v)[:200]
    # a rule that starts (new, or switched on) counts from today unless a date is given:
    # an old log line years ago would otherwise make it "30000 km overdue" at once
    starting = rid is None or (vals.get("active") == 1 and not
                               c.execute("SELECT active FROM garage_rules WHERE id=?", (rid,)).fetchone()["active"])
    if starting and "last_date" not in vals and vals.get("active", 1):
        o = odometer(c)
        vals["last_date"], vals["last_odo"] = _today().isoformat(), o["now"]
    if rid is None:
        if not vals.get("name"):
            raise ValueError("Give the reminder a name")
        vals.setdefault("match", vals["name"])
        cur = c.execute(f"INSERT INTO garage_rules({','.join(vals)}) VALUES ({','.join('?' * len(vals))})", list(vals.values()))
        return cur.lastrowid
    if vals:
        c.execute(f"UPDATE garage_rules SET {', '.join(k + '=?' for k in vals)} WHERE id=?", list(vals.values()) + [rid])
    return rid


def delete_rule(c, rid):
    c.execute("DELETE FROM garage_rules WHERE id=?", (rid,))


def due_items(c, odo=None, log=None):
    """Every active service rule and every document with how much is left. status: ok / soon / due."""
    odo = odo or odometer(c)
    log = log if log is not None else list(reversed(list_log(c)))
    now_km, today = odo["now"], _today()
    out = []
    for r in list_rules(c):
        if not r["active"] or not (r["every_km"] or r["every_days"]):
            continue
        done = next((e for e in reversed(log) if _has(e, r["match"] or r["name"])), None)
        last_date, last_odo = (done["date"], done["odo"]) if done else (None, None)
        if r["last_date"] and (not last_date or r["last_date"] > last_date):
            last_date, last_odo = r["last_date"], r["last_odo"]
        item = {"type": "service", "id": r["id"], "name": r["name"], "last_date": last_date, "last_odo": last_odo,
                "status": "ok", "km_left": None, "days_left": None}
        if r["every_km"] and now_km is not None:
            base = last_odo if last_odo is not None else None
            if base is not None:
                item["km_left"] = round(base + r["every_km"] - now_km)
                item["due_km"] = round(base + r["every_km"])
        if r["every_days"] and last_date:
            due = _d(last_date) + datetime.timedelta(days=r["every_days"])
            item["days_left"] = (due - today).days
            item["due_date"] = due.isoformat()
        if item["km_left"] is None and item["days_left"] is None:
            item["status"] = "unknown"
        else:
            if (item["km_left"] is not None and item["km_left"] <= 0) or (item["days_left"] is not None and item["days_left"] <= 0):
                item["status"] = "due"
            elif (item["km_left"] is not None and item["km_left"] <= r["remind_km"]) or \
                 (item["days_left"] is not None and item["days_left"] <= r["remind_days"]):
                item["status"] = "soon"
        out.append(item)
    for dct in list_docs(c):
        if not dct["expiry"]:
            continue
        left = (_d(dct["expiry"]) - today).days
        if left < -60:                  # long gone (an old card replaced by a new one)
            continue
        st = "due" if left <= 0 else "soon" if left <= dct["remind_days"] else "ok"
        out.append({"type": "doc", "id": dct["id"], "name": dct["title"] or dct["kind"], "days_left": left,
                    "due_date": dct["expiry"], "status": st, "km_left": None})
    order = {"due": 0, "soon": 1, "unknown": 2, "ok": 3}
    out.sort(key=lambda x: (order[x["status"]], x["days_left"] if x["days_left"] is not None else 9999,
                            x["km_left"] if x["km_left"] is not None else 99999))
    return out


def reminder_check(c, force=False):
    """Once a day (after 9 am): one alert listing every service or paper that is due or nearly due.
    A paper is announced 30 / 7 / 1 days before and on the day; a service when it becomes 'soon'
    and again when it is 'due' (then once a week while still due)."""
    import events
    today = _today().isoformat()
    st = db.get_status(c)
    if not force and (st.get("garage_check") == today or datetime.datetime.now().hour < 9):
        return 0
    try:
        update_gps_km(c)
    except Exception as e:
        print(f"[garage] gps km: {e}")
    sent = json.loads(st.get("garage_sent") or "{}")
    texts = []
    dev = gps_device(c) or "*"
    for it in due_items(c):
        key = f"{it['type']}:{it['id']}"
        if it["type"] == "doc":
            left = it["days_left"]
            if left not in (30, 7, 1, 0) and not (left < 0 and (-left) % 7 == 0):
                continue
            mark = f"{it['due_date']}:{left}"
            if sent.get(key) == mark:
                continue
            when = "today" if left == 0 else f"in {left} day{'s' if left != 1 else ''}" if left > 0 else f"{-left} days ago"
            text = f"{it['name']} expires {when} ({_nice(it['due_date'])}). Renew it."
        else:
            if it["status"] not in ("soon", "due"):
                sent.pop(key, None)
                continue
            mark = f"{it['status']}:{it.get('last_date')}"
            last = sent.get(key + ":at", "")
            if sent.get(key) == mark and not (it["status"] == "due" and last and
                                               (_today() - _d(last)).days >= 7):
                continue
            bits = []
            if it["km_left"] is not None:
                bits.append(f"{abs(it['km_left'])} km {'overdue' if it['km_left'] < 0 else 'left'}")
            if it["days_left"] is not None:
                bits.append(f"{abs(it['days_left'])} days {'overdue' if it['days_left'] < 0 else 'left'}")
            text = f"{it['name']} {'is due' if it['status'] == 'due' else 'soon'}: {', '.join(bits)}."
        texts.append(text)
        sent[key] = mark
        sent[key + ":at"] = today
    if texts:                         # everything due today in one notification, not one each
        events.emit(c, dev, None, "care", int(time.time()),
                    texts[0] if len(texts) == 1 else f"{len(texts)} things to look at: " + " ".join(texts))
    db.set_status(c, garage_check=today, garage_sent=json.dumps(sent))
    return len(texts)


FUEL_CHECK_S = 600


def fuel_check(c, force=False):
    """Tell the owner to refuel: once when the reserve is near (fuel_range says "soon") and once when the
    bike should be on it. Each at most once per refuel, so an estimate that wobbles never repeats it."""
    import events
    now, st = int(time.time()), db.get_status(c)
    if not force and now - int(float(st.get("fuel_checked") or 0)) < FUEL_CHECK_S:
        return None
    db.set_status(c, fuel_checked=now)
    dev = gps_device(c)
    if not dev:                         # without a tracker the km only change when the owner types them
        return None
    log = list(reversed(list_log(c)))
    r = fuel_range(c, log, odometer(c))
    if not r or r["status"] not in ("soon", "due") or not r["used_km"]:
        return None
    fill = max((e for e in log if "Fuel" in e["cats"]), key=lambda e: (e["date"], e["at"] or 0, e["id"]))["id"]
    try:
        told = json.loads(st.get("fuel_told") or "{}")
    except ValueError:
        told = {}
    stages = told.get("stages", []) if told.get("fill") == fill else []
    if r["status"] in stages or "due" in stages:
        return None
    db.set_status(c, fuel_told=json.dumps({"fill": fill, "stages": stages + [r["status"]]}))
    if r["reserve"]["manual"] or (r["total_km"] or 0) <= (40 if r["status"] == "soon" else 0):
        return None                     # the owner pressed Reserve, or put in too little for this to be news
    if r["status"] == "soon":
        if r["left_km"] <= 0:           # "not on reserve", says the owner: nobody knows how far it still goes
            return None
        text = f"About {r['left_km']} km left before reserve. Refuel soon."
    else:
        left = r["reserve"]["left_km"]
        text = ("The bike should be on reserve now" + (f", about {left} km left in it" if left else "")
                + ". Refuel, or write the refuel in Garage if you already did.")
    events.emit(c, dev, None, "fuel", now, text)
    return r["status"]


def _nice(iso):
    d = _d(iso)
    return d.strftime("%d %b %Y") if d else iso


# ---------------------------------------------------------------- documents
def list_docs(c):
    docs = [dict(r) for r in c.execute("SELECT * FROM garage_docs ORDER BY COALESCE(expiry, '9999') DESC")]
    files = {}
    for f in c.execute("SELECT id, name, mime, size, ts, doc_id, replaced FROM garage_files WHERE doc_id IS NOT NULL "
                       "ORDER BY replaced IS NOT NULL, COALESCE(replaced, ts) DESC, id DESC"):
        files.setdefault(f["doc_id"], []).append({"id": f["id"], "name": f["name"], "mime": f["mime"], "size": f["size"],
                                                  "ts": f["ts"], "replaced": f["replaced"]})
    today = _today()
    for d in docs:
        try:
            d["details"] = json.loads(d.get("details") or "{}")
        except ValueError:
            d["details"] = {}
        d["files"] = files.get(d["id"], [])
        d["days_left"] = (_d(d["expiry"]) - today).days if _d(d["expiry"]) else None
    return docs


def joyride_dates(c):
    """The day of every JoyRide service in the log: Documents counts them on each card."""
    return [e["date"] for e in reversed(list_log(c)) if "JoyRide Card-Service" in e["cats"]]


def doc_kinds(c):
    """The built-in kinds, then every custom kind the owner has typed (Tax token, ..., Bike purchase papers)."""
    extra = [r["kind"] for r in c.execute("SELECT DISTINCT kind FROM garage_docs ORDER BY kind COLLATE NOCASE")
             if r["kind"] and r["kind"] not in DOC_KINDS]
    return DOC_KINDS[:-1] + extra + DOC_KINDS[-1:]


def save_doc(c, b, did=None):
    vals = {}
    for k in ("kind", "title", "number", "note"):
        if k in b:
            vals[k] = str(b.get(k) or "").strip()[:300]
    if "kind" in vals and not vals["kind"]:
        vals["kind"] = "Other"
    for k in ("issue", "expiry"):
        if k in b:
            vals[k] = _d(b.get(k)).isoformat() if _d(b.get(k)) else None
    if "remind_days" in b:
        vals["remind_days"] = max(0, min(365, int(b.get("remind_days") or 30)))
    if isinstance(b.get("details"), dict):
        vals["details"] = json.dumps(_clean_details(b["details"]), ensure_ascii=False)
    if did is None:
        vals.setdefault("kind", "Other")
        vals.setdefault("title", vals["kind"])
        vals["created"] = int(time.time())
        cur = c.execute(f"INSERT INTO garage_docs({','.join(vals)}) VALUES ({','.join('?' * len(vals))})", list(vals.values()))
        return cur.lastrowid
    if vals:
        c.execute(f"UPDATE garage_docs SET {', '.join(k + '=?' for k in vals)} WHERE id=?", list(vals.values()) + [did])
    return did


def _clean_details(d):
    out = {}
    for k, v in list(d.items())[:40]:
        k, v = str(k or "").strip()[:60], str(v if v is not None else "").strip()[:300]
        if k and v:
            out[k] = v
    return out


def doc_from_file(c, name, stream, mime="", doc_id=None, replace=False, only_empty=False):
    """A document's PDF / photo comes in (Documents tab). The file is kept; a PDF with text is read
    (docparse) and what it says fills the document: number, issue / expiry date and the details.
    No doc_id: a new document of the kind the PDF turns out to be. replace: the document's
    current files become older versions and the new file's facts overwrite the old ones.
    only_empty: fill only what the owner has not written yet (a PDF added while editing by hand)."""
    import docparse
    fid = save_file(c, name, stream, mime, doc_id=doc_id)
    f = get_file(c, fid)
    parsed = {}
    if (f["mime"] or "").endswith("pdf") or (name or "").lower().endswith(".pdf"):
        try:
            with open(os.path.join(FILES_DIR, f["stored"]), "rb") as fh:
                parsed = docparse.parse(fh.read())
        except Exception:
            parsed = {}
    doc = c.execute("SELECT * FROM garage_docs WHERE id=?", (doc_id,)).fetchone() if doc_id else None
    updated = False
    if not doc and parsed.get("kind") in ("Tax token", "Driving licence", "Registration"):
        # a new tax token / licence / registration PDF: it is the newer version of the one already here
        doc = c.execute("SELECT * FROM garage_docs WHERE kind=? ORDER BY COALESCE(expiry, issue, '') DESC, id DESC LIMIT 1",
                        (parsed["kind"],)).fetchone()
        if doc:
            doc_id, replace, only_empty, updated = doc["id"], True, False, True
            c.execute("UPDATE garage_files SET doc_id=? WHERE id=?", (doc_id, fid))
    mismatch = None
    if doc and parsed.get("kind") and doc["kind"] in DOC_KINDS[:-1] and parsed["kind"] != doc["kind"]:
        mismatch, parsed = parsed["kind"], {}          # a licence PDF added to the tax token: keep it, change nothing
    if parsed.get("kind") == "Registration" and re.fullmatch(r"\d{2}-\d{4}", parsed.get("number", "")):
        # the series letters are Bangla in that PDF; the tax token has the full number in English
        for r in c.execute("SELECT details FROM garage_docs WHERE kind='Tax token'"):
            full = (json.loads(r["details"] or "{}") or {}).get("Registration no.", "")
            if full.endswith(parsed["number"]):
                parsed["number"] = full
                break
    if not doc:
        base = os.path.splitext(os.path.basename(name or "Document"))[0][:80]
        kind = parsed.get("kind") or "Other"
        doc_id = save_doc(c, {"kind": kind, "title": kind if parsed.get("kind") else base})
        c.execute("UPDATE garage_files SET doc_id=? WHERE id=?", (doc_id, fid))
        doc = c.execute("SELECT * FROM garage_docs WHERE id=?", (doc_id,)).fetchone()
    if replace:
        c.execute("UPDATE garage_files SET replaced=? WHERE doc_id=? AND id<>? AND replaced IS NULL",
                  (int(time.time()), doc_id, fid))
    read = []
    if parsed:
        upd = {k: parsed[k] for k in ("number", "issue", "expiry") if parsed.get(k) and not (only_empty and doc[k])}
        if parsed.get("details"):
            try:
                old = json.loads(doc["details"] or "{}")
            except ValueError:
                old = {}
            if only_empty:
                upd["details"] = {**parsed["details"], **old}
            else:           # the newer paper wins; what the old PDF said and this one does not is dropped
                upd["details"] = {**{k: v for k, v in old.items() if not (replace and k in docparse.KEYS)}, **parsed["details"]}
        if doc["kind"] == "Other" and parsed.get("kind"):
            upd["kind"] = parsed["kind"]
        if upd:
            save_doc(c, upd, doc_id)
        read = [k for k in ("number", "issue", "expiry") if parsed.get(k)] + list(parsed.get("details", {}))
    return {"doc_id": doc_id, "file_id": fid, "kind": parsed.get("kind"), "read": read, "mismatch": mismatch, "updated": updated}


def delete_doc(c, did):
    for f in c.execute("SELECT id FROM garage_files WHERE doc_id=?", (did,)).fetchall():
        delete_file(c, f["id"])
    c.execute("DELETE FROM garage_docs WHERE id=?", (did,))


# ---------------------------------------------------------------- files
_SAFE_EXT = re.compile(r"^\.[a-z0-9]{1,6}$")


def save_file(c, name, stream, mime="", log_id=None, doc_id=None, note=""):
    os.makedirs(FILES_DIR, exist_ok=True)
    ext = os.path.splitext(name or "")[1].lower()
    ext = ext if _SAFE_EXT.match(ext) else ""
    stored = uuid.uuid4().hex + ext
    path = os.path.join(FILES_DIR, stored)
    limit = MAX_FILE_MB * 2**20
    size = 0
    with open(path, "wb") as f:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            size += len(chunk)
            if size > limit:
                f.close()
                os.remove(path)
                raise ValueError(f"File is larger than {MAX_FILE_MB} MB")
            f.write(chunk)
    cur = c.execute("INSERT INTO garage_files(name, stored, mime, size, ts, log_id, doc_id, note) VALUES (?,?,?,?,?,?,?,?)",
                    (os.path.basename(name or "file")[:200], stored, mime or "", size, int(time.time()),
                     log_id, doc_id, (note or "")[:500]))
    return cur.lastrowid


def list_files(c):
    rows = [dict(r) for r in c.execute(
        "SELECT f.*, l.date AS log_date, l.cats AS log_cats, d.title AS doc_title FROM garage_files f "
        "LEFT JOIN garage_log l ON l.id=f.log_id LEFT JOIN garage_docs d ON d.id=f.doc_id ORDER BY f.ts DESC")]
    for r in rows:
        r.pop("stored", None)
    return rows


def get_file(c, fid):
    r = c.execute("SELECT * FROM garage_files WHERE id=?", (fid,)).fetchone()
    return dict(r) if r else None


def update_file(c, fid, b):
    vals = {}
    for k in ("name", "note"):
        if k in b:
            vals[k] = str(b[k] or "")[:300]
    for k in ("log_id", "doc_id"):
        if k in b:
            vals[k] = int(b[k]) if b[k] not in (None, "", 0) else None
    if vals:
        c.execute(f"UPDATE garage_files SET {', '.join(k + '=?' for k in vals)} WHERE id=?", list(vals.values()) + [fid])


def delete_file(c, fid):
    r = get_file(c, fid)
    if r:
        try:
            os.remove(os.path.join(FILES_DIR, r["stored"]))
        except OSError:
            pass
        c.execute("DELETE FROM garage_files WHERE id=?", (fid,))


def files_size_mb():
    total = 0
    for root, _, names in os.walk(FILES_DIR):
        for n in names:
            try:
                total += os.path.getsize(os.path.join(root, n))
            except OSError:
                pass
    return round(total / 2**20, 1)


# ---------------------------------------------------------------- Google Drive backup (login or script: drive.py, or rclone)
def drive_backup(c, backup_path=None, force=False, fresh=False):
    """Copy the newest database backup and the Garage files to Google Drive with rclone.
    Setup once on the board:  sudo apt install rclone  ->  rclone config  (new remote, type 'drive',
    name it e.g. gdrive)  ->  in TagTrail: the setting gdrive_remote = 'gdrive:TagTrail'."""
    s = db.get_settings(c)
    import gdrive
    remote, web = (s.get("gdrive_remote") or "").strip(), gdrive.ready(s) or (s.get("gdrive_script") or "").strip()
    if not remote and not web:
        return {"ok": False, "why": "not set up"}
    if not web and not shutil.which("rclone"):
        if db.get_status(c).get("gdrive_error", "").startswith("rclone is not") is False:
            db.set_status(c, gdrive_error="rclone is not installed on the board (sudo apt install rclone)")
        return {"ok": False, "why": "rclone missing"}
    today = _today().isoformat()
    st = db.get_status(c)
    if not force and st.get("gdrive_date") == today:
        return {"ok": True, "why": "already today"}
    if not force and time.time() - float(st.get("gdrive_try") or 0) < 3600:
        return {"ok": False, "why": "tried less than an hour ago"}
    db.set_status(c, gdrive_try=int(time.time()))
    import features
    if not backup_path:
        b = features.list_backups()
        backup_path = os.path.join(features.BACKUP_DIR, b[0]["name"]) if b else None
    c.commit()                        # an upload can take minutes: never hold the database meanwhile
    try:
        if web:
            import drive
            r = drive.backup(backup_path or features.daily_backup(c, force=True), force=force, fresh=fresh)
            db.set_status(c, gdrive_date=today, gdrive_at=int(time.time()), gdrive_error="", gdrive_account=r["account"], gdrive_mb=r["mb"],
                          gdrive_full=r["full"], gdrive_every=r["every"], gdrive_days=r["days"])
            return r
        if backup_path:
            subprocess.run(["rclone", "copy", backup_path, remote.rstrip("/") + "/database", "--max-age", "48h"],
                           check=True, timeout=1800, capture_output=True)
        if os.path.isdir(FILES_DIR):
            subprocess.run(["rclone", "copy", FILES_DIR, remote.rstrip("/") + "/files"],
                           check=True, timeout=3600, capture_output=True)
        db.set_status(c, gdrive_date=today, gdrive_at=int(time.time()), gdrive_error="")
        return {"ok": True}
    except subprocess.CalledProcessError as e:
        msg = (e.stderr or b"").decode(errors="replace").strip().splitlines()[-1:] or [str(e)]
        db.set_status(c, gdrive_error=msg[0][:300])
        return {"ok": False, "why": msg[0][:300]}
    except Exception as e:
        db.set_status(c, gdrive_error=str(e)[:300])
        return {"ok": False, "why": str(e)[:300]}


# ---------------------------------------------------------------- Google Sheet sync (the Google Form's sheet)
# Two ways, set in Garage > Log > Google Sheet:
#   1. the sheet's share link ("Anyone with the link can view"): TagTrail reads new form answers.
#   2. the small Apps Script below, deployed as a web app from the sheet: reads AND writes, so an
#      entry made in TagTrail is added to "Form Responses 1" in the same format. The sheet can stay private.
SHEET_NAME = "Form Responses 1"
SYNC_EVERY_S = 600

APPS_SCRIPT = r"""// TagTrail <-> this sheet. Extensions > Apps Script, paste this, Save,
// Deploy > New deployment > type: Web app, Execute as: Me, Who has access: Anyone > Deploy,
// allow access, then copy the web app URL into TagTrail (Garage > Log > Google Sheet).
const SECRET = '__SECRET__';
const SHEET = 'Form Responses 1';
function sheet_() { return SpreadsheetApp.getActive().getSheetByName(SHEET); }
function out_(o) { return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON); }
function doGet(e) {
  if ((e.parameter.secret || '') !== SECRET) return out_({ok: false, error: 'wrong secret'});
  const tz = Session.getScriptTimeZone();
  const rows = sheet_().getDataRange().getValues().map(r => r.map(v =>
    v instanceof Date ? Utilities.formatDate(v, tz, "yyyy-MM-dd'T'HH:mm:ssXXX") : v));
  return out_({ok: true, rows: rows});
}
function doPost(e) {
  const d = JSON.parse((e.postData && e.postData.contents) || '{}');
  if (d.secret !== SECRET) return out_({ok: false, error: 'wrong secret'});
  const sh = sheet_(), lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    (d.rows || []).forEach(r => sh.appendRow([
      new Date(r.at * 1000), r.date ? new Date(r.date + 'T00:00:00') : '', r.purpose,
      r.cost === null ? '' : r.cost, r.odo === null ? '' : r.odo, r.note || '', r.link || '',
      r.rate === null ? '' : r.rate, r.next ? new Date(r.next + 'T00:00:00') : '']));
  } finally { lock.releaseLock(); }
  return out_({ok: true, added: (d.rows || []).length});
}
"""


def apps_script(c):
    return APPS_SCRIPT.replace("__SECRET__", sheet_secret(c))


def sheet_secret(c):
    s = db.get_settings(c).get("gsheet_secret") or ""
    if not s:
        import secrets
        s = secrets.token_hex(10)
        db.set_settings(c, {"gsheet_secret": s})
    return s


def _csv_url(link):
    m = re.search(r"/spreadsheets/d/([\w-]+)", link or "")
    if not m:
        return None
    sid = m.group(1)
    gid = re.search(r"[#&?]gid=(\d+)", link)
    if gid:
        return f"https://docs.google.com/spreadsheets/d/{sid}/export?format=csv&gid={gid.group(1)}"
    from urllib.parse import quote
    return f"https://docs.google.com/spreadsheets/d/{sid}/gviz/tq?tqx=out:csv&sheet={quote(SHEET_NAME)}"


def _http(url, data=None, timeout=40):
    import urllib.request
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "TagTrail", **({"Content-Type": "application/json"} if data else {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def pull_sheet(c):
    s = db.get_settings(c)
    script, link = (s.get("gsheet_script") or "").strip(), (s.get("gsheet_url") or "").strip()
    if script:
        from urllib.parse import quote
        j = json.loads(_http(f"{script}?secret={quote(sheet_secret(c))}").decode("utf-8", "replace"))
        if not j.get("ok"):
            raise ValueError(f"Apps Script: {j.get('error') or 'no answer'}")
        rows = j.get("rows") or []
    elif link:
        url = _csv_url(link)
        if not url:
            raise ValueError("That is not a Google Sheets link")
        raw = _http(url).decode("utf-8-sig", "replace")
        if raw.lstrip().startswith("<"):
            raise ValueError("Google asked for a login - set the sheet's sharing to 'Anyone with the link can view', or use the Apps Script")
        rows = list(csv.reader(io.StringIO(raw)))
    else:
        return None
    return import_table(c, rows, src="sheet")


def push_sheet(c):
    """Send entries made in TagTrail to the sheet (Apps Script only). Meter-reading-only lines stay here."""
    s = db.get_settings(c)
    script = (s.get("gsheet_script") or "").strip()
    if not script:
        return 0
    rows = [dict(r) for r in c.execute("SELECT * FROM garage_log WHERE pushed=0 AND src='app' AND cats <> 'Odometer' ORDER BY at, id")]
    if not rows:
        return 0
    payload = {"secret": sheet_secret(c), "rows": [{
        "at": r["at"] or _at_for(r["date"]), "date": r["date"], "purpose": ", ".join(_cats(r["cats"])),
        "cost": r["cost"], "odo": r["odo"], "note": r["note"], "link": r["link"], "rate": r["rate"],
        "next": r["next_date"]} for r in rows]}
    j = json.loads(_http(script, json.dumps(payload).encode()).decode("utf-8", "replace"))
    if not j.get("ok"):
        raise ValueError(f"Apps Script: {j.get('error') or 'no answer'}")
    c.executemany("UPDATE garage_log SET pushed=1 WHERE id=?", [(r["id"],) for r in rows])
    return len(rows)


def sync_sheet(c, force=False):
    """Every 10 minutes (collector), or now (Sync button): send new TagTrail entries, then read
    new / changed form answers. The result is kept for the Garage page."""
    s = db.get_settings(c)
    if not ((s.get("gsheet_script") or "").strip() or (s.get("gsheet_url") or "").strip()):
        return None
    st = db.get_status(c)
    if not force and time.time() - float(st.get("gsheet_try") or 0) < SYNC_EVERY_S:
        return None
    db.set_status(c, gsheet_try=int(time.time()))
    out = {"sent": 0, "added": 0, "updated": 0}
    try:
        out["sent"] = push_sheet(c)
        r = pull_sheet(c) or {}
        out["added"], out["updated"] = r.get("added", 0), r.get("updated", 0)
        db.set_status(c, gsheet_at=int(time.time()), gsheet_error="",
                      gsheet_last=json.dumps(out))
        out["ok"] = True
    except Exception as e:
        msg = str(e)
        if "HTTP Error 401" in msg or "HTTP Error 403" in msg:
            msg = "Google refused access - share the sheet as 'Anyone with the link can view', or use the Apps Script"
        db.set_status(c, gsheet_error=msg[:300])
        out.update(ok=False, error=msg[:300])
    return out
