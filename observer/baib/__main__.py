"""python -m baib --connection FILE call TOOL [--arguments JSON] | mcp"""
import argparse
from pathlib import Path
import sys
from .core import BridgeError, json_bytes, parse_json
from .transport import Client


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--connection", required=True, type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    call = sub.add_parser("call")
    call.add_argument("tool")
    call.add_argument("--arguments", default="{}")
    sub.add_parser("mcp")
    args = parser.parse_args()
    try:
        client = Client.from_file(args.connection)
        if args.command == "mcp":
            from .gateway import MCPServer
            MCPServer(client).serve()
        else:
            result = client.call(args.tool, parse_json(args.arguments.encode("utf-8")))
            sys.stdout.buffer.write(json_bytes(result) + b"\n")
    except BridgeError as exc:
        print(f"{exc.code}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
