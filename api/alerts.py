"""Vercel function: SF Bay Ferry advisories and cancelled sailings, as JSON.

GET /api/alerts returns the same document that tools/build_alerts.py writes.
The 511 token is read from the FIVE11_API_KEY environment variable and never
appears in a response. Vercel's CDN caches a good answer for three minutes, so
511 is asked at most about 40 times an hour (two requests per refresh) however
many riders are looking; the 511 limit is 60 an hour.
"""

import os
import sys
import time
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
import build_alerts  # noqa: E402
import build_schedule  # noqa: E402

CACHE_SECONDS = 180
AGENCY = "SB"

# The last good answer, kept while this instance stays warm. Together with the query-string
# rule below it stops a caller from making the function ask 511 more often than the cache
# period, which would otherwise let anyone exhaust the token's hourly quota.
_last = {"at": 0.0, "body": None}


def cached_document():
    now = time.time()
    if _last["body"] is None or now - _last["at"] >= CACHE_SECONDS:
        _last["body"], _last["at"] = build_document(), now
    return _last["body"]


def build_document():
    token = os.environ.get("FIVE11_API_KEY", "").strip()
    if not token:
        raise RuntimeError("the 511 token is not configured")
    excluded = {route.strip() for route in build_schedule.DEFAULT_EXCLUDED_ROUTES.split(",") if route.strip()}
    try:
        alerts = build_schedule.fetch("servicealerts", api_key=token, agency=AGENCY, format="json")
        trips = build_schedule.fetch("tripupdates", api_key=token, agency=AGENCY, format="json")
    except SystemExit as failure:
        # fetch() reports failures by exiting with a message that omits the URL and token.
        raise RuntimeError(str(failure.code))
    document = build_alerts.transform(build_alerts.parse_raw(alerts, secret=token), int(time.time()), excluded)
    document["cancellations"] = build_alerts.cancellations(build_alerts.parse_raw(trips, secret=token), excluded)
    return build_alerts.encode(document)


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        # Vercel's cache is keyed by the whole URL, so a query string would be a way round
        # it. The one address this serves has none; anything else is refused before 511 is asked.
        if self.path.split("#")[0] != "/api/alerts":
            return self.reply(404, '{"error":"not found"}\n', "public, max-age=0, s-maxage=3600")
        try:
            body, status = cached_document(), 200
            cache = f"public, max-age=0, s-maxage={CACHE_SECONDS}, stale-while-revalidate=120"
        except (RuntimeError, build_alerts.FeedError) as error:
            # Not cached, so the next request tries 511 again. Readers keep their last good copy.
            body, status, cache = '{"error":"%s"}\n' % str(error).replace('"', "'")[:200], 502, "no-store"
        self.reply(status, body, cache)

    do_HEAD = do_GET

    def reply(self, status, text, cache):
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_message(self, *arguments):
        pass  # request lines add nothing, and silence cannot leak anything
