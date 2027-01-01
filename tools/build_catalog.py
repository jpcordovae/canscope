"""Builds databases/catalog.json (make / model / years -> DBC files) from the downloaded databases.

    python tools/build_catalog.py

opendbc: DBCs that opendbc assembles from parts (``CM_ "IMPORT x.dbc";``) are generated here with the same
rule; DBCs produced by opendbc's Python generator scripts are skipped (downloaded code is never executed).
Car models and years come from the CarDocs entries in opendbc/car/*/values.py, read with ``ast`` (static parsing,
no import). DBC files that no car entry references are added from MANUAL_OPENDBC when their file name identifies
the vehicle.
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_DIR = ROOT / "databases"
OPENDBC = DB_DIR / "opendbc"
DBC_DIR = OPENDBC / "opendbc" / "dbc"
GEN_SRC = DBC_DIR / "generator"
GEN_OUT = OPENDBC / "generated"
INCLUDE = re.compile(r'CM_ "IMPORT (.*?)";\n')
MULTIWORD_MAKES = ("Alfa Romeo", "Land Rover", "Mercedes-Benz", "Rolls Royce", "Aston Martin")
YEARS = re.compile(r"(?<!\d)((?:19|20)\d{2})(?:-((?:19|20)?\d{2}))?(?!\d)")

# Unreferenced opendbc files whose name identifies the vehicle (years only when the source states them).
MANUAL_OPENDBC = {
    "bmw_e9x_e8x": ("BMW", "1 / 3 Series (E8x / E9x)", None),
    "gwm_haval_h6_phev_2024": ("GWM", "Haval H6 PHEV", (2024, 2024)),
    "hongqi_hs5": ("Hongqi", "HS5", None),
    "hyundai_i30_2014": ("Hyundai", "i30", (2014, 2014)),
    "hyundai_santafe_2007": ("Hyundai", "Santa Fe", (2007, 2007)),
    "luxgen_s5_2015": ("Luxgen", "S5", (2015, 2015)),
    "mazda_rx8": ("Mazda", "RX-8", None),
    "mercedes_benz_e350_2010": ("Mercedes-Benz", "E350", (2010, 2010)),
    "nissan_xterra_2011": ("Nissan", "Xterra", (2011, 2011)),
    "opel_omega_2001": ("Opel", "Omega", (2001, 2001)),
    "toyota_iQ_2009_can": ("Toyota", "iQ", (2009, 2009)),
    "toyota_prius_2010_pt": ("Toyota", "Prius", (2010, 2010)),
    "volvo_v40_2017_pt": ("Volvo", "V40", (2017, 2017)),
    "volvo_v60_2015_pt": ("Volvo", "V60", (2015, 2015)),
    "fca_giorgio": ("Alfa Romeo", "Giulia / Stelvio (Giorgio platform)", None),
    "vw_mlb": ("Audi", "MLB platform vehicles (A4/A5/Q5 family)", None),
    "honda_clarity_hybrid_2018_can_generated": ("Honda", "Clarity Hybrid", (2018, 2018)),
    "hyundai_palisade_2023_generated": ("Hyundai", "Palisade", (2023, 2023)),
    "mazda_3_2019": ("Mazda", "3", (2019, 2019)),
    "ford_fusion_2018_pt ford_fusion_2018_adas": ("Ford", "Fusion", (2018, 2018)),
    "acura_ilx_2016_nidec": ("Acura", "ILX (Nidec radar)", (2016, 2016)),
    "vw_mqbevo": ("Volkswagen", "MQB Evo platform vehicles (Golf 8 family)", None),
    "cadillac_ct6_powertrain cadillac_ct6_chassis cadillac_ct6_object": ("Cadillac", "CT6", None),
    "tesla_can tesla_powertrain": ("Tesla", "Model S / X (earlier platform)", None),
    "ford_cgea1_2_ptcan_2011 ford_cgea1_2_bodycan_2011": ("Ford", "CGEA 1.2 platform vehicles", (2011, 2011)),
}
UNKNOWN_YEARS = (1996, 2027)

# Other downloaded collections (see tools/fetch_databases.py): folder -> [(make, model, years, files)].
# Years follow the generations each source documents; "approximate" ranges are noted in the entry.
COMMUNITY = {
    "tesla-model3dbc": [("Tesla", "Model 3 (Model3CAN)", (2017, 2023), ["Model3CAN.dbc"]),
                        ("Tesla", "Model Y (Model3CAN)", (2020, 2023), ["Model3CAN.dbc"])],
    "tesla-teslax": [
        ("Tesla", "Model 3 / Y (tesLAX)", (2017, 2026), ["DBCs/tesLAX_Model3_CH.dbc", "DBCs/tesLAX_Model3_VEH.dbc",
                                                          "DBCs/tesLAX_Model3_shared.dbc"]),
        ("Tesla", "Model S / X (tesLAX)", (2012, 2020), ["DBCs/tesLAX_ModelSX_pre2021_CH.dbc",
                                                          "DBCs/tesLAX_ModelSX_pre2021_PT.dbc",
                                                          "DBCs/tesLAX_ModelSX_pre2021_shared.dbc"]),
        ("Tesla", "Model S / X 2021+ (tesLAX)", (2021, 2026), ["DBCs/tesLAX_ModelSX_2021plus_CH.dbc",
                                                                "DBCs/tesLAX_ModelSX_2021plus_PT.dbc",
                                                                "DBCs/tesLAX_ModelSX_2021plus_VEH.dbc",
                                                                "DBCs/tesLAX_ModelSX_2021plus_shared.dbc"])],
    "nissan-leaf": [("Nissan", "Leaf (ZE0)", (2010, 2013), ["EV-can_ZE0.dbc", "AV-CAN.dbc", "QC-CAN_ALL.dbc"]),
                    ("Nissan", "Leaf (AZE0)", (2013, 2017), ["EV-can_AZE0.dbc", "CAR-can_AZE0.dbc", "AV-CAN.dbc",
                                                              "QC-CAN_ALL.dbc"]),
                    ("Nissan", "Leaf (ZE1)", (2017, 2025), ["EV-can_ZE1.dbc", "QC-CAN_ALL.dbc"])],
    "hyundai-kona-ev": [("Hyundai", "Kona Electric", (2018, 2023), ["pcan.dbc", "ccan.dbc", "bcan.dbc",
                                                                     "comp_can.dbc"])],
    "mazda-nd": [("Mazda", "MX-5 (ND)", (2015, 2026), ["MX5ND_6thGenMazda_HSCAN.dbc", "MX5ND_6thGenMazda_MSCAN.dbc"])],
    "bmw-e39-e90": [("BMW", "5 Series (E39)", (1995, 2003), ["dbc/bmw-e39.dbc"]),
                    ("BMW", "3 Series (E90)", (2005, 2012), ["dbc/bmw-e90.dbc"])],
    "opendbc-archive": [("Volkswagen", "Golf Mk4", (1997, 2006), ["opendbc/dbc/vw_golf_mk4.dbc"]),
                        ("Hyundai", "Generic (older platforms)", UNKNOWN_YEARS,
                         ["opendbc/dbc/hyundai_kia_generic.dbc"]),
                        ("Kia", "Generic (older platforms)", UNKNOWN_YEARS, ["opendbc/dbc/hyundai_kia_generic.dbc"])],
    "savvycan-examples": [("Think", "City", (2008, 2012), ["examples/ThinkCity.dbc"]),
                          ("Nissan", "Leaf (powertrain, SavvyCAN example)", (2010, 2017),
                           ["examples/LeafPowertrainBus.dbc"])],
    "smart-450": [("Smart", "Fortwo (450) / Roadster (452)", (1998, 2007), ["Smart450_452.dbc"])],
}


def generate_opendbc() -> dict[str, Path]:
    """Writes <name>_generated.dbc for every generator source that only uses IMPORT; returns name -> path."""
    GEN_OUT.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    for src in sorted(GEN_SRC.rglob("*.dbc")):
        if src.name.startswith("_"):
            continue
        text = src.read_text(encoding="utf-8")
        parts = ['CM_ "AUTOGENERATED FILE, DO NOT EDIT";\n']
        ok = True
        for include in INCLUDE.findall(text):
            path = src.parent / include
            if not path.is_file():  # produced by a generator script: skip this file
                ok = False
                break
            parts.append(f'\n\nCM_ "Imported file {include} starts here";\n')
            parts.append(path.read_text(encoding="utf-8"))
        if not ok:
            print(f"  skip {src.name}: needs a script-generated part", file=sys.stderr)
            continue
        parts.append(f'\nCM_ "{src.name} starts here";\n')
        parts.append(INCLUDE.sub("", text))
        name = f"{src.stem}_generated"
        target = GEN_OUT / f"{name}.dbc"
        target.write_text("".join(parts), encoding="utf-8")
        out[name] = target
    return out


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _strings(node: ast.AST) -> list[str]:
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def parse_docs_name(text: str) -> tuple[str, str, list[tuple[int, int]]] | None:
    """'Toyota RAV4 Hybrid 2019-21' -> ('Toyota', 'RAV4 Hybrid', [(2019, 2021)])."""
    matches = list(YEARS.finditer(text))
    if not matches:
        return None
    ranges = []
    for m in matches:
        first = int(m[1])
        last = m[2]
        if last is None:
            end = first
        elif len(last) == 2:
            end = (first // 100) * 100 + int(last)
        else:
            end = int(last)
        ranges.append((first, max(first, end)))
    head = text[:matches[0].start()].strip().rstrip(",")
    tail = text[matches[-1].end():].strip()
    make = next((mk for mk in MULTIWORD_MAKES if head.startswith(mk + " ")), head.split(" ", 1)[0])
    model = head[len(make):].strip()
    if tail:
        model = f"{model} {tail}".strip()
    if not model:
        return None
    return make, model, ranges


def opendbc_entries(known: dict[str, Path]) -> tuple[list[dict], set[str]]:
    entries: list[dict] = []
    used: set[str] = set()
    for values in sorted((OPENDBC / "opendbc" / "car").glob("*/values.py")):
        brand = values.parent.name
        if brand in ("body", "mock"):
            continue
        tree = ast.parse(values.read_text(encoding="utf-8"))
        classes = {c.name: c for c in ast.walk(tree) if isinstance(c, ast.ClassDef)}

        def class_dbcs(name: str, seen: set[str] | None = None, classes: dict = classes) -> list[str]:
            seen = seen or set()
            cls = classes.get(name)
            if cls is None or name in seen:
                return []
            seen.add(name)
            found = [s for s in _strings(cls) if s in known]
            for base in cls.bases:
                found += class_dbcs(_name(base), seen)
            return found

        for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call) and _name(n.func).endswith("PlatformConfig")):
            docs = [d.args[0].value for d in ast.walk(call) if isinstance(d, ast.Call)
                    and "CarDocs" in _name(d.func) and d.args and isinstance(d.args[0], ast.Constant)
                    and isinstance(d.args[0].value, str)]
            dbcs = list(dict.fromkeys(s for s in _strings(call) if s in known)) or \
                list(dict.fromkeys(class_dbcs(_name(call.func))))
            if not docs or not dbcs:
                continue
            used.update(dbcs)
            for doc in docs:
                parsed = parse_docs_name(doc)
                if parsed is None:
                    continue
                make, model, ranges = parsed
                for first, last in ranges:
                    entries.append({
                        "make": make, "model": model, "years": [first, last],
                        "dbc": [known[d].relative_to(DB_DIR).as_posix() for d in dbcs],
                        "notes": f"opendbc ({brand}); community reverse-engineered, MIT licence",
                    })
    return entries, used


# -- every car: vehicle lists + candidate databases ----------------------------------------------------
LISTS = DB_DIR / "vehicle-lists"
MAKE_SPELLING = {"KIA": "Kia", "RAM": "Ram", "MCLAREN": "McLaren", "DELOREAN": "DeLorean", "SKODA": "Škoda",
                 "CUPRA": "CUPRA", "SEAT": "SEAT", "MINI": "MINI", "SMART": "Smart", "FIAT": "Fiat",
                 "MERCEDES-BENZ": "Mercedes-Benz", "MERCEDES BENZ": "Mercedes-Benz", "AMC": "AMC", "BMW": "BMW",
                 "GMC": "GMC", "BYD": "BYD", "MG": "MG", "DS": "DS", "GWM": "GWM", "JAC": "JAC", "SRT": "SRT"}
FIRST_OBD_YEAR = 1996
LAST_LIST_YEAR = 2027


def make_name(raw: str, known: dict[str, str]) -> str:
    key = raw.strip().upper()
    if key in known:
        return known[key]
    if key in MAKE_SPELLING:
        return MAKE_SPELLING[key]
    words = []
    for word in key.split(" "):
        words.append("-".join(part if len(part) <= 3 and part.isalpha() and part not in ("KIA", "RAM")
                              else part.capitalize() for part in word.split("-")))
    return " ".join(words)


def year_ranges(years: list[int]) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    for y in sorted(set(years)):
        if ranges and y == ranges[-1][1] + 1:
            ranges[-1] = (ranges[-1][0], y)
        else:
            ranges.append((y, y))
    return ranges


def candidate_sets(make: str, model: str, years: tuple[int, int], verified: list[dict]) -> list[list[str]]:
    """Up to 3 DBC sets of verified vehicles of the same make: same model name first, then closest years."""
    first_word = model.lower().split(" ")[0] if model else ""
    scored = []
    for v in verified:
        if v["make"] != make or v["years"] == list(UNKNOWN_YEARS):
            continue
        same_model = v["model"].lower().split(" ")[0] == first_word
        lo, hi = v["years"]
        gap = 0 if lo <= years[1] and years[0] <= hi else min(abs(lo - years[1]), abs(years[0] - hi))
        scored.append((not same_model, gap, v["dbc"]))
    scored.sort(key=lambda x: (x[0], x[1]))
    out: list[list[str]] = []
    for _, _, dbc in scored:
        if dbc not in out:
            out.append(dbc)
        if len(out) == 3:
            break
    return out


COMPANY_SUFFIXES = (" Motor Company", " Motor Corporation", " Motors Corporation", " Motor Co.", " Motors",
                    " Automobiles", " Automobile", " Automotive", " Auto", " Group", " AG", " S.p.A.", " Corporation",
                    " Company", " Limited", " Ltd", " Inc.", " GmbH", " SA", " North America", " of America")


def clean_company(name: str) -> str:
    changed = True
    while changed:
        changed = False
        for suffix in COMPANY_SUFFIXES:
            if name.endswith(suffix) and len(name) > len(suffix) + 1:
                name = name[: -len(suffix)].strip(" ,")
                changed = True
    return name


def wikidata_brand_model(row: dict, brands: set[str]) -> tuple[str, str]:
    """Brand from Wikidata's brand property, else the longest known brand that starts the model label, else the
    manufacturer without company suffixes. The brand prefix is removed from the model name."""
    label = row["model"]
    brand = clean_company(row["brand"]) if row.get("brand") else None
    if not brand:
        prefixes = [b for b in brands if label.upper().startswith(b.upper() + " ")]
        brand = max(prefixes, key=len) if prefixes else clean_company(row["make"])
    model = label[len(brand) + 1:] if label.upper().startswith(brand.upper() + " ") else label
    return brand, model


def all_vehicles(verified: list[dict]) -> list[dict]:
    known = {v["make"].upper(): v["make"] for v in verified}
    entries: dict[tuple[str, str, int, int], dict] = {}

    def add(make: str, model: str, years: tuple[int, int], source: str, note: str = "") -> None:
        key = (make, model, years[0], years[1])
        if key in entries or not model:
            return
        candidates = candidate_sets(make, model, years, verified)
        obd = years[1] >= FIRST_OBD_YEAR
        notes = [source]
        if note:
            notes.append(note)
        notes.append("candidate databases from similar vehicles of the same make (unverified)" if candidates
                     else "no open signal database for this make")
        if obd:
            notes.append("OBD-II diagnostics" + (" (OBD-II over CAN is universal from 2008; earlier cars may use "
                                                 "K-line or J1850)" if years[0] < 2008 else ""))
        entries[key] = {"make": make, "model": model, "years": list(years), "dbc": [],
                        "candidates": candidates, "obd": obd, "notes": "; ".join(notes)}

    vpic_file = LISTS / "nhtsa_vpic.json"
    if vpic_file.is_file():
        for raw_make, models in json.loads(vpic_file.read_text(encoding="utf-8")).items():
            make = make_name(raw_make, known)
            for model, years in models.items():
                for rng in year_ranges(years):
                    add(make, model.strip(), rng, "NHTSA vPIC (US market)")
    wiki_file = LISTS / "wikidata_models.json"
    if wiki_file.is_file():
        rows = json.loads(wiki_file.read_text(encoding="utf-8"))
        brands = {v["make"] for v in verified} | {clean_company(r["brand"]) for r in rows if r.get("brand")} | \
            {k[0] for k in entries}
        parsed = [(row, *wikidata_brand_model(row, brands)) for row in rows]
        # brands still relevant to a CAN tool: in a signal database, or with a model made from 1990 on
        current = {v["make"].upper() for v in verified} | {k[0].upper() for k in entries} | {
            make_name(b, known).upper() for r, b, _ in parsed if max(r.get("start") or 0, r.get("end") or 0) >= 1990}
        listed = {(k[0].upper(), k[1].upper()) for k in entries}
        for row, brand, model in parsed:
            make = make_name(brand, known)
            if (make.upper(), model.upper()) in listed or make.upper() not in current:
                continue
            start, end = row.get("start"), row.get("end")
            if start is None and end is None:
                rng, note = (FIRST_OBD_YEAR, LAST_LIST_YEAR), "production years not recorded"
            else:
                start = start or end
                if end is None:
                    end = min(LAST_LIST_YEAR, start + 10)
                    note = "end of production not recorded (assumed up to 10 years)"
                else:
                    note = ""
                rng = (start, max(start, end))
            if rng[1] < 1990:
                continue
            add(make, model, rng, f"Wikidata {row['wikidata']} (worldwide)", note)
            listed.add((make.upper(), model.upper()))
    return sorted(entries.values(), key=lambda e: (e["make"], e["model"], e["years"]))


def main() -> int:
    generated = generate_opendbc()
    known = {p.stem: p for p in DBC_DIR.glob("*.dbc")}
    known.update(generated)
    entries, used = opendbc_entries(known)
    for stems, (make, model, years) in MANUAL_OPENDBC.items():
        files = [s for s in stems.split() if s in known]
        if files and not set(files) <= used:
            entries.append({
                "make": make, "model": model, "years": list(years or UNKNOWN_YEARS),
                "dbc": [known[s].relative_to(DB_DIR).as_posix() for s in files],
                "notes": "opendbc, MIT licence" + ("" if years else "; model years not stated in the source"),
            })
            used.update(files)
    index = DB_DIR / "sources.json"
    sources = {r["name"]: r for r in json.loads(index.read_text(encoding="utf-8"))} if index.is_file() else {}
    for folder, vehicles in COMMUNITY.items():
        base = DB_DIR / folder
        if not base.is_dir():
            continue
        lic = sources.get(folder, {}).get("license", "see folder")
        repo = sources.get(folder, {}).get("repo", folder)
        for make, model, years, files in vehicles:
            paths = [base / f for f in files if (base / f).is_file()]
            if paths:
                entries.append({"make": make, "model": model, "years": list(years),
                                "dbc": [p.relative_to(DB_DIR).as_posix() for p in paths],
                                "notes": f"{repo}, {lic} licence; community reverse-engineered"
                                         + ("; model years not stated in the source" if years == UNKNOWN_YEARS
                                            else "")})
    unused = sorted(set(known) - used)
    entries.sort(key=lambda e: (e["make"], e["model"], e["years"]))
    (DB_DIR / "catalog.json").write_text(json.dumps(entries, indent=1, ensure_ascii=False), encoding="utf-8")
    makes = sorted({e["make"] for e in entries})
    print(f"generated {len(generated)} DBCs; catalog: {len(entries)} entries, {len(makes)} makes")
    print("makes:", ", ".join(makes))
    print("DBC files not linked to a vehicle:", ", ".join(unused) or "-")
    everything = all_vehicles(entries)
    if everything:
        (DB_DIR / "all_vehicles.json").write_text(json.dumps(everything, ensure_ascii=False, separators=(",", ":")),
                                                  encoding="utf-8")
        with_candidates = sum(1 for e in everything if e["candidates"])
        print(f"all vehicles: {len(everything)} entries, {len({e['make'] for e in everything})} makes, "
              f"{with_candidates} with candidate databases")
    return 0


if __name__ == "__main__":
    sys.exit(main())
