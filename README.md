# canscope

[![CI](https://github.com/jpcordovae/canscope/actions/workflows/ci.yml/badge.svg)](https://github.com/jpcordovae/canscope/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![License: PolyForm Noncommercial](https://img.shields.io/badge/license-PolyForm%20Noncommercial-orange)

A source-available **CAN bus analyzer**, free for noncommercial use, built around one hardware-independent driver interface. The goal is the
everyday analysis and debugging workflow of commercial tools (trace, statistics, transmit, logging, replay) on the
low-cost open hardware people actually use: CANable, candleLight, CANtact, USBtin, PiCAN/MCP2515, ESP32.

> Status: **v0.4**: drivers for the common open hardware, analyzer GUI, vehicle signal databases
> (422 vehicles, 43 makes), OBD-II diagnostics and drive recording with phone GPS / IMU.

![Trace window with the demo network](docs/img/trace.png)

## Analyzer GUI

```bash
pip install "canscope[gui]"
canscope gui --demo                          # simulated network, no hardware needed
canscope gui --uri "slcan://COM5?bitrate=250000&listen_only=1"
canscope gui --log trace.log                 # offline analysis of a recorded log
```

The GUI covers the everyday debugging workflow of commercial CAN analyzers (see [docs/UI_SPEC.md](docs/UI_SPEC.md)):

| View | What it gives you |
|---|---|
| **Trace: chronological** | Every frame with time (relative, absolute, or delta to the previous row), channel, ID, Rx/Tx, type (CAN, FD, RTR, error), DLC, data in hex or decimal, and ASCII. Tx rows are blue and error frames red. Search by ID or data. Pausing freezes the view while capture continues. With a vehicle or DBC loaded, each frame shows its message name; click a row to see its decoded signals, or tick **Show signals** for all. Search also finds message and signal names. |
| **Trace: fixed** | One row per ID, updated in place, with smoothed cycle time, min/max interval (jitter) and count. Changed bytes are highlighted, which is the fastest way to find which frame carries a value. Names and decoded signals as above, with live values. |
| **IDs** | Every captured ID with its frame type, DLC, count, cycle time and last data. Click rows to select, then **Plot selected** (all their bytes go to Graphics) or copy with Ctrl+C. Right-click a row to plot just that ID. |
| **Signals** | Choose a vehicle by make, model and year, or load any DBC file. Every signal is listed with its live decoded value (including value-table text), unit, range and comment. Select and **Plot selected**, or copy and paste into Graphics. Uses canscope's own DBC reader: Intel/Motorola, signed, multiplexed, value tables. |
| **Diagnostics (OBD-II)** | Works on any car with OBD-II over CAN: supported-PID scan, live data polling (rpm, speed, temperatures, fuel trims, MAF, voltage, ...), stored/pending/permanent trouble codes with meanings, VIN (multi-frame ISO-TP), clearing codes after confirmation, and automatic findings (check-engine light, lean/rich trims, charging voltage, overheating). |
| **Values** | Current, minimum and maximum of every plotted signal; min/max are captured automatically. |
| **Drive** | GPS and IMU from an Android phone (the Sensor Logger app's HTTP push) or any NMEA GPS (TCP, UDP or serial). Shows the live track, GPS vs OBD speed and acceleration. **Record** saves CAN, GPS and IMU together (`.log` + `.sensors.jsonl`). **Analyze trip** reports distance, speeds, acceleration and braking, harsh events with location, idling, fuel used and consumption (OBD fuel rate or MAF), and findings such as a speedometer that disagrees with GPS. |
| **Graphics** | Up to 8 stacked plots that share a linked time axis, each with up to three Y axes. Byte-aligned signals are defined by start byte, length, endianness, sign, scale and offset. While **LIVE**, the plots scroll with new data (10 s window by default, 0 = everything captured). Zooming or panning stops the view where you put it; **Resume live** (or the End key) goes back to the newest data. **Zoom section** opens a second plot of just the shaded window on the main plots: drag or resize the window, pan or zoom the second plot, or type the start and length. The main plots can stay live meanwhile, and **Move with live** makes the section travel with them. Each Y axis has its own scale mode: **Hold min/max** (the default: the axis spans every value seen, so it never jumps), **Auto**, or **Manual**; **Freeze** copies the captured min/max into Manual. Click a signal chip to move it to another plot or axis. Two cursors show Δt and each signal's value at both cursors. **Paste IDs** brings in the copied IDs: plot all their bytes at once (one Y axis per ID), or pick one to define a multi-byte signal. Click a legend entry to hide a line. |
| **Bus statistics** | Bus load (current and peak) and frames/s; counts of standard, extended, remote, CAN FD and error frames; IDs seen; host-side drops; a 60 s load history. |
| **Transmit list** | Manual and cyclic frames with editable ID, data and cycle time, and a per-frame sent counter. |
| **Filters** | Pass or stop by ID ranges (`100-1FF, 7E8`), plus Rx, Tx and error-frame toggles. They are applied to the views, so changing a filter is retroactive. |
| **Logging and offline** | Record to a candump log; open a log for offline analysis; save the trace. |
| **Console** | Connection, logging and error messages. |

<p>
<img src="docs/img/fixed.png" width="49%" alt="Fixed per-ID trace with decoded CAN and J1939 messages">
<img src="docs/img/graphics.png" width="49%" alt="Live signal plots with cursors and a zoom section">
</p>

The **View** menu hides the side and bottom panels, and **Hide setup** hides the signal / Y scale panel of Graphics,
to leave more room for the data.

The device, bit rate, listen-only mode, hidden panels, selected vehicle and phone / GPS sources are remembered between
sessions (`settings.json` in `%APPDATA%\canscope` or `~/.config/canscope`).

The demo network simulates a handful of ECUs with invented frames, plus two frames that follow public SAE J1939
layouts (EEC1 engine speed and CCVS vehicle speed), so the views have realistic traffic to work on.

## Supported hardware

| Backend | URI | Hardware | Platforms |
|---|---|---|---|
| `slcan` | `slcan://COM5?bitrate=500000` | CANable (slcan firmware), CANtact, USBtin, Lawicel CANUSB, ESP32/Arduino/STM32 slcan sketches; CAN FD on CANable 2.0 | Windows, Linux, macOS |
| `gs_usb` | `gs_usb://0?bitrate=500000` | CANable / candleLight / CANtact Pro with candleLight firmware, native over USB (`pip install "canscope[gs_usb]"`) | Windows, Linux, macOS |
| `gvret` | `gvret://COM7?bitrate=500000&bus=0` | SavvyCAN's GVRET protocol: Macchina M2, ESP32RET and other ESP32 / Due / Teensy boards | Windows, Linux, macOS |
| `elm327` | `elm327://COM6?bitrate=500000` | ELM327 / STN11xx OBD dongles, USB or Bluetooth: diagnostics and light monitoring | Windows, Linux, macOS |
| `socketcan` | `socketcan://can0` | Anything with a Linux kernel driver: candleLight / CANable (gs_usb), PiCAN and MCP2515 HATs, PCAN-USB, Kvaser, on-board controllers, `vcan` | Linux |
| `python-can` | `python-can://gs_usb?index=0`, `python-can://pcan:PCAN_USBBUS1` | Every interface python-can supports: gs_usb on Windows, PEAK, Kvaser, Vector, IXXAT, NI-XNET, … | per interface |
| `virtual` | `virtual://demo` | In-process virtual bus for tests and simulation | all |

`canscope detect` recognises CANable, CANtact, USBtin and CANUSB (SLCAN) and candleLight / gs_usb adapters by
USB VID:PID and lists SocketCAN interfaces. Common URI options: `bitrate`, `fd=1`, `data_bitrate`, `listen_only=1` (silent mode, safe on a vehicle
bus) and `receive_own_messages=1`.

## Vehicle signal databases

`databases/` holds openly licensed, community reverse-engineered DBC collections: opendbc (MIT; Toyota/Lexus,
Honda/Acura, Hyundai/Kia/Genesis, VW group, GM, Ford, Stellantis, Subaru, Nissan, Mazda, Tesla, Rivian, PSA, BYD,
MG and more), Tesla Model 3/Y/S/X, Nissan Leaf, Hyundai Kona EV, Mazda MX-5 ND, BMW E39/E90, Smart 450 and others.
`tools/fetch_databases.py` downloads them pinned to a commit after checking each licence; `tools/build_catalog.py`
turns them into `catalog.json` (make / model / years -> DBC files) for the vehicle selector. See
[databases/SOURCES.md](databases/SOURCES.md) for sources and licences; copyleft files keep their own licence.

Manufacturers do not publish their CAN databases, so no open collection covers every car: coverage is deepest for
2016+ models of the brands above, and the signals are the commonly needed ones (speeds, steering, pedals, gear,
doors, ...). OBD-II diagnostics work on practically any car regardless. Many recent cars also put a gateway
between the OBD port and the internal buses, so raw signals may need a direct bus connection.

## Command line

```bash
pip install canscope              # core (SLCAN, SocketCAN, virtual)
pip install "canscope[python-can]" # + PEAK, Kvaser, Vector, gs_usb on Windows, ...

canscope drivers                           # backends, capabilities, availability
canscope detect                            # connected hardware and the URI to open it
canscope dump slcan://COM5?bitrate=250000 --log trace.log
canscope send socketcan://can0 18FEF100#0102030405060708 -n 10 -p 100
canscope replay socketcan://vcan0 trace.log --speed 2
canscope evidence trace.log --dbc car.dbc  # findings + the frames behind them, in one zip
canscope verify trace-evidence.zip --log trace.log
canscope mcp --root my-logs                # read-only MCP server over recorded logs
```

Frames and logs use the Linux `candump -l` format, so traces interoperate with can-utils and Wireshark.

## Diagnosing a log

**Evidence pack.** `canscope evidence trace.log` runs a few conservative checks (trouble codes, check-engine light,
coolant temperature, charging voltage, fuel trims, interrupted or stopped messages, error frames) and writes
`trace-evidence.zip`: an HTML report, the log lines behind every finding, the same data as JSON and CSV, what the log
*cannot* tell, and SHA-256 checksums of every file and of the original log. `canscope verify` checks them. The checksums
show that nothing changed; they do not prove who made the pack. The VIN is hidden in diagnostic answers, positions are
left out, and the full log is not included, unless you add `--private`.

**MCP server.** Lets an AI assistant query recorded logs. It has nine tools, all read-only: it cannot write files, open a
CAN device, transmit or clear codes, and it reads logs only from the folder given with `--root`. What the assistant
asks for (decoded values, log lines) is sent to the assistant's provider. Needs Python 3.11 or newer.

```bash
pip install "canscope[mcp]"
claude mcp add canscope -- canscope mcp --root /path/to/logs     # Claude Code
```

**Skill.** [`.claude/skills/diagnose-log`](.claude/skills/diagnose-log/SKILL.md) teaches Claude the method: read the
limits first, follow the time line, cite time and line, separate measured from inferred, test other explanations. In
this folder just say "diagnose this log"; to have it everywhere, copy the folder to `~/.claude/skills/`.

## Library

```python
from canscope import open_bus, CanFrame

with open_bus("slcan://COM5?bitrate=500000&listen_only=1") as bus:
    for frame in bus:            # yields frames until closed
        print(frame)             # 18FEF100  [8]  01 02 03 04 05 06 07 08
```

## Architecture

```mermaid
flowchart LR
    subgraph app[Applications]
        CLI[CLI: dump / send / replay]
        GUI[Analyzer GUI<br/>trace, fixed view, graphics,<br/>statistics, transmit, logging]
    end
    subgraph core[canscope core]
        REG[Driver registry<br/>URI parsing, plugins]
        IF[CanDriver interface<br/>open / send / recv / close<br/>capabilities, detect]
        MEAS[Measurement<br/>reader thread, history,<br/>filters, transmit list]
        STATS[BusStatistics<br/>per-ID period, bus load]
        LOG[candump log<br/>read / write]
    end
    subgraph drivers[Backends]
        SL[slcan]
        SC[socketcan]
        PC[python-can bridge]
        VI[virtual]
        PL[third-party plugins]
    end
    CLI --> REG
    GUI --> MEAS --> REG
    MEAS --> STATS & LOG
    REG --> IF
    IF --- SL & SC & PC & VI & PL
    SL --- HW1[(CANable / CANtact / USBtin / ESP32)]
    SC --- HW2[(gs_usb / MCP2515 / PCAN / vcan)]
    PC --- HW3[(PEAK / Kvaser / Vector / IXXAT)]
```

Every backend implements the same small interface (`CanDriver`): `_open_impl`, `_close_impl`, `_send_impl`,
`_recv_impl(timeout)`, plus class-level `capabilities` (CAN FD, listen-only, software bit rate, hardware timestamps,
error frames) and optional `is_available()` / `detect()`. The base class enforces the common rules: no transmit in
listen-only mode, no CAN FD on classic-only hardware, and errors raised as `DriverError`.

## Adding a hardware driver

```python
from canscope.drivers import register_driver
from canscope.drivers.base import CanDriver, Capability

@register_driver
class MyAdapter(CanDriver):
    name = "myadapter"                       # URI scheme: myadapter://...
    description = "My USB-CAN adapter"
    capabilities = Capability.SET_BITRATE | Capability.LISTEN_ONLY

    def _open_impl(self): ...                # use self.channel, self.config.bitrate, self.options
    def _close_impl(self): ...
    def _send_impl(self, frame): ...
    def _recv_impl(self, timeout): ...       # return CanFrame or None on timeout
```

External packages can register drivers without touching canscope through the `canscope.drivers` entry-point group.

## Roadmap

- More databases: PSA-RE (Peugeot / Citroen, YAML to DBC converter), UDS / manufacturer PID lists for EVs
- Map tiles behind the drive track; plotting GPS / IMU channels in Graphics
- Symbolic transmit list (set signal values instead of bytes)
- Trace detail pane, markers, Trace and Graphics cursor sync, triggered logging (pre/post trigger)
- Offline playback controls (step, animate) and replay from the GUI
- More native drivers: gs_usb over libusb (Windows without python-can), Waveshare USB-CAN-A, ESP32 TWAI over USB,
  Microchip CAN Bus Analyzer
- J1939 multi-packet messages and PGN / source address columns (single J1939 messages already decode through a DBC);
  ISO-TP decoding outside OBD-II

## Development

```bash
pip install -e ".[dev,python-can]"      # dev includes Dear PyGui
pytest            # 102 tests (the GUI is smoke-tested headless); CANSCOPE_VCAN=vcan0 adds the SocketCAN test
ruff check src tests
```

## License

[PolyForm Noncommercial 1.0.0](LICENSE): free to use, study, change and share for noncommercial purposes. Commercial use
is not permitted; for a commercial licence, contact the author.

This covers canscope's own code. The third-party files in `databases/` keep their own licences, listed in
[databases/SOURCES.md](databases/SOURCES.md).
