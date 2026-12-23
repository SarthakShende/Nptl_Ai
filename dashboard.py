from __future__ import annotations

import argparse
import os

import uvicorn

from dashboard.app import create_app
from engine.safety import PathSafetyError


def main() -> int:
    parser = argparse.ArgumentParser(description="NPTEL AI Phase 1 local dashboard")
    parser.add_argument("--host", default="127.0.0.1", help="Host to bind (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="Port to bind (default: 8000)")
    parser.add_argument("--config", default=None, help="Path to settings.json")
    args = parser.parse_args()

    # Enforce local-only default binding.
    host = args.host
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("Refusing to bind to non-local host. Use 127.0.0.1 for local-only dashboard.")
        return 2

    try:
        app = create_app(config_path=args.config)
    except PathSafetyError as e:
        print(f"Safety error: {e}")
        return 2

    print("NPTEL AI Dashboard")
    print(f"URL: http://{host}:{args.port}")
    print("Press CTRL+C to stop the dashboard server (scan worker is managed separately).")
    uvicorn.run(app, host=host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
