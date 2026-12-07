"""
Main entrypoint for the AODLF Server.
Launches the FastAPI REST, SSE, and Web UI server in foreground or detached mode,
and provides local lifecycle controls (`stop`, `status`, `restart`, `logs`).
"""

import argparse
import atexit
import os
from pathlib import Path
import signal
import subprocess
import sys
from typing import List, Optional

# Add project root to sys.path to enable imports
current_dir = Path(__file__).resolve().parent
if str(current_dir) not in sys.path:
    sys.path.insert(0, str(current_dir))

from server import __version__
from server.config.settings import SERVER_LOG_PATH
from server.core.process_manager import (
    extract_funnel_url,
    get_server_status,
    query_tailscale_funnel_status,
    read_server_logs,
    remove_pid_record,
    resolve_bind_defaults,
    start_detached_server,
    stop_server,
    write_pid_record,
)

_LIFECYCLE_ACTIONS = {"start", "stop", "status", "restart", "logs"}


def _run_server_foreground(host: str, port: int, is_detached_child: bool = False) -> int:
    status = get_server_status()
    if status["running"]:
        print(
            f"[AODLF] Server is already running (PID {status['pid']}, URL: {status['url']}). "
            "Use `aodlf stop` or `python main.py stop` first.",
            file=sys.stderr,
        )
        return 1

    funnel_enabled = os.getenv("AODLF_FUNNEL_ENABLED", "false").lower() == "true"
    public_url: Optional[str] = None
    funnel_output: Optional[str] = None
    if funnel_enabled:
        try:
            res = subprocess.run(
                ["tailscale", "funnel", "-bg", str(port)],
                check=True,
                capture_output=True,
                text=True,
            )
            captured = "\n".join(part.strip() for part in (res.stdout, res.stderr) if part and part.strip())
            if captured:
                funnel_output = captured
                print(captured, flush=True)
            public_url = extract_funnel_url(captured)
            if not public_url:
                queried_url, queried_out = query_tailscale_funnel_status()
                public_url = queried_url
                if queried_out and not funnel_output:
                    funnel_output = queried_out
                    print(queried_out, flush=True)
            if public_url:
                print(f"[Tailscale] Funnel active on port {port} -> {public_url}", flush=True)
            else:
                print(f"[Tailscale] Funnel started in background on port {port}", flush=True)
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            err_detail = ""
            if isinstance(e, subprocess.CalledProcessError):
                err_detail = "\n".join(part.strip() for part in (e.stdout, e.stderr) if part and part.strip())
            print(f"[Tailscale] Warning: Failed to start funnel: {err_detail or e}", flush=True)
            if err_detail:
                funnel_output = err_detail

    my_pid = os.getpid()
    write_pid_record(
        pid=my_pid,
        host=host,
        port=port,
        detached=is_detached_child,
        funnel_enabled=funnel_enabled,
        log_file=SERVER_LOG_PATH if is_detached_child else None,
        public_url=public_url,
        funnel_output=funnel_output,
    )

    cleaned_up = False

    def _cleanup() -> None:
        nonlocal cleaned_up
        if cleaned_up:
            return
        cleaned_up = True
        remove_pid_record(expected_pid=my_pid)
        if funnel_enabled:
            try:
                subprocess.run(["tailscale", "funnel", "--https=443", "off"], check=True)
                print("[Tailscale] Funnel cleaned up (disabled).")
            except (subprocess.CalledProcessError, FileNotFoundError) as e:
                print(f"[Tailscale] Warning: Failed to stop funnel during shutdown: {e}")

    atexit.register(_cleanup)

    def _handle_signal(signum, _frame) -> None:
        _cleanup()
        raise SystemExit(0)

    for sig_name in ("SIGTERM", "SIGINT", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle_signal)
            except (ValueError, OSError):
                pass

    import uvicorn
    from server.api.routes import app

    print(
        f"Starting AODLF Server v{__version__} on http://{host}:{port} "
        "(Web UI & API; use `python -m server.root_ctl` for Level 0 Root control)..."
    )
    try:
        uvicorn.run(app, host=host, port=port)
    finally:
        _cleanup()
    return 0


def _print_status() -> int:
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


def main(argv: Optional[List[str]] = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    default_host, default_port = resolve_bind_defaults()

    action = "start"
    if raw_args and raw_args[0] in _LIFECYCLE_ACTIONS:
        action = raw_args.pop(0)

    parser = argparse.ArgumentParser(
        prog="main.py",
        description="AODLF Server Entrypoint & Lifecycle Control",
        epilog="Actions: start (default), stop, status, restart, logs",
    )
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
    parser.add_argument(
        "-d",
        "--detach",
        action="store_true",
        help="Run the server in the background (detached mode)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force-kill the server immediately when stopping/restarting",
    )
    parser.add_argument(
        "-n",
        "--lines",
        type=int,
        default=40,
        help="Number of log lines to display for `logs` (default: 40)",
    )
    parser.add_argument(
        "--_detached-child",
        action="store_true",
        help=argparse.SUPPRESS,
    )

    args = parser.parse_args(raw_args)

    if action == "status":
        return _print_status()

    if action == "logs":
        print(read_server_logs(lines=args.lines))
        return 0

    if action == "stop":
        ok, msg = stop_server(force=args.force)
        print(msg)
        return 0 if ok else 1

    if action == "restart":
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
        return _run_server_foreground(args.host, args.port, is_detached_child=False)

    # action == "start"
    if args.detach and not args._detached_child:
        ok, msg, _ = start_detached_server(host=args.host, port=args.port)
        print(msg)
        return 0 if ok else 1

    return _run_server_foreground(args.host, args.port, is_detached_child=args._detached_child)


if __name__ == "__main__":
    sys.exit(main())
