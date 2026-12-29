"""Stdio MCP server for agents. Run it inside the app's container, next to the running app:

    docker exec -i <container> python scripts/run_mcp.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.mcp_server import build_server, check_ready


def main() -> int:
    # Stdout carries the MCP protocol, so errors go to stderr.
    try:
        check_ready()
    except (RuntimeError, ValueError) as exc:
        print(f"[mcp] {exc}", file=sys.stderr)
        return 1
    build_server().run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
