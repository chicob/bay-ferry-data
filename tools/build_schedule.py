#!/usr/bin/env python3
"""Build the compact schedule JSON that Bay Ferry Rider bundles.

Downloads the San Francisco Bay Ferry static GTFS feed from 511 SF Bay open
data (or reads a local GTFS zip or folder) and writes one JSON file.

    python3 tools/build_schedule.py                      # download from 511
    python3 tools/build_schedule.py --gtfs feed.zip      # use a local feed
    python3 tools/build_schedule.py --gtfs tools/fixtures/gtfs --source fixture

The 511 token is read from the FIVE11_API_KEY environment variable or from an
untracked `.env` file in the repository root (`FIVE11_API_KEY=...`). It is
used only here and is never written to the output.

Output shape (times are minutes after "noon minus 12 hours" on the service
day, as in GTFS, so they can exceed 1440):

    {
      "version": 1,
      "source": "511",
      "generated": "2026-12-29T23:10:00Z",
      "timezone": "America/Los_Angeles",
      "validFrom": "2026-12-01", "validTo": "2027-03-31",
      "terminals": [{"id": "...", "name": "...", "lat": 0.0, "lon": 0.0}],
      "routes": {"A>B": ["GTFS route id"]},
      "trips": ["GTFS trip id", ...],
      "dayTypes": [{"A>B": [[departure, arrival, "gate" or null, index into trips]]}],
      "dates": {"2026-12-29": 0}
    }

`dates` maps each service date to an index in `dayTypes`. Dates with no
service are absent. Python standard library only.
"""

import argparse
import csv
import datetime as dt
import io
import json
import os
import sys
import urllib.parse
import urllib.request
import zipfile
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = REPO_ROOT / "FerryCore/Sources/FerryCore/Resources/schedule.json"
# HTTPS, although 511's documentation shows http: the token is part of the URL, so over
# plain HTTP anyone on the network path could read it.
API_BASE = "https://api.511.org/transit"
OPERATOR_NAME_HINT = "bay ferry"
PAIR_SEPARATOR = ">"
# OAS is the Oakland Alameda Water Shuttle: a short estuary hop, not a bay crossing.
# Its Oakland dock is 200 m from the ferry terminal, so including it would make
# "nearest dock" pick the wrong one for riders at Jack London Square.
DEFAULT_EXCLUDED_ROUTES = "OAS"


# ---------------------------------------------------------------- 511 access

def read_token():
    token = os.environ.get("FIVE11_API_KEY")
    if token:
        return token.strip()
    env_file = REPO_ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key.strip() == "FIVE11_API_KEY":
                return value.strip().strip("\"'")
    sys.exit(
        "No 511 token found. Put FIVE11_API_KEY=your_token in "
        f"{env_file} (untracked) or set it in the environment.\n"
        "Request a token at https://511.org/open-data/token"
    )


def fetch(path, **params):
    url = f"{API_BASE}/{path}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(url, headers={"User-Agent": "gtfs-schedule-builder"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        # Do not echo the URL: it contains the token.
        sys.exit(f"511 request for '{path}' failed: HTTP {error.code} {error.reason}")
    except urllib.error.URLError as error:
        sys.exit(f"511 request for '{path}' failed: {error.reason}")


def find_operator_id(token):
    raw = fetch("gtfsoperators", api_key=token).decode("utf-8-sig")
    try:
        operators = json.loads(raw)
    except json.JSONDecodeError:
        sys.exit("Could not parse the 511 operator list as JSON. First 200 characters:\n" + raw[:200])
    matches = [
        op for op in operators
        if OPERATOR_NAME_HINT in str(op.get("Name", "")).lower()
    ]
    if len(matches) != 1:
        names = ", ".join(f"{op.get('Id')}={op.get('Name')}" for op in operators)
        sys.exit(
            f"Expected one operator matching '{OPERATOR_NAME_HINT}', found {len(matches)}. "
            f"Pass --operator-id. Operators: {names}"
        )
    operator = matches[0]
    print(f"Operator: {operator.get('Name')} (id {operator.get('Id')}, "
          f"last generated {operator.get('LastGenerated', 'unknown')})")
    return operator["Id"]


# ------------------------------------------------------------- GTFS reading

class Feed:
    """Reads GTFS tables from a zip (bytes or path) or an unpacked folder."""

    def __init__(self, source):
        self.folder = None
        self.zip = None
        if isinstance(source, bytes):
            self.zip = zipfile.ZipFile(io.BytesIO(source))
        elif Path(source).is_dir():
            self.folder = Path(source)
        else:
            self.zip = zipfile.ZipFile(source)

    def table(self, name, required=True):
        text = None
        if self.folder is not None:
            path = self.folder / name
            if path.exists():
                text = path.read_text(encoding="utf-8-sig")
        else:
            # Some feeds nest files in a folder inside the zip.
            for member in self.zip.namelist():
                if member == name or member.endswith("/" + name):
                    text = self.zip.read(member).decode("utf-8-sig")
                    break
        if text is None:
            if required:
                sys.exit(f"GTFS feed has no {name}")
            return []
        rows = []
        for row in csv.DictReader(io.StringIO(text)):
            rows.append({(k or "").strip(): (v or "").strip() for k, v in row.items()})
        return rows


def parse_date(value):
    return dt.date(int(value[0:4]), int(value[4:6]), int(value[6:8]))


def parse_minutes(value):
    """'HH:MM:SS' (hours may exceed 23) to whole minutes, or None if blank."""
    if not value:
        return None
    hours, minutes, _seconds = (value.split(":") + ["0", "0"])[:3]
    return int(hours) * 60 + int(minutes)


WEEKDAY_COLUMNS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def service_dates(feed):
    """service_id -> set of dates, with calendar_dates exceptions applied."""
    dates = defaultdict(set)
    for row in feed.table("calendar.txt", required=False):
        start, end = parse_date(row["start_date"]), parse_date(row["end_date"])
        day = start
        while day <= end:
            if row.get(WEEKDAY_COLUMNS[day.weekday()]) == "1":
                dates[row["service_id"]].add(day)
            day += dt.timedelta(days=1)
    for row in feed.table("calendar_dates.txt", required=False):
        day = parse_date(row["date"])
        if row["exception_type"] == "1":
            dates[row["service_id"]].add(day)
        elif row["exception_type"] == "2":
            dates[row["service_id"]].discard(day)
    return dates


def build(feed, source_label, exclude_routes=()):
    stops = {row["stop_id"]: row for row in feed.table("stops.txt")}

    def terminal_id(stop_id):
        return stops[stop_id].get("parent_station") or stop_id

    def gate(stop_id):
        stop = stops[stop_id]
        return stop.get("platform_code") if stop.get("parent_station") else ""

    trips = {
        row["trip_id"]: row for row in feed.table("trips.txt")
        if row.get("route_id") not in exclude_routes
    }

    calls_by_trip = defaultdict(list)
    for row in feed.table("stop_times.txt"):
        if row["trip_id"] in trips:
            calls_by_trip[row["trip_id"]].append(row)

    # service_id -> pair key -> set of (departure, arrival, gate)
    by_service = defaultdict(lambda: defaultdict(set))
    used_terminals = set()
    pair_routes = defaultdict(set)
    for trip_id, calls in calls_by_trip.items():
        calls.sort(key=lambda call: int(call["stop_sequence"]))
        service_id = trips[trip_id]["service_id"]
        route_id = trips[trip_id].get("route_id", "")
        for i, origin in enumerate(calls):
            departure = parse_minutes(origin.get("departure_time") or origin.get("arrival_time"))
            if departure is None or origin.get("pickup_type") == "1":
                continue
            for destination in calls[i + 1:]:
                arrival = parse_minutes(destination.get("arrival_time") or destination.get("departure_time"))
                if arrival is None or destination.get("drop_off_type") == "1":
                    continue
                a, b = terminal_id(origin["stop_id"]), terminal_id(destination["stop_id"])
                if a == b:
                    continue
                used_terminals.update((a, b))
                if route_id:
                    pair_routes[a + PAIR_SEPARATOR + b].add(route_id)
                by_service[service_id][a + PAIR_SEPARATOR + b].add(
                    (departure, arrival, gate(origin["stop_id"]), trip_id)
                )

    # Group dates by the set of services running that day: one "day type" each.
    services_by_date = defaultdict(set)
    for service_id, days in service_dates(feed).items():
        if service_id in by_service:
            for day in days:
                services_by_date[day].add(service_id)

    # Trip ids are long and repeat across terminal pairs, so entries point into one table.
    trip_ids = sorted({entry[3] for pairs in by_service.values() for entries in pairs.values() for entry in entries})
    trip_index = {trip_id: index for index, trip_id in enumerate(trip_ids)}

    day_types, day_type_index, dates = [], {}, {}
    for day in sorted(services_by_date):
        key = frozenset(services_by_date[day])
        if key not in day_type_index:
            pairs = defaultdict(set)
            for service_id in key:
                for pair, entries in by_service[service_id].items():
                    pairs[pair] |= entries
            day_type_index[key] = len(day_types)
            day_types.append({
                pair: [[d, a, g or None, trip_index[t]] for d, a, g, t in sorted(pairs[pair])]
                for pair in sorted(pairs)
            })
        dates[day.isoformat()] = day_type_index[key]

    if not dates:
        sys.exit("The feed has no service dates with trips.")

    feed_info = feed.table("feed_info.txt", required=False)
    info = feed_info[0] if feed_info else {}
    valid_from = parse_date(info["feed_start_date"]) if info.get("feed_start_date") else min(services_by_date)
    valid_to = parse_date(info["feed_end_date"]) if info.get("feed_end_date") else max(services_by_date)

    agencies = feed.table("agency.txt", required=False)
    timezone = agencies[0].get("agency_timezone") if agencies else ""

    terminals = []
    for stop_id in sorted(used_terminals, key=lambda s: stops[s]["stop_name"]):
        stop = stops[stop_id]
        terminals.append({
            "id": stop_id,
            "name": stop["stop_name"],
            "lat": round(float(stop["stop_lat"]), 6),
            "lon": round(float(stop["stop_lon"]), 6),
        })

    return {
        "version": 1,
        "source": source_label,
        "generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "timezone": timezone or "America/Los_Angeles",
        "validFrom": valid_from.isoformat(),
        "validTo": valid_to.isoformat(),
        "terminals": terminals,
        "routes": {pair: sorted(ids) for pair, ids in sorted(pair_routes.items())},
        "trips": trip_ids,
        "dayTypes": day_types,
        "dates": dates,
    }


def summarise(schedule):
    names = {t["id"]: t["name"] for t in schedule["terminals"]}
    print(f"Valid {schedule['validFrom']} to {schedule['validTo']}, "
          f"{len(schedule['dates'])} service dates, {len(schedule['dayTypes'])} day types, "
          f"{len(schedule['terminals'])} terminals")
    for terminal in schedule["terminals"]:
        print(f"  {terminal['id']:>12}  {terminal['name']}")
    today = dt.date.today().isoformat()
    if today in schedule["dates"]:
        print(f"Departures today ({today}):")
        for pair, entries in schedule["dayTypes"][schedule["dates"][today]].items():
            a, b = pair.split(PAIR_SEPARATOR)
            times = " ".join(f"{e[0] // 60}:{e[0] % 60:02d}" for e in entries)
            print(f"  {names[a]} -> {names[b]}: {times}")
    else:
        print(f"No service listed for today ({today}).")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--gtfs", help="local GTFS zip or folder; skips the download")
    parser.add_argument("--operator-id", help="511 operator id; looked up by name if omitted")
    parser.add_argument("--source", help="label stored in the output (default: 511, or local with --gtfs)")
    parser.add_argument("--exclude-routes", default=DEFAULT_EXCLUDED_ROUTES,
                        help="comma-separated GTFS route ids to leave out (default: %(default)s; pass '' to keep all)")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="output JSON path")
    args = parser.parse_args()

    if args.gtfs:
        feed, label = Feed(args.gtfs), args.source or "local"
    else:
        token = read_token()
        operator_id = args.operator_id or find_operator_id(token)
        feed, label = Feed(fetch("datafeeds", api_key=token, operator_id=operator_id)), args.source or "511"

    excluded = {r.strip() for r in args.exclude_routes.split(",") if r.strip()}
    schedule = build(feed, label, excluded)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(schedule, separators=(",", ":"), ensure_ascii=False) + "\n")
    summarise(schedule)
    print(f"Wrote {out} ({out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
