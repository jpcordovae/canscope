"""Vehicle catalog: pick a car by make, model and year and get the signal databases that apply to it.

Sources, in order:
  1. built in: "Generic / OBD-II" (every make, standard diagnostics) and the canscope demo vehicle
  2. the project databases: <repo>/databases/catalog.json (built by tools/build_catalog.py from the openly
     licensed collections in databases/, e.g. opendbc), or the folder named by CANSCOPE_DATABASES
  3. the user catalog: <config dir>/vehicles.json, which maps vehicles to DBC files the user owns, e.g.
       [{"make": "Toyota", "model": "RAV4", "years": [2019, 2021], "dbc": ["C:/dbc/toyota_rav4.dbc"],
         "notes": "powertrain CAN at the OBD port"}]
Manufacturer signal definitions are proprietary; community-maintained DBC collections can be added to the user
catalog (or imported) when their license allows it.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

OBD_FIRST_YEAR = 1996


@dataclass(frozen=True)
class Vehicle:
    make: str
    model: str
    years: tuple[int, int]
    dbc: tuple[str, ...] = ()
    obd: bool = True
    notes: str = ""
    source: str = "user"
    candidates: tuple[tuple[str, ...], ...] = ()  # unverified DBC sets from similar vehicles (same make, close years)

    @property
    def verified(self) -> bool:
        return bool(self.dbc)

    @property
    def status(self) -> str:
        if self.dbc:
            return "signal database"
        if self.candidates:
            return "candidate database (unverified)"
        return "OBD-II only" if self.obd else "no data"

    def covers(self, year: int) -> bool:
        return self.years[0] <= year <= self.years[1]

    @property
    def label(self) -> str:
        first, last = self.years
        span = f"{first}" if first == last else f"{first}-{last}"
        return f"{self.make} {self.model} {span}"


def demo_dbc_path() -> str:
    return str(resources.files("canscope") / "data" / "demo.dbc")


def config_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home())) / "canscope"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "canscope"


def databases_dir() -> Path | None:
    env = os.environ.get("CANSCOPE_DATABASES")
    if env:
        return Path(env)
    repo = Path(__file__).resolve().parents[2] / "databases"  # source checkout / editable install
    return repo if repo.is_dir() else None


def builtin_vehicles(this_year: int = 2027) -> list[Vehicle]:
    return [
        Vehicle("Generic", "OBD-II (any make)", (OBD_FIRST_YEAR, this_year), (), True,
                "Standard diagnostics: live data, trouble codes, VIN. CAN-based OBD from 2008 (US) "
                "and most 2004+ cars elsewhere.", "built-in"),
        Vehicle("canscope", "Demo vehicle", (2020, this_year), (demo_dbc_path(),), True,
                "Signals of the simulated demo network.", "built-in"),
    ]


@dataclass
class Catalog:
    vehicles: list[Vehicle] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, user_file: str | Path | None = None) -> Catalog:
        catalog = cls(builtin_vehicles())
        project = databases_dir()
        if project is not None:
            for name in ("catalog.json", "all_vehicles.json"):  # verified first: find() prefers them
                if (project / name).is_file():
                    catalog.extend_from_json(project / name)
        path = Path(user_file) if user_file else config_dir() / "vehicles.json"
        if path.is_file():
            catalog.extend_from_json(path)
        return catalog

    def extend_from_json(self, path: Path) -> None:
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.errors.append(f"{path}: {exc}")
            return
        for i, e in enumerate(entries if isinstance(entries, list) else []):
            try:
                years = e.get("years") or [e["year"], e["year"]]
                dbc = tuple(_resolve(path, d) for d in e.get("dbc", []))
                candidates = tuple(tuple(_resolve(path, d) for d in group) for group in e.get("candidates", []))
                self.vehicles.append(Vehicle(str(e["make"]), str(e["model"]), (int(years[0]), int(years[-1])),
                                             dbc, bool(e.get("obd", True)), str(e.get("notes", "")), str(path),
                                             candidates))
            except (KeyError, TypeError, ValueError, IndexError) as exc:
                self.errors.append(f"{path} entry {i}: {exc}")

    def makes(self) -> list[str]:
        return sorted({v.make for v in self.vehicles}, key=lambda m: (m != "Generic", m))

    def models(self, make: str) -> list[str]:
        return sorted({v.model for v in self.vehicles if v.make == make})

    def years(self, make: str, model: str) -> list[int]:
        years: set[int] = set()
        for v in self.vehicles:
            if v.make == make and v.model == model:
                years.update(range(v.years[0], v.years[1] + 1))
        return sorted(years, reverse=True)

    def find(self, make: str, model: str, year: int) -> Vehicle | None:
        return next((v for v in self.vehicles if v.make == make and v.model == model and v.covers(year)), None)

    def candidates_for(self, vehicle: Vehicle, year: int, limit: int = 3) -> list[tuple[str, ...]]:
        """DBC sets of verified vehicles of the same make, closest to `year` (the same model counts as 2 years
        closer). Used for cars no database documents: a starting point to confirm with Find matching database."""
        first = vehicle.model.lower().split(" ")[0] if vehicle.model else ""
        scored = []
        for v in self.vehicles:
            if v.make != vehicle.make or not v.dbc or "years not stated" in v.notes:
                continue
            gap = 0 if v.covers(year) else min(abs(v.years[0] - year), abs(year - v.years[1]))
            same = v.model.lower().split(" ")[0] == first
            scored.append((gap - (2 if same else 0), gap, v.dbc))
        scored.sort(key=lambda x: (x[0], x[1]))
        out: list[tuple[str, ...]] = []
        for _, _, dbc in scored:
            if dbc not in out:
                out.append(dbc)
            if len(out) == limit:
                break
        return out

    def search(self, text: str) -> list[Vehicle]:
        """'yaris', 'rav4 2020', 'yaris sport 2012': a 4-digit word is a year the vehicle must cover; the other
        words are matched in make + model. Vehicles matching the most words come first (so a market name such as
        'Sport' that no source uses still finds the Yaris); verified databases before candidates."""
        words = [w for w in re.split(r"[\s()/,-]+", text.lower()) if w]
        years = [int(w) for w in words if w.isdigit() and len(w) == 4]
        terms = [w for w in words if not (w.isdigit() and len(w) == 4)]
        labels = [(v, [w for w in re.split(r"[\s()/,-]+", f"{v.make} {v.model}".lower()) if w]) for v in self.vehicles]
        # rare words weigh more: 'yaris' outranks 'sport' in 'yaris sport 2012'
        weight = {t: math.log((1 + len(labels)) / (1 + sum(1 for _, ws in labels if any(w.startswith(t) for w in ws))))
                  for t in terms}
        scored = []
        for v, ws in labels:
            if any(not v.covers(y) for y in years):
                continue
            score = sum(weight[t] for t in terms if any(w.startswith(t) for w in ws))
            if terms and score <= 0:
                continue
            scored.append((score, v))
        if not scored:
            return []
        best = max(sc for sc, _ in scored)
        rank = {"signal database": 0, "candidate database (unverified)": 1}
        return sorted((v for sc, v in scored if sc >= best * 0.999),
                      key=lambda v: (rank.get(v.status, 2), "years not recorded" in v.notes, v.make, v.model,
                                     v.years))


def _resolve(base: Path, item: str) -> str:
    return item if os.path.isabs(item) else os.path.normpath(os.path.join(base.parent, item))


def user_catalog_path() -> Path:
    return config_dir() / "vehicles.json"


def save_user_vehicle(vehicle: Vehicle, path: str | Path | None = None) -> Path:
    """Adds a vehicle to the user catalog (e.g. a car matched to a database of a similar model)."""
    target = Path(path) if path else user_catalog_path()
    entries = []
    if target.is_file():
        try:
            entries = json.loads(target.read_text(encoding="utf-8"))
        except ValueError:
            entries = []
    entries.append({"make": vehicle.make, "model": vehicle.model, "years": list(vehicle.years),
                    "dbc": list(vehicle.dbc), "obd": vehicle.obd, "notes": vehicle.notes})
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(entries, indent=1, ensure_ascii=False), encoding="utf-8")
    return target
