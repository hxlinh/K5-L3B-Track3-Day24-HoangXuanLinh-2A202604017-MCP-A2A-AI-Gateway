"""python -m advanced.agui [--port 8004]   (cần `day24 mock-server` đang chạy)"""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from .app import build_app


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m advanced.agui")
    parser.add_argument("--root", default=".", help="repo root (.env, inputs/, contracts/)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8004)
    args = parser.parse_args()
    print(f"AG-UI case investigator: http://{args.host}:{args.port}")
    uvicorn.run(build_app(Path(args.root)), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
