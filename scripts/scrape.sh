#!/usr/bin/env bash
# One-shot Google Maps scrape: create job -> poll -> download -> summarize.
# Usage:   ./scripts/scrape.sh "<keyword>" <lat> <lon> [depth]
# Example: ./scripts/scrape.sh "coffee shops in Austin TX" 30.2672 -97.7431 5
# Results language: Arabic when the keyword is written in Arabic, otherwise English.
#          Force one with SCRAPER_LANG, e.g.  SCRAPER_LANG=en ./scripts/scrape.sh "مطاعم في الرياض" 24.7136 46.6753
set -euo pipefail

BASE="${SCRAPER_BASE_URL:-http://localhost:8080}"
KEY="${SCRAPER_API_KEY:-}"
# Always non-empty: expanding an EMPTY array under 'set -u' aborts on bash < 4.4 (macOS ships 3.2).
AUTH=(-H "Accept: */*"); [ -n "$KEY" ] && AUTH+=(-H "X-API-Key: $KEY")

KEYWORD="${1:-}"; LAT="${2:-}"; LON="${3:-}"; DEPTH="${4:-5}"
if [ -z "$KEYWORD" ] || [ -z "$LAT" ] || [ -z "$LON" ]; then
  echo "Usage: $0 \"<keyword>\" <lat> <lon> [depth]" >&2
  echo "Example: $0 \"coffee shops in Austin TX\" 30.2672 -97.7431 5" >&2
  exit 1
fi

# lat/lon/depth go into the JSON body as-is, so they must be plain numbers.
NUM_RE='^-?[0-9]+([.][0-9]+)?$'; INT_RE='^[1-9][0-9]*$'
if ! [[ $LAT =~ $NUM_RE && $LON =~ $NUM_RE ]]; then
  echo "✗ lat/lon must be numbers, e.g. 30.2672 -97.7431 (got: '$LAT' '$LON')." >&2; exit 1
fi
if ! [[ $DEPTH =~ $INT_RE ]]; then
  echo "✗ depth must be a positive whole number (got: '$DEPTH')." >&2; exit 1
fi

# True when the text contains Arabic letters (U+0600–U+06FF). In UTF-8 those are exactly the
# characters whose first byte is 0xD8–0xDB, so a byte-wise match works on any bash and any OS.
has_arabic() {
  local LC_ALL=C
  case "$1" in *$'\xd8'*|*$'\xd9'*|*$'\xda'*|*$'\xdb'*) return 0 ;; esac
  return 1
}

# Language of the results: SCRAPER_LANG if set (same variable scrape.py and the dashboard read),
# otherwise "ar" for an Arabic keyword and "en" for anything else. It goes into the JSON body,
# so only a plain language code is accepted.
LANG_RE='^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$'
JOB_LANG="${SCRAPER_LANG:-auto}"
if [ "$JOB_LANG" = auto ]; then
  if has_arabic "$KEYWORD"; then JOB_LANG=ar; else JOB_LANG=en; fi
elif ! [[ $JOB_LANG =~ $LANG_RE ]]; then
  echo "✗ SCRAPER_LANG must be a language code such as ar or en (got: '$JOB_LANG')." >&2; exit 1
fi

# Escape the keyword for use inside a JSON string (quotes, backslashes, control characters).
json_escape() {
  local s=$1
  s=${s//\\/\\\\}
  s=${s//\"/\\\"}
  s=${s//$'\t'/\\t}
  s=${s//$'\n'/\\n}
  s=${s//$'\r'/\\r}
  printf '%s' "$s"
}

# Is the scraper up?
if ! curl -s -m 5 "${AUTH[@]}" "$BASE/api/v1/jobs" >/dev/null 2>&1; then
  echo "✗ Scraper not reachable at $BASE — run 'docker compose up -d' first." >&2
  exit 1
fi

echo "▶ Creating job: \"$KEYWORD\" @ $LAT,$LON depth=$DEPTH lang=$JOB_LANG (email extraction ON)"
# email:true → the scraper visits each business website to pull emails (the key lead field). A bit slower.
BODY=$(printf '{"name":"scrape-cli","keywords":["%s"],"lang":"%s","zoom":15,"lat":"%s","lon":"%s","fast_mode":false,"radius":10000,"depth":%s,"email":true,"max_time":600}' \
  "$(json_escape "$KEYWORD")" "$JOB_LANG" "$LAT" "$LON" "$DEPTH")
RESP=$(curl -s -X POST "$BASE/api/v1/jobs" "${AUTH[@]}" -H "Content-Type: application/json" -d "$BODY" || true)
ID=$(printf '%s' "$RESP" | grep -oE '[a-f0-9-]{36}' | head -1 || true)
[ -n "$ID" ] || { echo "✗ Failed to create job. Scraper said: ${RESP:0:200}" >&2; exit 1; }
echo "  job id: $ID"

# The job itself may run for max_time (600s); poll a little longer so a job that finishes
# right at its limit is still picked up instead of being reported as timed out.
echo "▶ Polling (up to ~12 min)…"
for i in $(seq 1 75); do
  # '|| true' keeps the script alive under 'set -euo pipefail' when grep finds no match yet
  S=$(curl -s "${AUTH[@]}" "$BASE/api/v1/jobs/$ID" | grep -oE '"Status":"[^"]*"' | head -1 | cut -d'"' -f4 || true)
  printf '\r  status: %-10s (attempt %d)' "${S:-?}" "$i"
  [ "$S" = ok ] && { echo; break; }
  [ "$S" = failed ] && { echo; echo "✗ Job failed." >&2; exit 1; }
  sleep 10
done
[ "$S" = ok ] || { echo; echo "✗ Timed out waiting for job." >&2; exit 1; }

# File name from the keyword: spaces and slashes become "_", only characters that are unsafe in
# file names are dropped — so non-Latin keywords (Arabic etc.) keep a readable, distinct name.
NAME="$(printf '%s' "$KEYWORD" | tr ' /' '__' | tr -d '\\:*?"<>|\n\r\t')"
[ -n "$NAME" ] || NAME="${ID:0:8}"
OUT="results-$NAME.csv"
RAW="$(mktemp)"
echo "▶ Downloading…"
curl -s "${AUTH[@]}" "$BASE/api/v1/jobs/$ID/download" -o "$RAW"

# Trim the raw 34-column dump down to money-useful LEAD fields only (drops geo coords, IDs, hours, images…).
if command -v python3 >/dev/null 2>&1; then
  python3 - "$RAW" "$OUT" <<'PY'
import csv, re, sys
for _s in (sys.stdout, sys.stderr):      # print UTF-8 whatever the console code page is
    try: _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError): pass
LEAD = ["title", "phone", "emails", "website", "category", "address", "review_rating", "review_count"]
def csv_safe(v):
    # Scraped text a spreadsheet would run as a formula gets a leading apostrophe;
    # plain numbers / phone numbers ("+20 100 …") are left as they are. Same rule as leadutil.py.
    s = "" if v is None else str(v)
    if s.startswith(("=", "+", "-", "@", "\t", "\r")) and not re.match(r"^[+\-]?[\d\s().\-]+$", s):
        return "'" + s
    return s
with open(sys.argv[1], newline='', encoding="utf-8-sig") as f:
    rows = list(csv.DictReader(f))
# utf-8-sig = UTF-8 with a BOM, so Excel shows Arabic (and other non-Latin) text correctly.
with open(sys.argv[2], "w", newline='', encoding="utf-8-sig") as f:
    w = csv.DictWriter(f, fieldnames=LEAD); w.writeheader()
    for r in rows:
        w.writerow({k: csv_safe(r.get(k, "")) for k in LEAD})
print(f"✓ Done — {len(rows)} leads saved to {sys.argv[2]}")
print("  (name, phone, email, website, category, address, rating, reviews)\n")
print("Preview (name | phone | email | website):")
for r in rows[:6]:
    print(f"  • {r.get('title','')} | {r.get('phone','')} | {r.get('emails','')} | {r.get('website','')}")
PY
  rm -f "$RAW"
else
  mv "$RAW" "$OUT"
  echo "✓ Done — raw CSV saved to $OUT (install python3 to auto-trim to lead fields only)"
fi
