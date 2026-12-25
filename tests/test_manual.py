"""The two user guides (docs/*.pdf): both there, clickable, sample data only, and served by the app."""
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from pypdf import PdfReader

import server

SAMPLE_IMEI = "350000000000017"


class Guides(unittest.TestCase):
    def test_served_by_the_app(self):
        app = server.app.test_client()
        for lang, name in server.MANUALS.items():
            with app.get(f"/api/manual/{lang}") as r:
                self.assertEqual((r.status_code, r.mimetype), (200, "application/pdf"))
                self.assertNotIn("attachment", r.headers.get("Content-Disposition", ""))
            with app.get(f"/api/manual/{lang}?download=1") as r:
                self.assertIn("attachment", r.headers["Content-Disposition"])
                self.assertIn(name, r.headers["Content-Disposition"])
        with app.get("/api/manual") as r:
            self.assertEqual(r.status_code, 200)
        self.assertEqual(app.get("/api/manual/xx").status_code, 404)

    def test_contents_to_page_and_back(self):
        parts = []
        for name in server.MANUALS.values():
            pdf = PdfReader(os.path.join(ROOT, "docs", name))
            number = {p.indirect_reference.idnum: n for n, p in enumerate(pdf.pages, 1)}
            targets = {k: number[d.raw_get("/Page").idnum] for k, d in pdf.named_destinations.items()}
            links = []
            for page in pdf.pages:
                found = [a.get_object() for a in page.get("/Annots") or []]
                links.append([targets[str(a.get("/Dest") or a["/A"]["/D"])] for a in found])
            for n, to in enumerate(links, 1):
                if n != 2:
                    self.assertIn(2, to, f"{name} page {n} has no link back to the contents")
            self.assertGreater(len(links[1]), 40)
            self.assertEqual(links[1], sorted(links[1]))
            parts.append(len(links[1]))
        self.assertEqual(parts[0], parts[1], "the Bangla and the English guide have different parts")

    def test_only_the_sample_tracker(self):
        for name in server.MANUALS.values():
            text = " ".join(p.extract_text() for p in PdfReader(os.path.join(ROOT, "docs", name)).pages)
            self.assertLessEqual(set(re.findall(r"\b\d{15}\b", text)), {SAMPLE_IMEI})


if __name__ == "__main__":
    unittest.main()
