"""Downloads complete make / model / year lists so every car can appear in the vehicle catalog.

    python tools/fetch_vehicle_lists.py              # Wikidata (one query)
    python tools/fetch_vehicle_lists.py --vpic       # also NHTSA vPIC: ~7000 requests, sent one at a time (slow)

  * NHTSA vPIC (US government, public domain): every model per make and model year, US market, 1990 onwards.
  * Wikidata (CC0): automobile models worldwide (names, generations; production years where recorded), which adds
    models sold mainly outside the US.

Writes databases/vehicle-lists/{nhtsa_vpic.json, wikidata_models.json}. tools/build_catalog.py merges them with
the signal databases: each car gets its verified DBC when one exists, otherwise candidate DBCs of the same brand
and closest years, and OBD-II diagnostics from 1996.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "databases" / "vehicle-lists"
VPIC = "https://vpic.nhtsa.dot.gov/api/vehicles"
USER_AGENT = "canscope-vehicle-catalog/0.4 (open-source CAN analyzer)"
FIRST_YEAR, LAST_YEAR = 1990, 2027
VEHICLE_TYPES = ("car", "multipurpose passenger vehicle (mpv)", "truck")


def _get_json(url: str, retries: int = 4) -> dict:
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.load(resp)
        except Exception:  # noqa: BLE001 - transient network errors: retry with backoff
            if attempt == retries - 1:
                raise
            time.sleep(2 ** attempt)
    return {}


def fetch_vpic() -> dict:
    makes: dict[int, str] = {}
    for vtype in VEHICLE_TYPES:
        data = _get_json(f"{VPIC}/GetMakesForVehicleType/{urllib.parse.quote(vtype)}?format=json")
        for row in data["Results"]:
            makes[int(row["MakeId"])] = row["MakeName"].strip()
    jobs = [(make_id, year) for make_id in makes for year in range(FIRST_YEAR, LAST_YEAR + 1)]
    result: dict[str, dict[str, list[int]]] = {}

    def one(job):
        make_id, year = job
        data = _get_json(f"{VPIC}/GetModelsForMakeIdYear/makeId/{make_id}/modelyear/{year}?format=json")
        time.sleep(0.3)
        return make_id, year, [r["Model_Name"].strip() for r in data.get("Results", [])]

    done = 0
    with ThreadPoolExecutor(max_workers=1) as pool:  # one request at a time: be polite to the public API
        for make_id, year, models in pool.map(one, jobs):
            done += 1
            if done % 1000 == 0:
                print(f"  vPIC {done}/{len(jobs)} requests")
            for model in models:
                result.setdefault(makes[make_id], {}).setdefault(model, []).append(year)
    for models in result.values():
        for years in models.values():
            years.sort()
    return result


WIKIDATA_QUERY = """
SELECT ?model ?modelLabel ?makeLabel ?brandLabel (MIN(YEAR(?s)) AS ?start) (MAX(YEAR(?e)) AS ?end) WHERE {
  ?model wdt:P31/wdt:P279* wd:Q3231690 ;
         wdt:P176 ?make .
  OPTIONAL { ?model wdt:P1716 ?brand. }
  OPTIONAL { ?model wdt:P571|wdt:P580|wdt:P2031|wdt:P729 ?s. }
  OPTIONAL { ?model wdt:P2669|wdt:P582|wdt:P2032|wdt:P730 ?e. }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
} GROUP BY ?model ?modelLabel ?makeLabel ?brandLabel
"""


def fetch_wikidata() -> list[dict]:
    url = "https://query.wikidata.org/sparql?" + urllib.parse.urlencode({"query": WIKIDATA_QUERY, "format": "json"})
    data = _get_json(url)
    out = []
    for row in data["results"]["bindings"]:
        model = row["modelLabel"]["value"]
        make = row["makeLabel"]["value"]
        if model.startswith("Q") and model[1:].isdigit():  # no English label
            continue
        brand = row.get("brandLabel", {}).get("value")
        out.append({"make": make, "brand": brand, "model": model,
                    "wikidata": row["model"]["value"].rsplit("/", 1)[-1],
                    "start": int(row["start"]["value"]) if "start" in row else None,
                    "end": int(row["end"]["value"]) if "end" in row else None})
    return out


def main(argv: list[str]) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    print("Wikidata ...")
    wikidata = fetch_wikidata()
    (OUT / "wikidata_models.json").write_text(json.dumps(wikidata, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"  {len(wikidata)} models")
    if "--vpic" in argv:
        print("NHTSA vPIC (one request at a time) ...")
        vpic = fetch_vpic()
        (OUT / "nhtsa_vpic.json").write_text(json.dumps(vpic, ensure_ascii=False, indent=0), encoding="utf-8")
        print(f"  {len(vpic)} makes, {sum(len(m) for m in vpic.values())} models")
    (OUT / "SOURCE.md").write_text(
        "# Vehicle lists\n\n"
        "- `nhtsa_vpic.json`: NHTSA Product Information Catalog (vPIC) API, make -> model -> model years, US market."
        " US government work, public domain.\n"
        "- `wikidata_models.json`: Wikidata automobile models (worldwide), CC0.\n\n"
        f"Downloaded {time.strftime('%Y-%m-%d')} by tools/fetch_vehicle_lists.py.\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
