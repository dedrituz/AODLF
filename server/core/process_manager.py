"""
Server Process Lifecycle Manager for AODLF.
Handles PID file tracking, detached background startup, health probing,
orphan process detection, and graceful/forced shutdown across Windows & POSIX.
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx
import psutil

from server.config.env_manager import EnvManager
from server.config.settings import (
    DATA_DIR,
    DEFAULT_APP_DIR,
    DEFAULT_SERVER_HOST,
    DEFAULT_SERVER_PORT,
    SERVER_LOG_PATH,
    SERVER_PID_PATH,
)


def resolve_bind_defaults() -> Tuple[str, int]:
    """Loads .env and returns the configured (host, port) defaults."""
    EnvManager().load_env()
    host = os.getenv("AODLF_HOST", DEFAULT_SERVER_HOST).strip() or DEFAULT_SERVER_HOST
    try:
        port = int(os.getenv("AODLF_PORT", str(DEFAULT_SERVER_PORT)))
    except ValueError:
        port = DEFAULT_SERVER_PORT
    return host, port


def _probe_host(host: str) -> str:
    cleaned = (host or "").strip()
    if cleaned in ("", "0.0.0.0", "::", "[::]"):
        return "127.0.0.1"
    return cleaned


def _read_pid_record() -> Optional[Dict[str, Any]]:
    if not SERVER_PID_PATH.exists():
        return None
    try:
        data = json.loads(SERVER_PID_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def extract_funnel_url(text: str) -> Optional[str]:
    """Extracts the first public https:// Tailscale Funnel URL from CLI output."""
    if not text:
        return None
    matches = re.findall(r"https://[^\s\"'<>]+", text)
    for url in matches:
        cleaned = url.rstrip(".,;:)/")
        if ".ts.net" in cleaned.lower():
            return cleaned
    return matches[0].rstrip(".,;:)/") if matches else None


def query_tailscale_funnel_status() -> Tuple[Optional[str], str]:
    """Queries `tailscale funnel status` (and falls back to DNSName) for the public HTTPS address."""
    combined_out = ""
    try:
        res = subprocess.run(
            ["tailscale", "funnel", "status"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        combined_out = "\n".join(part.strip() for part in (res.stdout, res.stderr) if part and part.strip())
        url = extract_funnel_url(combined_out)
        if url:
            return url, combined_out
    except Exception:
        pass

    try:
        res_json = subprocess.run(
            ["tailscale", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if res_json.returncode == 0 and res_json.stdout.strip():
            payload = json.loads(res_json.stdout)
            dns_name = ((payload.get("Self") or {}).get("DNSName") or "").strip().rstrip(".")
            if dns_name:
                return f"https://{dns_name}", combined_out
    except Exception:
        pass

    return None, combined_out


def write_pid_record(
    pid: int,
    host: str,
    port: int,
    detached: bool,
    funnel_enabled: bool,
    log_file: Optional[Path] = None,
    public_url: Optional[str] = None,
    funnel_output: Optional[str] = None,
) -> Dict[str, Any]:
    """Persists PID and create_time metadata to data/server.pid.json."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    create_time = 0.0
    try:
        create_time = psutil.Process(pid).create_time()
    except psutil.Error:
        create_time = time.time()

    record: Dict[str, Any] = {
        "pid": int(pid),
        "create_time": float(create_time),
        "host": host,
        "port": int(port),
        "url": f"http://{_probe_host(host)}:{int(port)}",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "detached": bool(detached),
        "funnel_enabled": bool(funnel_enabled),
        "public_url": public_url,
        "funnel_output": funnel_output,
        "log_file": str(log_file) if log_file else None,
    }
    SERVER_PID_PATH.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return record


def remove_pid_record(expected_pid: Optional[int] = None) -> None:
    """Removes data/server.pid.json if it exists and matches expected_pid (when given)."""
    if not SERVER_PID_PATH.exists():
        return
    if expected_pid is not None:
        rec = _read_pid_record()
        if rec is not None and rec.get("pid") != expected_pid:
            return
    try:
        SERVER_PID_PATH.unlink(missing_ok=True)
    except OSError:
        pass


def _get_verified_process(record: Dict[str, Any]) -> Optional[psutil.Process]:
    """Verifies a PID record refers to the live AODLF process (guards against PID reuse)."""
    pid = record.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        return None
    if not psutil.pid_exists(pid):
        return None
    try:
        proc = psutil.Process(pid)
        if proc.status() == psutil.STATUS_ZOMBIE:
            return None
        recorded_ct = record.get("create_time")
        if recorded_ct is not None and abs(proc.create_time() - float(recorded_ct)) > 2.0:
            return None
        return proc
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
        return None


def _find_orphan_aodlf_processes(exclude_pids: Optional[set] = None) -> List[psutil.Process]:
    """Finds running Python processes executing this repo's main.py without a matching PID file."""
    excluded = set(exclude_pids or set())
    excluded.add(os.getpid())
    main_script = str((DEFAULT_APP_DIR / "main.py").resolve()).lower()
    orphans: List[psutil.Process] = []

    for proc in psutil.process_iter(["pid", "cmdline", "name"]):
        try:
            pid = proc.info["pid"]
            if pid in excluded:
                continue
            cmdline = proc.info.get("cmdline") or []
            if not cmdline:
                continue
            joined = " ".join(str(arg) for arg in cmdline).lower()
            if main_script in joined or (
                "main.py" in joined
                and "--_detached-child" in joined
            ):
                orphans.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return orphans


def get_server_status() -> Dict[str, Any]:
    """Returns current running state, cleaning up stale PID records automatically."""
    record = _read_pid_record()
    proc = _get_verified_process(record) if record else None

    if record and proc is None:
        remove_pid_record()
        record = None

    exclude = {proc.pid} if proc is not None else set()
    orphans = _find_orphan_aodlf_processes(exclude_pids=exclude)

    if proc is not None and record is not None:
        return {
            "running": True,
            "pid": proc.pid,
            "host": record.get("host", DEFAULT_SERVER_HOST),
            "port": record.get("port", DEFAULT_SERVER_PORT),
            "url": record.get("url") or f"http://{_probe_host(record.get('host', DEFAULT_SERVER_HOST))}:{record.get('port', DEFAULT_SERVER_PORT)}",
            "started_at": record.get("started_at"),
            "detached": bool(record.get("detached", False)),
            "funnel_enabled": bool(record.get("funnel_enabled", False)),
            "public_url": record.get("public_url"),
            "funnel_output": record.get("funnel_output"),
            "log_file": record.get("log_file"),
            "orphans": [p.pid for p in orphans],
        }

    if orphans:
        primary = orphans[0]
        return {
            "running": True,
            "pid": primary.pid,
            "host": DEFAULT_SERVER_HOST,
            "port": DEFAULT_SERVER_PORT,
            "url": f"http://{DEFAULT_SERVER_HOST}:{DEFAULT_SERVER_PORT}",
            "started_at": None,
            "detached": True,
            "funnel_enabled": os.getenv("AODLF_FUNNEL_ENABLED", "false").lower() == "true",
            "public_url": None,
            "funnel_output": None,
            "log_file": str(SERVER_LOG_PATH) if SERVER_LOG_PATH.exists() else None,
            "orphans": [p.pid for p in orphans],
        }

    return {
        "running": False,
        "pid": None,
        "host": None,
        "port": None,
        "url": None,
        "started_at": None,
        "detached": False,
        "funnel_enabled": False,
        "public_url": None,
        "funnel_output": None,
        "log_file": str(SERVER_LOG_PATH) if SERVER_LOG_PATH.exists() else None,
        "orphans": [],
    }


def _tail_lines(path: Path, lines: int = 20) -> str:
    if not path.exists():
        return ""
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(content[-lines:])
    except OSError:
        return ""


def read_server_logs(lines: int = 40) -> str:
    """Returns the last N lines of the detached server log file."""
    if not SERVER_LOG_PATH.exists():
        return f"No server log file found at {SERVER_LOG_PATH}."
    text = _tail_lines(SERVER_LOG_PATH, lines=max(1, lines))
    return text or "(server log file is empty)"


def start_detached_server(
    host: Optional[str] = None,
    port: Optional[int] = None,
    startup_timeout: float = 25.0,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """Spawns the AODLF server in detached background mode and waits for /health."""
    status = get_server_status()
    if status["running"]:
        return (
            False,
            f"AODLF server is already running (PID {status['pid']}, URL: {status['url']}). "
            "Run `aodlf stop` or `aodlf restart -d` first.",
            status,
        )

    def_host, def_port = resolve_bind_defaults()
    bind_host = (host or def_host).strip() or def_host
    bind_port = int(port if port is not None else def_port)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    main_script = str((DEFAULT_APP_DIR / "main.py").resolve())
    cmd = [
        sys.executable,
        main_script,
        "--host",
        bind_host,
        "--port",
        str(bind_port),
        "--_detached-child",
    ]

    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    app_dir_str = str(DEFAULT_APP_DIR)
    env["PYTHONPATH"] = f"{app_dir_str}{os.pathsep}{existing_pp}" if existing_pp else app_dir_str
    env["PYTHONUNBUFFERED"] = "1"

    header = (
        f"\n=== AODLF Detached Start ({datetime.now(timezone.utc).isoformat()}) "
        f"on http://{_probe_host(bind_host)}:{bind_port} ===\n"
    )
    with open(SERVER_LOG_PATH, "a", encoding="utf-8") as log_fh:
        log_fh.write(header)
        log_fh.flush()

        popen_kwargs: Dict[str, Any] = {
            "cwd": app_dir_str,
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": log_fh,
            "stderr": subprocess.STDOUT,
            "close_fds": True,
        }
        if os.name == "nt":
            detached_flag = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            new_group_flag = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            no_win_flag = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            popen_kwargs["creationflags"] = detached_flag | new_group_flag | no_win_flag
        else:
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(cmd, **popen_kwargs)

    health_url = f"http://{_probe_host(bind_host)}:{bind_port}/health"
    deadline = time.monotonic() + startup_timeout
    healthy = False

    while time.monotonic() < deadline:
        exit_code = proc.poll()
        if exit_code is not None:
            remove_pid_record(expected_pid=proc.pid)
            tail = _tail_lines(SERVER_LOG_PATH, lines=15)
            return (
                False,
                f"Detached server exited immediately with code {exit_code}.\n{tail}".strip(),
                None,
            )

        try:
            resp = httpx.get(health_url, timeout=1.0)
            if resp.status_code == 200:
                healthy = True
                break
        except httpx.HTTPError:
            pass
        time.sleep(0.25)

    final_status = get_server_status()
    funnel_on = os.getenv("AODLF_FUNNEL_ENABLED", "false").lower() == "true"
    if not final_status["running"]:
        # Child may still be binding if health check timed out; verify directly
        if proc.poll() is None:
            final_status = write_pid_record(
                pid=proc.pid,
                host=bind_host,
                port=bind_port,
                detached=True,
                funnel_enabled=funnel_on,
                log_file=SERVER_LOG_PATH,
            )
            final_status["running"] = True
        else:
            tail = _tail_lines(SERVER_LOG_PATH, lines=15)
            return False, f"Detached server failed to start.\n{tail}".strip(), None

    public_url = final_status.get("public_url")
    funnel_output = (final_status.get("funnel_output") or "").strip()
    if funnel_on or final_status.get("funnel_enabled"):
        if not public_url and not funnel_output:
            # Give the child's `tailscale funnel -bg` call a moment to finish writing PID metadata
            wait_until = time.monotonic() + 3.0
            while time.monotonic() < wait_until:
                refreshed = get_server_status()
                if refreshed.get("public_url") or refreshed.get("funnel_output"):
                    final_status = refreshed
                    public_url = refreshed.get("public_url")
                    funnel_output = (refreshed.get("funnel_output") or "").strip()
                    break
                time.sleep(0.25)
        if not public_url:
            queried_url, queried_out = query_tailscale_funnel_status()
            if queried_url:
                public_url = queried_url
            if queried_out and not funnel_output:
                funnel_output = queried_out
            if public_url or funnel_output:
                final_status = write_pid_record(
                    pid=final_status.get("pid") or proc.pid,
                    host=bind_host,
                    port=bind_port,
                    detached=True,
                    funnel_enabled=True,
                    log_file=SERVER_LOG_PATH,
                    public_url=public_url,
                    funnel_output=funnel_output or None,
                )
                final_status["running"] = True

    note = "ready" if healthy else "starting (health probe timed out, process is alive)"
    msg_lines = [
        f"AODLF server started in background ({note}) — PID {proc.pid}, URL: http://{_probe_host(bind_host)}:{bind_port}, Log: {SERVER_LOG_PATH}"
    ]
    if funnel_on or final_status.get("funnel_enabled"):
        if public_url:
            msg_lines.append(f"Public Funnel URL: {public_url}")
        if funnel_output:
            msg_lines.append(f"[Tailscale Funnel]\n{funnel_output}")
        elif not public_url:
            msg_lines.append("[Tailscale Funnel] Enabled, but public address could not be determined yet. Run `tailscale funnel status` to verify.")

    return (
        True,
        "\n".join(msg_lines),
        final_status,
    )


def stop_server(force: bool = False, timeout: float = 8.0) -> Tuple[bool, str]:
    """Stops the running AODLF server (and child processes) cleanly or forcefully."""
    EnvManager().load_env()
    record = _read_pid_record()
    primary = _get_verified_process(record) if record else None
    exclude = {primary.pid} if primary is not None else set()
    orphans = _find_orphan_aodlf_processes(exclude_pids=exclude)

    targets: List[psutil.Process] = []
    if primary is not None:
        targets.append(primary)
    targets.extend(orphans)

    if not targets:
        remove_pid_record()
        return True, "No running AODLF server instance found."

    funnel_enabled = bool(record.get("funnel_enabled")) if record else (
        os.getenv("AODLF_FUNNEL_ENABLED", "false").lower() == "true"
    )

    all_procs: List[psutil.Process] = []
    seen_pids = set()
    for t in targets:
        try:
            for child in t.children(recursive=True):
                if child.pid not in seen_pids:
                    seen_pids.add(child.pid)
                    all_procs.append(child)
        except psutil.Error:
            pass
        if t.pid not in seen_pids:
            seen_pids.add(t.pid)
            all_procs.append(t)

    killed_pids: List[int] = []
    if not force:
        for p in targets:
            try:
                p.terminate()
            except psutil.Error:
                pass
        _, alive = psutil.wait_procs(all_procs, timeout=timeout)
    else:
        alive = all_procs

    if alive:
        for p in alive:
            try:
                p.kill()
                killed_pids.append(p.pid)
            except psutil.Error:
                pass
        _, still_alive = psutil.wait_procs(alive, timeout=3.0)
        if still_alive:
            remaining = ", ".join(str(p.pid) for p in still_alive)
            return False, f"Failed to terminate process(es): {remaining}"

    if funnel_enabled:
        try:
            subprocess.run(
                ["tailscale", "funnel", "--https=443", "off"],
                check=False,
                timeout=5,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass

    remove_pid_record()
    stopped_pids = ", ".join(str(t.pid) for t in targets)
    mode_label = "force-killed" if (force or killed_pids) else "stopped gracefully"
    return True, f"AODLF server {mode_label} (PID: {stopped_pids})."
