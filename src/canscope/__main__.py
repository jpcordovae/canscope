"""canscope command line.

    canscope drivers                         list backends, capabilities and availability
    canscope detect                          list connected hardware and the URI to open it
    canscope dump URI [--log FILE]           print (and optionally log) bus traffic
    canscope send URI ID#DATA [-n N -p MS]   transmit a frame (candump/cansend syntax)
    canscope replay URI FILE [--speed X]     replay a candump log with original timing
    canscope evidence FILE [--dbc FILE]      analyse a log and pack the findings with their evidence
    canscope verify PACK [--log FILE]        check an evidence pack
    canscope mcp [--root FOLDER]             read-only MCP server over logs (needs canscope[mcp])
    canscope gui [--demo | --uri URI | --log FILE]   analyzer GUI (needs canscope[gui])
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from . import __version__
from .drivers import DriverError, detect_devices, drivers, open_bus
from .frame import CanFrame
from .logfile import format_frame, parse_line, read_log


def parse_cansend(text: str) -> CanFrame:
    """'123#DEADBEEF', '12345678#01', '123#R', '123##1AABB' -> CanFrame."""
    frame = parse_line(f"(0.0) cli {text}")
    if frame is None:
        raise argparse.ArgumentTypeError(f"bad frame {text!r} (expected e.g. 123#DEADBEEF)")
    return frame


def cmd_drivers(_: argparse.Namespace) -> int:
    for name, cls in sorted(drivers().items()):
        ok, reason = cls.is_available()
        caps = ", ".join(c.name.lower() for c in type(cls.capabilities) if c in cls.capabilities and c.name) or "-"
        status = "available" if ok else f"unavailable ({reason})"
        print(f"{name:<12} {status:<45} {caps}\n             {cls.description}")
    return 0


def cmd_detect(_: argparse.Namespace) -> int:
    devices = detect_devices()
    if not devices:
        print("no CAN hardware detected (SLCAN adapters with unknown USB ids can still be opened by URI)")
    for dev in devices:
        print(f"{dev.uri:<35} {dev.description}")
    return 0


def cmd_dump(args: argparse.Namespace) -> int:
    log = open(args.log, "w", encoding="ascii") if args.log else None
    count = 0
    try:
        with open_bus(args.uri) as bus:
            start = time.monotonic()
            while args.duration is None or time.monotonic() - start < args.duration:
                frame = bus.recv(timeout=0.2)
                if frame is None:
                    continue
                line = format_frame(frame)
                print(line, flush=True)
                if log:
                    log.write(line + "\n")
                count += 1
                if args.count and count >= args.count:
                    break
    except KeyboardInterrupt:
        pass
    finally:
        if log:
            log.close()
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    with open_bus(args.uri) as bus:
        for i in range(args.count):
            bus.send(args.frame)
            if i + 1 < args.count:
                time.sleep(args.period / 1000.0)
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    frames = list(read_log(args.file))
    if not frames:
        print("log is empty")
        return 1
    with open_bus(args.uri) as bus:
        t0_log, t0 = frames[0].timestamp, time.monotonic()
        for frame in frames:
            delay = (frame.timestamp - t0_log) / args.speed - (time.monotonic() - t0)
            if delay > 0:
                time.sleep(delay)
            bus.send(frame)
    print(f"replayed {len(frames)} frames")
    return 0


def cmd_evidence(args: argparse.Namespace) -> int:
    from .evidence import LogAnalysis, write_pack

    out = args.output or args.file.with_name(args.file.stem + "-evidence.zip")
    try:
        log = LogAnalysis(args.file, args.dbc, args.bitrate, args.private)
        write_pack(log, out)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for f in log.findings()[0]:
        print(f"{f.id:<4} {f.severity:<8} {f.text}  [{', '.join(f.evidence)}]")
    print(f"evidence pack: {out}")
    if args.private:
        print("it contains private data: the full log, the VIN and any recorded positions")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    from .evidence import verify_pack

    try:
        problems = verify_pack(args.pack, args.log)
    except OSError as exc:
        problems = [str(exc)]
    print("\n".join(problems) if problems else "OK: every file matches the manifest"
          + (" and the log is the original" if args.log else ""))
    return 1 if problems else 0


def cmd_mcp(args: argparse.Namespace) -> int:
    try:
        from .mcp_server import run
    except ImportError:
        print('error: the MCP server needs: pip install "canscope[mcp]"', file=sys.stderr)
        return 1
    return run(args.root)


def cmd_gui(args: argparse.Namespace) -> int:
    try:
        from .gui import run
    except ImportError:
        print('error: the GUI needs Dear PyGui: pip install "canscope[gui]"', file=sys.stderr)
        return 1
    return run(demo=args.demo, uri=args.uri, log=args.log)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="canscope", description="Hardware-independent CAN bus analyzer")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("drivers", help="list backends").set_defaults(func=cmd_drivers)
    sub.add_parser("detect", help="list connected hardware").set_defaults(func=cmd_detect)

    p = sub.add_parser("dump", help="print bus traffic")
    p.add_argument("uri")
    p.add_argument("--log", help="also write a candump-format log file")
    p.add_argument("--count", type=int, help="stop after N frames")
    p.add_argument("--duration", type=float, help="stop after N seconds")
    p.set_defaults(func=cmd_dump)

    p = sub.add_parser("send", help="transmit a frame")
    p.add_argument("uri")
    p.add_argument("frame", type=parse_cansend)
    p.add_argument("-n", "--count", type=int, default=1)
    p.add_argument("-p", "--period", type=float, default=100.0, help="ms between repetitions")
    p.set_defaults(func=cmd_send)

    p = sub.add_parser("replay", help="replay a candump log")
    p.add_argument("uri")
    p.add_argument("file")
    p.add_argument("--speed", type=float, default=1.0)
    p.set_defaults(func=cmd_replay)

    p = sub.add_parser("evidence", help="analyse a log and pack the findings with their evidence")
    p.add_argument("file", type=Path)
    p.add_argument("--dbc", type=Path, action="append", default=[], help="signal database (can be repeated)")
    p.add_argument("-o", "--output", type=Path, help="default: <log>-evidence.zip next to the log")
    p.add_argument("--bitrate", type=int, default=500_000, help="for the bus load; logs do not store it")
    p.add_argument("--private", action="store_true", help="include the full log, the VIN and recorded positions")
    p.set_defaults(func=cmd_evidence)

    p = sub.add_parser("verify", help="check an evidence pack")
    p.add_argument("pack", type=Path)
    p.add_argument("--log", type=Path, help="also check that this is the log it was made from")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("mcp", help="read-only MCP server over recorded logs (stdio)")
    p.add_argument("--root", type=Path, default=Path("."), help="only logs in this folder can be read")
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser("gui", help="analyzer GUI")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--demo", action="store_true", help="start with the simulated demo network")
    group.add_argument("--uri", help="connect to this device on start")
    group.add_argument("--log", help="open this candump log for offline analysis")
    p.set_defaults(func=cmd_gui)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except DriverError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
