"""
Main entrypoint for the AODLF Server.
Launches the FastAPI REST, SSE, and Web UI server bound to localhost/Tailscale by default.
"""

import argparse
import os
import sys
import atexit
import subprocess
from pathlib import Path

# Add project root to sys.path to enable imports
current_dir = Path(__file__).resolve().parent
if str(current_dir) not in sys.path:
    sys.path.insert(0, str(current_dir))

from server import __version__
from server.config.env_manager import EnvManager
from server.config.settings import DEFAULT_SERVER_HOST, DEFAULT_SERVER_PORT


def main():
    EnvManager().load_env()

    default_host = os.getenv("AODLF_HOST", DEFAULT_SERVER_HOST).strip() or DEFAULT_SERVER_HOST
    try:
        default_port = int(os.getenv("AODLF_PORT", str(DEFAULT_SERVER_PORT)))
    except ValueError:
        default_port = DEFAULT_SERVER_PORT
        
    funnel_enabled = os.getenv("AODLF_FUNNEL_ENABLED", "false").lower() == "true"
    if funnel_enabled:
        try:
            subprocess.run(["tailscale", "funnel", "-bg", str(default_port)], check=True)
            print(f"[Tailscale] Funnel started in background on port {default_port}")
        except subprocess.CalledProcessError as e:
            print(f"[Tailscale] Warning: Failed to start funnel: {e}")

    def cleanup_funnel():
        if funnel_enabled:
            try:
                subprocess.run(["tailscale", "funnel", "--https=443", "off"], check=True)
                print("[Tailscale] Funnel cleaned up (disabled).")
            except subprocess.CalledProcessError as e:
                print(f"[Tailscale] Warning: Failed to stop funnel during shutdown: {e}")

    atexit.register(cleanup_funnel)

    parser = argparse.ArgumentParser(description="AODLF Server Entrypoint")
    parser.add_argument(
        "--host",
        type=str,
        default=default_host,
        help=f"Server bind host (default: {default_host}; use 127.0.0.1 or Tailscale IP)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=default_port,
        help=f"Server port (default: {default_port})",
    )

    args = parser.parse_args()

    import uvicorn
    from server.api.routes import app

    print(
        f"Starting AODLF Server v{__version__} on http://{args.host}:{args.port} "
        "(Web UI & API; use `python -m server.root_ctl` for Level 0 Root control)..."
    )
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
