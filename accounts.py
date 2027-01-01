"""
TagTrail - extra Google accounts.

The first (main) account lives where it always did: GoogleFindMyTools/Auth/secrets.json.
Every extra account is one login file, accounts/<id>.json. It is made by signing in on Google's page
in the phone app (phone_login.py), or on a PC with the login tool (login-tool/, downloaded from the
Google accounts page). The account's owner signs in there; TagTrail keeps no Google password.

GoogleFindMyTools can hold one login per process, so each extra account gets its own small
collector process (collector.py --account <id>). The main collector starts, restarts and stops
them, and a problem in one account never touches the tags of another.

A login file opens that whole Google account: it stays on the board, readable by the TagTrail
user only, is in .gitignore, and is never sent back to a page or copied into a backup.
"""
import hashlib
import json
import os
import subprocess
import sys
import threading
import time

import db

HERE = os.path.dirname(os.path.abspath(__file__))
DIR = os.environ.get("TAGTRAIL_ACCOUNTS", os.path.join(HERE, "accounts"))
RETRY_S, RETRY_MAX_S = 60, 1800


def path(acc):
    return os.path.join(DIR, f"{acc}.json")


def main_path():
    return os.path.join(os.environ.get("GFMT_DIR", os.path.join(HERE, "GoogleFindMyTools")), "Auth", "secrets.json")


def _save(where, secrets):
    """Write a login file in one go, readable by the TagTrail user only."""
    tmp = where + ".new"
    if os.path.exists(tmp):
        os.unlink(tmp)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump(secrets, f)
    os.replace(tmp, where)


def account_id(email):
    return hashlib.sha256(email.lower().encode()).hexdigest()[:12]


def main_email():
    try:
        with open(main_path()) as f:
            return json.load(f).get("username") or ""
    except (OSError, ValueError, AttributeError):
        return ""


def listing(c):
    """What the page shows: the main account first. Never anything out of a login file."""
    def tags(acc):
        return [r["name"] for r in c.execute("SELECT name FROM devices WHERE account=? AND source='tag' AND removed=0 "
                                             "AND archived=0 ORDER BY created_at", (acc,))]
    st = db.get_status(c)
    out = [{"id": "", "main": True, "email": main_email(), "label": "", "tags": tags(""),
            "error": "", "last_run": int(st.get("last_run") or 0)}]
    for r in c.execute("SELECT * FROM accounts ORDER BY added"):
        out.append({"id": r["id"], "main": False, "email": r["email"], "label": r["label"], "tags": tags(r["id"]),
                    "error": r["error"], "last_run": r["last_run"]})
    return out


def add(c, secrets, label=""):
    """Add an account from its login file, or renew the login of one already here. ValueError = why not."""
    if not isinstance(secrets, dict) or not isinstance(secrets.get("aas_token"), str) or not secrets["aas_token"]:
        raise ValueError("This is not a TagTrail login file. Make one with the login tool on a PC.")
    email = str(secrets.get("username") or "").strip()
    if "@" not in email or len(email) > 200:
        raise ValueError("The login file does not say which Google account it is. Make it again with the login tool.")
    if not (secrets.get("owner_key") or secrets.get("shared_key")):
        raise ValueError("The second sign-in (with the phone's screen lock) was not finished, so locations "
                         "could not be read. Run the login tool again.")
    if email.lower() == main_email().lower():
        raise ValueError(f"{email} is already the main account.")
    acc = account_id(email)
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    _save(path(acc), secrets)
    label = str(label or "").strip()[:40]
    if c.execute("SELECT 1 FROM accounts WHERE id=?", (acc,)).fetchone():
        c.execute("UPDATE accounts SET error='', label=CASE WHEN ?='' THEN label ELSE ? END WHERE id=?", (label, label, acc))
    else:
        c.execute("INSERT INTO accounts(id, email, label, added) VALUES (?,?,?,?)", (acc, email, label, int(time.time())))
        key = f"acct_archived_{acc}"                  # it was here before: its tags come back with their history
        for did in json.loads(db.get_status(c).get(key) or "[]"):
            db.set_archived(c, did, False)
        db.set_status(c, **{key: "[]"})
    return acc


def remove(c, acc):
    """Forget the login and stop its tags. Their history is kept in the archive."""
    if not c.execute("SELECT 1 FROM accounts WHERE id=?", (acc,)).fetchone():
        return False
    try:
        os.unlink(path(acc))
    except FileNotFoundError:
        pass
    ids = [r["id"] for r in c.execute("SELECT id FROM devices WHERE account=? AND removed=0 AND archived=0", (acc,))]
    for did in ids:
        db.set_archived(c, did, True)
    db.set_status(c, **{f"acct_archived_{acc}": json.dumps(ids)})
    c.execute("DELETE FROM accounts WHERE id=?", (acc,))
    return True


def make_main(c, acc):
    """Swap: this extra account becomes the main one, the main one becomes an extra one. Every tag stays
    with its own account. Returns the id the old main account has now. The main collector must restart.
    Only for a login that was just tried (phone_login.check): the main collector also watches the bike."""
    row = c.execute("SELECT email FROM accounts WHERE id=?", (acc,)).fetchone()
    if not row:
        raise ValueError("This account is not in TagTrail any more.")
    with open(path(acc)) as f:
        new = json.load(f)
    try:
        with open(main_path()) as f:
            old = json.load(f)
        email = str(old.get("username") or "").strip()
    except (OSError, ValueError, AttributeError):
        old, email = None, ""
    if not email:
        raise ValueError("TagTrail does not know which Google account is the main one now, so it cannot be changed here.")
    was = account_id(email)
    if was == acc:
        raise ValueError(f"{email} is already the main account.")
    _save(path(was), old)
    _save(main_path(), new)
    c.execute("UPDATE devices SET account=? WHERE account='' AND source='tag'", (was,))
    c.execute("UPDATE devices SET account='' WHERE account=?", (acc,))
    c.execute("DELETE FROM accounts WHERE id=?", (acc,))
    c.execute("INSERT OR REPLACE INTO accounts(id, email, label, added) VALUES (?,?,'',?)", (was, email, int(time.time())))
    os.unlink(path(acc))
    db.set_status(c, restart_collector="1")
    return was


def note(c, acc, error=None, ran=False):
    """The account's collector says how it is doing."""
    if error is not None:
        c.execute("UPDATE accounts SET error=? WHERE id=?", (str(error)[:300], acc))
    if ran:
        c.execute("UPDATE accounts SET last_run=? WHERE id=?", (int(time.time()), acc))


def mine(c, acc, tags):
    """The tags this account tracks. A tag shared between two accounts is followed by the one that
    had it first, unless that account was removed."""
    owners = {r["id"] for r in c.execute("SELECT id FROM accounts")} | {""}
    out = []
    for name, cid in tags:
        r = c.execute("SELECT account FROM devices WHERE id=?", (cid,)).fetchone()
        if r and r["account"] != acc:
            if r["account"] in owners:
                continue
            c.execute("UPDATE devices SET account=? WHERE id=?", (acc, cid))
        out.append((name, cid))
    return out


# ---------------------------------------------------------------- one process per extra account
def supervise(stop, every=5.0):
    """Runs in the main collector: keep one collector process alive per extra account."""
    running, wait = {}, {}      # id -> (process, login file time), id -> (next try, delay)
    while not stop.is_set():
        try:
            with db.session() as c:
                want = {r["id"] for r in c.execute("SELECT id FROM accounts")}
            stamps = {a: os.path.getmtime(path(a)) for a in want if os.path.exists(path(a))}
            for a, (p, stamp, since) in list(running.items()):
                if p.poll() is not None:                      # it stopped by itself: try again, slower each time
                    delay = RETRY_S if time.time() - since > 900 else min(RETRY_MAX_S, wait.get(a, (0, RETRY_S / 2))[1] * 2)
                    wait[a] = (time.time() + delay, delay)
                    del running[a]
                elif a not in stamps or _login_renewed(a, stamp):
                    p.terminate()
                    p.wait(10)
                    del running[a]
                    wait.pop(a, None)
            for a in stamps:
                if a not in running and time.time() >= wait.get(a, (0, 0))[0]:
                    # its stdin is a pipe from here: when this process ends in any way, the pipe closes and it ends too
                    p = subprocess.Popen([sys.executable, os.path.join(HERE, "collector.py"), "--account", a],
                                         stdin=subprocess.PIPE, cwd=HERE)
                    running[a] = (p, _token(a), time.time())
                    print(f"[accounts] started the collector of account {a}")
        except Exception as e:
            print(f"[accounts] {e}")
        stop.wait(every)
    for p, _, _ in running.values():
        p.terminate()


def _token(acc):
    try:
        with open(path(acc)) as f:
            return json.load(f).get("aas_token")
    except (OSError, ValueError, AttributeError):
        return None


def _login_renewed(acc, token):
    """The library writes its own small changes into the file, so compare the login, not the file time."""
    now = _token(acc)
    return now is not None and now != token


def start(stop):
    threading.Thread(target=supervise, args=(stop,), daemon=True, name="accounts").start()
