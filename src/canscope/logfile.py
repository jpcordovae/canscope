"""Reading and writing traces in the Linux `candump -l` log format (also read by Wireshark/can-utils).

    (1700000000.123456) can0 123#DEADBEEF        classic data
    (1700000000.123456) can0 12345678#0102        extended (8 hex digits)
    (1700000000.123456) can0 123#R4              remote frame, DLC 4
    (1700000000.123456) can0 20000080#            error frame (error flag 0x20000000 + error class)
    (1700000000.123456) can0 123##1AABBCC          CAN FD, flags nibble (1 = BRS) then data
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import TextIO

from .frame import CanFrame

ERROR_FLAG = 0x20000000
_LINE = re.compile(r"^\((?P<ts>[\d.]+)\)\s+(?P<chan>\S+)\s+(?P<id>[0-9A-Fa-f]+)#(?P<body>.*)$")


def format_frame(frame: CanFrame, channel: str | None = None) -> str:
    chan = channel or frame.channel or "can0"
    ident = f"{frame.arbitration_id:08X}" if frame.is_extended else f"{frame.arbitration_id:03X}"
    if frame.is_error:
        ident = f"{ERROR_FLAG | frame.arbitration_id:08X}"
    if frame.is_fd:
        body = f"#{1 if frame.bitrate_switch else 0:X}{frame.data.hex().upper()}"
    elif frame.is_remote:
        body = f"R{frame.dlc}" if frame.dlc else "R"
    else:
        body = frame.data.hex().upper()
    return f"({frame.timestamp:.6f}) {chan} {ident}#{body}"


def parse_line(line: str) -> CanFrame | None:
    match = _LINE.match(line.strip())
    if not match:
        return None
    ident_text, body = match["id"], match["body"]
    if len(ident_text) == 8 and int(ident_text, 16) & 0xE0000000 == ERROR_FLAG:
        ident = int(ident_text, 16) & 0x1FFFFFFF
        return CanFrame(ident, bytes.fromhex(body), is_extended=ident > 0x7FF, is_error=True,
                        timestamp=float(match["ts"]), channel=match["chan"])
    extended = len(ident_text) > 3
    common = dict(arbitration_id=int(ident_text, 16), is_extended=extended,
                  timestamp=float(match["ts"]), channel=match["chan"])
    if body.startswith("#"):
        flags = int(body[1], 16) if len(body) > 1 else 0
        return CanFrame(data=bytes.fromhex(body[2:]), is_fd=True, bitrate_switch=bool(flags & 1), **common)
    if body.upper().startswith("R"):
        dlc = int(body[1:]) if len(body) > 1 else 0
        return CanFrame(is_remote=True, dlc=dlc, **common)
    return CanFrame(data=bytes.fromhex(body), **common)


def read_log(source: str | Path | TextIO) -> Iterator[CanFrame]:
    if isinstance(source, (str, Path)):
        with open(source, encoding="ascii") as fh:
            yield from read_log(fh)
        return
    for line in source:
        frame = parse_line(line)
        if frame is not None:
            yield frame


def write_log(frames: Iterable[CanFrame], target: str | Path | TextIO) -> int:
    if isinstance(target, (str, Path)):
        with open(target, "w", encoding="ascii") as fh:
            return write_log(frames, fh)
    count = 0
    for frame in frames:
        target.write(format_frame(frame) + "\n")
        count += 1
    return count
