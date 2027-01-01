"""Downloads the openly licensed vehicle signal databases into databases/<source>/, pinned to a commit.

    python tools/fetch_databases.py            # all sources
    python tools/fetch_databases.py opendbc    # one source

Only data files are fetched (DBC files, licences, and opendbc's car definition files, which are read as text and
never executed). Each source's licence is checked against the expected one before anything is written, and
databases/SOURCES.md records URL, commit and licence. Set GITHUB_TOKEN to avoid the API rate limit.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_DIR = ROOT / "databases"

SOURCES = [
    ("opendbc", "commaai/opendbc", "MIT",
     r"^(LICENSE|opendbc/dbc/.*|opendbc/car/[a-z_]+/(values|fingerprints)\.py)$"),
    ("opendbc-archive", "sunnypilot/opendbc-archive", "MIT",
     r"^(LICENSE|opendbc/dbc/(hyundai_kia_generic|vw_golf_mk4|vw_mqb_2010|tesla_radar|tesla_can_pre1916|"
     r"byd_tang_phev_2015)\.dbc)$"),
    ("tesla-model3dbc", "joshwardell/model3dbc", "MIT", r"^(LICENSE.*|[^/]+\.dbc)$"),
    ("tesla-teslax", "tesLAXApp/tesLAX-DBCs", "CC-BY-SA-4.0", r"^(LICENSE.*|DBCs/.*\.dbc)$"),
    ("nissan-leaf", "dalathegreat/leaf_can_bus_messages", "GPL-3.0", r"^(LICENSE.*|[^/]+\.dbc)$"),
    ("jaguar-xf-x250", "fsfarmscaper/jaguar-xf-x250-can", "MIT", r"^(LICENSE.*|[^/]+\.dbc)$"),
    ("hyundai-kona-ev", "projectgus/kona-ev-dbc", "MIT", r"^(LICENSE.*|[^/]+\.dbc)$"),
    ("mazda-nd", "berumiya/CAN_DBC_6thGenMazda", "CC-BY-4.0", r"^(LICENSE.*|[^/]+\.dbc)$"),
    ("bmw-e39-e90", "nberlette/canbus", "MIT", r"^(license\.md|dbc/.*\.dbc)$"),
    ("savvycan-examples", "collin80/SavvyCAN", "MIT", r"^(LICENSE.*|examples/.*\.dbc)$"),
    ("smart-450", "smarteng21/SmartCarDBC", "MIT", r"^(LICENSE.*|.*\.dbc)$"),
]


def _get(url: str, raw: bool = False) -> bytes:
    headers = {"User-Agent": "canscope-fetch"}
    token = os.environ.get("GITHUB_TOKEN")
    if token and "api.github.com" in url:
        headers["Authorization"] = f"Bearer {token}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as resp:
        return resp.read()


def _api(path: str) -> dict:
    return json.loads(_get(f"https://api.github.com/{path}"))


def fetch(name: str, repo: str, expected_license: str, include: str) -> dict:
    info = _api(f"repos/{repo}")
    spdx = (info.get("license") or {}).get("spdx_id")
    if spdx != expected_license:
        raise RuntimeError(f"{repo}: licence is {spdx}, expected {expected_license}; not downloading")
    sha = _api(f"repos/{repo}/commits/{info['default_branch']}")["sha"]
    tree = _api(f"repos/{repo}/git/trees/{sha}?recursive=1")["tree"]
    pattern = re.compile(include)
    paths = [e["path"] for e in tree if e["type"] == "blob" and pattern.match(e["path"])]
    target = DB_DIR / name
    total = 0
    for path in paths:
        data = _get(f"https://raw.githubusercontent.com/{repo}/{sha}/{path}")
        out = target / path
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        total += len(data)
    (target / ".source_commit").write_text(f"{sha}\n", encoding="utf-8")
    print(f"{name}: {len(paths)} files, {total // 1024} KB, {spdx}, {sha[:10]}")
    return {"name": name, "repo": repo, "license": spdx, "commit": sha, "files": len(paths), "kb": total // 1024}


def write_sources(records: list[dict]) -> None:
    index = DB_DIR / "sources.json"
    known = {r["name"]: r for r in json.loads(index.read_text(encoding="utf-8"))} if index.is_file() else {}
    known.update({r["name"]: r for r in records})
    index.write_text(json.dumps(list(known.values()), indent=1), encoding="utf-8")
    lines = ["# Vehicle signal databases", "",
             "Downloaded by `tools/fetch_databases.py`; `tools/build_catalog.py` builds `catalog.json` "
             "(make / model / years -> DBC files) from them.", "",
             "Each folder keeps its own licence file. Copyleft data (GPL, CC-BY-SA) stays under its licence; "
             "canscope's own licence does not apply to any of these files.", "",
             "| Folder | Source | Licence | Commit | Files | Size |", "|---|---|---|---|---|---|"]
    for r in known.values():
        lines.append(f"| `{r['name']}/` | [{r['repo']}](https://github.com/{r['repo']}) | {r['license']} | "
                     f"`{r['commit'][:10]}` | {r['files']} | {r['kb']} KB |")
    lines += ["", "Community reverse-engineered data: signal names, scaling and coverage vary in quality. "
              "Manufacturers do not publish their CAN databases."]
    (DB_DIR / "SOURCES.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str]) -> int:
    wanted = set(argv)
    records, failed = [], []
    for name, repo, lic, include in SOURCES:
        if wanted and name not in wanted:
            continue
        try:
            records.append(fetch(name, repo, lic, include))
        except Exception as exc:  # noqa: BLE001 - report and continue with the other sources
            failed.append(name)
            print(f"{name}: FAILED: {exc}", file=sys.stderr)
    write_sources(records)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
