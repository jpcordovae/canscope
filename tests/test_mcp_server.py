import ast
import asyncio
import hashlib
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")
from mcp import Client, StdioServerParameters  # noqa: E402
from test_evidence import VIN, healthy, isotp, reply, save  # noqa: E402

import canscope.mcp_server as mcp_server  # noqa: E402
from canscope.mcp_server import create_server  # noqa: E402


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "logs"
    folder.mkdir()
    save(folder / "hot.log", healthy() + [reply(3.5, 0x41, 0x05, 160)] + isotp(1.005, b"\x49\x02\x01" + VIN.encode()))
    save(tmp_path / "outside.log", healthy(1))
    (folder / "own.dbc").write_text('BO_ 256 Msg: 2 ECU\n SG_ Counter : 0|8@1+ (1,0) [0|255] "" ECU\n')
    (tmp_path / "outside.dbc").write_text("")
    return folder


def snapshot(folder):
    return {p: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in folder.rglob("*") if p.is_file()}


CALLS = [("list_logs", {}), ("overview", {"log": "hot.log"}), ("match_databases", {"log": "hot.log"}),
         ("findings", {"log": "hot.log"}), ("obd_data", {"log": "hot.log"}), ("message_timing", {"log": "hot.log"}),
         ("list_signals", {"log": "hot.log", "dbc": "logs:own.dbc"}),
         ("signal_values", {"log": "hot.log", "name": "Msg.Counter", "dbc": "logs:own.dbc", "points": 20}),
         ("raw_frames", {"log": "hot.log", "can_id": "7E8", "limit": 200})]


async def exercise(target):
    out = {}
    async with Client(target) as client:
        tools = (await client.list_tools()).tools
        for name, args in CALLS:
            result = await client.call_tool(name, args)
            assert not result.is_error, (name, result.content)
            out[name] = json.loads(result.content[0].text)
    return tools, out


def check(tools, out):
    assert {t.name for t in tools} == {name for name, _ in CALLS}
    assert all(t.annotations.read_only_hint and not t.annotations.destructive_hint for t in tools)
    assert [x["name"] for x in out["list_logs"]["logs"]] == ["hot.log"]
    assert out["findings"]["findings"][0]["text"] == "Coolant reached 120 °C."
    assert out["signal_values"]["thinned"] and len(out["signal_values"]["values"]) <= 20
    assert VIN[4:11].encode().hex().upper() not in json.dumps(out) and VIN[4:] not in json.dumps(out)


def test_tools_in_process_change_nothing(root):
    before = snapshot(root.parent)
    check(*asyncio.run(exercise(create_server(root))))
    assert snapshot(root.parent) == before


def test_real_client_over_stdio(root):
    server = StdioServerParameters(command=sys.executable, args=["-m", "canscope", "mcp", "--root", str(root)])
    check(*asyncio.run(asyncio.wait_for(exercise(server), 60)))


@pytest.mark.parametrize("args", [
    {"log": "../outside.log"}, {"log": "own.dbc"}, {"log": "missing.log"},
    {"log": "hot.log", "dbc": "logs:../outside.dbc"},
    {"log": "hot.log", "dbc": "C:/Windows/win.ini"}, {"log": "hot.log", "dbc": "databases:../README.md"}])
def test_other_files_are_refused(root, args):
    if args["log"] == "../outside.log":
        args = {"log": str(root.parent / "outside.log")} if sys.platform == "win32" else args

    async def call():
        async with Client(create_server(root)) as client:
            return await client.call_tool("overview", args)
    result = asyncio.run(call())
    assert result.is_error and "named" in result.content[0].text


def test_server_code_has_no_way_to_transmit_or_write():
    """The server and what it is built on must not import drivers or the measurement."""
    package = Path(mcp_server.__file__).parent
    for name in ("mcp_server.py", "evidence.py"):
        tree = ast.parse((package / name).read_text(encoding="utf-8"))
        imported = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        assert not {m for m in imported if m.startswith(("drivers", "analysis"))}
    source = (package / "mcp_server.py").read_text(encoding="utf-8")
    assert not any(word in source for word in ("write_pack", "write_text", "write_bytes", "open(\"", ".unlink"))
