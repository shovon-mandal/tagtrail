"""
TagTrail - add a Google account by signing in on the phone (Devices > Google accounts).

The TagTrail app opens Google's own sign-in page (LoginActivity.java) and hands over two things, each
to be used once and in this order:
  1. Google's one-time code, swapped here for the account's login. The answer is the address of
     Google's page that asks for the phone's screen lock.
  2. the key that page gives, which opens the encrypted locations.
The same two steps as login-tool/ on a PC. The Google password stays on Google's page.

GoogleFindMyTools can hold one login per process, so the talking to Google is done by a short process
of its own (this file, started with a step and an id). Between the steps the half-made login waits in
accounts/, readable by the TagTrail user only; it is deleted when done, and after an hour in any case.
"""
import json
import os
import re
import secrets as rnd
import subprocess
import sys
import time

import accounts

HERE = os.path.dirname(os.path.abspath(__file__))
TIMEOUT_S, KEEP_S = 100, 3600
UNLOCK = "https://accounts.google.com/encryption/unlock/android?"
FAILED = "Google did not finish this sign-in. Try again, or use the login tool on a PC."


def _clean():
    try:
        for n in os.listdir(accounts.DIR):
            p = os.path.join(accounts.DIR, n)
            if n.startswith("phone-") and time.time() - os.path.getmtime(p) > KEEP_S:
                os.unlink(p)
    except FileNotFoundError:
        pass


def _read(pid):
    with open(accounts.path(pid)) as f:
        return json.load(f)


def _write(pid, data):
    os.makedirs(accounts.DIR, mode=0o700, exist_ok=True)
    with os.fdopen(os.open(accounts.path(pid), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(data, f)


def drop(pid):
    try:
        os.unlink(accounts.path(pid))
    except FileNotFoundError:
        pass


def _run(step, pid):
    """One step in its own process. Its answer comes back in the waiting file, under "phone"."""
    try:
        subprocess.run([sys.executable, os.path.abspath(__file__), step, pid], cwd=HERE, timeout=TIMEOUT_S,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        data = _read(pid)
    except subprocess.TimeoutExpired:
        raise ValueError("Google did not answer in time. Try again.")
    except (OSError, ValueError):
        raise ValueError(FAILED)
    out = data.pop("phone", None) or {}
    if not out.get("ok"):
        raise ValueError(out.get("error") or FAILED)
    return data, out


def begin(code):
    """Google's one-time code -> {id, email, url: where Google asks for the screen lock}. ValueError = why not."""
    if not isinstance(code, str) or not re.fullmatch(r"[\x21-\x7e]{10,4000}", code):
        raise ValueError(FAILED)
    _clean()
    pid = "phone-" + rnd.token_hex(12)
    try:
        _write(pid, {"phone": {"code": code}})
        data, out = _run("begin", pid)
        email = str(data.get("username") or "")
        if not str(out.get("url")).startswith(UNLOCK):
            raise ValueError(FAILED)
        if email.lower() == accounts.main_email().lower():
            raise ValueError(f"{email} is already the main account. Its new tags come with \"Check Google for new tags\".")
        _write(pid, data)
        return {"id": pid, "email": email, "url": out["url"]}
    except BaseException:
        drop(pid)
        raise


def finish(c, pid, keys, label=""):
    """The keys Google's page gave -> the account is added. Returns (its id, its email, names of its tags)."""
    if not isinstance(pid, str) or not re.fullmatch(r"phone-[0-9a-f]{24}", pid) or not os.path.exists(accounts.path(pid)):
        raise ValueError("This sign-in took too long. Start it again.")
    try:
        data = _read(pid)
        data["phone"] = {"keys": str(keys or "")[:20000]}
        _write(pid, data)
        data, out = _run("finish", pid)
        return accounts.add(c, data, label), data.get("username", ""), out.get("tags") or []
    finally:
        drop(pid)


def check(acc):
    """Try the login of an account already here: can it list its tags and read their places? ValueError = no."""
    pid = "phone-" + rnd.token_hex(12)
    try:
        _write(pid, {**_read(acc), "phone": {}})            # a copy: its collector goes on using its own file
        _, out = _run("check", pid)
    except OSError:
        raise ValueError("This account is not in TagTrail any more.")
    finally:
        drop(pid)
    if not out.get("tags"):
        raise ValueError("This account has no tags yet. Pair one to it in Find Hub first.")
    return out["tags"]


# ---------------------------------------------------------------- in its own process, with the Google library
def _begin(job):
    import gpsoauth
    from Auth.fcm_receiver import FcmReceiver
    from Auth.token_cache import set_cached_value
    from KeyBackup.shared_key_request import get_security_domain_request_url
    r = gpsoauth.exchange_token("", job["code"], FcmReceiver().get_android_id())
    if not r.get("Token") or not r.get("Email"):
        print(f"[phone login] Google refused the code: {r.get('Error', 'no reason given')}", file=sys.stderr)
        return {"error": FAILED}
    set_cached_value("aas_token", r["Token"])
    set_cached_value("username", r["Email"])
    url, _, kdi = get_security_domain_request_url().strip().partition("kdi=")
    return {"ok": True, "url": url + "kdi=" + kdi.replace("+", "%2B").replace("/", "%2F").replace("=", "%3D")}


def _finish(job):
    from Auth.token_cache import set_cached_value
    from KeyBackup.response_parser import get_fmdn_shared_key
    try:
        set_cached_value("shared_key", bytes(get_fmdn_shared_key(job["keys"])).hex())
    except Exception:
        return {"error": "Google gave no key for the locations. Pair a tag to this account in Find Hub first, then sign in again."}
    return _check(job)


def _check(job):
    from NovaApi.ListDevices.nbe_list_devices import request_device_list
    from ProtoDecoders.decoder import get_canonic_ids, parse_device_list_protobuf
    from SpotApi.GetEidInfoForE2eeDevices.get_owner_key import get_owner_key
    try:
        get_owner_key()                 # proves that the key fits, and is kept with the login
    except (Exception, SystemExit) as e:
        print(f"[phone login] owner key: {type(e).__name__}: {e}", file=sys.stderr)
        return {"error": "The locations could not be unlocked. Sign in again, with the same account if Google asks twice."}
    tags = sorted({n or "Tag" for n, _ in get_canonic_ids(parse_device_list_protobuf(request_device_list()))})
    return {"ok": True, "tags": tags}


def worker(step, pid):
    import collector
    job = _read(pid).get("phone") or {}
    try:
        collector.ACCOUNT = pid          # the library then keeps this login in the waiting file
        collector.load_gfmt()
        out = {"begin": _begin, "finish": _finish, "check": _check}[step](job)
    except (Exception, SystemExit) as e:
        print(f"[phone login] {step}: {type(e).__name__}: {e}", file=sys.stderr)
        out = {"error": FAILED}
    if os.path.exists(accounts.path(pid)):              # not given up meanwhile
        _write(pid, {**_read(pid), "phone": out})


if __name__ == "__main__":
    worker(sys.argv[1], sys.argv[2])
    sys.stderr.flush()
    os._exit(0)                          # the library's push listener would keep the process alive
