"""
TagTrail - Google login for one more account. Runs on a PC with Google Chrome.

Google asks for the sign-in in a real browser window, which the board does not have. This makes a
login file for one account; add that file in TagTrail: Devices > Google accounts > Add account.
The password is typed into Google's own page and is never seen or saved here.
"""
import importlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
GFMT = os.path.join(HERE, "GoogleFindMyTools")
GFMT_ZIP = "https://codeload.github.com/leonboe1/GoogleFindMyTools/zip/refs/heads/main"
SECRETS = os.path.join(GFMT, "Auth", "secrets.json")


def setup():
    if not os.path.exists(os.path.join(GFMT, "main.py")):
        print("Downloading GoogleFindMyTools ...")
        data = urllib.request.urlopen(GFMT_ZIP, timeout=180).read()
        tmp = os.path.join(HERE, "_download")
        shutil.rmtree(tmp, ignore_errors=True)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            root = z.namelist()[0].split("/")[0]
            z.extractall(tmp)
        shutil.rmtree(GFMT, ignore_errors=True)
        shutil.move(os.path.join(tmp, root), GFMT)
        shutil.rmtree(tmp, ignore_errors=True)
    done = os.path.join(HERE, ".packages")
    if not os.path.exists(done):
        print("Installing what the login needs (a few minutes, only the first time) ...")
        with open(os.path.join(GFMT, "requirements.txt")) as f:
            reqs = [r.strip() for r in f if r.strip() and not r.lstrip().lower().startswith(("#", "frida"))]
        subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check", *reqs])
        open(done, "w").close()


def login():
    if os.path.exists(SECRETS):          # always a fresh sign-in: never the account of last time
        os.unlink(SECRETS)
    sys.path[:0] = [GFMT, HERE]
    importlib.invalidate_caches()        # packages installed a moment ago
    import setuptools  # noqa: F401      (brings back distutils, which the Chrome helper needs on Python 3.12+)
    import chrome_fix
    for name in ("chrome_driver", "Auth.auth_flow", "KeyBackup.shared_key_flow"):
        importlib.import_module(name).create_driver = chrome_fix.create_driver
    from Auth.token_cache import get_cached_value, set_cached_value
    from NovaApi.ListDevices.nbe_list_devices import request_device_list
    from ProtoDecoders.decoder import get_canonic_ids, parse_device_list_protobuf
    from SpotApi.GetEidInfoForE2eeDevices.get_owner_key import get_owner_key

    print("\nSIGN-IN 1 of 2: sign in with the Google account whose tags you want to add.")
    tags = sorted({n or "Tag" for n, _ in get_canonic_ids(parse_device_list_protobuf(request_device_list()))})
    print("\nSIGN-IN 2 of 2: sign in with the SAME account again. Google then asks for the screen lock")
    print("(PIN or pattern) of that account's Android phone: it unlocks the encrypted locations.")
    get_owner_key()
    if not get_cached_value("username"):
        set_cached_value("username", input("\nEmail of this Google account: ").strip())
    with open(SECRETS) as f:
        secrets = json.load(f)
    os.unlink(SECRETS)                   # the only copy is the file below
    out = os.path.join(HERE, "tagtrail-login-" + re.sub(r"[^A-Za-z0-9.@_-]", "_", secrets["username"]) + ".json")
    with os.fdopen(os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(secrets, f)
    return out, tags


def main():
    print("=" * 64)
    print("  TagTrail - add one more Google account")
    print("=" * 64)
    print("The owner of the account signs in here, and knows that TagTrail will")
    print("show where the tags of this account are.\n")
    setup()
    out, tags = login()
    print("\n" + "=" * 64)
    print(f"  Done. Tags on this account: {', '.join(tags) or 'none yet'}")
    print(f"  Login file: {out}")
    print("=" * 64)
    print("Now, in TagTrail: Devices > Google accounts > Add account, and choose this file.")
    print("The file opens the whole Google account. Send it to nobody, and delete it once it is added.")
    if os.name == "nt":
        subprocess.Popen(["explorer", "/select,", out])


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(1)
    except (Exception, SystemExit) as e:
        print(f"\nThe login did not finish: {e or type(e).__name__}\nClose this window and start it again.")
        sys.exit(1)
