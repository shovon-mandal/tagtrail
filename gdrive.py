"""
TagTrail - the owner's Google Drive by logging in with Google.

The board has no public https address, so it uses Google's login for TVs and other devices without a browser:
TagTrail shows a short code, the owner types it at Google on any phone or PC, chooses the account and allows it.
The only permission asked for is drive.file: TagTrail sees the files it made itself and nothing else in the Drive.

The client ID and secret come from the owner's own Google Cloud project (type "TVs and Limited Input devices").
They, and the login (refresh token), live only in the board's database: never in the code, on a page or in a log.
https://developers.google.com/identity/protocols/oauth2/limited-input-device
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request

import db

SCOPE = "https://www.googleapis.com/auth/drive.file"
CODE_URL = "https://oauth2.googleapis.com/device/code"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER = "application/vnd.google-apps.folder"
ROOT = "TagTrail"            # not "TagTrail backup": that is the script's folder, which this login cannot see
CHUNK = 8 * 2**20            # Google wants a multiple of 256 KB
AGAIN = "Google has ended the login. In Garage, Files tap Change and log in with Google again."


class Refused(ValueError):
    def __init__(self, status, code, text):
        super().__init__(text)
        self.status, self.code = status, code


def _http(method, url, data=None, headers=None, timeout=60):
    """(status, headers, body). Tests put a stand-in for Google here."""
    req = urllib.request.Request(url, data=data, method=method, headers={"User-Agent": "TagTrail", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def _json(raw):
    try:
        j = json.loads(raw or b"{}")
        return j if isinstance(j, dict) else {}
    except ValueError:
        return {}


def _form(url, **fields):
    status, _, raw = _http("POST", url, urllib.parse.urlencode(fields).encode(), {"Content-Type": "application/x-www-form-urlencoded"})
    j = _json(raw)
    if status >= 400:
        code = str(j.get("error") or j.get("error_code") or status)
        raise Refused(status, code, str(j.get("error_description") or code))
    return j


# ---------------------------------------------------------------- the login
def start(client_id, secret):
    """Ask Google for a code to show. {"user_code", "url", "wait", "until", "device_code"}"""
    if not client_id.endswith(".apps.googleusercontent.com"):
        raise ValueError("The Client ID should end in .apps.googleusercontent.com")
    if not secret:
        raise ValueError("Paste the Client secret too")
    try:
        j = _form(CODE_URL, client_id=client_id, scope=SCOPE)
    except Refused as e:
        if e.code in ("invalid_client", "unauthorized_client"):
            raise ValueError('Google does not know this Client ID for this kind of login. The type must be "TVs and Limited Input devices".')
        raise ValueError(f"Google said: {e}")
    return {"user_code": j["user_code"], "url": j.get("verification_url") or j.get("verification_uri"), "device_code": j["device_code"],
            "wait": int(j.get("interval") or 5), "until": int(time.time()) + int(j.get("expires_in") or 1800)}


def finish(client_id, secret, device_code):
    """Has the owner allowed it? None = not yet, "slow" = ask less often, else the refresh token and an access token."""
    try:
        j = _form(TOKEN_URL, client_id=client_id, client_secret=secret, device_code=device_code,
                  grant_type="urn:ietf:params:oauth:grant-type:device_code")
    except Refused as e:
        if e.code == "authorization_pending":
            return None
        if e.code == "slow_down":
            return "slow"
        raise ValueError({"access_denied": "The login was refused at Google. Start again and tap Allow.",
                          "expired_token": "The code is too old. Start again.",
                          "invalid_grant": "The code is too old. Start again.",
                          "invalid_client": "The Client secret does not belong to this Client ID. Copy both again.",
                          "admin_policy_enforced": "This account's administrator does not allow it. Use a normal Gmail."}.get(e.code, f"Google said: {e}"))
    if SCOPE not in (j.get("scope") or SCOPE).split():
        raise ValueError("Google Drive was not allowed. Start again and allow it.")
    if not j.get("refresh_token"):
        raise ValueError("Google did not give a lasting login. Start again.")
    return j


def revoke(token):
    """Tell Google that TagTrail is done with this login. It is forgotten on the board either way."""
    try:
        _form(REVOKE_URL, token=token)
    except (ValueError, OSError):
        pass


# ---------------------------------------------------------------- the Drive
class Login:
    """The Drive of the owner who logged in. Only TagTrail's own folder in it."""

    def __init__(self, settings, access=None):
        self.id, self.secret, self.refresh = (settings.get(k) or "" for k in ("gdrive_client_id", "gdrive_client_secret", "gdrive_token"))
        self.access, self.until = access, time.time() + 1800 if access else 0
        self.dirs = {}

    def _bearer(self):
        if not self.access or time.time() > self.until:
            try:
                j = _form(TOKEN_URL, client_id=self.id, client_secret=self.secret, refresh_token=self.refresh, grant_type="refresh_token")
            except Refused as e:
                if e.code in ("invalid_grant", "invalid_client", "unauthorized_client", "deleted_client"):
                    raise ValueError(AGAIN)
                raise ValueError(f"Google login: {e}")
            self.access, self.until = j["access_token"], time.time() + int(j.get("expires_in") or 3600) - 300
        return {"Authorization": f"Bearer {self.access}"}

    def _send(self, method, url, data=None, headers=None, timeout=60, ok=()):
        """One request; a busy Google is asked again, an access token that ended is renewed once."""
        for n in range(4):
            status, h, raw = _http(method, url, data, {**self._bearer(), **(headers or {})}, timeout)
            if status < 400 or status in ok:
                return status, h, raw
            e = _json(raw).get("error")
            e = e if isinstance(e, dict) else {"message": str(e or status)}
            why = ((e.get("errors") or [{}])[0].get("reason") or "") if isinstance(e.get("errors"), list) else ""
            if status == 401 and n == 0:
                self.access = None
            elif n < 3 and (status in (429, 500, 502, 503, 504) or why in ("rateLimitExceeded", "userRateLimitExceeded")):
                time.sleep(2 ** n)
            else:
                break
        if why == "storageQuotaExceeded":
            raise ValueError("The Google Drive itself is full. Make room in it, or use another account.")
        if why in ("accessNotConfigured", "SERVICE_DISABLED"):
            raise ValueError("The Google Drive API is not switched on in your Google Cloud project.")
        raise Refused(status, why, f"Google Drive: {e.get('message') or status}")

    def _api(self, method, path, body=None, **query):
        url = f"{API}/{path}" + (f"?{urllib.parse.urlencode(query)}" if query else "")
        return _json(self._send(method, url, json.dumps(body).encode() if body is not None else None,
                                {"Content-Type": "application/json"} if body is not None else None)[2])

    def account(self):
        return (self._api("GET", "about", fields="user(emailAddress)").get("user") or {}).get("emailAddress", "")

    def _list(self, q, fields):
        out, page = [], ""
        while True:
            j = self._api("GET", "files", q=q, fields=f"nextPageToken,files({fields})", pageSize=1000, **({"pageToken": page} if page else {}))
            out += j.get("files") or []
            page = j.get("nextPageToken")
            if not page:
                return out

    def _folder(self, name, parent):
        found = self._list(f"name='{name}' and mimeType='{FOLDER}' and trashed=false" + (f" and '{parent}' in parents" if parent else ""), "id")
        return (found[0] if found else self._api("POST", "files", {"name": name, "mimeType": FOLDER, **({"parents": [parent]} if parent else {})}, fields="id"))["id"]

    def open(self, root=""):
        """Find TagTrail's folder, by its id even after the owner moved or renamed it. Gives the id back."""
        if root:
            try:
                if self._api("GET", f"files/{root}", fields="trashed").get("trashed"):
                    root = ""
            except Refused as e:
                if e.status != 404:
                    raise
                root = ""
        self.root = root or self._folder(ROOT, None)
        self.dirs = {}
        return self.root

    def _dir(self, name):
        if name not in self.dirs:
            self.dirs[name] = self._folder(name, self.root)
        return self.dirs[name]

    def files(self):
        """Everything of TagTrail that is there now: [{"n": folder/name, "b": bytes, "id"}]. Not what the owner threw away."""
        out = []
        for d in self._list(f"'{self.root}' in parents and mimeType='{FOLDER}' and trashed=false", "id,name"):
            self.dirs.setdefault(d["name"], d["id"])
            out += [{"n": f"{d['name']}/{f['name']}", "b": int(f.get("size") or 0), "id": f["id"]}
                    for f in self._list(f"'{d['id']}' in parents and trashed=false", "id,name,size")]
        return out

    def put(self, folder, name, data, mime):
        """Send one file whole, in steps. Gives its id; an earlier file of the same name is the caller's to remove."""
        meta = json.dumps({"name": name, "parents": [self._dir(folder)]}).encode()
        _, h, _ = self._send("POST", f"{UPLOAD}?uploadType=resumable&fields=id,size", meta,
                             {"Content-Type": "application/json; charset=UTF-8", "X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(len(data))})
        to, at, raw, stuck = h["Location"], 0, b"", 0
        while True:
            part = data[at:at + CHUNK]
            span = f"bytes {at}-{at + len(part) - 1}/{len(data)}" if data else "bytes */0"
            status, h, raw = self._send("PUT", to, part, {"Content-Range": span}, 300, ok=(308,))
            if status != 308:
                break
            got = h.get("Range")                          # "bytes=0-8388607": what has really arrived
            now = int(got.rsplit("-", 1)[1]) + 1 if got else 0
            stuck = stuck + 1 if now <= at else 0
            if stuck > 3:
                raise ValueError(f"{name} did not arrive whole")
            at = now
        j = _json(raw)
        if not j.get("id") or int(j.get("size") or 0) != len(data):
            raise ValueError(f"{name} did not arrive whole")
        return j["id"]

    def remove(self, file_id):
        """For good, not to the trash: Google would count the trash for 30 more days."""
        self._send("DELETE", f"{API}/files/{file_id}", ok=(404,))


def ready(settings):
    return bool(settings.get("gdrive_token") and settings.get("gdrive_client_id"))


def forget(c):
    """Log out: the copies in Drive stay, and so do the client ID and secret for the next login."""
    token = db.get_settings(c).get("gdrive_token")
    db.set_settings(c, {"gdrive_token": ""})
    return token
