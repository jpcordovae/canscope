"""Finds the signal databases that best explain a capture: useful for cars no database is listed for.

Each DBC is scored by the CAN IDs seen on the bus that it defines with the same payload length. A good match
explains most of the car's periodic traffic; candidates still need checking (e.g. the decoded vehicle speed should
follow the speedometer or GPS).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .dbc import Database, load_dbc
from .vehicles import Catalog, databases_dir


@dataclass
class MatchResult:
    path: str
    vehicles: list[str]
    observed: int        # distinct IDs in the capture
    matched: int         # observed IDs the DBC defines with the same length
    id_only: int         # observed IDs the DBC defines with a different length
    db_messages: int

    @property
    def explained(self) -> float:
        """Share of the car's IDs this database explains."""
        return self.matched / self.observed if self.observed else 0.0

    @property
    def precision(self) -> float:
        """Share of the matching IDs whose length agrees (low = probably a different car using the same IDs)."""
        hits = self.matched + self.id_only
        return self.matched / hits if hits else 0.0


def score(db: Database, observed: dict[tuple[int, bool], int]) -> tuple[int, int]:
    matched = id_only = 0
    for (ident, ext), length in observed.items():
        msg = db.get(ident, ext)
        if msg is None:
            continue
        if msg.length == length:
            matched += 1
        else:
            id_only += 1
    return matched, id_only


def candidate_files(catalog: Catalog | None = None) -> dict[str, list[str]]:
    """Every DBC known to the catalog or present in the databases folder -> vehicles using it."""
    catalog = catalog or Catalog.load()
    files: dict[str, list[str]] = {}
    for v in catalog.vehicles:
        for path in v.dbc:
            files.setdefault(str(Path(path).resolve()), []).append(v.label)
    root = databases_dir()
    if root is not None:
        for path in root.rglob("*.dbc"):
            if not path.name.startswith("_"):
                files.setdefault(str(path.resolve()), [])
    return files


def rank(observed: dict[tuple[int, bool], int], catalog: Catalog | None = None, limit: int = 15,
         cache: dict[str, Database] | None = None) -> list[MatchResult]:
    """Ranks databases by how much of `observed` ({(id, extended): payload length}) they explain."""
    if not observed:
        return []
    cache = cache if cache is not None else {}
    results = []
    for path, vehicles in candidate_files(catalog).items():
        db = cache.get(path)
        if db is None:
            try:
                db = cache.setdefault(path, load_dbc(path))
            except OSError:
                continue
        matched, id_only = score(db, observed)
        if matched == 0:
            continue
        results.append(MatchResult(path, sorted(set(vehicles)), len(observed), matched, id_only, len(db.messages)))
    results.sort(key=lambda r: (r.matched, r.precision, -r.db_messages), reverse=True)
    return results[:limit]
