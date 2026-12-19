"""
TagTrail launcher - one command (or one double-click) that does everything.

    python launcher.py            # setup if needed, Google login first time, then collector + web server
    python launcher.py --demo     # sample data only, no Google login
    python launcher.py --setup    # only install / update the dependencies
    python launcher.py --no-browser   # do not open the browser (used by Windows autostart)
"""
import argparse
import io
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

GFMT = os.path.join(HERE, "GoogleFindMyTools")
GFMT_ZIP = "https://codeload.github.com/leonboe1/GoogleFindMyTools/zip/refs/heads/main"
SETUP_MARK = os.path.join(HERE, ".setup_done")
PORT = int(os.environ.get("TAGTRAIL_PORT", 8080))
URL = f"http://localhost:{PORT}"
PY = sys.executable


def say(msg=""):
    print(msg, flush=True)


def banner(title, lines=()):
    say()
    say("=" * 60)
    say(f"  {title}")
    say("=" * 60)
    for line in lines:
        say(f"  {line}")
    say()


# ------------------------------------------------------------------ setup
def pip_install(*args):
    subprocess.check_call([PY, "-m", "pip", "install", "--disable-pip-version-check", *args])


def download_gfmt():
    say("Downloading GoogleFindMyTools from GitHub ...")
    data = urllib.request.urlopen(GFMT_ZIP, timeout=180).read()
    tmp = os.path.join(HERE, "_gfmt_download")
    shutil.rmtree(tmp, ignore_errors=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = z.namelist()[0].split("/")[0]
        z.extractall(tmp)
    # keep an existing login (secrets.json) if we are updating
    old_secrets = os.path.join(GFMT, "Auth", "secrets.json")
    saved = open(old_secrets, "rb").read() if os.path.exists(old_secrets) else None
    shutil.rmtree(GFMT, ignore_errors=True)
    shutil.move(os.path.join(tmp, root), GFMT)
    shutil.rmtree(tmp, ignore_errors=True)
    if saved:
        with open(old_secrets, "wb") as f:
            f.write(saved)


def setup(update=False):
    banner("TagTrail setup", ["Installing what TagTrail needs. This can take a few minutes."])
    pip_install("--upgrade", "flask>=3.0")
    try:
        pip_install("openpyxl")             # Garage: import / export the bike log as Excel
    except Exception:
        say("openpyxl could not be installed - Garage Excel import will ask for CSV instead.")
    try:
        pip_install("pypdf")                # Documents: read number / dates off BRTA PDFs
    except Exception:
        say("pypdf could not be installed - document PDFs are kept but not read.")
    if update or not os.path.exists(os.path.join(GFMT, "main.py")):
        download_gfmt()
    # frida is listed by GoogleFindMyTools but never imported, and it has no wheels for
    # many ARM boards (Tinker Board, Raspberry Pi 32-bit), so it is skipped.
    reqs = []
    with open(os.path.join(GFMT, "requirements.txt")) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and not line.lower().startswith("frida"):
                reqs.append(line)
    pip_install(*reqs)
    with open(SETUP_MARK, "w") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M"))
    say("Setup finished.")


# ------------------------------------------------------------------ checks
def port_in_use():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def logged_in():
    path = os.path.join(GFMT, "Auth", "secrets.json")
    try:
        with open(path) as f:
            return bool(json.load(f))
    except Exception:
        return False


def chrome_found():
    import chrome_fix
    return chrome_fix.find_chrome() is not None


def clear_demo_if_any():
    import db
    db.init()
    with db.session() as c:
        if db.get_status(c).get("mode") == "demo":
            import demo_data
            demo_data.clear(c)
            db.set_status(c, mode="", last_run="0", last_new="0")
            say("Removed the demo data.")


# ------------------------------------------------------------------ run
def first_login():
    banner("First time: Google login", [
        "A Chrome window will open. Sign in with the SAME Google account",
        "where your tag is added in Find Hub.",
        "If it asks for your Android phone's screen lock PIN, enter it -",
        "Google needs it to unlock the encrypted locations.",
        "",
        "You only have to do this once.",
    ])
    if not chrome_found():
        say("WARNING: Google Chrome was not found. Install Chrome first: https://www.google.com/chrome/")
        say()
    rc = subprocess.call([PY, "collector.py", "--list"])
    if rc != 0 or not logged_in():
        banner("Login did not finish", ["Close this window and start TagTrail again to retry.",
                                        "If it keeps failing, copy the error above and ask for help."])
        return False
    say("Login saved. The tags listed above will be tracked.")
    return True


def serve():
    import db
    import server
    db.init()
    logging.getLogger("werkzeug").setLevel(logging.ERROR)   # keep the window readable
    server.app.run(host=os.environ.get("TAGTRAIL_HOST", "0.0.0.0"), port=PORT, threaded=True, use_reloader=False)


def main():
    ap = argparse.ArgumentParser(description="TagTrail launcher")
    ap.add_argument("--demo", action="store_true", help="sample data, no Google login")
    ap.add_argument("--setup", action="store_true", help="install dependencies and exit")
    ap.add_argument("--update", action="store_true", help="re-download GoogleFindMyTools and exit")
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser")
    args = ap.parse_args()

    if args.setup or args.update:
        setup(update=args.update)
        return 0

    if port_in_use():
        say(f"TagTrail is already running. Opening {URL}")
        if not args.no_browser:
            webbrowser.open(URL)
        return 0

    collector = None
    if args.demo:
        try:
            import flask  # noqa: F401
        except ImportError:
            pip_install("flask>=3.0")
        subprocess.check_call([PY, "demo_data.py"])
    else:
        if not os.path.exists(SETUP_MARK) or not os.path.exists(os.path.join(GFMT, "main.py")):
            setup()
        clear_demo_if_any()
        if not logged_in() and not first_login():
            return 1
        collector = subprocess.Popen([PY, "collector.py"])

    if not args.no_browser:
        threading.Timer(2.0, webbrowser.open, [URL]).start()
    banner("TagTrail is running", [
        f"Open in the browser:  {URL}",
        "From your phone (same WiFi): http://<this PC's IP>:" + str(PORT),
        "",
        "Keep this window open (you can minimize it).",
        "To stop TagTrail, close this window or press Ctrl+C.",
    ])
    try:
        serve()
    except KeyboardInterrupt:
        pass
    finally:
        if collector and collector.poll() is None:
            collector.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main())
