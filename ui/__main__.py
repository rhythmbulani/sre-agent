"""The web console: watch the services, inject an incident, approve the fix.

python -m ui                 # http://localhost:18500
python -m ui --port 28500    # or set SRE_DEMO_UI_PORT
"""

from __future__ import annotations

import argparse
import os

import uvicorn

from agent.settings import Settings
from ui.monitor import Monitor
from ui.runner import Runner
from ui.server import create_app

DEFAULT_PORT = 18500  # next to the demo's other ports, away from common dev ports


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m ui")
    parser.add_argument(
        "--port", type=int, default=int(os.environ.get("SRE_DEMO_UI_PORT", DEFAULT_PORT))
    )
    args = parser.parse_args()
    settings = Settings.from_env()
    app = create_app(settings, Runner(settings), Monitor(settings))
    print(f"SRE agent console: http://localhost:{args.port}  (Ctrl+C to stop)")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
