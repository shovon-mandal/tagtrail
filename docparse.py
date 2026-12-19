"""
TagTrail - read the facts off a document PDF (Documents tab).

Knows the BRTA (Bangladesh Road Transport Authority) papers as they come from bsp.brta.gov.bd:
  e-Tax token certificate, e-Driving licence, e-Registration certificate.
Any other PDF with text gives at least the dates it finds. Scans / photos have no text: nothing is read.

parse(data) -> {"kind": ..., "number": ..., "issue": "YYYY-MM-DD", "expiry": ..., "details": {label: value}}
Only what was found is in the answer. Needs pypdf (pure Python); without it returns {}.
"""
import datetime
import io
import re
import subprocess
import sys

_MON = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}
_BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
_CHASSIS = re.compile(r"\b[A-HJ-NPR-Z0-9]{17}\b")
_REG_NO = re.compile(r"\b([A-Z][A-Z .]+?-[A-Z]{1,3}-\d{2}-\d{4})\b")


def _ensure_pypdf():
    try:
        import pypdf  # noqa: F401
        return True
    except ImportError:
        pass
    try:            # pure Python, small: installed on the board the first time it is needed
        subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-q", "pypdf"],
                       check=True, timeout=300)
        import pypdf  # noqa: F401
        return True
    except Exception:
        return False


def text_of(data, pages=3):
    if not _ensure_pypdf():
        return ""
    import pypdf
    try:
        r = pypdf.PdfReader(io.BytesIO(data))
        return "\n".join((p.extract_text() or "") for p in r.pages[:pages])
    except Exception:
        return ""


def _date(s):
    """26-JUL-2024, 27/07/2022, 2024-07-26 -> 2024-07-26"""
    s = (s or "").strip().translate(_BN_DIGITS)
    m = re.match(r"(\d{1,2})[-/ ]([A-Za-z]{3})[A-Za-z]*[-/ ,]+(\d{4})", s)
    try:
        if m:
            return datetime.date(int(m[3]), _MON[m[2].upper()], int(m[1])).isoformat()
        m = re.match(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", s)
        if m:
            return datetime.date(int(m[3]), int(m[2]), int(m[1])).isoformat()
        m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
        if m:
            return datetime.date(int(m[1]), int(m[2]), int(m[3])).isoformat()
    except (ValueError, KeyError):
        pass
    return None


def _after(text, label, upto=r"(?=\s{2,}|\n|$)"):
    """The value after 'Label :' on the same line (English labels)."""
    m = re.search(re.escape(label) + r"\s*:\s*(.+?)" + upto, text)
    return m.group(1).strip(" ,") if m else ""


_DATE_ANY = r"\d{1,2}-[A-Z]{3}-\d{4}"


def _licence(t):
    out = {"kind": "Driving licence", "details": {}}
    no = _after(t, "License No.", r"(?=\s|$)")
    if no:
        out["number"] = no
    for key, label in (("issue", "Issue Date"), ("expiry", "Expiry Date")):
        m = re.search(re.escape(label) + r"\s*:\s*(" + _DATE_ANY + ")", t)
        if m and _date(m[1]):
            out[key] = _date(m[1])
    d = out["details"]
    for label, name in (("Name", "Name"), ("License Classs", "Class"), ("License Type", "Type"),
                        ("Date Of Birth", "Date of birth"), ("Blood Group", "Blood group"),
                        ("Reference No.", "Reference no."), ("Licensing Authority", "Authority")):
        m = re.search(r"(?<![A-Za-z'])" + re.escape(label) + r"\s*:\s*([^\n:]+?)(?=\s+[A-Z][A-Za-z.' ]+\s*:|\s*[\u0980-\u09FF]|\n|$)", t)
        if m and m[1].strip():
            d[name] = m[1].strip(" ,")
    m = re.search(r"License Type\s*:\s*([A-Z-]+)", t)
    if m:
        d["Type"] = m[1]
    if d.get("Authority"):
        d["Authority"] = re.sub(r"License Type.*$", "", d["Authority"]).strip(" ,")
    return out


def _tax_token(t):
    out = {"kind": "Tax token", "details": {}}
    d = out["details"]
    m = re.search(r":\s*(\d{10,16})\b", t[t.find("-"):] if _REG_NO.search(t) else t)
    m = re.search(_REG_NO.pattern + r"[^\n]*?:\s*(\d{10,16})", t) or m
    if m:
        out["number"] = m.groups()[-1]
    r = _REG_NO.search(t)
    if r:
        d["Registration no."] = r[1].strip()
    dates = re.findall(_DATE_ANY, t)
    if len(dates) >= 2:
        out["issue"], out["expiry"] = _date(dates[0]), _date(dates[1])
    c = _CHASSIS.search(t)
    if c:
        d["Chassis no."] = c[0]
    m = re.search(r"\b(MOTOR CYCLE[^\n:]*?|[A-Z][A-Z ()]+?)\s+(\d{4})\s*\n", t)
    if m and "MOTOR" in m[1]:
        d["Vehicle"] = f"{m[1].strip()} {m[2]}"
    amounts = re.findall(r"\*\*([\d,]+)\*\*", t)
    if amounts:
        d["Total paid (Tk)"] = amounts[-1]
    m = re.search(r"\b(\d{2}/\d{2}/\d{4})\s*$", t, re.M)
    if m:
        d["Token issued"] = m[1]
    return out


def _registration(t):
    out = {"kind": "Registration", "details": {}}
    d = out["details"]
    lines = [l.strip() for l in t.splitlines() if l.strip()]
    first = lines[0] if lines else ""
    m = re.search(r"(\d{2}/\d{2}/\d{4})", first)
    if m:
        out["issue"] = _date(m[1])
    digits = re.search(r"([০-৯0-9]{2}-[০-৯0-9]{4})", first)
    if digits:
        out["number"] = digits[1].translate(_BN_DIGITS)          # the series letters are in Bangla: see the tax token
    c = _CHASSIS.search(t)
    if c:
        d["Chassis no."] = c[0]
        m = re.search(r"\b([A-Z0-9]{8,16})\s+" + c[0], t)
        if m:
            d["Engine no."] = m[1]
    m = re.search(r"Name:\s*([^\n]+)", t)
    if m:
        d["Owner"] = m[1].strip()
    m = re.search(r"^(\d{2,4})\s+(PETROL|OCTANE|DIESEL|CNG|ELECTRIC|HYBRID)\b", t, re.M)
    if m:
        d["CC"], d["Fuel"] = m[1], m[2].title()
    m = re.search(r"^(MOTOR CYCLE[^\n]*?)\s+([A-Z]+(?:/[A-Z]+)*)\s*$", t, re.M)
    if m:
        d["Vehicle"], d["Colour"] = m[1].strip(), m[2].title()
    m = re.search(r"^((?:19|20)\d{2})\s*$", t, re.M)
    if m:
        d["Year"] = m[1]
    return out


# every detail name the reader can fill: a newer PDF replaces these (other details were typed by hand)
KEYS = {"Name", "Class", "Type", "Date of birth", "Blood group", "Reference no.", "Authority",
        "Registration no.", "Chassis no.", "Engine no.", "Vehicle", "Total paid (Tk)", "Token issued",
        "Owner", "CC", "Fuel", "Colour", "Year"}


def parse(data):
    t = text_of(data)
    if not t.strip():
        return {}
    up = t.upper()
    if "DRIVING LICENSE" in up or "LICENSE NO." in up:
        out = _licence(t)
    elif "**" in t and re.search(_DATE_ANY, t) and _REG_NO.search(t):
        out = _tax_token(t)
    elif "NAME:" in up and _CHASSIS.search(t) and re.search(r"\d{2}/\d{2}/\d{4}", t):
        out = _registration(t)
    else:                       # something else: the first and last dates it shows
        found = [x for x in (_date(s) for s in re.findall(r"\d{1,2}[-/][A-Za-z0-9]{2,3}[-/]\d{4}", t)) if x]
        out = {}
        if found:
            out["issue"] = min(found)
            if max(found) > datetime.date.today().isoformat():
                out["expiry"] = max(found)
        return out
    out["details"] = {k: v for k, v in out["details"].items() if v}
    return {k: v for k, v in out.items() if v}


if __name__ == "__main__":          # python docparse.py file.pdf
    import json
    print(json.dumps(parse(open(sys.argv[1], "rb").read()), indent=2, ensure_ascii=False))
