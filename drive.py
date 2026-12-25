"""
TagTrail - everything copied to the owner's own Google Drive, every day.

The owner pastes a small script (script() below) at script.google.com while signed in to the Google account
that should hold the backup, and gives TagTrail its web app address. The script runs as the owner, writes
only into the folder "TagTrail backup", and accepts nothing without the key inside it. TagTrail never gets
a Google password or any other access to the Drive.

  database/   the whole database, packed: every location, alert, place, setting and the garage (14 days,
              and the first of each month for a year)
  location/   one readable CSV per month
  garage/     the bike log as CSV
  files/      receipts, papers and photos

Not copied: the Google logins of the tags (secrets.json, accounts/). Make those again on a PC if needed.
"""
import base64
import csv
import datetime
import gzip
import io
import json
import os
import secrets
import time

import db

PART = 15 * 2**20            # one upload; Apps Script takes 50 MB of text, and base64 adds a third
KEEP_DAYS, KEEP_MONTHLY_DAYS = 14, 370


def key(c):
    k = db.get_settings(c).get("gdrive_key") or ""
    if not k:
        k = secrets.token_urlsafe(24)
        db.set_settings(c, {"gdrive_key": k})
    return k


def script(c):
    return """// TagTrail backup: receives the daily copy and keeps it in the Drive folder "TagTrail backup".
const KEY = "%s";
const ROOT = "TagTrail backup";

function sub(parent, name) {
  const it = parent.getFoldersByName(name);
  return it.hasNext() ? it.next() : parent.createFolder(name);
}
function answer(o) {
  return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON);
}
function doPost(e) {
  try {
    const b = JSON.parse(e.postData.contents);
    if (b.key !== KEY) return answer({ok: false, error: "wrong key: paste the script from TagTrail again"});
    const root = sub(DriveApp.getRootFolder(), ROOT);
    if (b.action === "hello") {
      return answer({ok: true, account: Session.getEffectiveUser().getEmail(), free: DriveApp.getStorageLimit() - DriveApp.getStorageUsed()});
    }
    if (b.action === "put") {
      const dir = sub(root, b.dir), old = [], it = dir.getFilesByName(b.name);
      while (it.hasNext()) old.push(it.next());
      const f = dir.createFile(Utilities.newBlob(Utilities.base64Decode(b.data), b.mime, b.name));
      old.forEach(x => x.setTrashed(true));            // the new copy is safe first
      return answer({ok: true, size: f.getSize()});
    }
    if (b.action === "tidy") {                         // old database copies only
      const all = sub(root, "database").getFiles(); let n = 0;
      while (all.hasNext()) {
        const f = all.next(), m = f.getName().match(/^tagtrail-(\\d{4}-\\d{2}-(\\d{2}))/);
        if (m && m[1] < b.before && !(m[2] === "01" && m[1] >= b.monthly)) { f.setTrashed(true); n++; }
      }
      return answer({ok: true, removed: n});
    }
    return answer({ok: false, error: "unknown request"});
  } catch (err) { return answer({ok: false, error: String(err)}); }
}
function test() { sub(DriveApp.getRootFolder(), ROOT); Logger.log(Session.getEffectiveUser().getEmail()); }
""" % key(c)


def _call(url, k, action, timeout=300, **more):
    import garage
    raw = garage._http(url, json.dumps({"key": k, "action": action, **more}).encode(), timeout=timeout).decode("utf-8", "replace")
    try:
        j = json.loads(raw)
    except ValueError:
        raise ValueError('Google did not run the script. Deploy it as "Web app", "Execute as: Me", "Who has access: Anyone".')
    if not j.get("ok"):
        raise ValueError(j.get("error") or "no answer from the script")
    return j


def valid(url):
    return url.startswith("https://script.google.com/macros/s/") and url.endswith("/exec")


def hello(url, k):
    """Is the script there, and in whose Drive does it write?"""
    if not valid(url):
        raise ValueError("The address should look like https://script.google.com/macros/s/.../exec")
    return _call(url, k, "hello", timeout=60)


def _put(url, k, folder, name, data, mime):
    parts = [data[i:i + PART] for i in range(0, len(data), PART)] or [b""]
    for n, part in enumerate(parts):
        label = name if len(parts) == 1 else f"{name}.part{n + 1:02d}of{len(parts):02d}"
        j = _call(url, k, "put", dir=folder, name=label, mime=mime, data=base64.b64encode(part).decode())
        if j.get("size") != len(part):
            raise ValueError(f"{label} did not arrive whole")
    return len(data)


def location_csv(c, month):
    """All positions of one month (YYYY-MM), readable in Excel."""
    y, m = map(int, month.split("-"))
    a = int(datetime.datetime(y, m, 1).timestamp())
    b = int(datetime.datetime(y + m // 12, m % 12 + 1, 1).timestamp())
    names = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM devices")}
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Time", "Device", "Latitude", "Longitude", "Accuracy (m)", "Speed (km/h)"])
    for r in c.execute("SELECT device_id, ts, lat, lon, accuracy, speed FROM points WHERE ts>=? AND ts<? AND lat IS NOT NULL ORDER BY ts", (a, b)):
        w.writerow([datetime.datetime.fromtimestamp(r["ts"]).strftime("%Y-%m-%d %I:%M:%S %p"), names.get(r["device_id"], r["device_id"]),
                    round(r["lat"], 6), round(r["lon"], 6), r["accuracy"], r["speed"]])
    return out.getvalue()


def backup(path):
    """Send everything that is new. `path`: today's copy of the database. Opens its own short sessions, so
    the database is never held while a slow upload runs."""
    import garage
    with db.session() as c:
        s, st, k = db.get_settings(c), db.get_status(c), key(c)
        url = (s.get("gdrive_script") or "").strip()
        done = json.loads(st.get("gdrive_done") or "{}")
        first = c.execute("SELECT MIN(ts) FROM points WHERE lat IS NOT NULL").fetchone()[0]
        files = [dict(r) for r in c.execute("SELECT id, name, stored, mime FROM garage_files")]
        log = garage.export_csv(c)
    if done.get("url") != url:                      # another Drive: everything goes again
        done = {"url": url, "months": [], "files": []}
    who = hello(url, k)
    sent = 0
    with open(path, "rb") as f:
        sent += _put(url, k, "database", os.path.basename(path) + ".gz", gzip.compress(f.read(), 6), "application/gzip")
    sent += _put(url, k, "garage", "bike-log.csv", log.encode("utf-8-sig"), "text/csv")

    def remember():
        with db.session() as c:
            db.set_status(c, gdrive_done=json.dumps(done))
    today = datetime.date.today()
    months, d = [], datetime.date.fromtimestamp(first).replace(day=1) if first else today.replace(day=1)
    while d <= today:
        months.append(d.strftime("%Y-%m"))
        d = (d + datetime.timedelta(days=32)).replace(day=1)
    for m in months:
        if m in done["months"]:
            continue
        with db.session() as c:
            text = location_csv(c, m)
        sent += _put(url, k, "location", f"location-{m}.csv", text.encode("utf-8-sig"), "text/csv")
        # last month once more on the first days of the new one: late tag reports still come in
        if m < (today - datetime.timedelta(days=5)).strftime("%Y-%m"):
            done["months"].append(m)
            remember()
    for f in files:
        p = os.path.join(garage.FILES_DIR, f["stored"])
        if f["id"] in done["files"] or not os.path.isfile(p):
            continue
        with open(p, "rb") as fh:
            sent += _put(url, k, "files", f"{f['id']}-{f['name']}", fh.read(), f["mime"] or "application/octet-stream")
        done["files"].append(f["id"])
        remember()
    remember()
    _call(url, k, "tidy", before=(today - datetime.timedelta(days=KEEP_DAYS)).isoformat(),
          monthly=(today - datetime.timedelta(days=KEEP_MONTHLY_DAYS)).isoformat())
    return {"ok": True, "account": who.get("account", ""), "mb": round(sent / 2**20, 1)}
