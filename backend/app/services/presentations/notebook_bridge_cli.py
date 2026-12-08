"""Standard-library client for a presentation run's local notebook bridge."""

import argparse
import json
import os
import socket
import sys

_TIMEOUT_SECONDS = 60


def main() -> int:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("search").add_argument("--query", required=True)
    commands.add_parser("fetch-image").add_argument("--asset-id", required=True)
    args = parser.parse_args()
    path = os.environ.get("PPT_NOTEBOOK_BRIDGE_SOCKET")
    token = os.environ.get("PPT_NOTEBOOK_BRIDGE_TOKEN")
    if not path or not token:
        response = {"ok": False, "error": "bridge_unavailable"}
    else:
        request = (
            {"action": "search", "query": args.query} if args.command == "search"
            else {"action": "fetch_image", "asset_id": args.asset_id}
        )
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(_TIMEOUT_SECONDS)
                connection.connect(path)
                connection.sendall(json.dumps({**request, "token": token}).encode("utf-8") + b"\n")
                with connection.makefile("rb") as stream:
                    response = json.loads(stream.readline())
            if not isinstance(response, dict):
                raise ValueError
        except (OSError, ValueError, RecursionError):
            response = {"ok": False, "error": "bridge_unavailable"}
    print(json.dumps(response, ensure_ascii=False))
    return 0 if response.get("ok") is True else 1


if __name__ == "__main__":
    sys.exit(main())
