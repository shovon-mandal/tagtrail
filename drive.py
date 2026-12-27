"""
TagTrail - everything copied to the owner's own Google Drive, every day.

Two ways to connect. With the Google login (gdrive.py) TagTrail writes into the folder "TagTrail" itself. Without
it, by a script: the owner pastes a small script (script() below) at script.google.com while signed in to the Google account
that should hold the backup, and gives TagTrail its web app address. The script runs as the owner, writes
only into the folder "TagTrail backup", and accepts nothing without the key inside it. TagTrail never gets
a Google password or any other access to the Drive.

  database/   the whole database, packed: every location, alert, place, setting and the garage (the last
              30 days, while that fits)
  location/   one readable CSV per month
  garage/     the bike log as CSV
  files/      receipts, papers and photos

Never more than the owner's limit (Settings > Google Drive limit, 500 MB unless changed), with what TagTrail itself put in the Drive's trash: Google counts the trash for
30 days. TagTrail keeps its own list of what it sent (status gdrive_done, "sent"), so the owner's script needs no
change. When it gets tight PLANS says what gives way, in this order: the unfinished month's CSV (it is in the
database anyway), the oldest database copies, then a full copy every 2, 3 or 7 days.
The newest whole database copy, the finished months and the owner's files are never removed; what does not fit
any more is not sent, and the page says so.

From the script to the login, in the same Drive: what the script sent stays where it is, still counts, and is not
sent again; its old database copies still go when they are too old. In another Drive everything is sent again.
"Start fresh" (backup(fresh=True)) sends what only the script's folder has into the login's folder and stops counting
the script's folder, so that the owner can delete it: the login cannot see that folder, or that it is gone.

Not copied: the Google logins of the tags (secrets.json, accounts/). Make those again on a PC if needed.
"""
import base64
import csv
import datetime
import gzip
import io
import json
import os
import re
import secrets
import time

import db

PART = 15 * 2**20            # one upload; Apps Script takes 50 MB of text, and base64 adds a third
LIMIT_MB = 500               # the most the backup may take in the Drive, trash included, until the owner chooses another
ROOM = 0.93                  # a plan has to fit in this much of it: databases grow
TRASH_DAYS = 31              # Google empties the trash after 30 days
# (a full copy every .. days, kept for .. days, the unfinished month's CSV daily)
PLANS = [(1, 30, True), (1, 30, False), (1, 25, False), (1, 20, False), (1, 15, False), (1, 10, False),
         (1, 7, False), (1, 3, False), (2, 4, False), (3, 6, False), (7, 14, False)]


def limit(settings):
    """The owner's limit in bytes. Anything that is not a sensible number counts as the usual one."""
    try:
        mb = int(settings.get("gdrive_limit_mb") or LIMIT_MB)
    except ValueError:
        mb = LIMIT_MB
    return (mb if 100 <= mb <= 100_000 else LIMIT_MB) * 2**20


def words(size):
    """500 MB, 1 GB"""
    mb = size // 2**20
    return f"{mb // 1024} GB" if mb >= 1024 and mb % 1024 == 0 else f"{mb} MB"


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
    j = _call(url, k, "put", dir=folder, name=name, mime=mime, data=base64.b64encode(data).decode())
    if j.get("size") != len(data):
        raise ValueError(f"{name} did not arrive whole")


class Sent:
    """What TagTrail has put in the Drive: {"n": folder/name, "b": bytes, "x": the day it went to the trash,
    "id": only for a file sent with the Google login}. The script's files and the login's are in two folders,
    neither can touch the other's, and both count."""

    def __init__(self, items, today, most):
        self.day, self.most = today.toordinal(), most
        self.items = [i for i in items if not i.get("x") or self.day - i["x"] < TRASH_DAYS]

    def used(self):
        return sum(i["b"] for i in self.items)

    def live(self, folder):
        return [i for i in self.items if not i.get("x") and i["n"].startswith(folder + "/")]

    def fits(self, size):
        return self.used() + size <= self.most              # the old copy stays until the new one is safe, so the new one is all extra

    def add(self, name, size):
        """A file sent through the script, which puts the one it replaces in the trash."""
        for i in self.items:
            if i["n"] == name and not i.get("x") and not i.get("id"):
                i["x"] = self.day
        self.items.append({"n": name, "b": size})

    def copies(self, before="9999", login=False):
        """The database copies made before that day, oldest first: the script's, or the login's."""
        out = []
        for i in self.live("database"):
            m = re.match(r"database/tagtrail-(\d{4}-\d{2}-\d{2})", i["n"])
            if m and m[1] < before and bool(i.get("id")) == login:
                out.append((m[1], i))
        return [i for _, i in sorted(out, key=lambda x: x[0])]

    def tidy(self, before):
        """The same rule as "tidy" in the script."""
        for i in self.copies(before):
            i["x"] = self.day


def guess_sent(size, day_one, today):
    """A Drive that was connected before TagTrail kept its list: what the old rule can have left there at most."""
    out = []
    for n in range(1, 371):
        d = today - datetime.timedelta(days=n)
        if d < day_one:
            break
        trash = n > 14 and d.day != 1
        if n <= 14 + TRASH_DAYS or not trash:
            i = {"n": f"database/tagtrail-{d.isoformat()}.db.gz", "b": size}
            if trash:
                i["x"] = d.toordinal() + 14
            out.append(i)
    return out


def needs(plan, full, month, fixed, trash=TRASH_DAYS):
    """Bytes in the Drive once this plan has run for a while: `full` one database copy, `month` one month's CSV,
    `trash` how many days a removed file still counts (0 with the Google login, which removes for good)."""
    every, days, daily_csv = plan
    copies = -(-days // every) + 1 + max(1, -(-trash // every))
    return fixed + full * copies + month * (1 if not daily_csv else 20 if trash else 2)


def choose(full, month, fixed, most, trash=TRASH_DAYS):
    return next((p for p in PLANS if needs(p, full, month, fixed, trash) <= most * ROOM), PLANS[-1])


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


def old_folder(c):
    """With the login: what the script's folder still holds, by TagTrail's own list. {"mb", "months"} or None.
    "months": their locations are no longer whole on the board ("Keep history" is over), so only that folder has them."""
    import gdrive
    s = db.get_settings(c)
    if not gdrive.ready(s):
        return None
    items = [i for i in json.loads(db.get_status(c).get("gdrive_done") or "{}").get("sent") or [] if not i.get("id") and not i.get("x")]
    if not items:
        return None
    keep = db.setting_float(c, "retention_days")
    edge = (datetime.date.today() - datetime.timedelta(days=keep)).strftime("%Y-%m") if keep > 0 else ""
    months = sorted({m[1] for i in items if (m := re.match(r"location/location-(\d{4}-\d{2})\.csv", i["n"])) and m[1] <= edge})
    return {"mb": round(sum(i["b"] for i in items) / 2**20, 1), "months": months}


def forget_script(done):
    """Only what the login itself sent stays on the list, so the rest goes again."""
    done["sent"] = [i for i in done.get("sent") or [] if i.get("id")]
    have = {i["n"] for i in done["sent"]}
    done["files"] = [n for n in done.get("files", []) if any(h.startswith(f"files/{n}-") for h in have)]
    done["months"] = [m for m in done.get("months", []) if f"location/location-{m}.csv" in have]
    if not any(h.startswith("database/") for h in have):
        done["last"] = None


def backup(path, force=False, fresh=False):
    """Send everything that is new and fits. `path`: today's copy of the database. `force`: the owner asked, so
    the full copy goes even if the plan has it on another day. `fresh`: do without the script's folder. Opens its own short sessions, so the database is
    never held while a slow upload runs."""
    import garage
    import gdrive
    with db.session() as c:
        s, st, k = db.get_settings(c), db.get_status(c), key(c)
        script_url = (s.get("gdrive_script") or "").strip()
        me = gdrive.Login(s) if gdrive.ready(s) else None
        url = "login" if me else script_url
        done = json.loads(st.get("gdrive_done") or "{}")
        first = c.execute("SELECT MIN(ts) FROM points WHERE lat IS NOT NULL").fetchone()[0]
        files = [dict(r) for r in c.execute("SELECT id, name, stored, mime FROM garage_files")]
        log = garage.export_csv(c).encode("utf-8-sig")
    today = datetime.date.today()
    who = {"account": me.account()} if me else hello(url, k)
    trash = 0 if me else TRASH_DAYS
    with open(path, "rb") as f:
        full = gzip.compress(f.read(), 6)
    day_one = datetime.date.fromtimestamp(first) if first else today
    if fresh and me:
        forget_script(done)
    known, account = done.get("sent"), who.get("account", "")
    if done.get("url") and "login" in (url, done["url"]) and done.get("account") == account and known is not None:
        done["url"] = url                           # script <-> login in the same Drive: what is there stays there
    elif done.get("url") != url:                    # another address: everything goes again
        if done.get("account", account) != account:
            known = []                              # another Drive too, an empty one
        elif known is None:
            known = guess_sent(len(full), day_one, today) if done.get("url") else []
        done = {"url": url, "months": [], "files": [], "last": done.get("last") if known else None}
    if me:                                          # what is really there now, also after the owner tidied up by hand
        root = done.get("root") or ""
        done["root"] = me.open(root)
        if root and done["root"] != root:           # the owner deleted TagTrail's folder: a new start, all of it again
            forget_script(done)
            known = done["sent"]
        there = me.files()
        gone = {i["n"] for i in known or [] if i.get("id")} - {i["n"] for i in there}
        known = [i for i in known or [] if not i.get("id")] + there
        done["files"] = [n for n in done["files"] if not any(g.startswith(f"files/{n}-") for g in gone)]
        done["months"] = [m for m in done["months"] if f"location/location-{m}.csv" not in gone]
    paths = {f["id"]: os.path.join(garage.FILES_DIR, f["stored"]) for f in files}
    if known is None:                               # connected before there was a list
        known = guess_sent(len(full), day_one, today)
        with db.session() as c:
            known += [{"n": f"location/location-{m}.csv", "b": len(location_csv(c, m).encode("utf-8-sig"))} for m in done["months"]]
        known += [{"n": f"files/{f['id']}-{f['name']}", "b": os.path.getsize(paths[f["id"]])}
                  for f in files if f["id"] in done["files"] and os.path.isfile(paths[f["id"]])]
    done["account"] = account
    most = limit(s)
    have = Sent(known, today, most)

    def remember():
        done["sent"] = have.items
        with db.session() as c:
            db.set_status(c, gdrive_done=json.dumps(done), gdrive_used=round(have.used() / 2**20, 1))

    def drop(items):
        for i in items:
            me.remove(i["id"])
            have.items.remove(i)
            remember()

    def fits(size):
        """With the login the oldest copies make room at once, never the newest."""
        if me:
            old = have.copies(login=True)[:-1]
            if have.used() - sum(i["b"] for i in old) + size > most:
                return False                        # not even without them: then they stay
            while old and not have.fits(size):
                drop([old.pop(0)])
        return have.fits(size)

    def put(folder, name, data, mime):
        if me:
            label = f"{folder}/{name}"
            before = [i for i in have.live(folder) if i["n"] == label and i.get("id")]
            have.items.append({"n": label, "b": len(data), "id": me.put(folder, name, data, mime)})
            remember()
            drop(before)                            # the new copy is safe first
            return len(data)
        sent = 0
        parts = [data[i:i + PART] for i in range(0, len(data), PART)] or [b""]
        for n, part in enumerate(parts):
            label = name if len(parts) == 1 else f"{name}.part{n + 1:02d}of{len(parts):02d}"
            _put(url, k, folder, label, part, mime)
            have.add(f"{folder}/{label}", len(part))
            remember()
            sent += len(part)
        return sent

    sent, late, left = 0, "", []
    fixed = sum(i["b"] for i in have.live("location") + have.live("files")) + len(log) * (trash + 1)
    month = max([i["b"] for i in have.live("location")] or [0])
    plan = choose(len(full), month, fixed, most, trash)
    last = done.get("last")
    due = force or not last or (today - datetime.date.fromisoformat(last)).days >= plan[0]
    if due and fits(len(full)):
        sent += put("database", os.path.basename(path) + ".gz", full, "application/gzip")
        done["last"] = last = today.isoformat()
    elif due:
        late = f"The full copy of today was not sent: the backup's {words(most)} in Drive is full. " + (
            f"The one of {last} is still there. " if last else "") + ("" if me else "It goes by itself when older copies have left Drive's trash (30 days).")
    if fits(len(log)):
        sent += put("garage", "bike-log.csv", log, "text/csv")
    else:
        left.append("bike-log.csv")

    def room(size):
        """Things that stay for good may not take the place of the full copies."""
        return needs(PLANS[-1], len(full), month, fixed + size, trash) <= most and fits(size)

    for f in files:                                 # the owner's papers before the readable extras
        p = paths[f["id"]]
        if f["id"] in done["files"] or not os.path.isfile(p):
            continue
        with open(p, "rb") as fh:
            data = fh.read()
        if not room(len(data)):
            left.append(f["name"])
            continue
        sent += put("files", f"{f['id']}-{f['name']}", data, f["mime"] or "application/octet-stream")
        fixed += len(data)
        done["files"].append(f["id"])
        remember()
    months, d = [], day_one.replace(day=1)
    while d <= today:
        months.append(d.strftime("%Y-%m"))
        d = (d + datetime.timedelta(days=32)).replace(day=1)
    for m in months:
        # last month once more on the first days of the new one: late tag reports still come in
        final = m < (today - datetime.timedelta(days=5)).strftime("%Y-%m")
        if m in done["months"] or not (final or plan[2]):
            continue
        with db.session() as c:
            data = location_csv(c, m).encode("utf-8-sig")
        if not room(len(data)):
            if final:
                left.append(f"location-{m}.csv")
            continue
        sent += put("location", f"location-{m}.csv", data, "text/csv")
        if final:
            fixed += len(data)
            done["months"].append(m)
            remember()
    if done.get("last"):                            # never the newest whole copy
        before = min((today - datetime.timedelta(days=plan[1])).isoformat(), done["last"])
        # the script in the owner's account can also spare the 1st of each month since "monthly": none are kept
        if me:
            drop(have.copies(before, login=True))
        if not me or (script_url and have.copies(before)):
            try:
                _call(script_url, k, "tidy", before=before, monthly=today.isoformat())
                have.tidy(before)
            except (ValueError, OSError):           # with the login the script is only needed for its own old copies
                if not me:
                    raise
    fits(0)                                         # the owner may have chosen a smaller limit since the last time
    remember()
    full_note = " ".join(x for x in (late, f"The backup's {words(most)} in Drive is full. Not sent: {', '.join(left[:5])}"
                                     f"{f' and {len(left) - 5} more' if len(left) > 5 else ''}. Keep a copy by hand." if left else "") if x)
    return {"ok": True, "account": account, "mb": round(sent / 2**20, 1), "full": full_note, "every": plan[0], "days": plan[1]}
