"""Tests for tools/build_alerts.py. Standard library only.

    python3 -m unittest discover -s tools -p 'test_*.py'
"""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import build_alerts  # noqa: E402

FIXTURE = TOOLS / "fixtures" / "alerts-raw.json"
NOW = 1798593000

EXPECTED_ALERTS = [
    {"id": "SB_missing-fields", "header": "Pedestrian access restricted at the terminal.",
     "description": None, "routes": ["SEA"], "start": None, "end": None, "effect": None},
    {"id": "SB_unknown-effect", "header": "Schedule survey is open.",
     "description": "Tell us what you think.", "routes": [],
     "start": None, "end": 1798643000, "effect": None},
    {"id": "SB_open-ended", "header": "Bike racks are limited on the Richmond route.",
     "description": None, "routes": ["RCH"], "start": 1797629940, "end": None, "effect": None},
    {"id": "SB_system-weather",
     "header": "Weather-related service disruptions may occur this afternoon.",
     "description": "Expect heavy rain and rough conditions. Use handrails when moving around the vessel.",
     "routes": [], "start": 1798503000, "end": 1798613000, "effect": "OTHER_EFFECT"},
    {"id": "SB_route-cancel", "header": "4:35pm Alameda Main St trip to South SF is canceled.",
     "description": None, "routes": ["SSF"],
     "start": 1798587000, "end": 1798605000, "effect": "REDUCED_SERVICE"},
    {"id": "SB_excluded-and-shown", "header": "Oakland terminal ramp is slippery.",
     "description": None, "routes": ["OA", "OAS"],
     "start": 1798589000, "end": None, "effect": "OTHER_EFFECT"},
    {"id": "SB_multi-period-current", "header": "Gate change at Downtown S.F. on weekday evenings.",
     "description": "Board at Gate F instead of Gate E.", "routes": ["OA", "RCH", "VJO"],
     "start": 1798590000, "end": 1798597000, "effect": "MODIFIED_SERVICE"},
    {"id": "SB_stop-only", "header": "Elevator out of service at Harbor Bay terminal.",
     "description": "Staff can assist.", "routes": [],
     "start": 1798591000, "end": 1798595000, "effect": "ACCESSIBILITY_ISSUE"},
    {"id": "SB_spanish-only", "header": "Servicio adicional para el partido.",
     "description": None, "routes": ["SFSP"],
     "start": 1798592000, "end": 1798594000, "effect": "ADDITIONAL_SERVICE"},
    {"id": "SB_multi-period-upcoming", "header": "Reduced weekend service for vessel maintenance.",
     "description": None, "routes": [],
     "start": 1798663000, "end": 1798673000, "effect": "REDUCED_SERVICE"},
    {"id": "SB_future", "header": "No ferry service on New Year's Day.",
     "description": "Ferries run a normal weekday schedule on New Year's Eve.", "routes": ["OA"],
     "start": 1798793000, "end": 1798883000, "effect": "NO_SERVICE"},
]

# Stop ids the operator named, per alert. Most fixture alerts name none.
EXPECTED_STOPS = {"SB_stop-only": ["72013"]}
for _alert in EXPECTED_ALERTS:
    _alert["stops"] = EXPECTED_STOPS.get(_alert["id"], [])


def run(*arguments):
    """Run the CLI quietly; returns what it printed."""
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        build_alerts.main(list(arguments))
    return output.getvalue()


def alert(periods=None, informed=None, header="Header", **fields):
    body = {"HeaderText": {"Translations": [{"Text": header, "Language": "en"}]}}
    if periods is not None:
        body["ActivePeriods"] = periods
    if informed is not None:
        body["InformedEntities"] = informed
    body.update(fields)
    return {"Header": {"Timestamp": NOW}, "Entities": [{"Id": "x", "Alert": body}]}


def only(raw, now=NOW, exclude=("OAS",)):
    alerts = build_alerts.transform(raw, now, exclude)["alerts"]
    return alerts[0] if alerts else None


class FixtureTests(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.out = Path(self.folder.name) / "public" / "alerts.json"

    def test_cli_writes_the_exact_document(self):
        printed = run("--input", str(FIXTURE), "--now", str(NOW), "--out", str(self.out))
        text = self.out.read_text(encoding="utf-8")
        self.assertEqual(json.loads(text), {"version": 1, "generated": NOW, "alerts": EXPECTED_ALERTS, "cancellations": []})
        self.assertTrue(text.endswith("}\n"))
        self.assertNotIn(": ", text.split('"alerts"')[0])  # compact separators
        self.assertIn("11 advisories", printed)
        self.assertIn("[SSF] REDUCED_SERVICE: 4:35pm Alameda Main St trip", printed)

    def test_key_order_matches_the_contract(self):
        run("--input", str(FIXTURE), "--now", str(NOW), "--out", str(self.out))
        document = json.loads(self.out.read_text())
        self.assertEqual(list(document), ["version", "generated", "alerts", "cancellations"])
        for item in document["alerts"]:
            self.assertEqual(list(item), ["id", "header", "description", "routes", "stops", "start", "end", "effect"])

    def test_output_is_identical_apart_from_generated(self):
        run("--input", str(FIXTURE), "--now", str(NOW), "--out", str(self.out))
        first = self.out.read_text()
        run("--input", str(FIXTURE), "--now", str(NOW + 60), "--out", str(self.out))
        second = self.out.read_text()
        self.assertNotEqual(first, second)
        self.assertEqual(first.replace(str(NOW), str(NOW + 60), 1), second)

    def test_excluded_routes_option(self):
        run("--input", str(FIXTURE), "--now", str(NOW), "--out", str(self.out), "--exclude-routes", "")
        ids = [a["id"] for a in json.loads(self.out.read_text())["alerts"]]
        self.assertIn("SB_excluded-only", ids)
        self.assertEqual(len(ids), len(EXPECTED_ALERTS) + 1)

        run("--input", str(FIXTURE), "--now", str(NOW), "--out", str(self.out), "--exclude-routes", "OAS, OA")
        ids = [a["id"] for a in json.loads(self.out.read_text())["alerts"]]
        for dropped in ("SB_excluded-only", "SB_excluded-and-shown", "SB_future"):
            self.assertNotIn(dropped, ids)
        self.assertIn("SB_multi-period-current", ids)  # also about RCH and VJO

    def test_later_clock_drops_ended_alerts(self):
        run("--input", str(FIXTURE), "--now", str(NOW + 1000000), "--out", str(self.out))
        ids = [a["id"] for a in json.loads(self.out.read_text())["alerts"]]
        self.assertEqual(ids, ["SB_missing-fields", "SB_open-ended", "SB_excluded-and-shown"])

    def test_keep_if_unchanged_still_advances_generated(self):
        first = run("--input", str(FIXTURE), "--now", str(NOW), "--out", str(self.out), "--keep-if-unchanged")
        self.assertIn("Alerts changed.", first)
        second = run("--input", str(FIXTURE), "--now", str(NOW + 300), "--out", str(self.out), "--keep-if-unchanged")
        self.assertIn("Alerts unchanged", second)
        document = json.loads(self.out.read_text())
        self.assertEqual(document["generated"], NOW + 300)
        self.assertEqual(document["alerts"], EXPECTED_ALERTS)

    def test_failures_leave_the_published_file_alone(self):
        self.out.parent.mkdir(parents=True)
        self.out.write_text("GOOD")
        bad_inputs = {
            "not-json.json": b"<html>Service unavailable</html>",
            "wrong-shape.json": b'{"error": "rate limit exceeded"}',
            "list.json": b"[]",
            "entities-not-list.json": b'{"Header": {}, "Entities": {"a": 1}}',
            "not-utf8.json": b"\xff\xfe\x00{",
        }
        for name, content in bad_inputs.items():
            path = Path(self.folder.name) / name
            path.write_bytes(content)
            with self.subTest(name), self.assertRaises(SystemExit) as raised:
                run("--input", str(path), "--out", str(self.out))
            self.assertIsInstance(raised.exception.code, str)  # a message, so exit status 1
            self.assertIn("Nothing was written", raised.exception.code)
            self.assertEqual(self.out.read_text(), "GOOD")
            self.assertEqual([p.name for p in self.out.parent.iterdir()], ["alerts.json"])

        with self.assertRaises(SystemExit) as raised:
            run("--input", str(Path(self.folder.name) / "missing.json"), "--out", str(self.out))
        self.assertIsInstance(raised.exception.code, str)
        self.assertEqual(self.out.read_text(), "GOOD")

    def test_empty_feed_and_bom(self):
        path = Path(self.folder.name) / "empty.json"
        path.write_bytes(b'\xef\xbb\xbf{"Header": {"Timestamp": 1}, "Entities": []}')
        run("--input", str(path), "--now", str(NOW), "--out", str(self.out))
        self.assertEqual(json.loads(self.out.read_text()), {"version": 1, "generated": NOW, "alerts": [], "cancellations": []})


class TransformTests(unittest.TestCase):
    def test_effect_names_follow_gtfs_realtime(self):
        names = ["NO_SERVICE", "REDUCED_SERVICE", "SIGNIFICANT_DELAYS", "DETOUR", "ADDITIONAL_SERVICE",
                 "MODIFIED_SERVICE", "OTHER_EFFECT", "UNKNOWN_EFFECT", "STOP_MOVED", "NO_EFFECT",
                 "ACCESSIBILITY_ISSUE"]
        for number, name in enumerate(names, start=1):
            self.assertEqual(only(alert(effect=number))["effect"], name)
            self.assertEqual(only(alert(Effect=name))["effect"], name)
        for odd in (0, 12, -1, "nonsense", None, True, [1]):
            self.assertIsNone(only(alert(effect=odd))["effect"])

    def test_period_bounds(self):
        self.assertIsNone(only(alert(periods=[{"Start": NOW - 10, "End": NOW - 1}])))
        ending_now = only(alert(periods=[{"Start": NOW - 10, "End": NOW}]))
        self.assertEqual((ending_now["start"], ending_now["end"]), (NOW - 10, NOW))
        for empty in ([], None, [{}], [{"Start": 0, "End": 0}], [{"Start": None, "End": None}]):
            item = only(alert(periods=empty))
            self.assertEqual((item["start"], item["end"]), (None, None))
        text = only(alert(periods=[{"Start": str(NOW - 5), "End": str(NOW + 5)}]))
        self.assertEqual((text["start"], text["end"]), (NOW - 5, NOW + 5))

    def test_current_period_beats_upcoming(self):
        periods = [{"Start": NOW + 100, "End": NOW + 200}, {"Start": NOW - 100, "End": NOW + 50},
                   {"Start": NOW - 500, "End": NOW - 400}]
        item = only(alert(periods=periods))
        self.assertEqual((item["start"], item["end"]), (NOW - 100, NOW + 50))
        item = only(alert(periods=periods), now=NOW + 60)
        self.assertEqual((item["start"], item["end"]), (NOW + 100, NOW + 200))
        self.assertIsNone(only(alert(periods=periods), now=NOW + 201))

    def test_cancellations(self):
        raw = json.loads((TOOLS / "fixtures" / "trips-raw.json").read_text())
        self.assertEqual(build_alerts.cancellations(raw, {"OAS"}), [
            {"trip": "20261102_20270228_oa_pm2_oa_10", "date": "20261229", "route": "OA"},
            {"trip": "20261102_20270228_oa_pm2_oa_11", "date": "20261229", "route": "OA"},
            {"trip": "20261102_20270228_vjo_pm3_vjo_7", "date": "20261230", "route": "VJO"},
        ])
        self.assertEqual(len(build_alerts.cancellations(raw)), 4)  # the water shuttle too
        self.assertEqual(build_alerts.cancellations({"Header": {}, "Entities": []}), [])
        with self.assertRaises(build_alerts.FeedError):
            build_alerts.cancellations({"unexpected": True})

    def test_stops(self):
        # Stops are listed whether or not a route is named; gates and terminals alike.
        self.assertEqual(only(alert(informed=[{"StopId": "7206"}, {"StopId": "72011"}, {"StopId": "7206"}]))["stops"],
                         ["72011", "7206"])
        self.assertEqual(only(alert(informed=[{"RouteId": "OA", "StopId": "7209"}]))["stops"], ["7209"])
        self.assertEqual(only(alert(informed=[{"AgencyId": "SB"}]))["stops"], [])

    def test_routes(self):
        agency = {"AgencyId": "SB", "Trip": None}
        self.assertEqual(only(alert(informed=[{"RouteId": "VJO"}, {"RouteId": "OA"}, {"RouteId": "OA"}]))["routes"],
                         ["OA", "VJO"])
        self.assertEqual(only(alert(informed=[{"RouteId": "OA"}, agency]))["routes"], [])
        self.assertEqual(only(alert(informed=[{"RouteId": "OAS"}, agency]))["routes"], [])
        self.assertEqual(only(alert(informed=None))["routes"], [])
        # Seen live: an empty RouteId is the whole agency, listed next to stop entities.
        live = [{"AgencyId": "SB", "RouteId": "", "Trip": None}, {"AgencyId": "SB", "Trip": None, "StopId": "7206"}]
        self.assertEqual(only(alert(informed=live))["routes"], [])
        self.assertEqual(only(alert(informed=[{"AgencyId": "SB", "RouteId": "OA", "StopId": "1"}]))["routes"], ["OA"])
        self.assertEqual(only(alert(informed=[{"routeId": "OA"}]))["routes"], ["OA"])
        self.assertIsNone(only(alert(informed=[{"RouteId": "OAS"}])))
        # A stop notice alongside the excluded route is still shown, for its other riders.
        self.assertEqual(only(alert(informed=[{"RouteId": "OAS"}, {"StopId": "1"}]))["routes"], ["OAS"])

    def test_texts(self):
        raw = alert(header="  Spaced \n", DescriptionText={"Translations": [
            {"Text": " ", "Language": "en"}, {"Text": "Bonjour", "Language": "fr"}]})
        item = only(raw)
        self.assertEqual((item["header"], item["description"]), ("Spaced", "Bonjour"))
        for nothing in ("*", " - ", "...", "", None, {"Translations": None}, {"Translations": []}):
            self.assertIsNone(only(alert(DescriptionText=nothing))["description"])
        self.assertEqual(only(alert(DescriptionText="Plain string"))["description"], "Plain string")
        self.assertIsNone(only(alert(header="   ")))

    def test_missing_and_duplicate_ids(self):
        raw = alert()
        raw["Entities"].append(json.loads(json.dumps(raw["Entities"][0])))
        del raw["Entities"][0]["Id"]
        raw["Entities"].append(json.loads(json.dumps(raw["Entities"][1])))
        alerts = build_alerts.transform(raw, NOW)["alerts"]
        self.assertEqual(len(alerts), 2)
        self.assertEqual(alerts[0]["id"], build_alerts.transform(raw, NOW + 5)["alerts"][0]["id"])
        self.assertTrue(alerts[0]["id"].startswith("noid_"))
        self.assertEqual(alerts[1]["id"], "x")

    def test_parse_error_never_echoes_the_token(self):
        with self.assertRaises(build_alerts.FeedError) as raised:
            build_alerts.parse_raw(b"Invalid key s3cr3t-token supplied", secret="s3cr3t-token")
        self.assertNotIn("s3cr3t-token", str(raised.exception))
        self.assertIn("[token]", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
