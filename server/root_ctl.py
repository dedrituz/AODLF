"""
Level 0 Root Control CLI (server/root_ctl.py).
Intended strictly for server-side / SSH administration. Level 0 has no web login.
All actions are logged to the persistent audit_logs table with source='root_cli'.

Usage:
    python -m server.root_ctl <command> [options]
"""

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import getpass
import os
from pathlib import Path
import sys
import time
import subprocess
from typing import Optional

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from server.auth.notifier import Notifier, record_invite_log
from server.auth.security import hash_password
from server.config.env_manager import EnvManager
from server.config.settings import (
    ACCESS_LEVEL_ADMIN,
    ACCESS_LEVEL_LEAD,
    ACCESS_LEVEL_MEMBER,
    DEFAULT_SERVER_HOST,
    DEFAULT_SERVER_PORT,
    ROLE_PRESETS,
    SUPPORTED_PROVIDERS,
)
from server.db.database import Database
from server.core.process_manager import (
    get_server_status,
    read_server_logs,
    resolve_bind_defaults,
    start_detached_server,
    stop_server,
)
from server.providers.manager import ProviderManager


console = Console()


def _prompt_password_if_missing(password: Optional[str]) -> str:
    if password:
        return password
    pw = getpass.getpass("Password (min 6 chars): ")
    confirm = getpass.getpass("Confirm password: ")
    if pw != confirm:
        raise ValueError("Passwords do not match.")
    return pw


def _audit(
    db: Database,
    action: str,
    target_type: Optional[str] = None,
    target_id: Optional[str] = None,
    details: Optional[dict] = None,
) -> None:
    db.log_audit(
        actor_id="root_cli",
        actor_email="root@localhost",
        actor_level=0,
        action=action,
        target_type=target_type,
        target_id=target_id,
        details=details or {},
        source="root_cli",
    )


def cmd_init_org(db: Database, args: argparse.Namespace) -> int:
    labels = dict(ROLE_PRESETS[args.preset]) if args.preset else {}
    if getattr(args, "label_admin", None):
        labels["1"] = args.label_admin.strip()
    if getattr(args, "label_lead", None):
        labels["2"] = args.label_lead.strip()
    if getattr(args, "label_member", None):
        labels["3"] = args.label_member.strip()

    allow_signup = None
    if args.self_signup is not None:
        allow_signup = args.self_signup == "on"

    allow_local = None
    if getattr(args, "client_local_models", None) is not None:
        allow_local = args.client_local_models == "on"

    updated = db.update_org_settings(
        org_name=args.name,
        role_labels=labels or None,
        allow_self_signup=allow_signup,
        allow_client_local_models=allow_local,
        monitoring_notice=getattr(args, "notice", None),
    )
    _audit(
        db,
        action="root_ctl_init_org",
        target_type="org_settings",
        target_id="1",
        details={
            "org_name": updated["org_name"],
            "preset": args.preset,
            "allow_self_signup": updated["allow_self_signup"],
            "allow_client_local_models": updated["allow_client_local_models"],
            "role_labels": updated["role_labels"],
            "monitoring_notice": updated["monitoring_notice"],
        },
    )
    console.print(Panel.fit(
        f"Org: [bold]{updated['org_name']}[/bold]\n"
        f"Self-signup: [cyan]{updated['allow_self_signup']}[/cyan]\n"
        f"Client local models: [cyan]{updated['allow_client_local_models']}[/cyan]\n"
        f"Role Labels: {updated['role_labels']}\n"
        f"Notice: {updated['monitoring_notice']}",
        title="Organization Settings Updated",
        border_style="green",
    ))
    return 0


def cmd_list_users(db: Database, args: argparse.Namespace) -> int:
    org = db.get_org_settings()
    labels = org["role_labels"]
    users = db.list_users(status=args.status, include_root=True)
    table = Table(title="AODLF Users", show_lines=False)
    table.add_column("Email", style="cyan")
    table.add_column("Name")
    table.add_column("Level")
    table.add_column("Status")
    table.add_column("Data Purged")
    table.add_column("Created At")

    for u in users:
        lvl = str(u["access_level"])
        role_str = f"{lvl} ({labels.get(lvl, 'User')})"
        st = u["status"]
        st_style = "green" if st == "active" else ("yellow" if st == "suspended" else "red")
        table.add_row(
            u["email"],
            u["display_name"],
            role_str,
            f"[{st_style}]{st}[/{st_style}]",
            "Yes" if u["data_purged"] else "No",
            (u["created_at"] or "")[:19],
        )
    console.print(table)
    return 0


def cmd_create_user(db: Database, args: argparse.Namespace, fixed_level: Optional[int] = None) -> int:
    level = fixed_level if fixed_level is not None else int(args.level)
    if level not in (ACCESS_LEVEL_ADMIN, ACCESS_LEVEL_LEAD, ACCESS_LEVEL_MEMBER):
        console.print("[red]Access level must be 1 (Admin), 2 (Lead/Teacher), or 3 (Member/Student).[/red]")
        return 1
    try:
        pw = _prompt_password_if_missing(args.password)
        pw_hash = hash_password(pw)
        user = db.create_user(
            email=args.email,
            display_name=args.name or args.email.split("@")[0],
            password_hash=pw_hash,
            access_level=level,
        )
    except ValueError as ve:
        console.print(f"[red]Error:[/red] {ve}")
        return 1

    _audit(
        db,
        action="root_ctl_create_user",
        target_type="user",
        target_id=user["id"],
        details={"email": user["email"], "access_level": level},
    )
    console.print(f"[green]Created user[/green] {user['email']} at access level {level} (id={user['id']}).")
    return 0


def cmd_invite(db: Database, args: argparse.Namespace) -> int:
    level = int(args.level)
    if level not in (ACCESS_LEVEL_ADMIN, ACCESS_LEVEL_LEAD, ACCESS_LEVEL_MEMBER):
        console.print("[red]Target level must be 1, 2, or 3.[/red]")
        return 1

    org = db.get_org_settings()
    role_label = org["role_labels"].get(str(level), f"Level {level}")
    inv = db.create_invite(email=args.email, target_access_level=level, invited_by="root_cli")

    host = os.getenv("AODLF_HOST", DEFAULT_SERVER_HOST).strip() or DEFAULT_SERVER_HOST
    port = os.getenv("AODLF_PORT", str(DEFAULT_SERVER_PORT)).strip() or str(DEFAULT_SERVER_PORT)
    invite_url = f"http://{host}:{port}/login?invite={inv['token']}"

    notif = Notifier(db).notify_invite(
        email=inv["email"],
        invite_url=invite_url,
        role_label=role_label,
        org_name=org["org_name"],
    )
    log_path = record_invite_log(
        inv,
        invite_url=invite_url,
        role_label=role_label,
        org_name=org["org_name"],
        source="root_cli",
        log_path=(db.db_path.parent / "invites_log.json") if str(db.db_path) != ":memory:" else None,
    )
    _audit(
        db,
        action="root_ctl_send_invite",
        target_type="invite",
        target_id=inv["id"],
        details={
            "email": inv["email"],
            "target_access_level": level,
            "email_sent": bool(notif.get("email_sent")),
            "log_path": str(log_path),
        },
    )
    console.print(Panel.fit(
        f"Email: [cyan]{inv['email']}[/cyan]\n"
        f"Role: [bold]{role_label}[/bold] (Level {level})\n"
        f"Invite URL: [green]{invite_url}[/green]\n"
        f"Invite Token: [yellow]{inv['token']}[/yellow]\n"
        f"Expires: {inv['expires_at']}\n"
        f"Saved Locally: [dim]{log_path}[/dim]\n"
        f"SMTP Email Sent: {'Yes' if notif.get('email_sent') else 'No (recorded locally)'}",
        title="Invite Created",
        border_style="cyan",
    ))
    return 0


def cmd_set_level(db: Database, args: argparse.Namespace) -> int:
    level = int(args.level)
    if level not in (ACCESS_LEVEL_ADMIN, ACCESS_LEVEL_LEAD, ACCESS_LEVEL_MEMBER):
        console.print("[red]Target level must be 1, 2, or 3.[/red]")
        return 1
    user = db.get_user_by_email(args.email)
    if not user:
        console.print(f"[red]User '{args.email}' not found.[/red]")
        return 1
    if int(user["access_level"]) == 0:
        console.print("[red]Cannot alter a Level 0 account via set-level.[/red]")
        return 1

    old_level = int(user["access_level"])
    updated = db.update_user(user["id"], access_level=level, bump_token=True)
    _audit(
        db,
        action="root_ctl_set_level",
        target_type="user",
        target_id=user["id"],
        details={"email": user["email"], "old_level": old_level, "new_level": level},
    )
    console.print(
        f"[green]Updated[/green] {updated['email']} from level {old_level} to {level} (sessions rotated)."
    )
    return 0


def cmd_suspend(db: Database, args: argparse.Namespace) -> int:
    user = db.get_user_by_email(args.email)
    if not user:
        console.print(f"[red]User '{args.email}' not found.[/red]")
        return 1
    if int(user["access_level"]) == 0:
        console.print("[red]Cannot suspend a Level 0 Root account.[/red]")
        return 1
    if user["status"] == "deleted":
        console.print("[red]User is already deleted.[/red]")
        return 1

    reason = args.reason or "Suspended by Root Administrator."
    updated = db.suspend_user(user["id"], reason=reason, actor_id="root_cli")
    org = db.get_org_settings()
    notif = Notifier(db).notify_suspension(updated, reason=reason, org_name=org["org_name"])
    _audit(
        db,
        action="root_ctl_suspend_user",
        target_type="user",
        target_id=user["id"],
        details={"email": user["email"], "reason": reason, "email_sent": bool(notif.get("email_sent"))},
    )
    console.print(f"[yellow]Suspended[/yellow] {user['email']}. Active sessions invalidated. Reason: {reason}")
    return 0


def cmd_unsuspend(db: Database, args: argparse.Namespace) -> int:
    user = db.get_user_by_email(args.email)
    if not user:
        console.print(f"[red]User '{args.email}' not found.[/red]")
        return 1
    if user["status"] != "suspended":
        console.print(f"[yellow]User '{args.email}' is not suspended (status={user['status']}).[/yellow]")
        return 0

    updated = db.unsuspend_user(user["id"])
    org = db.get_org_settings()
    Notifier(db).notify_unsuspension(updated, org_name=org["org_name"])
    _audit(
        db,
        action="root_ctl_unsuspend_user",
        target_type="user",
        target_id=user["id"],
        details={"email": user["email"]},
    )
    console.print(f"[green]Unsuspended[/green] {user['email']}.")
    return 0

def cmd_approve_user(db: Database, args: argparse.Namespace) -> int:
    """Changes a user status from 'pending' to 'active'."""
    user = db.get_user_by_email(args.email)
    if not user:
        console.print(f"[red]User '{args.email}' not found.[/red]")
        return 1
    if user["status"] != "pending":
        console.print(f"[yellow]User '{args.email}' status is '{user['status']}', not 'pending'.[/yellow]")
        return 0

    updated = db.update_user(user["id"], status="active")
    org = db.get_org_settings()
    Notifier(db).notify_unsuspension(updated, org_name=org["org_name"])
    _audit(
        db,
        action="root_ctl_approve_user",
        target_type="user",
        target_id=user["id"],
        details={"email": user["email"], "new_status": "active"},
    )
    console.print(f"[green]Approved[/green] {updated['email']}. Status is now 'active'.")
    return 0

def cmd_approve_user(db: Database, args: argparse.Namespace) -> int:
    """Changes a user status from 'pending' to 'active'."""
    user = db.get_user_by_email(args.email)
    if not user:
        console.print(f"[red]User '{args.email}' not found.[/red]")
        return 1
    if user["status"] != "pending":
        console.print(f"[yellow]User '{args.email}' status is '{user['status']}', not 'pending'.[/yellow]")
        return 0

    updated = db.update_user(user["id"], status="active")
    org = db.get_org_settings()
    # Notify the user they are now active (reuse unsuspension notification)
    Notifier(db).notify_unsuspension(updated, org_name=org["org_name"])
    _audit(
        db,
        action="root_ctl_approve_user",
        target_type="user",
        target_id=user["id"],
        details={"email": user["email"], "new_status": "active"},
    )
    console.print(f"[green]Approved[/green] {updated['email']}. Status is now 'active'.")
    return 0



def cmd_delete_user(db: Database, args: argparse.Namespace) -> int:
    user = db.get_user_by_email(args.email)
    if not user:
        console.print(f"[red]User '{args.email}' not found.[/red]")
        return 1
    if int(user["access_level"]) == 0:
        console.print("[red]Cannot delete a Level 0 Root account.[/red]")
        return 1

    db.delete_user(user["id"], purge_data=bool(args.purge_data))
    _audit(
        db,
        action="root_ctl_delete_user",
        target_type="user",
        target_id=user["id"],
        details={"email": user["email"], "purge_data": bool(args.purge_data)},
    )
    if args.purge_data:
        _audit(
            db,
            action="root_ctl_purge_user_data",
            target_type="user",
            target_id=user["id"],
            details={"email": user["email"]},
        )
        console.print(f"[red]Deleted user {user['email']} AND purged all personal user data.[/red]")
    else:
        console.print(f"[yellow]Deleted user {user['email']}[/yellow] (data preserved for audit/cleanup).")
    return 0


def cmd_cleanup_deleted_data(db: Database, args: argparse.Namespace) -> int:
    deleted_users = db.list_deleted_users_with_data()
    if args.list or (not args.email and args.older_than_days is None):
        table = Table(title="Deleted Users With Retained Data")
        table.add_column("Email", style="cyan")
        table.add_column("Deleted At")
        table.add_column("Chats")
        table.add_column("Messages")
        table.add_column("Workspaces")
        for u in deleted_users:
            table.add_row(
                u["email"],
                (u.get("deleted_at") or "")[:19],
                str(u.get("chat_count", 0)),
                str(u.get("message_count", 0)),
                str(u.get("workspace_count", 0)),
            )
        console.print(table)
        return 0

    targets = []
    if args.email:
        clean = args.email.strip().lower()
        targets = [u for u in deleted_users if u["email"] == clean]
        if not targets:
            console.print(f"[yellow]No unpurged deleted user found matching '{clean}'.[/yellow]")
            return 0
    elif args.older_than_days is not None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=max(0, args.older_than_days))
        for u in deleted_users:
            try:
                if u.get("deleted_at") and datetime.fromisoformat(u["deleted_at"]) <= cutoff:
                    targets.append(u)
            except Exception:
                pass

    if not targets:
        console.print("No deleted users matched cleanup criteria.")
        return 0

    for u in targets:
        res = db.purge_user_data(u["id"])
        _audit(
            db,
            action="root_ctl_purge_user_data",
            target_type="user",
            target_id=u["id"],
            details={"email": u["email"], **res},
        )
        console.print(
            f"[green]Purged data for {u['email']}:[/green] "
            f"{res['chats_removed']} chats, {res['messages_removed']} messages, {res['workspaces_removed']} workspaces."
        )
    return 0


async def _run_ping_models(provider_filter: Optional[str], model_id: Optional[str]) -> list:
    env_mgr = EnvManager()
    pm = ProviderManager(env_manager=env_mgr)
    targets = [provider_filter] if provider_filter else list(SUPPORTED_PROVIDERS.keys())
    results = []

    for pid in targets:
        provider = pm.get_provider(pid)
        if not provider:
            results.append((pid, model_id or "-", False, 0.0, f"Unknown provider '{pid}'"))
            continue

        status = env_mgr.get_provider_status(pid)
        if not status.configured and not SUPPORTED_PROVIDERS[pid].is_local:
            results.append((pid, model_id or "-", False, 0.0, f"Not configured ({status.error_message})"))
            continue

        t0 = time.perf_counter()
        ok, msg = await provider.test_connection()
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        if not ok:
            results.append((pid, model_id or "-", False, latency_ms, msg))
            continue

        if model_id:
            t1 = time.perf_counter()
            wok, wmsg = await provider.warmup_model(model_id, timeout_seconds=30)
            w_latency = round((time.perf_counter() - t1) * 1000.0, 1)
            results.append((pid, model_id, wok, w_latency, wmsg))
        else:
            results.append((pid, "(connectivity)", True, latency_ms, msg))
    return results


def cmd_ping_models(db: Database, args: argparse.Namespace) -> int:
    results = asyncio.run(_run_ping_models(args.provider, args.model))
    table = Table(title="Model & Provider Ping Results")
    table.add_column("Provider", style="cyan")
    table.add_column("Model")
    table.add_column("Status")
    table.add_column("Latency (ms)")
    table.add_column("Message")

    for pid, mid, ok, lat, msg in results:
        status_str = "[green]OK[/green]" if ok else "[red]FAIL[/red]"
        table.add_row(pid, mid, status_str, f"{lat}", msg)
        _audit(
            db,
            action="root_ctl_ping_model",
            target_type="provider",
            target_id=f"{pid}:{mid}",
            details={"provider_id": pid, "model_id": mid, "ok": ok, "latency_ms": lat, "message": msg},
        )
    console.print(table)
    return 0


def cmd_audit_logs(db: Database, args: argparse.Namespace) -> int:
    logs = db.list_audit_logs(limit=args.limit, action=args.action)
    table = Table(title=f"Audit Logs (latest {len(logs)})")
    table.add_column("ID")
    table.add_column("Timestamp")
    table.add_column("Source")
    table.add_column("Actor")
    table.add_column("Action", style="cyan")
    table.add_column("Target")
    table.add_column("Details")

    for row in logs:
        table.add_row(
            str(row["id"]),
            (row["timestamp"] or "")[:19],
            row["source"],
            f"{row.get('actor_email') or row['actor_id']} (L{row.get('actor_level')})",
            row["action"],
            f"{row.get('target_type') or '-'}:{row.get('target_id') or '-'}",
            str(row.get("details") or {}),
        )
    console.print(table)
    return 0


def cmd_backup_db(db: Database, args: argparse.Namespace) -> int:
    out_path = Path(args.out) if args.out else None
    backup_file = db.backup_db(out_path=out_path)
    _audit(
        db,
        action="root_ctl_backup_db",
        target_type="database",
        target_id=str(backup_file),
        details={"backup_path": str(backup_file)},
    )
    console.print(f"[green]Database snapshot saved to:[/green] {backup_file}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m server.root_ctl",
        description="AODLF Level 0 Root Control Utility (server/SSH only).",
    )
    parser.add_argument(
        "--db-path",
        type=str,
        default=None,
        help="Optional override path to SQLite DB (defaults to data/aodlf.db).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init-org", help="Configure organization name, role labels, signup, and policies.")
    p_init.add_argument("--name", type=str, default=None)
    p_init.add_argument("--preset", choices=["education", "corporate"], default=None)
    p_init.add_argument("--self-signup", choices=["on", "off"], default=None)
    p_init.add_argument("--client-local-models", choices=["on", "off"], default=None)
    p_init.add_argument("--notice", type=str, default=None, help="Monitoring notice banner text.")
    p_init.add_argument("--label-admin", type=str, default=None, help="Custom display label for Level 1.")
    p_init.add_argument("--label-lead", type=str, default=None, help="Custom display label for Level 2.")
    p_init.add_argument("--label-member", type=str, default=None, help="Custom display label for Level 3.")

    p_list = sub.add_parser("list-users", help="List all accounts in the system.")
    p_list.add_argument("--status", choices=["active", "suspended", "deleted"], default=None)

    p_cadmin = sub.add_parser("create-admin", help="Create a Level 1 Admin account.")
    p_cadmin.add_argument("email", type=str)
    p_cadmin.add_argument("--name", type=str, default=None)
    p_cadmin.add_argument("--password", type=str, default=None)

    p_cuser = sub.add_parser("create-user", help="Create a user at level 1, 2, or 3.")
    p_cuser.add_argument("email", type=str)
    p_cuser.add_argument("--name", type=str, default=None)
    p_cuser.add_argument("--level", type=int, required=True, choices=[1, 2, 3])
    p_cuser.add_argument("--password", type=str, default=None)

    p_inv = sub.add_parser("invite", help="Create a direct invite token & URL (default level 2 Teacher/Lead).")
    p_inv.add_argument("email", type=str)
    p_inv.add_argument("--level", type=int, default=ACCESS_LEVEL_LEAD, choices=[1, 2, 3])

    p_lvl = sub.add_parser("set-level", help="Change a user's access level (1, 2, or 3).")
    p_lvl.add_argument("email", type=str)
    p_lvl.add_argument("level", type=int, choices=[1, 2, 3])

    p_susp = sub.add_parser("suspend", help="Suspend a user account without erasing data.")
    p_susp.add_argument("email", type=str)
    p_susp.add_argument("--reason", type=str, default="Suspended by Root Administrator.")

    p_unsusp = sub.add_parser("unsuspend", help="Reactivate a suspended user account.")
    p_unsusp.add_argument("email", type=str)
    p_appr = sub.add_parser("approve-user", help="Approve a pending user.")
    p_appr.add_argument("email", type=str)

    p_del = sub.add_parser("delete-user", help="Delete a user account (preserves data by default).")
    p_del.add_argument("email", type=str)
    p_del.add_argument("--purge-data", action="store_true", help="Also erase the user's personal data.")

    p_clean = sub.add_parser("cleanup-deleted-data", help="List or purge data belonging to deleted users.")
    p_clean.add_argument("--list", action="store_true", help="List deleted users with retained data.")
    p_clean.add_argument("--email", type=str, default=None)
    p_clean.add_argument("--older-than-days", type=int, default=None)

    p_ping = sub.add_parser("ping-models", help="Ping providers/models to check availability and latency.")
    p_ping.add_argument("--provider", type=str, default=None)
    p_ping.add_argument("--model", type=str, default=None)

    p_audit = sub.add_parser("audit-logs", help="View recent audit log entries.")
    p_audit.add_argument("--limit", type=int, default=30)
    p_audit.add_argument("--action", type=str, default=None)

    p_bak = sub.add_parser("backup-db", help="Create a safe SQLite backup snapshot.")
    p_bak.add_argument("--out", type=str, default=None)

    p_funnel = sub.add_parser("funnel", help="Toggle Tailscale Funneling.")
    p_funnel.add_argument("action", choices=["on", "off"], help="Action to perform (on/off).")

    p_srv = sub.add_parser("server", help="Manage the AODLF background/foreground server lifecycle.")
    p_srv.add_argument("action", choices=["start", "stop", "status", "restart", "logs"], help="Server action.")
    p_srv.add_argument("-d", "--detach", action="store_true", help="Start/restart in detached background mode.")
    p_srv.add_argument("--host", type=str, default=None, help="Bind host override.")
    p_srv.add_argument("--port", type=int, default=None, help="Bind port override.")
    p_srv.add_argument("--force", action="store_true", help="Force-kill when stopping or restarting.")
    p_srv.add_argument("-n", "--lines", type=int, default=40, help="Lines to print for `logs`.")

    return parser

def cmd_funnel(db: Database, args: argparse.Namespace) -> int:
    """Set the desired state for Tailscale Funneling in .env."""
    env_mgr = EnvManager()
    is_on = (args.action == "on")
    
    try:
        # Just update the configuration; let the server handle execution on next start
        env_mgr.set_funnel_enabled(is_on)
        status = "[green]ON[/green]" if is_on else "[yellow]OFF[/yellow]"
        console.print(f"Tailscale Funneling state set to [bold]{status}[/bold].")
        console.print("Restart the server to apply changes.")
        return 0
    except Exception as e:
        console.print(f"[red]Error updating funnel setting:[/red] {e}")
        return 1

def cmd_server(db: Database, args: argparse.Namespace) -> int:
    """Manage AODLF server lifecycle from Level 0 Root CLI."""
    action = args.action
    if action == "status":
        st = get_server_status()
        if st["running"]:
            console.print(
                f"[green]RUNNING[/green] ({'detached' if st.get('detached') else 'foreground'}) — "
                f"PID [bold]{st['pid']}[/bold], URL [cyan]{st['url']}[/cyan]"
            )
        else:
            console.print("[yellow]STOPPED[/yellow]")
        return 0

    if action == "logs":
        console.print(read_server_logs(lines=args.lines))
        return 0

    if action == "stop":
        ok, msg = stop_server(force=args.force)
        if ok:
            _audit(db, action="root_ctl_server_stop", target_type="server", details={"force": args.force, "message": msg})
            console.print(f"[green]{msg}[/green]")
            return 0
        console.print(f"[red]{msg}[/red]")
        return 1

    def_host, def_port = resolve_bind_defaults()
    bind_host = args.host or def_host
    bind_port = args.port if args.port is not None else def_port

    if action == "restart":
        st = get_server_status()
        if st["running"]:
            ok, msg = stop_server(force=args.force)
            console.print(msg)
            if not ok:
                return 1
        if args.detach:
            ok, msg, st_new = start_detached_server(host=bind_host, port=bind_port)
            if ok:
                _audit(db, action="root_ctl_server_start", target_type="server", details={"detached": True, "port": bind_port})
                console.print(f"[green]{msg}[/green]")
                return 0
            console.print(f"[red]{msg}[/red]")
            return 1
        import main as root_main
        return root_main.main(["start", "--host", bind_host, "--port", str(bind_port)])

    # action == "start"
    if args.detach:
        ok, msg, _ = start_detached_server(host=bind_host, port=bind_port)
        if ok:
            _audit(db, action="root_ctl_server_start", target_type="server", details={"detached": True, "port": bind_port})
            console.print(f"[green]{msg}[/green]")
            return 0
        console.print(f"[red]{msg}[/red]")
        return 1

    import main as root_main
    return root_main.main(["start", "--host", bind_host, "--port", str(bind_port)])

def main(argv: Optional[list] = None) -> int:
    EnvManager().load_env()
    parser = build_parser()
    args = parser.parse_args(argv)
    db = Database(db_path=Path(args.db_path) if args.db_path else None)
    try:
        cmd = args.command
        if cmd == "init-org": return cmd_init_org(db, args)
        if cmd == "list-users": return cmd_list_users(db, args)
        if cmd == "create-admin": return cmd_create_user(db, args, fixed_level=ACCESS_LEVEL_ADMIN)
        if cmd == "create-user": return cmd_create_user(db, args)
        if cmd == "invite": return cmd_invite(db, args)
        if cmd == "set-level": return cmd_set_level(db, args)
        if cmd == "suspend": return cmd_suspend(db, args)
        if cmd == "unsuspend": return cmd_unsuspend(db, args)
        if cmd == "approve-user": return cmd_approve_user(db, args)
        if cmd == "delete-user": return cmd_delete_user(db, args)
        if cmd == "cleanup-deleted-data": return cmd_cleanup_deleted_data(db, args)
        if cmd == "ping-models": return cmd_ping_models(db, args)
        if cmd == "audit-logs": return cmd_audit_logs(db, args)
        if cmd == "backup-db": return cmd_backup_db(db, args)
        if cmd == "funnel": return cmd_funnel(db, args)
        if cmd == "server": return cmd_server(db, args)
    except Exception as e:
        console.print(f"[red]Error executing {args.command}: {e}[/red]")
        return 1
    finally:
        db.close()
    return 0

if __name__ == "__main__":
    sys.exit(main())