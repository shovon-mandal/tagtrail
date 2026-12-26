"""The Google Sheet sync (garage.import_table): an entry must be in the log once, or the fuel counts twice.
Run:  python3 -m unittest tests.test_garage_sheet"""
import datetime
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import db
import garage

HEAD = ["Timestamp", "Date", "Purpose", "Cost", "Odometer-Total (KM)", "Note", "Uploads", "Rate", "Next Servicing Date"]


class Sheet(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = db.DB_PATH
        db.DB_PATH = os.path.join(self.tmp.name, "t.db")
        db.init()
        self.sheet = []                    # the rows of the Google Sheet

    def tearDown(self):
        db.DB_PATH = self.old
        self.tmp.cleanup()

    def day(self, ago):
        return (datetime.date.today() - datetime.timedelta(days=ago)).isoformat()

    def form(self, when, purpose, cost, odo, note="", rate=125):
        """An answer sent with the Google Form."""
        self.sheet.append([when.strftime("%m/%d/%Y %H:%M:%S"), when.strftime("%m/%d/%Y"), purpose, cost, odo, note, "", rate, ""])

    def push(self, c):
        """What push_sheet and the Apps Script do with the entries made in TagTrail."""
        for r in c.execute("SELECT * FROM garage_log WHERE pushed=0 AND src='app' ORDER BY at, id").fetchall():
            self.sheet.append([datetime.datetime.fromtimestamp(r["at"]).isoformat(), r["date"], r["cats"].replace(",", ", "),
                               r["cost"] if r["cost"] is not None else "", r["odo"] or "", r["note"], r["link"], r["rate"] or "", ""])
        c.execute("UPDATE garage_log SET pushed=1")

    def sync(self, c):
        """Twice: the second one must find nothing to do."""
        out = garage.import_table(c, [HEAD, *self.sheet], src="sheet")
        again = garage.import_table(c, [HEAD, *self.sheet], src="sheet")
        self.assertEqual((again["added"], again["updated"]), (0, 0))
        return out["added"], out["updated"]

    def log(self, c, what="odo"):
        return [r[what] for r in c.execute("SELECT * FROM garage_log ORDER BY at, id")]

    def test_a_changed_entry_does_not_come_back_as_a_second_one(self):
        with db.session() as c:
            eid = garage.add_entry(c, {"date": self.day(0), "cats": ["Fuel"], "cost": 500, "rate": 125, "odo": 12000})
            self.push(c)
            self.assertEqual(self.sync(c), (0, 0))
            garage.update_entry(c, eid, {"odo": 12010, "cost": 600, "litres": 4.8})
            self.assertEqual(self.sync(c), (0, 0))
            self.assertEqual((self.log(c), self.log(c, "litres")), ([12010], [4.8]))

    def test_two_entries_of_an_older_day_have_the_same_time(self):
        with db.session() as c:
            for cats, cost in ((["Fuel"], 500), (["Engine Oil"], 450), (["Wash"], 30)):
                garage.add_entry(c, {"date": self.day(3), "cats": cats, "cost": cost, "odo": 12000, "rate": 125})
            self.push(c)
            garage.update_entry(c, 2, {"odo": 12040})
            garage.update_entry(c, 3, {"cost": 40})
            self.assertEqual(self.sync(c), (0, 0))
            self.assertEqual((self.log(c), self.log(c, "cost")), ([12000, 12040, 12000], [500, 450, 40]))

    def test_a_deleted_entry_stays_deleted(self):
        noon = datetime.datetime.combine(datetime.date.today() - datetime.timedelta(days=1), datetime.time(12))
        with db.session() as c:
            self.form(noon, "Fuel", 1000, 12100)
            self.form(noon + datetime.timedelta(minutes=5), "Fuel", 1000, 12101)             # sent twice by mistake
            self.assertEqual(self.sync(c), (2, 0))
            garage.add_entry(c, {"date": self.day(0), "cats": ["Fuel"], "cost": 200, "rate": 125, "odo": 12150})
            self.push(c)
            garage.update_entry(c, 3, {"odo": 12155})                                        # changed, then deleted
            garage.delete_entry(c, 3)
            garage.delete_entry(c, 2)
            self.assertEqual(self.sync(c), (0, 0))
            self.assertEqual(self.log(c), [12100])
            self.form(noon + datetime.timedelta(hours=2), "Fuel", 300, 12120)                # a new answer still comes in
            self.assertEqual(self.sync(c), (1, 0))
            # importing the file by hand brings everything in it
            self.assertEqual(garage.import_table(c, [HEAD, *self.sheet])["added"], 2)

    def test_a_row_changed_in_the_sheet(self):
        noon = datetime.datetime.combine(datetime.date.today() - datetime.timedelta(days=2), datetime.time(12))
        with db.session() as c:
            self.form(noon, "Fuel", 1000, 12100)
            garage.add_entry(c, {"date": self.day(0), "cats": ["Fuel"], "cost": 520, "rate": 125, "litres": 4.1, "odo": 12400})
            self.push(c)
            self.assertEqual(self.sync(c), (1, 0))
            self.sheet[0][4], self.sheet[1][4] = 12110, 12410
            self.assertEqual(self.sync(c), (0, 2))
            self.assertEqual((self.log(c), self.log(c, "litres")), ([12110, 12410], [8, 4.1]))
            # the date too: the time the odometer counts from goes with it
            self.sheet[0][1] = (noon - datetime.timedelta(days=1)).strftime("%m/%d/%Y")
            self.assertEqual(self.sync(c), (0, 1))
            self.assertEqual(datetime.date.fromtimestamp(self.log(c, "at")[0]).isoformat(), self.day(3))

    def test_sheet_rows_with_one_time_between_them(self):
        t = datetime.datetime.combine(datetime.date.today() - datetime.timedelta(days=9), datetime.time(12))
        with db.session() as c:
            for cost in (100, 200, 300):
                self.form(t, "Fuel", cost, 11000 + cost)
            self.assertEqual(self.sync(c), (3, 0))
            self.sheet[0][3], self.sheet[2][3] = 110, 330
            self.assertEqual(self.sync(c), (0, 2))
            self.assertEqual(self.log(c, "cost"), [110, 200, 330])

    def test_a_form_answer_and_an_entry_not_sent_yet(self):
        with db.session() as c:
            garage.add_entry(c, {"date": self.day(1), "cats": ["Wash"], "cost": 20})
            self.form(datetime.datetime.combine(datetime.date.today() - datetime.timedelta(days=1), datetime.time(23, 59)), "Fuel", 500, 12000)
            self.assertEqual(self.sync(c), (1, 0))
            self.assertEqual(sorted(self.log(c, "cost")), [20, 500])


if __name__ == "__main__":
    unittest.main()
