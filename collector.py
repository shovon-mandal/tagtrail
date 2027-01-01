"""
TagTrail - background collector.

Every N seconds (Settings > "Check every", default 10, minimum 10):
  1. asks Google Find Hub for the location reports of every tag on the account
  2. decrypts them locally (keys never leave this machine)
  3. saves only the new points into SQLite
  4. checks geofences and sends enter/exit notifications

Needs the GoogleFindMyTools project next to this file:
    git clone https://github.com/leonboe1/GoogleFindMyTools
    pip install -r GoogleFindMyTools/requirements.txt

Usage:
    python collector.py            # run forever
    python collector.py --once     # one round, then exit (good for cron)
    python collector.py --list     # show the tags on the account
"""
import argparse
import hashlib
import os
import sys
import threading
import time
import traceback

import accounts
import db
import events
import features
import gps
import roads

HERE = os.path.dirname(os.path.abspath(__file__))
GFMT_DIR = os.environ.get("GFMT_DIR", os.path.join(HERE, "GoogleFindMyTools"))
RESPONSE_TIMEOUT_S = 60      # how long to wait for Google's FCM answer per tag
EXTRA_WAIT_S = 4             # Google may send more answers for the same request (crowd reports
                             # often come after a first, empty or cached one); keep listening this long
DEVICE_REFRESH_S = 15 * 60   # re-read the tag list every 15 minutes (one cheap request)
NOANSWER_RESTART = 4         # this many "no answer" checks in a row (across 2+ tags) -> the push
                             # listener is dead (typical after a power cut: the board booted before
                             # the internet was back). Restart the process to get a fresh one.
SELF_RESTART_GAP_S = 20 * 60 # but not more often than this
ACCOUNT = ""                 # "" = the main Google account; else this process serves that extra one (accounts.py)
SEEN = {"locate_req": 0.0, "refresh_req": 0.0}     # extra account: the last request from the page already handled


def own(key):
    """Status key of this account, so two accounts never count each other's failures."""
    return f"{key}:{ACCOUNT}" if ACCOUNT else key


def asked(st, req):
    """Extra account: was this asked on the page since we last looked?"""
    at = float(st.get(req) or 0)
    if at <= SEEN[req]:
        return False
    SEEN[req] = at
    return True


def load_gfmt():
    if not os.path.isdir(GFMT_DIR):
        sys.exit(f"GoogleFindMyTools not found at {GFMT_DIR}\n"
                 "Run: git clone https://github.com/leonboe1/GoogleFindMyTools")
    sys.path.insert(0, GFMT_DIR)
    if ACCOUNT:                  # this account's login instead of the library's own secrets.json
        import Auth.token_cache as token_cache
        token_cache._get_secrets_file = lambda: accounts.path(ACCOUNT)
    patch_chrome()
    patch_fcm()


def patch_chrome():
    """Swap GoogleFindMyTools' Chrome starter for TagTrail's more reliable one (chrome_fix.py)."""
    import importlib
    import chrome_fix
    for name in ("chrome_driver", "Auth.auth_flow", "KeyBackup.shared_key_flow"):
        try:
            importlib.import_module(name).create_driver = chrome_fix.create_driver
        except Exception as e:
            print(f"[collector] could not patch {name}: {e}")


def b64_fix(value):
    """FCM headers like crypto-key / encryption can arrive without base64 padding
    and with extra ';'-separated parameters. Keep the first value and pad it."""
    v = value.split(";")[0].split(",")[0].strip()
    return v + "=" * (-len(v) % 4)


def patch_fcm():
    """Fix GoogleFindMyTools' push (FCM) client, which is how Google delivers locations.

    1. Google now sends crypto-key / salt without base64 padding. The library's
       urlsafe_b64decode then fails with "Incorrect padding".
    2. Any error while handling one push message shuts the whole listener down, and
       the message is never acknowledged, so Google re-sends it after every restart.
       Result: no location answer ever arrives ("no answer from Google within 60s").
    We pad the values and skip (but still acknowledge) a message that cannot be read."""
    try:
        from Auth.firebase_messaging import fcmpushclient as fp
    except Exception as e:
        print(f"[collector] could not patch the FCM client: {e}")
        return
    C = fp.FcmPushClient
    if getattr(C, "_tagtrail_patched", False):
        return
    orig_decrypt = C._decrypt_raw_data          # a staticmethod, so this is the plain function
    orig_handle = C._handle_data_message

    def decrypt(credentials, crypto_key_str, salt_str, raw_data):
        return orig_decrypt(credentials, b64_fix(crypto_key_str), b64_fix(salt_str), raw_data)

    def handle(self, msg):
        try:
            return orig_handle(self, msg)
        except Exception as e:
            print(f"[collector] skipped one push message that could not be read: {e}")

    C._decrypt_raw_data = staticmethod(decrypt)
    C._handle_data_message = handle
    C._tagtrail_patched = True


class FindHubClient:
    """Thin wrapper around GoogleFindMyTools that RETURNS points instead of printing them."""

    def __init__(self):
        load_gfmt()
        from Auth.fcm_receiver import FcmReceiver
        from NovaApi.ExecuteAction.LocateTracker.location_request import create_location_request
        from NovaApi.ListDevices.nbe_list_devices import request_device_list
        from NovaApi.nova_request import nova_request
        from NovaApi.scopes import NOVA_ACTION_API_SCOPE
        from NovaApi.util import generate_random_uuid
        from ProtoDecoders.decoder import parse_device_list_protobuf, parse_device_update_protobuf, get_canonic_ids

        self._create_location_request = create_location_request
        self._request_device_list = request_device_list
        self._nova_request = nova_request
        self._scope = NOVA_ACTION_API_SCOPE
        self._uuid = generate_random_uuid
        self._parse_list = parse_device_list_protobuf
        self._parse_update = parse_device_update_protobuf
        self._canonic_ids = get_canonic_ids

        self._pending = {}           # request uuid -> list of device updates received so far
        self._lock = threading.Lock()
        # one FCM listener for the whole process; responses are matched by request uuid
        self._fcm_token = FcmReceiver().register_for_location_updates(self._on_fcm)

    def _on_fcm(self, hex_payload):
        try:
            update = self._parse_update(hex_payload)
        except Exception as e:
            print(f"[collector] could not parse FCM payload: {e}")
            return
        uuid = update.fcmMetadata.requestUuid
        with self._lock:
            if uuid in self._pending:
                self._pending[uuid].append(update)

    def list_devices(self):
        device_list = self._parse_list(self._request_device_list())
        seen, out = set(), []
        for name, cid in self._canonic_ids(device_list):
            if cid not in seen:
                seen.add(cid)
                out.append((name or "Tag", cid))
        return out

    def play_sound(self, canonic_id, start=True):
        """Ask Google to ring the tag (works only when one of the owner's phones is in Bluetooth range)."""
        from NovaApi.ExecuteAction.PlaySound.sound_request import create_sound_request
        self._nova_request(self._scope, create_sound_request(start, canonic_id, self._fcm_token))

    def locate(self, canonic_id):
        uuid = self._uuid()
        with self._lock:
            self._pending[uuid] = []
        try:
            self._nova_request(self._scope, self._create_location_request(canonic_id, self._fcm_token, uuid))
            start = time.time()
            deadline = start + RESPONSE_TIMEOUT_S
            first_with_data = None
            while time.time() < deadline:
                with self._lock:
                    updates = list(self._pending.get(uuid, []))
                if first_with_data is None and any(count_reports(u) for u in updates):
                    first_with_data = time.time()
                    deadline = min(deadline, first_with_data + EXTRA_WAIT_S)
                time.sleep(0.2)
            if not updates:
                print(f"[collector] no answer from Google within {RESPONSE_TIMEOUT_S}s")
                raise NoAnswer(f"Google did not answer within {RESPONSE_TIMEOUT_S} s")
            print(f"[collector]   {len(updates)} answer(s) from Google, reports per answer: "
                  + ", ".join(str(count_reports(u)) for u in updates))
            points, seen = [], set()
            for u in updates:
                for p in decrypt_update(u):
                    key = (p["ts"], p.get("lat"), p.get("lon"), p.get("semantic"))
                    if key not in seen:
                        seen.add(key)
                        points.append(p)
            return points
        finally:
            with self._lock:
                self._pending.pop(uuid, None)


def count_reports(update):
    lp = update.deviceMetadata.information.locationInformation.reports.recentLocationAndNetworkLocations
    return len(lp.networkLocations) + (1 if lp.HasField("recentLocation") else 0)


class NoAnswer(Exception):
    """Google sent no location answer in time. Not an error by itself (it happens now and then)."""


class TagError(Exception):
    """A problem with one tag. Shown next to that tag in the web UI; other tags keep working."""


def identity_key_for(reg):
    """Decrypt a tag's identity key with the account's owner key.

    GoogleFindMyTools caches the owner key in secrets.json and calls exit(1) when
    a tag cannot be decrypted, which killed the whole collector. A tag added
    later can be encrypted with a newer owner key version, so on failure we fetch
    the current owner key from Google once, update the cache and try again."""
    from Auth.token_cache import set_cached_value
    from KeyBackup.cloud_key_decryptor import decrypt_eik
    from NovaApi.ExecuteAction.LocateTracker.decrypt_locations import is_mcu_tracker
    from SpotApi.CreateBleDevice.util import flip_bits
    from SpotApi.GetEidInfoForE2eeDevices import get_owner_key as gok

    enc = flip_bits(reg.encryptedUserSecrets.encryptedIdentityKey, is_mcu_tracker(reg))
    try:
        return decrypt_eik(gok.get_owner_key(), enc)
    except Exception:
        pass
    print("[collector] cached owner key does not fit this tag, fetching the current one from Google ...")
    try:
        fresh = gok._retrieve_owner_key()
    except BaseException as e:   # the library may call exit()
        raise TagError(f"could not fetch the owner key from Google: {e}")
    try:
        key = decrypt_eik(bytes.fromhex(fresh), enc)
    except Exception:
        raise TagError(
            f"this tag was encrypted with owner key version {reg.encryptedUserSecrets.ownerKeyVersion} "
            "and cannot be decrypted. If you reset Find Hub encryption, remove and re-add the tag "
            "in the Find Hub app, or log in again on the PC and copy the new secrets.json.")
    set_cached_value("owner_key", fresh)
    print("[collector] owner key updated in secrets.json")
    return key


def decrypt_update(update):
    """Same logic as GoogleFindMyTools' decrypt_location_response_locations(),
    but returns a list of dicts."""
    from FMDNCrypto.foreign_tracker_cryptor import decrypt
    from KeyBackup.cloud_key_decryptor import decrypt_aes_gcm
    from ProtoDecoders import Common_pb2, DeviceUpdate_pb2

    from NovaApi.ExecuteAction.LocateTracker.decrypt_locations import is_mcu_tracker

    reg = update.deviceMetadata.information.deviceRegistration
    identity_key = identity_key_for(reg)
    is_mcu = is_mcu_tracker(reg)
    lp = update.deviceMetadata.information.locationInformation.reports.recentLocationAndNetworkLocations

    locs = list(lp.networkLocations)
    times = list(lp.networkLocationTimestamps)
    if lp.HasField("recentLocation"):
        locs.append(lp.recentLocation)
        times.append(lp.recentLocationTimestamp)

    out, skipped = [], []
    for loc, t in zip(locs, times):
        ts = int(t.seconds)
        try:
            if loc.status == Common_pb2.Status.SEMANTIC:
                if loc.semanticLocation.locationName:
                    out.append({"ts": ts, "lat": None, "lon": None, "own_report": True,
                                "semantic": loc.semanticLocation.locationName})
                continue
            enc = loc.geoLocation.encryptedReport
            if enc.publicKeyRandom == b"":   # report from my own phone
                raw = decrypt_aes_gcm(hashlib.sha256(identity_key).digest(), enc.encryptedLocation)
            else:                            # report from someone else's phone (crowd)
                offset = 0 if is_mcu else loc.geoLocation.deviceTimeOffset
                raw = decrypt(identity_key, enc.encryptedLocation, enc.publicKeyRandom, offset)
            pl = DeviceUpdate_pb2.Location()
            pl.ParseFromString(raw)
            lat, lon = pl.latitude / 1e7, pl.longitude / 1e7
            if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
                continue
            out.append({"ts": ts, "lat": lat, "lon": lon, "alt": pl.altitude,
                        "accuracy": float(loc.geoLocation.accuracy),
                        "own_report": bool(enc.isOwnReport), "semantic": None})
        except Exception as e:
            print(f"[collector] skipped one report: {e}")
            skipped.append(str(e) or e.__class__.__name__)
    if skipped and not out:
        raise TagError(f"Google sent {len(skipped)} report(s) but none could be decrypted: {skipped[0]}")
    return out


MIN_POLL_S = 10


def poll_seconds():
    with db.session() as c:
        return max(MIN_POLL_S, db.setting_float(c, "poll_seconds"))


CLIENT = None   # the FindHubClient, so web-page commands (play sound) can use the login


def run_commands(st):
    """Commands from the web page that need the Google login: play / stop sound."""
    cmd = st.get("sound_cmd", "")
    if not cmd or CLIENT is None:
        return
    action, _, cid = cmd.partition(":")
    with db.session() as c:
        row = c.execute("SELECT account FROM devices WHERE id=?", (cid,)).fetchone()
        if row and row["account"] != ACCOUNT:
            return                       # a tag of another Google account: its own collector does it
        db.set_status(c, sound_cmd="")
    try:
        CLIENT.play_sound(cid, action == "start")
        result = "ok"
        print(f"[collector] {action} sound on {cid}")
    except BaseException as e:   # the library may call exit()
        result = f"error: {e}"
        print(f"[collector] sound failed: {e}")
    with db.session() as c:
        db.set_status(c, sound_result=result, sound_at=int(time.time()))


def refresh_requested():
    """True when the web UI asked for a new tag list ("Check Google for new tags")
    or for a collector restart. Also performs the restart and runs web-page commands."""
    with db.session() as c:
        st = db.get_status(c)
    run_commands(st)
    if ACCOUNT:                  # the main collector handles the restart and takes us along
        return float(st.get("refresh_req") or 0) > SEEN["refresh_req"]
    with db.session() as c:
        if st.get("restart_collector") == "1" and os.name != "nt":
            db.set_status(c, restart_collector="0")
            restart = True
        else:
            restart = False
    if restart:
        print("[collector] restart requested from the web page")
        os.execv(sys.executable, [sys.executable] + sys.argv)   # same process id, so systemd keeps tracking it
    return st.get("refresh_devices") == "1"


def wait_until_due(next_due):
    """Sleep until the next tag is due. Wakes up early for a tag-list refresh or for
    "Check now" in the web UI (which makes every tag due). Writes a heartbeat so the
    web UI knows the collector is alive while parked tags are checked only every few minutes."""
    last_beat = 0
    while True:
        if refresh_requested():
            return
        now = time.time()
        with db.session() as c:
            st = db.get_status(c)
            if asked(st, "locate_req") if ACCOUNT else st.get("locate_now") == "1":
                if not ACCOUNT:
                    db.set_status(c, locate_now="0")
                for k in next_due:
                    next_due[k] = 0
                print("[collector] check now requested from the web page")
                return
            if now - last_beat >= 20 and not ACCOUNT:
                db.set_status(c, alive=int(now))
                last_beat = now
        if not next_due or min(next_due.values()) <= now:
            return
        time.sleep(2)


def refresh_devices(client, devices):
    """Re-read the tag list from Google. Always clears the refresh flag, so a
    failed refresh can never block tracking; the result is shown in the web UI."""
    known = {cid for _, cid in devices}
    if ACCOUNT:
        with db.session() as c:
            asked(db.get_status(c), "refresh_req")
    try:
        fresh = client.list_devices()
    except Exception as e:
        traceback.print_exc()
        with db.session() as c:
            if ACCOUNT:
                accounts.note(c, ACCOUNT, error=login_words(e))
                return devices
            db.set_status(c, refresh_devices="0",
                          refresh_result=f"error: {e}", refresh_at=int(time.time()))
        return devices
    if not fresh:
        fresh = devices
    with db.session() as c:
        fresh = accounts.mine(c, ACCOUNT, fresh)
        added = [n for n, cid in fresh if cid not in known]
        for name, cid in fresh:
            db.upsert_device(c, cid, name, account=ACCOUNT)
        if ACCOUNT:
            accounts.note(c, ACCOUNT, error="", ran=True)
            return fresh
        db.set_status(c, refresh_devices="0", refresh_at=int(time.time()),
                      refresh_result=f"{len(fresh)} tag(s)" + (f", new: {', '.join(added)}" if added else ", no new tags"))
    print(f"[collector] tag list refreshed: {len(fresh)} tag(s)" + (f", new: {', '.join(added)}" if added else ""))
    return fresh


def login_words(e):
    """A short reason for the page. A refused login shows up in the library as odd errors."""
    s = str(e) or e.__class__.__name__
    if isinstance(e, KeyError) and "Auth" in s or isinstance(e, EOFError):
        return "Google did not accept this login any more. Make a new login file and add it again."
    return s


def wait_for_internet(max_s=600):
    """After a power cut the board is often up before the router. Google's push listener
    started without internet may never recover, so wait (up to 10 min) for Google first."""
    if os.environ.get("TAGTRAIL_SKIP_NET_WAIT"):      # tests
        return True
    import socket
    start = time.time()
    while time.time() - start < max_s:
        try:
            socket.create_connection(("mtalk.google.com", 5228), timeout=5).close()
            return True
        except OSError:
            print("[collector] waiting for internet ...")
            time.sleep(10)
    return False


def check_listener(c, result, cid):
    """Restart the collector when Google's answers stop arriving for every tag."""
    st = db.get_status(c)
    if result != "noanswer":
        db.set_status(c, **{own("noanswer_streak"): 0, own("noanswer_tags"): ""})
        return
    streak = int(st.get(own("noanswer_streak"), "0") or 0) + 1
    tags = set(filter(None, st.get(own("noanswer_tags"), "").split(","))) | {cid}
    db.set_status(c, **{own("noanswer_streak"): streak, own("noanswer_tags"): ",".join(sorted(tags))})
    tracked = c.execute("SELECT COUNT(*) FROM devices WHERE removed=0 AND archived=0 AND account=?", (ACCOUNT,)).fetchone()[0]
    last = int(st.get(own("self_restart_at"), "0") or 0)
    if streak >= NOANSWER_RESTART and (len(tags) >= 2 or tracked <= 1) and time.time() - last > SELF_RESTART_GAP_S:
        db.set_status(c, **{own("self_restart_at"): int(time.time()), own("noanswer_streak"): 0, own("noanswer_tags"): "",
                            own("last_error"): f"{time.strftime('%Y-%m-%d %H:%M')} Google stopped answering; restarted the listener automatically"})
        print("[collector] no answers from Google for every tag: restarting to get a fresh push listener")
        c.commit()
        os._exit(75)   # systemd (Restart=always) starts us again


def run_round(client, devices):
    """Locate the given tags. Returns the ids that were actually checked
    (a tag-list refresh can cut the round short)."""
    total_new, done = 0, []
    for name, cid in devices:
        if refresh_requested():   # stop this round early; main loop refreshes the tag list first
            print("[collector] tag-list refresh requested, ending this round early")
            break
        with db.session() as c:
            if db.is_removed(c, cid):
                done.append(cid)          # not tracked, but scheduled like the others (no busy loop)
                continue
        print(f"[collector] {time.strftime('%H:%M:%S')} locating {name} ...")
        try:
            pts = client.locate(cid)
            err = ""
            result = f"ok {len(pts)}"
        except NoAnswer as e:
            pts, err, result = [], "", "noanswer"
        except (Exception, SystemExit) as e:
            result = "error"   # one bad tag must never stop the others
            traceback.print_exc()
            if isinstance(e, SystemExit):
                err = "Google library stopped while reading this tag (details in: journalctl -u tagtrail-collector)"
            else:
                err = str(e) or e.__class__.__name__
            pts = []
            print(f"[collector]   {name}: {err}")
        with db.session() as c:
            db.upsert_device(c, cid, name, account=ACCOUNT)
            new = db.insert_points(c, cid, pts)
            if result.startswith("ok"):
                result += f" {len(new)}"
            db.set_device_check(c, cid, err, result)
            features.record_check(c, result.startswith("ok"), err or ("no answer from Google" if result == "noanswer" else ""), cid, ACCOUNT)
            check_listener(c, result, cid)
            dev_name = c.execute("SELECT name FROM devices WHERE id=?", (cid,)).fetchone()["name"]
            events.handle_new_points(c, cid, dev_name, new)
            if ACCOUNT:
                accounts.note(c, ACCOUNT, error="" if result.startswith("ok") else None, ran=True)
            else:
                db.set_status(c, last_run=int(time.time()), mode="live")   # heartbeat for the web page
        print(f"[collector]   {len(pts)} reports, {len(new)} new")
        total_new += len(new)
        done.append(cid)
    if ACCOUNT:
        return done
    with db.session() as c:
        pruned = db.prune(c)
        db.set_status(c, last_run=int(time.time()), last_new=total_new, last_error="", mode="live")
    if pruned:
        print(f"[collector] pruned {pruned} old points")
    return done


# ---------------------------------------------------------------- GPS trackers (Traccar)
def gps_round():
    """One pass over the GPS trackers. Returns the seconds to wait before the next one."""
    with db.session() as c:
        cfg = gps.config(c)
        wait = cfg["interval"]
        if not cfg["enabled"] or not cfg["url"]:
            return max(30.0, wait)
        try:
            checked, new = gps.poll(c, on_new=lambda did, name, pts: events.handle_new_points(c, did, name, pts))
            db.set_status(c, gps_last_run=int(time.time()), gps_last_error="",
                          gps_devices=checked, gps_last_new=new)
            features.guard_blind(c, "")
            if new:
                print(f"[gps] {checked} tracker(s), {new} new position(s)")
            if events.holding(c) or gps.waiting(c):     # a possible theft, or a label in doubt, waits for the tracker's answer
                wait = min(wait, 5.0)
        except gps.TraccarError as e:
            db.set_status(c, gps_last_run=int(time.time()), gps_last_error=str(e))
            features.guard_blind(c, str(e))
            print(f"[gps] {e}")
            wait = max(wait, 60.0)      # a server that is down is not hammered
        return wait


def gps_follow():
    """Between two rounds: a bike on the move is followed more closely (gps.follow)."""
    with db.session() as c:
        try:
            gps.follow(c, on_new=lambda did, name, pts: events.handle_new_points(c, did, name, pts))
        except gps.TraccarError as e:
            print(f"[gps] {e}")


def gps_loop(stop):
    """GPS trackers report on their own schedule, so they are polled on their own clock -
    a slow Find Hub round must never hold up the live position of a bike."""
    while not stop.is_set():
        try:
            due = time.time() + gps_round()
            while not stop.wait(max(0, min(gps.FOLLOW_S, due - time.time()))) and due - time.time() > 2:
                gps_follow()
        except Exception:
            traceback.print_exc()
            stop.wait(60)


def start_gps_thread():
    stop = threading.Event()
    threading.Thread(target=gps_loop, args=(stop,), daemon=True, name="gps").start()
    return stop


def account_main(acc):
    """The collector of one extra Google account: only its tags, nothing else. The main collector
    does everything that is not per account (GPS, summaries, garage, backups)."""
    global ACCOUNT, CLIENT
    import builtins
    ACCOUNT = acc

    def follow_parent():         # the pipe closes when the main collector ends or restarts
        while os.read(0, 1024):
            pass
        os._exit(0)
    threading.Thread(target=follow_parent, daemon=True).start()

    def no_browser(*_):          # the library asks before it opens Chrome to sign in: not on the board
        raise EOFError("login needed")
    builtins.input = no_browser
    with db.session() as c:
        st = db.get_status(c)
    asked(st, "refresh_req"), asked(st, "locate_req")
    wait_for_internet()
    try:
        client = CLIENT = FindHubClient()
        devices = client.list_devices()
    except (Exception, SystemExit) as e:
        traceback.print_exc()
        with db.session() as c:
            accounts.note(c, acc, error=login_words(e))
        sys.exit(1)
    with db.session() as c:
        devices = accounts.mine(c, acc, devices)
        for name, cid in devices:
            db.upsert_device(c, cid, name, account=acc)
        accounts.note(c, acc, error="", ran=True)
    print(f"[collector] account {acc}: tracking {len(devices)} tag(s)")
    last_refresh, next_due = time.time(), {cid: 0 for _, cid in devices}
    while True:
        try:
            if refresh_requested() or time.time() - last_refresh > DEVICE_REFRESH_S:
                devices = refresh_devices(client, devices)
                last_refresh = time.time()
            due = [(n, cid) for n, cid in devices if next_due.get(cid, 0) <= time.time()]
            done = run_round(client, due) if due else []
            with db.session() as c:
                for cid in done:
                    next_due[cid] = time.time() + features.poll_interval(c, cid)
            next_due = {cid: next_due.get(cid, 0) for _, cid in devices}
        except Exception as e:
            traceback.print_exc()
            with db.session() as c:
                accounts.note(c, acc, error=str(e))
            time.sleep(5)
        if devices:
            wait_until_due(next_due)
        else:
            time.sleep(5)


DRIVE = threading.Lock()


def drive_in_background(made):
    """The daily copy to Google Drive can take minutes: tags and alerts go on meanwhile."""
    def run():
        try:
            import garage
            with db.session() as c:
                garage.drive_backup(c, made)
        except Exception:
            traceback.print_exc()
        finally:
            DRIVE.release()
    if DRIVE.acquire(blocking=False):
        threading.Thread(target=run, daemon=True, name="drive").start()


def main():
    sys.stdout.reconfigure(line_buffering=True)   # print each line to the log right away (systemd/journalctl)
    ap = argparse.ArgumentParser(description="TagTrail collector")
    ap.add_argument("--once", action="store_true", help="run one round and exit")
    ap.add_argument("--list", action="store_true", help="list tags and exit")
    ap.add_argument("--account", help=argparse.SUPPRESS)      # started by accounts.supervise
    args = ap.parse_args()
    if args.account:
        return account_main(args.account)

    global CLIENT
    db.init()
    wait_for_internet()
    if not (args.once or args.list):
        accounts.start(threading.Event())   # extra Google accounts, one process each
        roads.start()                   # measures the days of the GPS trackers along the roads
    gps_stop = start_gps_thread()       # GPS trackers run on their own clock, next to the tags
    client = CLIENT = FindHubClient()   # first run opens Chrome for Google login (see README)
    devices = client.list_devices()
    if args.list:
        for name, cid in devices:
            print(f"{name}: {cid}")
        gps_stop.set()
        return
    if not devices:
        with db.session() as c:
            if not gps.config(c)["enabled"]:
                gps_stop.set()
                sys.exit("No Find Hub tags on this Google account, and no GPS tracker set up "
                         "(Settings > GPS trackers).")
        print("[collector] no Find Hub tags; running for GPS trackers only")
    with db.session() as c:
        devices = accounts.mine(c, "", devices)
        for name, cid in devices:
            db.upsert_device(c, cid, name)
        db.set_status(c, refresh_devices="0")
        features.offline_check(c)
    print(f"[collector] tracking {len(devices)} tag(s): " + ", ".join(n for n, _ in devices))
    last_refresh = time.time()
    next_due = {}          # device id -> unix time of its next check (adaptive polling)

    while True:
        try:
            if refresh_requested() or time.time() - last_refresh > DEVICE_REFRESH_S:
                devices = refresh_devices(client, devices)
                last_refresh = time.time()
            now = time.time()
            due = [(n, cid) for n, cid in devices if next_due.get(cid, 0) <= now]
            if due:
                done = run_round(client, due)
                with db.session() as c:
                    for cid in done:
                        next_due[cid] = time.time() + features.poll_interval(c, cid)
            for _, cid in devices:
                next_due.setdefault(cid, 0)
            for gone in set(next_due) - {cid for _, cid in devices}:
                next_due.pop(gone)
            with db.session() as c:
                features.check_silent(c)
                features.daily_summary(c)
                features.weekly_report(c)
                features.night_guard(c)
            with db.session() as c:
                made = features.daily_backup(c)
            with db.session() as c:
                import garage
                garage.reminder_check(c)            # service due / papers expiring, once a day
                garage.fuel_check(c)                # reserve is near or reached
                drive_in_background(made)           # Google Drive copy, if set up
                garage.sync_sheet(c)                # Google Form sheet: new answers in, new entries out (10 min)
                features.end_theft_mode(c)          # theft mode ends by itself
        except Exception as e:
            traceback.print_exc()
            with db.session() as c:
                db.set_status(c, last_error=f"{time.strftime('%Y-%m-%d %H:%M')} {e}")
            time.sleep(5)
        if args.once:
            gps_round()
            break
        if not devices:
            with db.session() as c:
                db.set_status(c, alive=int(time.time()))   # wait_until_due does this when there are tags
            time.sleep(5)        # GPS-only: nothing to schedule, let the gps thread do the work
            continue
        wait_until_due(next_due)
    gps_stop.set()


if __name__ == "__main__":
    main()
