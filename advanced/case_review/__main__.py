"""Chạy server case-review.

    python -m advanced.case_review host  [--port 8003]   # mini host có UI: mở http://127.0.0.1:8003
    python -m advanced.case_review serve [--port 8002]   # MCP Streamable HTTP cho host bên ngoài
                                                          # (vd examples/basic-host của ext-apps)
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import uvicorn
from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from .server import UI_URI, build_server

HOST_HTML = Path(__file__).with_name("host.html")


def host_app(root: Path) -> Starlette:
    """Mini host: trang web + proxy tools/call tới server qua MCP client in-process."""
    server = build_server(root)

    async def page(_: Request) -> HTMLResponse:
        return HTMLResponse(HOST_HTML.read_text(encoding="utf-8"))

    async def resource(_: Request) -> JSONResponse:
        async with Client(server) as client:
            result = await client.read_resource(UI_URI)
        content = result.contents[0]
        return JSONResponse({"mimeType": content.mime_type, "text": content.text})

    async def call(request: Request) -> JSONResponse:
        body: dict[str, Any] = await request.json()
        async with Client(server) as client:
            result = await client.call_tool(str(body.get("name")), body.get("arguments") or {})
        return JSONResponse(result.model_dump(mode="json", by_alias=True, exclude_none=True))

    return Starlette(routes=[Route("/", page), Route("/api/resource", resource),
                             Route("/api/call", call, methods=["POST"])])


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m advanced.case_review")
    parser.add_argument("mode", choices=["host", "serve"])
    parser.add_argument("--root", default=".", help="repo root có outputs/ và traces/")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()
    root = Path(args.root).resolve()
    if args.mode == "host":
        port = args.port or 8003
        print(f"case-review mini host: http://{args.host}:{port}")
        uvicorn.run(host_app(root), host=args.host, port=port, log_level="warning")
    else:
        port = args.port or 8002
        print(f"case-review MCP server: http://{args.host}:{port}/mcp")
        app = build_server(root).streamable_http_app(stateless_http=True, json_response=True)
        uvicorn.run(app, host=args.host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
