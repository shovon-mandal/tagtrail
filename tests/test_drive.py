"""Google Drive backup (drive.py) against a stand-in for the owner's Apps Script.
Run:  python3 -m unittest tests.test_drive"""
import base64
import gzip
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import db
import drive
import garage

URL = "https://script.google.com/macros/s/abc/exec"


class Drive(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = db.DB_PATH, garage.FILES_DIR
        db.DB_PATH, garage.FILES_DIR = os.path.join(self.tmp.name, "t.db"), os.path.join(self.tmp.name, "files")
        db.init()
        self.store, self.calls = {}, []
        with db.session() as c:
            self.key = drive.key(c)
            db.set_settings(c, {"gdrive_script": URL})
            db.upsert_device(c, "gps:1", "Bike", "gps")
            now = int(time.time())
            for days in (70, 40, 1, 0):
                db.insert_points(c, "gps:1", [{"ts": now - days * 86400 - 60, "lat": 22.8, "lon": 89.5}])
            garage.add_entry(c, {"date": "2026-12-06", "cats": ["Fuel"], "cost": 2300, "rate": 165, "odo": 50678})
            os.makedirs(garage.FILES_DIR, exist_ok=True)
            with open(os.path.join(garage.FILES_DIR, "x.jpg"), "wb") as f:
                f.write(b"card picture")
            c.execute("INSERT INTO garage_files(name, stored, mime) VALUES ('card.jpg', 'x.jpg', 'image/jpeg')")
        self.path = os.path.join(self.tmp.name, "tagtrail-2026-12-26.db")
        src, dst = sqlite3.connect(db.DB_PATH), sqlite3.connect(self.path)
        src.backup(dst)
        src.close()
        dst.close()
        p = mock.patch.object(garage, "_http", self.script)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        db.DB_PATH, garage.FILES_DIR = self.old
        self.tmp.cleanup()

    def script(self, url, data=None, timeout=0):
        b = json.loads(data)
        self.calls.append(b["action"])
        if b["key"] != self.key:
            return b'{"ok": false, "error": "wrong key"}'
        # nothing may hold the database while an upload runs
        c = sqlite3.connect(db.DB_PATH, timeout=0.2)
        c.execute("INSERT OR REPLACE INTO status(key, value) VALUES ('free', '1')")
        c.commit()
        c.close()
        if b["action"] == "put":
            self.store[f"{b['dir']}/{b['name']}"] = base64.b64decode(b["data"])
            return json.dumps({"ok": True, "size": len(base64.b64decode(b["data"]))}).encode()
        return b'{"ok": true, "account": "me@gmail.com"}'

    def run_it(self):
        with db.session() as c:
            return garage.drive_backup(c, self.path, force=True)

    def test_everything_goes_and_can_be_restored(self):
        r = self.run_it()
        self.assertTrue(r["ok"], r)
        self.assertIn("files/1-card.jpg", self.store)
        self.assertIn("13.94", self.store["garage/bike-log.csv"].decode("utf-8-sig"))
        self.assertGreaterEqual(sum(k.startswith("location/") for k in self.store), 2)
        back = os.path.join(self.tmp.name, "back.db")
        with open(back, "wb") as f:
            f.write(gzip.decompress(self.store["database/tagtrail-2026-12-26.db.gz"]))
        c = sqlite3.connect(back)
        self.assertEqual((c.execute("SELECT COUNT(*) FROM points").fetchone()[0], c.execute("SELECT COUNT(*) FROM garage_log").fetchone()[0]), (4, 1))
        c.close()

    def test_the_next_day_sends_only_what_is_new(self):
        self.run_it()
        self.store.clear()
        self.run_it()
        self.assertNotIn("files/1-card.jpg", self.store)
        self.assertLessEqual(sum(k.startswith("location/") for k in self.store), 2)
        self.assertIn("database/tagtrail-2026-12-26.db.gz", self.store)

    def test_big_copies_go_in_parts(self):
        with mock.patch.object(drive, "PART", 1000):
            self.run_it()
        parts = sorted(k for k in self.store if k.startswith("database/"))
        self.assertGreater(len(parts), 1)
        self.assertTrue(gzip.decompress(b"".join(self.store[k] for k in parts)).startswith(b"SQLite format 3"))

    def test_other_addresses_and_wrong_keys_are_refused(self):
        self.assertRaises(ValueError, drive.hello, "https://example.com/exec", self.key)
        self.assertEqual(self.calls, [])
        self.assertRaises(ValueError, drive.hello, URL, "other")


if __name__ == "__main__":
    unittest.main()
