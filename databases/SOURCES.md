# Vehicle signal databases

Downloaded by `tools/fetch_databases.py`; `tools/build_catalog.py` builds `catalog.json` (make / model / years -> DBC files) from them.

Each folder keeps its own licence file. Copyleft data (GPL, CC-BY-SA) stays under its licence; canscope's own licence does not apply to any of these files.

| Folder | Source | Licence | Commit | Files | Size |
|---|---|---|---|---|---|
| `opendbc/` | [commaai/opendbc](https://github.com/commaai/opendbc) | MIT | `0f11193e0e` | 168 | 4792 KB |
| `opendbc-archive/` | [sunnypilot/opendbc-archive](https://github.com/sunnypilot/opendbc-archive) | MIT | `529474a50e` | 4 | 290 KB |
| `tesla-model3dbc/` | [joshwardell/model3dbc](https://github.com/joshwardell/model3dbc) | MIT | `c56c113c35` | 2 | 315 KB |
| `tesla-teslax/` | [tesLAXApp/tesLAX-DBCs](https://github.com/tesLAXApp/tesLAX-DBCs) | CC-BY-SA-4.0 | `9ad39da0ab` | 11 | 3870 KB |
| `nissan-leaf/` | [dalathegreat/leaf_can_bus_messages](https://github.com/dalathegreat/leaf_can_bus_messages) | GPL-3.0 | `6eca0f8d2f` | 7 | 232 KB |
| `hyundai-kona-ev/` | [projectgus/kona-ev-dbc](https://github.com/projectgus/kona-ev-dbc) | MIT | `0b569b9ce0` | 5 | 46 KB |
| `mazda-nd/` | [berumiya/CAN_DBC_6thGenMazda](https://github.com/berumiya/CAN_DBC_6thGenMazda) | CC-BY-4.0 | `3f54198ed2` | 3 | 39 KB |
| `bmw-e39-e90/` | [nberlette/canbus](https://github.com/nberlette/canbus) | MIT | `719953b664` | 6 | 57 KB |
| `savvycan-examples/` | [collin80/SavvyCAN](https://github.com/collin80/SavvyCAN) | MIT | `39045e315d` | 4 | 273 KB |
| `smart-450/` | [smarteng21/SmartCarDBC](https://github.com/smarteng21/SmartCarDBC) | MIT | `0d5e8eeaa2` | 2 | 8 KB |

Community reverse-engineered data: signal names, scaling and coverage vary in quality. Manufacturers do not publish their CAN databases.

## Vehicle lists (every car in the selector)

| Folder | Source | Licence |
|---|---|---|
| `vehicle-lists/wikidata_models.json` | Wikidata automobile models, worldwide (`tools/fetch_vehicle_lists.py`) | CC0 |
| `vehicle-lists/nhtsa_vpic.json` (optional, `--vpic`) | NHTSA vPIC, US models per model year | Public domain (US government) |

`all_vehicles.json` lists every model. A car without a verified signal database gets candidate databases from the same
brand and the closest model years (unverified: confirm them with *Find matching database* on the car), and OBD-II
diagnostics from 1996. Many Wikidata models have no recorded production years; those are marked in the notes.
