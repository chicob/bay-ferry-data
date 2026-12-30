# bay-ferry-data

Service advisories for San Francisco Bay Ferry, republished as one small JSON file for the Bay Ferry Rider watch app.

**Independent project. Not affiliated with, endorsed by, or operated by San Francisco Bay Ferry.** The advisory text is the operator's own, taken unchanged from [511 SF Bay open data](https://511.org/open-data/transit) (GTFS-Realtime service alerts).

## The file

- <https://bay-ferry-data.vercel.app/api/alerts>: fetched from 511 on demand and cached for three minutes.
- <https://raw.githubusercontent.com/chicob/bay-ferry-data/data/alerts.json>: the same document, written by a scheduled GitHub workflow. A fallback; GitHub may run the schedule late or not at all.

```json
{"version": 1, "generated": 1798592337,
 "alerts": [{"id": "...", "header": "...", "description": "... or null",
             "routes": ["OA"], "stops": ["7209"], "start": 1798586506, "end": 1798605000,
             "effect": "REDUCED_SERVICE"}],
 "cancellations": [{"trip": "20261102_20270228_oa_pm2_oa_11", "date": "20261229", "route": "OA"}]}
```

Times are Unix seconds. `routes` holds GTFS route ids and `stops` the stop ids the operator named (a terminal or one of its gates); an advisory with neither is for the whole system. `effect` is a GTFS-Realtime effect name or null. `cancellations` lists sailings the operator has marked cancelled in the GTFS-Realtime trip updates: a GTFS trip id and its service day. Treat a file whose `generated` time is hours old as stale.

## How it is made

`tools/build_alerts.py` turns the two 511 feeds into the document. `api/alerts.py` wraps it as a Vercel function; the 511 token is the Vercel environment variable `FIVE11_API_KEY` and never appears in a response. `.github/workflows/publish-advisories.yml` runs the same script on a schedule and replaces the `data` branch with a single commit, using the repository secret of the same name.

Deploy the function with `vercel deploy --prod`.

```sh
python3 tools/build_alerts.py --input tools/fixtures/alerts-raw.json --now 1798593000 --out /tmp/alerts.json
python3 -m unittest discover -s tools -p 'test_*.py'
```
