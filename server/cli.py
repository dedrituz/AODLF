"""
Global CLI entrypoints for AODLF (`aodlf` and `aodlf-stop`).
Allows starting (foreground or detached), checking status, viewing logs,
stopping the server, or invoking Root CLI commands from any working directory.
"""

import argparse
from pathlib import Path
import sys
from typing import List, Optional

from server.config.settings import DEFAULT_APP_DIR
from server.core.process_manager import (
    get_server_status,
    read_server_logs,
    resolve_bind_defaults,
    start_detached_server,
    stop_server,
)


def _ensure_app_root_on_path() -> None:
    app_root = str(DEFAULT_APP_DIR)
    if app_root not in sys.path:
        sys.path.insert(0, app_root)


def main(argv: Optional[List[str]] = None) -> int:
    """Unified global CLI entrypoint (`aodlf <command>`)."""
    _ensure_app_root_on_path()
    raw_args = list(sys.argv[1:] if argv is None else argv)

    # Forward `aodlf root ...` straight to server.root_ctl
    if raw_args and raw_args[0] == "root":
        from server.root_ctl import main as root_ctl_main
        return root_ctl_main(raw_args[1:])

    default_host, default_port = resolve_bind_defaults()

    parser = argparse.ArgumentParser(
        prog="aodlf",
        description="AODLF Global Server & Administration CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_start = sub.add_parser("start", help="Start the AODLF server (foreground or --detach).")
    p_start.add_argument("-d", "--detach", action="store_true", help="Run in background (detached) mode.")
    p_start.add_argument("--host", type=str, default=default_host, help=f"Bind host (default: {default_host}).")
    p_start.add_argument("--port", type=int, default=default_port, help=f"Bind port (default: {default_port}).")

    p_stop = sub.add_parser("stop", help="Shut down any running AODLF server instance.")
    p_stop.add_argument("--force", action="store_true", help="Force-kill immediately instead of graceful termination.")

    sub.add_parser("status", help="Show whether the AODLF server is currently running.")

    p_restart = sub.add_parser("restart", help="Restart the AODLF server.")
    p_restart.add_argument("-d", "--detach", action="store_true", help="Restart in background (detached) mode.")
    p_restart.add_argument("--host", type=str, default=default_host, help=f"Bind host (default: {default_host}).")
    p_restart.add_argument("--port", type=int, default=default_port, help=f"Bind port (default: {default_port}).")
    p_restart.add_argument("--force", action="store_true", help="Force-kill existing server before restarting.")

    p_logs = sub.add_parser("logs", help="Show recent lines from the detached server log.")
    p_logs.add_argument("-n", "--lines", type=int, default=40, help="Number of trailing lines (default: 40).")

    args = parser.parse_args(raw_args)

    if args.command == "status":
        st = get_server_status()
        if st["running"]:
            mode = "detached" if st.get("detached") else "foreground"
            public_line = ""
            if st.get("public_url"):
                public_line = f"\n  Public URL: {st['public_url']}"
            elif st.get("funnel_enabled"):
                public_line = "\n  Public URL: (Tailscale Funnel enabled — run `tailscale funnel status`)"
            print(
                f"AODLF Server: RUNNING ({mode})\n"
                f"  PID:        {st['pid']}\n"
                f"  URL:        {st['url']}{public_line}\n"
                f"  Started At: {st.get('started_at') or 'unknown'}\n"
                f"  Log File:   {st.get('log_file') or 'stdout'}"
            )
            return 0
        print("AODLF Server: STOPPED")
        return 0

    if args.command == "logs":
        print(read_server_logs(lines=args.lines))
        return 0

    if args.command == "stop":
        ok, msg = stop_server(force=args.force)
        print(msg)
        return 0 if ok else 1

    if args.command == "restart":
        st = get_server_status()
        if st["running"]:
            ok, msg = stop_server(force=args.force)
            print(msg)
            if not ok:
                return 1
        if args.detach:
            ok, msg, _ = start_detached_server(host=args.host, port=args.port)
            print(msg)
            return 0 if ok else 1
        import main as root_main
        return root_main.main(["start", "--host", args.host, "--port", str(args.port)])

    if args.command == "start":
        if args.detach:
            ok, msg, _ = start_detached_server(host=args.host, port=args.port)
            print(msg)
            return 0 if ok else 1
        import main as root_main
        return root_main.main(["start", "--host", args.host, "--port", str(args.port)])

    return 0


def stop_main(argv: Optional[List[str]] = None) -> int:
    """Global `aodlf-stop` shortcut command to shut down the AODLF server from anywhere."""
    _ensure_app_root_on_path()
    parser = argparse.ArgumentParser(
        prog="aodlf-stop",
        description="Shut down the running AODLF server instance from any directory.",
    )
    parser.add_argument("--force", action="store_true", help="Force-kill the server immediately.")
    args = parser.parse_args(argv)
    ok, msg = stop_server(force=args.force)
    print(msg)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
