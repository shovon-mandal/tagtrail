"""Google Drive backup (drive.py) against a stand-in for the owner's Apps Script.
Run:  python3 -m unittest tests.test_drive"""
import base64
import datetime
import gzip
import json
import os
import re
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
        self.store, self.calls, self.trash, self.day = {}, [], [], datetime.date.today()
        with db.session() as c:
            self.key = drive.key(c)
            db.set_settings(c, {"gdrive_script": URL})
            db.upsert_device(c, "gps:1", "Bike", "gps")
            now = int(time.time())
            for days in (70, 40, 1, 0):
                db.insert_points(c, "gps:1", [{"ts": now - days * 86400 - 60, "lat": 22.8, "lon": 89.5}])
            garage.add_entry(c, {"date": "2026-12-06", "cats": ["Fuel"], "cost": 1500, "rate": 125, "odo": 15000})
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
            name = f"{b['dir']}/{b['name']}"
            if name in self.store:
                self.trash.append((self.day, self.store[name]))
            self.store[name] = base64.b64decode(b["data"])
            return json.dumps({"ok": True, "size": len(base64.b64decode(b["data"]))}).encode()
        if b["action"] == "tidy":
            for n in list(self.store):
                m = re.match(r"database/tagtrail-(\d{4}-\d{2}-(\d{2}))", n)
                if m and m[1] < b["before"] and not (m[2] == "01" and m[1] >= b["monthly"]):
                    self.trash.append((self.day, self.store.pop(n)))
        return b'{"ok": true, "account": "me@gmail.com"}'

    def run_it(self):
        with db.session() as c:
            return garage.drive_backup(c, self.path, force=True)

    def test_everything_goes_and_can_be_restored(self):
        r = self.run_it()
        self.assertTrue(r["ok"], r)
        self.assertIn("files/1-card.jpg", self.store)
        self.assertIn("12.0", self.store["garage/bike-log.csv"].decode("utf-8-sig"))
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

    # ---- never more than the limit
    def run_days(self, days, size, limit, each=None):
        """One backup a day for `days` days, a database copy of `size` bytes, Google's trash emptied after 30 days."""
        test, start = self, datetime.date.today()

        class Day(datetime.date):
            @classmethod
            def today(cls):
                return cls(test.day.year, test.day.month, test.day.day)
        most, results = 0, []
        with mock.patch.object(drive, "limit", limit if callable(limit) else lambda s: limit), mock.patch.object(drive.datetime, "date", Day), \
                mock.patch.object(drive.gzip, "compress", lambda data, level: b"z" * size):
            for n in range(days):
                self.day = start + datetime.timedelta(days=n)
                if each:
                    each(n)
                path = os.path.join(self.tmp.name, f"tagtrail-{self.day.isoformat()}.db")
                with open(path, "wb") as f:
                    f.write(b"db")
                self.trash = [(d, x) for d, x in self.trash if (self.day - d).days < 30]
                results.append(drive.backup(path))
                os.remove(path)
                used = sum(map(len, self.store.values())) + sum(len(x) for _, x in self.trash)
                most = max(most, used)
                self.assertLessEqual(used, limit, f"day {n}")
        return most, results

    def copies(self):
        return sorted(n[18:28] for n in self.store if n.startswith("database/"))

    def last(self, days):
        return [(self.day - datetime.timedelta(days=n)).isoformat() for n in range(days, -1, -1)]

    def test_with_room_exactly_the_last_30_days_stay(self):
        _, r = self.run_days(100, 10_000, 1_000_000)
        self.assertEqual(self.copies(), self.last(30))
        self.assertEqual(r[-1]["days"], 30)
        self.assertGreaterEqual(sum(n.startswith("location/") for n in self.store), 5)     # finished months are never removed

    def test_copies_of_the_old_rule_older_than_30_days_go(self):
        for d in ("2020-01-01", "2020-01-02"):
            self.store[f"database/tagtrail-{d}.db.gz"] = b"old"
        self.run_days(1, 10_000, 1_000_000)
        self.assertEqual(self.copies(), self.last(0))

    def test_tight_the_oldest_copies_go_first_and_the_newest_stays(self):
        _, r = self.run_days(120, 10_000, 520_000)
        self.assertEqual({x["every"] for x in r}, {1})
        self.assertEqual({x["full"] for x in r}, {""})
        self.assertEqual(self.copies()[-1], self.day.isoformat())
        self.assertLess(r[-1]["days"], 30)
        self.assertEqual(self.copies(), self.last(r[-1]["days"]))              # an unbroken row up to today
        self.assertIn("files/1-card.jpg", self.store)

    def test_tighter_a_full_copy_every_few_days_and_the_papers_stay(self):
        _, r = self.run_days(120, 60_000, 1_000_000)
        self.assertGreater(r[-1]["every"], 1)
        self.assertGreaterEqual(self.copies()[-1], (self.day - datetime.timedelta(days=7)).isoformat())
        self.assertIn("files/1-card.jpg", self.store)
        self.assertEqual({x["full"] for x in r}, {""})

    def test_growing_database_stays_under_the_limit(self):
        def grow(n):
            drive.gzip.compress = lambda data, level: b"z" * (5_000 + 400 * n)
        _, r = self.run_days(200, 0, 1_000_000, grow)
        self.assertGreaterEqual(self.copies()[-1], (self.day - datetime.timedelta(days=8)).isoformat())

    def test_what_does_not_fit_is_said_and_nothing_is_lost(self):
        def paper(n):
            if n == 20:
                with db.session() as c, open(os.path.join(garage.FILES_DIR, "big.pdf"), "wb") as f:
                    f.write(b"p" * 900_000)
                    c.execute("INSERT INTO garage_files(name, stored, mime) VALUES ('big.pdf', 'big.pdf', 'application/pdf')")
        _, r = self.run_days(40, 40_000, 1_000_000, paper)
        self.assertEqual(r[19]["full"], "")
        self.assertIn("big.pdf", r[20]["full"])
        self.assertIn("big.pdf", r[-1]["full"])
        self.assertIn("files/1-card.jpg", self.store)
        self.assertTrue(self.copies())

    def test_a_copy_too_big_for_the_room_left_keeps_the_last_one(self):
        def jump(n):
            drive.gzip.compress = lambda data, level: b"z" * (15_000 if n < 40 else 600_000)
        _, r = self.run_days(48, 0, 1_000_000, jump)
        self.assertIn("full copy of today was not sent", r[46]["full"])
        self.assertIn((self.day - datetime.timedelta(days=8)).isoformat(), self.copies())

    def test_a_drive_connected_before_the_list_is_counted(self):
        with db.session() as c:
            db.set_status(c, gdrive_done=json.dumps({"url": URL, "months": [], "files": [1]}))
        self.run_it()
        with db.session() as c:
            sent = json.loads(db.get_status(c)["gdrive_done"])["sent"]
        names = [i["n"] for i in sent]
        self.assertIn("files/1-card.jpg", names)
        self.assertNotIn("files/1-card.jpg", self.store)
        self.assertGreaterEqual(sum(n.startswith("database/") for n in names), 45)


if __name__ == "__main__":
    unittest.main()
