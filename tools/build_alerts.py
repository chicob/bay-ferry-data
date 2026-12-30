#!/usr/bin/env python3
"""Build the small advisories JSON that Bay Ferry Rider reads.

Fetches the GTFS-Realtime Service Alerts for San Francisco Bay Ferry from 511
SF Bay open data (or reads a saved raw response) and writes one trimmed file.

    python3 tools/build_alerts.py                          # fetch from 511
    python3 tools/build_alerts.py --input raw.json         # use a saved response
    python3 tools/build_alerts.py --input tools/fixtures/alerts-raw.json \\
        --now 1798593000 --out /tmp/alerts.json

The 511 token is read by build_schedule.read_token() (FIVE11_API_KEY in the
environment or the untracked `.env`). It is never written to the output and
never printed.

Output shape (times are Unix seconds; see FerryCore/Sources/FerryCore/Advisory.swift):

    {"version": 1, "generated": 1798592337,
     "alerts": [{"id": "...", "header": "...", "description": "... or null",
                 "routes": ["OA"], "stops": ["7209"], "start": 1798586506, "end": null,
                 "effect": "NO_SERVICE"}],
     "cancellations": [{"trip": "<GTFS trip id>", "date": "20261229", "route": "OA"}]}

`routes` is empty for a system-wide advisory. `stops` lists any stop ids the
operator named (a terminal, or one of its gates); an advisory with stops but
no routes is about those terminals, not the whole system. Alerts whose active periods have
all ended are left out, as are alerts that are only about excluded routes.
On any fetch or parse failure the script exits non-zero and leaves the
existing output file untouched. Python standard library only.
"""

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_schedule  # noqa: E402  (shared 511 token handling and fetch)

REPO_ROOT = build_schedule.REPO_ROOT
DEFAULT_OUT = REPO_ROOT / "public/alerts.json"
DEFAULT_AGENCY = "SB"
DEFAULT_EXCLUDED_ROUTES = build_schedule.DEFAULT_EXCLUDED_ROUTES
SUMMARY_WIDTH = 72

# gtfs-realtime.proto, message Alert, enum Effect.
EFFECTS = {
    1: "NO_SERVICE",
    2: "REDUCED_SERVICE",
    3: "SIGNIFICANT_DELAYS",
    4: "DETOUR",
    5: "ADDITIONAL_SERVICE",
    6: "MODIFIED_SERVICE",
    7: "OTHER_EFFECT",
    8: "UNKNOWN_EFFECT",
    9: "STOP_MOVED",
    10: "NO_EFFECT",
    11: "ACCESSIBILITY_ISSUE",
}


class FeedError(Exception):
    """The raw response is not a usable service alerts feed."""


# ------------------------------------------------------------ raw accessors

def get(mapping, name):
    """Value for a key, ignoring case: 511 mixes 'HeaderText' and 'effect'."""
    if not isinstance(mapping, dict):
        return None
    if name in mapping:
        return mapping[name]
    wanted = name.lower()
    for key, value in mapping.items():
        if isinstance(key, str) and key.lower() == wanted:
            return value
    return None


def as_list(value):
    return value if isinstance(value, list) else []


def text_id(value):
    """A route, stop or trip id as a trimmed string, or '' if absent."""
    if value is None or isinstance(value, (dict, list, bool)):
        return ""
    return str(value).strip()


def timestamp(value):
    """A period bound as int Unix seconds; 0, missing or unreadable is None."""
    if isinstance(value, bool):
        return None
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        return None
    return seconds if seconds > 0 else None


def translated(value):
    """The English text of a TranslatedString, else the first non-empty one."""
    if isinstance(value, str):
        return value.strip()
    first = ""
    for translation in as_list(get(value, "Translations")):
        text = get(translation, "Text")
        if not isinstance(text, str) or not text.strip():
            continue
        language = get(translation, "Language")
        language = language.strip().lower() if isinstance(language, str) else ""
        if language == "en" or language.startswith("en-") or language.startswith("en_"):
            return text.strip()
        first = first or text.strip()
    return first


def effect_name(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        name = value.strip().upper()
        if name in EFFECTS.values():
            return name
        if not name.isdigit():
            return None
        value = int(name)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return EFFECTS.get(value) if isinstance(value, int) else None


# ------------------------------------------------------------ transformation

def choose_period(periods, now):
    """(keep, start, end) for an alert's active periods.

    No periods means "always". Otherwise the period containing `now` wins,
    else the next upcoming one; if every period has ended, keep is False.
    """
    bounds = []
    for period in as_list(periods):
        if isinstance(period, dict):
            bounds.append((timestamp(get(period, "Start")), timestamp(get(period, "End"))))
    if not bounds:
        return True, None, None
    # The app treats an advisory as active up to and including `end`.
    open_periods = [(start, end) for start, end in bounds if end is None or end >= now]
    if not open_periods:
        return False, None, None
    # Earliest start first: a period containing `now` sorts before any future one.
    start, end = min(open_periods, key=lambda p: (p[0] or 0, p[1] if p[1] is not None else float("inf")))
    return True, start, end


def informed_routes(entities):
    """(routes, system_wide) for an alert's informed entities.

    An entity with no route, stop or trip is the whole agency. An entity that
    names only a stop or a trip without a route cannot be tied to a route.
    """
    routes, stops, system_wide, unroutable = set(), set(), False, False
    for entity in as_list(entities):
        if not isinstance(entity, dict):
            continue
        trip = get(entity, "Trip")
        route = text_id(get(entity, "RouteId")) or text_id(get(trip, "RouteId"))
        stop = text_id(get(entity, "StopId"))
        has_trip = bool(text_id(get(trip, "TripId")))
        if stop:
            stops.add(stop)
        if route:
            routes.add(route)
        elif stop or has_trip:
            unroutable = True
        else:
            system_wide = True
    return routes, stops, system_wide, unroutable


def transform(raw, now, exclude_routes=()):
    """The published document for a parsed raw 511 response, without `generated`'s clock."""
    if not isinstance(raw, dict):
        raise FeedError("the response is not a JSON object")
    entities = get(raw, "Entities")
    if entities is None and get(raw, "Header") is None:
        raise FeedError("the response has neither 'Header' nor 'Entities'")
    if entities is not None and not isinstance(entities, list):
        raise FeedError("'Entities' is not a list")

    excluded = set(exclude_routes)
    alerts, seen = [], set()
    for entity in entities or []:
        alert = get(entity, "Alert")
        if not isinstance(alert, dict):
            continue  # a trip update or vehicle position, or a malformed entity
        header = translated(get(alert, "HeaderText"))
        if not header:
            continue
        keep, start, end = choose_period(get(alert, "ActivePeriods"), now)
        if not keep:
            continue
        routes, stops, system_wide, unroutable = informed_routes(get(alert, "InformedEntities"))
        if system_wide or not routes:
            # Agency-wide, or only stops/trips we cannot map to a route: showing
            # a terminal notice to everyone is safer than hiding it.
            listed = []
        elif routes <= excluded and not unroutable:
            continue
        else:
            listed = sorted(routes)

        description = translated(get(alert, "DescriptionText"))
        if not any(character.isalnum() for character in description):
            description = None

        identifier = text_id(get(entity, "Id"))
        if not identifier:
            digest = hashlib.sha1(f"{header}|{start}|{end}".encode("utf-8")).hexdigest()
            identifier = "noid_" + digest[:16]
        if identifier in seen:
            continue
        seen.add(identifier)

        alerts.append({
            "id": identifier,
            "header": header,
            "description": description,
            "routes": listed,
            "stops": sorted(stops),
            "start": start,
            "end": end,
            "effect": effect_name(get(alert, "Effect")),
        })

    alerts.sort(key=lambda a: (a["start"] or 0, a["id"]))
    return {"version": 1, "generated": int(now), "alerts": alerts}


CANCELED = 3  # GTFS-Realtime TripDescriptor.ScheduleRelationship


def cancellations(raw, exclude_routes=()):
    """Cancelled sailings from a parsed 511 trip updates response.

    Each is {"trip": GTFS trip id, "date": "YYYYMMDD" service day, "route": id}.
    The app matches trip and date against the bundled schedule, so a cancelled
    sailing is never offered as the next ferry.
    """
    if not isinstance(raw, dict):
        raise FeedError("the trip updates response is not a JSON object")
    entities = get(raw, "Entities")
    if entities is None and get(raw, "Header") is None:
        raise FeedError("the trip updates response has neither 'Header' nor 'Entities'")
    excluded, found = set(exclude_routes), set()
    for entity in as_list(entities):
        trip = get(get(entity, "TripUpdate"), "Trip") if isinstance(entity, dict) else None
        if not isinstance(trip, dict):
            continue
        relationship = get(trip, "schedule_relationship")
        if relationship is None:
            relationship = get(trip, "ScheduleRelationship")
        if relationship not in (CANCELED, "CANCELED"):
            continue
        trip_id, date = text_id(get(trip, "TripId")), text_id(get(trip, "StartDate"))
        route = text_id(get(trip, "RouteId"))
        if not trip_id or len(date) != 8 or not date.isdigit() or route in excluded:
            continue
        found.add((date, trip_id, route))
    return [{"trip": trip, "date": date, "route": route} for date, trip, route in sorted(found)]


def parse_raw(data, secret=None):
    """Parsed JSON from raw response bytes (which may start with a UTF-8 BOM)."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise FeedError(f"the response is not UTF-8 ({error.reason})")
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        snippet = " ".join(text[:200].split())
        if secret:
            snippet = snippet.replace(secret, "[token]")
        raise FeedError(f"the response is not JSON ({error.msg} at character {error.pos}). "
                        f"It starts: {snippet!r}")


# -------------------------------------------------------------------- output

def encode(document):
    return json.dumps(document, separators=(",", ":"), ensure_ascii=False) + "\n"


def write_atomically(path, text):
    """Write via a temporary file and rename, so readers never see half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise


def previous_alerts(path):
    """The `alerts` array of an existing output file, or None if unreadable."""
    try:
        return json.loads(path.read_text(encoding="utf-8-sig")).get("alerts")
    except (OSError, ValueError, AttributeError):
        return None


def truncate(text, width=SUMMARY_WIDTH):
    text = " ".join(text.split())
    return text if len(text) <= width else text[:width - 3].rstrip() + "..."


def summarise(document):
    alerts = document["alerts"]
    print(f"{len(alerts)} advisor{'y' if len(alerts) == 1 else 'ies'} (generated {document['generated']})")
    cancelled = document.get("cancellations", [])
    print(f"{len(cancelled)} cancelled sailing{'' if len(cancelled) == 1 else 's'}"
          + (": " + ", ".join(f"{c['route']} {c['trip'].rsplit('_', 3)[-3] if c['trip'].count('_') >= 3 else c['trip']}" for c in cancelled[:8]) if cancelled else ""))
    for alert in alerts:
        where = ",".join(alert["routes"]) or "all"
        print(f"  [{where}] {alert['effect'] or '-'}: {truncate(alert['header'])}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--input", help="saved raw 511 service alerts JSON; skips the fetch")
    parser.add_argument("--trips-input", help="saved raw 511 trip updates JSON, used with --input; "
                                              "without it --input produces no cancellations")
    parser.add_argument("--agency", default=DEFAULT_AGENCY, help="511 agency id (default: %(default)s)")
    parser.add_argument("--exclude-routes", default=DEFAULT_EXCLUDED_ROUTES,
                        help="comma-separated GTFS route ids; alerts only about these are left out "
                             "(default: %(default)s; pass '' to keep all)")
    parser.add_argument("--now", type=int, help="Unix seconds to use as the current time (for tests)")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="output JSON path (default: %(default)s)")
    parser.add_argument("--keep-if-unchanged", action="store_true",
                        help="compare with the existing output and say whether the alerts changed; "
                             "the file is rewritten either way so that `generated` advances")
    args = parser.parse_args(argv)

    token, trips_data = None, None
    if args.input:
        try:
            data = Path(args.input).read_bytes()
            if args.trips_input:
                trips_data = Path(args.trips_input).read_bytes()
        except OSError as error:
            sys.exit(f"Could not read {error.filename}: {error.strerror}")
    else:
        token = build_schedule.read_token()
        # fetch() exits with a message that omits the URL (it contains the token).
        data = build_schedule.fetch("servicealerts", api_key=token, agency=args.agency, format="json")
        trips_data = build_schedule.fetch("tripupdates", api_key=token, agency=args.agency, format="json")

    now = args.now if args.now is not None else int(time.time())
    excluded = {r.strip() for r in args.exclude_routes.split(",") if r.strip()}
    try:
        document = transform(parse_raw(data, secret=token), now, excluded)
        # A failure here stops the run too: publishing advisories with a silently empty
        # cancellation list would bring cancelled sailings back.
        document["cancellations"] = (
            cancellations(parse_raw(trips_data, secret=token), excluded) if trips_data is not None else []
        )
    except FeedError as error:
        sys.exit(f"511 response not usable: {error}. Nothing was written.")

    out = Path(args.out)
    unchanged = args.keep_if_unchanged and previous_alerts(out) == document["alerts"]
    write_atomically(out, encode(document))
    summarise(document)
    if args.keep_if_unchanged:
        print("Alerts unchanged; refreshed the generated time." if unchanged else "Alerts changed.")
    print(f"Wrote {out} ({out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
