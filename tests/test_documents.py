"""Documents holds the papers and the JoyRide cards; the services on a card are counted from the Garage log.
Run:  python3 -m unittest tests.test_documents"""
import datetime
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import db        # noqa: E402
import garage    # noqa: E402


class Documents(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = db.DB_PATH
        db.DB_PATH = os.path.join(self.tmp.name, "t.db")
        db.init()

    def tearDown(self):
        db.DB_PATH = self.old
        self.tmp.cleanup()

    def test_joyride_services_come_from_the_log(self):
        with db.session() as c:
            for day, cat in (("2026-10-20", "JoyRide Card-Service"), ("2026-06-01", "JoyRide Card-Service"), ("2026-07-01", "Wash")):
                garage.add_entry(c, {"date": day, "cats": [cat], "cost": 10})
            self.assertEqual(garage.joyride_dates(c), ["2026-06-01", "2026-10-20"])

    def test_an_expiring_paper_still_reminds(self):
        """Papers are no longer shown in Garage, but the phone reminder must keep coming."""
        with db.session() as c:
            day = (datetime.date.today() + datetime.timedelta(days=7)).isoformat()
            garage.save_doc(c, {"kind": "Tax token", "title": "Tax token", "expiry": day})
            self.assertEqual(garage.reminder_check(c, force=True), 1)


if __name__ == "__main__":
    unittest.main()
