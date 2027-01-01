# canscope UI specification

Functional target: the everyday analysis/debug workflow of commercial CAN analyzers (Vector CANalyzer/CANoe being
the reference), re-designed for open hardware. This document describes *our* features; names, layout and wording
are our own.

## Workflow
Source (hardware online, or a log file offline) → filters → analysis views (Trace, Statistics, Graphics, Data) →
optional logging. A separate transmit path (Transmit list, Replay) goes back to the hardware.

## Priorities
| Feature | What it does | Priority | Status |
|---|---|---|---|
| Trace: chronological | Timestamped Rx/Tx/error rows, pause, clear, hex/dec | P1 | v0.2 |
| Trace: fixed (per ID) | One row per ID, overwritten; Δt = cycle time, count, changed bytes | P1 | v0.2 |
| Time modes | Absolute / relative to measurement start / Δ to previous row | P1 | v0.2 |
| Search + filters | Text search; pass/stop ID ranges, Rx/Tx, error frames | P1 | v0.2 |
| Bus statistics | Load % (current/peak), frames/s, std/ext/remote/error counts | P1 | v0.2 |
| Channel setup | Driver/URI, bit rate, CAN FD, listen-only, detected hardware | P1 | v0.2 |
| Transmit list | Manual and periodic frames, edit ID/data/cycle | P1 | v0.2 |
| Logging + offline | Record to candump log; open a log and analyse offline | P1 | v0.2 |
| Console | System messages (connect, errors, logging, drops) | P1 | v0.2 |
| DBC decoding | Message/signal names, physical values, expandable rows | P1 | v0.3 Signals tab; names and expandable rows in Trace after v0.4 |
| Vehicle selection + OBD-II diagnostics | Make/model/year catalog, live PIDs, trouble codes, VIN, findings | user request | v0.3 |
| Y scale hold/freeze, value table | Stable axes from captured min/max, current/min/max table | user request | v0.3 |
| Resume live + zoom section | LIVE / Resume live button; movable window on the main plots with a linked zoom plot | user request | after v0.4 |
| Graphics | Values over time, cursors, zoom | P2 | v0.2 (byte plots) |
| ID list with copy to Graphics | Select captured IDs, copy, paste into Graphics | user request | v0.2 |
| Data/watch table | Signal values with staleness | P2 | – |
| Per-ID timing (jitter) | Count, mean, min, max interval | P2 | v0.2 (in fixed view) |
| Triggered logging | Pre/post-trigger capture around an event | P2 | – |
| Replay to bus | Retransmit a log with original timing | P2 | CLI |
| Drive recording (GPS / IMU) + trip analysis | Phone or NMEA GPS, track, speed, harsh events, fuel | user request | v0.4 |
| ISO-TP / J1939 decoding | Reassembly, PGN/SA/DA columns | P2 | – |
| Markers, Trace↔Graphics sync | Tag times, linked cursors | P2 | – |
| Timing diagram, signal generators, scope | Advanced | P3 | – |

## Layout
- **Toolbar:** three named groups: Connection (URI, bit rate, listen-only, Connect, Demo), Log (Record, Open), Display (Pause, Clear).
- **Left:** detected hardware, filters.
- **Centre tabs:** Trace (Chronological / Fixed), IDs, Signals, Diagnostics, Drive, Graphics.
- **Graphics:** Time and Measure controls above the plots; signals, plots and Y scales in a setup panel beside them.
- **Right:** Bus statistics.
- **Bottom tabs:** Transmit list, Values, Console.
- **Status bar:** measurement time, frames/s, buffered frames, dropped, logging file.
- The View menu hides the left, right and bottom panels (remembered between sessions).

## Visual rules (`gui_style.py`)
- Control outlines have at least 3:1 contrast with the panel (WCAG 1.4.11) and text at least 4.5:1 (WCAG 1.4.3); tested.
- Buttons are lighter than the panel and fields are darker, so they do not look alike.
- Blue: main action of a group. Green: running. Amber: view stopped. Red: recording (bright) or removes something (dark).
  The label changes as well, so colour is never the only cue.
- Related controls sit together under a caption; at most three groups per row, separated by a line.
- One level of folding at most: rarely used options (adding a signal by hand) are folded, everything else is visible.
