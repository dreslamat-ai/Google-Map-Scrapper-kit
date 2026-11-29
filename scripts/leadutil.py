"""Small text helpers shared by the kit's scripts (Python standard library only).

- Language: Google Maps returns names/addresses in the language you ask for. `pick_lang`
  chooses Arabic automatically when the search itself is written in Arabic.
- CSV output: files are written as UTF-8 *with a BOM* so Excel shows Arabic (and any other
  non-Latin text) correctly, and scraped values that look like spreadsheet formulas are
  neutralised before they are written.
"""
import re
import sys

# UTF-8 with a byte-order mark: without the BOM, Excel opens CSVs in the legacy code page
# and Arabic names come out as mojibake.
CSV_ENCODING = "utf-8-sig"

_ARABIC_RE = re.compile(r"[؀-ۿݐ-ݿࢠ-ࣿ]")
_LANG_RE = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$")
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
# "+966 11 000 0000", "-97.7431", "(02) 555-0100": numbers and phone numbers are not formulas.
_PLAIN_NUMBER_RE = re.compile(r"^[+\-]?[\d\s().\-]+$")


def has_arabic(text):
    return bool(_ARABIC_RE.search(text or ""))


def pick_lang(explicit, texts):
    """Language code for the scrape job.

    `explicit` is a user choice (--lang / SCRAPER_LANG / request field); "auto", empty or an
    invalid value means: "ar" if any of `texts` contains Arabic letters, otherwise "en".
    """
    explicit = (explicit or "").strip()
    if explicit and explicit.lower() != "auto" and _LANG_RE.match(explicit):
        return explicit
    return "ar" if any(has_arabic(t) for t in texts) else "en"


def join_query(niche, location):
    """'dentists' + 'Austin, TX' -> 'dentists in Austin, TX'; Arabic input is joined with 'في'."""
    joiner = "في" if has_arabic(niche) or has_arabic(location) else "in"
    return f"{niche} {joiner} {location}"


def csv_safe(value):
    """Neutralise spreadsheet formulas in scraped text (CSV / formula injection).

    Excel, LibreOffice and Google Sheets run a cell that starts with = + - or @ as a formula,
    and business names on Google Maps are written by third parties. Such values get a leading
    apostrophe so they stay text. Plain numbers and phone numbers ("+20 100 ...") are left
    untouched so they can be used as they are.
    """
    s = "" if value is None else str(value)
    if s.startswith(_FORMULA_START) and not _PLAIN_NUMBER_RE.match(s):
        return "'" + s
    return s


def csv_safe_row(row):
    return {k: csv_safe(v) for k, v in row.items()}


def utf8_console():
    """Print UTF-8 regardless of the console code page (Windows defaults to a legacy one,
    which makes printing Arabic names — or this kit's own ▶ ✓ symbols — raise an error)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
