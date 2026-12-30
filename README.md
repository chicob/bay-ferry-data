# bay-ferry-data

Service advisories for San Francisco Bay Ferry, republished as one small JSON file for the Bay Ferry Rider watch app.

**Independent project. Not affiliated with, endorsed by, or operated by San Francisco Bay Ferry.** The advisory text is the operator's own, taken unchanged from [511 SF Bay open data](https://511.org/open-data/transit) (GTFS-Realtime service alerts).

## The file

<https://raw.githubusercontent.com/chicob/bay-ferry-data/data/alerts.json>

```json
{"version": 1, "generated": 1798592337,
 "alerts": [{"id": "...", "header": "...", "description": "... or null",
             "routes": ["OA"], "stops": ["7209"], "start": 1798586506, "end": 1798605000,
             "effect": "REDUCED_SERVICE"}],
 "cancellations": [{"trip": "20261102_20270228_oa_pm2_oa_11", "date": "20261229", "route": "OA"}]}
```

Times are Unix seconds. `routes` holds GTFS route ids and `stops` the stop ids the operator named (a terminal or one of its gates); an advisory with neither is for the whole system. `effect` is a GTFS-Realtime effect name or null. `cancellations` lists sailings the operator has marked cancelled in the GTFS-Realtime trip updates: a GTFS trip id and its service day. Treat a file whose `generated` time is hours old as stale.

## How it is made

A scheduled GitHub Actions workflow runs `tools/build_alerts.py` every five minutes and replaces the `data` branch with a single commit. The 511 token is a repository secret and never appears in the output.

```sh
python3 tools/build_alerts.py --input tools/fixtures/alerts-raw.json --now 1798593000 --out /tmp/alerts.json
python3 -m unittest discover -s tools -p 'test_*.py'
```
