"""TagTrail on the sample data (demo.py), for taking the guide's pictures. Never talks to the internet:
roads come from the sample routes and addresses are made up."""
import json
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
if not os.environ.get("TAGTRAIL_DB"):
    sys.exit("Set TAGTRAIL_DB to the sample database (demo.py makes it).")
gfmt = os.path.join(os.path.dirname(os.environ["TAGTRAIL_DB"]), "login")
os.makedirs(os.path.join(gfmt, "Auth"), exist_ok=True)
with open(os.path.join(gfmt, "Auth", "secrets.json"), "w") as f:
    json.dump({"username": "you@gmail.com"}, f)                # a name to show, not a login
os.environ["GFMT_DIR"] = gfmt

import address   # noqa: E402
import analysis  # noqa: E402
import db        # noqa: E402
import routing   # noqa: E402
import server    # noqa: E402


def _straight(profile, pts, bearings=None):
    legs = []
    for a, b in zip(pts, pts[1:]):
        mid = [(a["lat"] + b["lat"]) / 2, (a["lon"] + b["lon"]) / 2]
        legs.append({"coords": [[a["lat"], a["lon"]], mid, [b["lat"], b["lon"]]], "snap_a": 0, "snap_b": 0,
                     "distance": analysis.haversine(a["lat"], a["lon"], b["lat"], b["lon"])})
    return legs


routing._osrm = _straight
address._fetch = lambda lat, lon, timeout: "Sample Road"


class _Ok:                                                     # any other request: answered here, nothing is sent
    status = 200
    headers = {}

    def read(self, *a):
        return b"{}"

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


urllib.request.urlopen = lambda *a, **k: _Ok()
_status = db.get_status


def fresh_status(c):                                           # the collector is not running: say it just did
    now = int(time.time())
    return {**_status(c), "last_run": now - 4, "alive": now - 4, "gps_last_run": now - 8, "conn_checked": now - 8}


db.get_status = fresh_status
db.init()
server.app.run(host="127.0.0.1", port=int(os.environ.get("TAGTRAIL_PORT", 8099)), threaded=True)
