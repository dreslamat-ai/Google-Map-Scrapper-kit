#!/usr/bin/env python3
import http.server
import socketserver
import json
import urllib.request
import urllib.parse
import urllib.error
import math
import os
import sys
import csv
import io
import re

from leadutil import join_query, pick_lang

PORT = 3000
BASE = os.environ.get("SCRAPER_BASE_URL", "http://localhost:8080")
KEY = os.environ.get("SCRAPER_API_KEY", "")
UA = "google-maps-scraper-kit/1.0 (+https://github.com/dreslamat-ai/Google-Map-Scrapper-kit)"

# Store lat/lon search cache
GEO_CACHE = {}

def req(method, path, body=None, timeout=30):
    headers = {"Content-Type": "application/json", "User-Agent": UA}
    if KEY:
        headers["X-API-Key"] = KEY
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        return resp.status, resp.read()

def geocode(place):
    if place in GEO_CACHE:
        return GEO_CACHE[place]
    q = urllib.parse.urlencode({"format": "json", "limit": 1, "q": place})
    url = f"https://nominatim.openstreetmap.org/search?{q}"
    r = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            hits = json.loads(resp.read())
        if hits:
            res = (str(hits[0]["lat"]), str(hits[0]["lon"]))
            GEO_CACHE[place] = res
            return res
    except Exception as e:
        print(f"Geocoding failed for {place}: {e}", file=sys.stderr)
    return None

# This dashboard is a local, single-user tool, so only its own page may talk to it:
#  - the Host header must be this server on localhost (stops DNS-rebinding attacks);
#  - if the browser sends Origin / Sec-Fetch-Site, the request must come from this page
#    (stops other websites from starting scrape jobs or reading results).
# No CORS headers are sent, and nothing but the routes below is served (no static files).
ALLOWED_HOSTS = {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}
ALLOWED_ORIGINS = {f"http://{h}" for h in ALLOWED_HOSTS}
MAX_BODY_BYTES = 16 * 1024
MAX_LIMIT = 500


def clamp_limit(value, default=50):
    try:
        return max(1, min(MAX_LIMIT, int(value)))
    except (TypeError, ValueError):
        return default


class ScraperHandler(http.server.BaseHTTPRequestHandler):
    def end_headers(self):
        self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0')
        self.send_header('X-Content-Type-Options', 'nosniff')
        super().end_headers()

    def send_json(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def host_allowed(self):
        host = (self.headers.get("Host") or "").strip().lower()
        return host in ALLOWED_HOSTS

    def request_allowed(self):
        """Full check for the /api/ routes (the page itself only needs host_allowed)."""
        if not self.host_allowed():
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin.strip().lower() not in ALLOWED_ORIGINS:
            return False
        fetch_site = self.headers.get("Sec-Fetch-Site")
        if fetch_site is not None and fetch_site.strip().lower() not in ("same-origin", "none"):
            return False
        return True

    def do_GET(self):
        # The page may be opened from anywhere (bookmark, link in the README); the API may not.
        is_api = self.path.startswith("/api/")
        if not (self.request_allowed() if is_api else self.host_allowed()):
            self.send_json(403, {"error": "Forbidden: open the dashboard at http://localhost:%d" % PORT})
            return

        # Serve the HTML frontend
        if self.path == "/" or self.path == "/index.html":
            try:
                html_path = os.path.join(os.path.dirname(__file__), "gui.html")
                with open(html_path, "r", encoding="utf-8") as f:
                    content = f.read()
                self.send_response(200)
                self.send_header("Content-type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(content.encode("utf-8"))
            except Exception as e:
                self.send_response(500)
                self.end_headers()
                self.wfile.write(f"Error loading UI: {e}".encode())
            return

        # Health endpoint for the connection badge: is the scraper container answering?
        # Short timeout, because this server handles one request at a time.
        if self.path.split("?", 1)[0] == "/api/health":
            try:
                req("GET", "/api/v1/jobs", timeout=3)
                self.send_json(200, {"scraper": "up"})
            except Exception as e:
                self.send_json(200, {"scraper": "down", "error": str(e)})
            return

        # Status check endpoint: /api/status/<job_id>?limit=50
        if self.path.startswith("/api/status/"):
            parsed = urllib.parse.urlparse(self.path)
            query = urllib.parse.parse_qs(parsed.query)
            limit = clamp_limit(query.get("limit", [50])[0])

            # Extract job_id
            match = re.search(r"^/api/status/([a-zA-Z0-9\-]+)", parsed.path)
            if not match:
                self.send_response(400)
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Missing job ID"}).encode())
                return
            
            job_id = match.group(1)

            try:
                # Check status from container
                _, raw = req("GET", f"/api/v1/jobs/{job_id}")
                job_data = json.loads(raw)
                status = job_data.get("Status")

                response = {"status": status}

                if status == "ok":
                    # Get results
                    _, raw_csv = req("GET", f"/api/v1/jobs/{job_id}/download")
                    # Parse CSV
                    f = io.StringIO(raw_csv.decode("utf-8", "replace"))
                    rows = list(csv.DictReader(f))
                    
                    # Keep core lead fields
                    lead_fields = ["title", "phone", "emails", "website", "category", "address", "review_rating", "review_count"]
                    results = []
                    for r in rows:
                        results.append({k: r.get(k, "") for k in lead_fields})
                    
                    # Slice to requested limit
                    response["results"] = results[:limit]
                    response["total_scraped"] = len(rows)

                self.send_response(200)
                self.send_header("Content-type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(response).encode())
            except Exception as e:
                self.send_response(500)
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode())
            return

        # Nothing else is served. (This used to fall back to static file serving of the
        # current folder, which exposed .env, result files and .git to the browser.)
        self.send_json(404, {"error": "Not found"})

    def do_POST(self):
        if not self.request_allowed():
            self.send_json(403, {"error": "Forbidden: open the dashboard at http://localhost:%d" % PORT})
            return

        if self.path == "/api/scrape":
            # JSON only: a cross-site HTML form cannot send this content type.
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                self.send_json(415, {"error": "Content-Type must be application/json"})
                return
            try:
                content_length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                content_length = 0
            if not 0 < content_length <= MAX_BODY_BYTES:
                self.send_json(400, {"error": "Missing or oversized request body"})
                return
            post_data = self.rfile.read(content_length)
            
            try:
                data = json.loads(post_data.decode("utf-8"))
                niche = data.get("niche", "").strip()
                location = data.get("location", "").strip()
                try:
                    limit = max(1, min(500, int(data.get("limit") or 50)))
                except (TypeError, ValueError):
                    limit = 50

                extract_emails = bool(data.get("extract_emails", True))
                # "No emails" is email=False, NOT fast_mode. Upstream fast mode is a beta that
                # returns at most ~21 results per query with reduced fields, so tying it to the
                # emails checkbox silently capped every no-email scrape at ~21 leads.
                fast_mode = False

                if not niche or not location:
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "Business niche and Location are required"}).encode())
                    return

                # Geocode
                coords = geocode(location)
                if not coords:
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": f"Could not geocode location: '{location}'"}).encode())
                    return

                lat, lon = coords
                
                # Estimate depth based on lead limit (20 leads per depth scroll page)
                # Cap it between depth 2 and depth 15
                depth = max(2, min(15, math.ceil(limit / 20) + 1))

                # Create container job
                body = {
                    "name": "gui-scrape",
                    "keywords": [join_query(niche, location)],
                    # Arabic search -> Arabic results; override with SCRAPER_LANG=ar|en|...
                    "lang": pick_lang(os.environ.get("SCRAPER_LANG"), [niche, location]),
                    "zoom": 15,
                    "lat": lat,
                    "lon": lon,
                    "fast_mode": fast_mode,
                    "radius": 10000,
                    "depth": depth,
                    "email": extract_emails,  # Enable email extraction if requested
                    "max_time": 3600 if extract_emails else 600  # 1 hour max limit if extracting emails
                }

                # Submit to scraper container
                _, raw = req("POST", "/api/v1/jobs", body)
                job_id = json.loads(raw).get("id")

                self.send_response(200)
                self.send_header("Content-type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"job_id": job_id, "status": "working"}).encode())

            except Exception as e:
                self.send_response(500)
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode())
            return

        self.send_json(404, {"error": "Not found"})

def run():
    # Make sure we use UTF-8 output encoding
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')

    handler = ScraperHandler
    # Bind to localhost only
    with socketserver.TCPServer(("127.0.0.1", PORT), handler) as httpd:
        print(f"🚀 Google Maps Scraper Dashboard running at: http://localhost:{PORT}")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nShutting down dashboard server.")

if __name__ == "__main__":
    run()
