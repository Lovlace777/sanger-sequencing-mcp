"""Real stdio initialization/tool discovery, live read, and local ABI reading."""
import asyncio
import json
import sys
from datetime import timedelta
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    root = Path(__file__).resolve().parents[1]
    params = StdioServerParameters(command=sys.executable, args=["-u", str(root / "server.py")], cwd=str(root),
                                   env={"PYTHONUTF8": "1"})
    result = {}
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer, read_timeout_seconds=timedelta(seconds=25)) as session:
            await session.initialize()
            print("initialized", file=sys.stderr, flush=True)
            tools = await session.list_tools()
            result["tools"] = [t.name for t in tools.tools]
            assert len(result["tools"]) == 7
            for provider in ("bgi", "tsingke"):
                called = await session.call_tool("sequencing_status", {"provider": provider})
                value = json.loads(called.content[0].text)
                assert value["ok"], value
                result[provider] = value["data"]
                print(f"{provider} live read passed", file=sys.stderr, flush=True)
            files = await session.call_tool("sequencing_local_files", {"provider": "bgi"})
            data = json.loads(files.content[0].text)
            print("local files listed", file=sys.stderr, flush=True)
            archives = next(o["archives"] for o in data["data"]["orders"] if o["archives"])
            entry = archives[-1]
            member = next(f["name"] for f in entry["files"] if f["name"].endswith(".ab1"))
            sequence = await session.call_tool("sequencing_read_result", {"archive_path": entry["path"], "member": member})
            value = json.loads(sequence.content[0].text)
            print("ABI read returned", file=sys.stderr, flush=True)
            assert value["ok"], value
            result["abi_check"] = {k: v for k, v in value["data"].items() if k != "sequence"}
            denied = await session.call_tool("sequencing_download_order", {"provider": "bgi", "order": "not-an-owned-order"})
            value = json.loads(denied.content[0].text)
            assert not value["ok"] and value["error"]["code"] == "order_not_found"
            result["unowned_order_rejected"] = True
            print("all MCP calls passed", file=sys.stderr, flush=True)
    target = root / "evidence" / "mcp_smoke.json"
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
