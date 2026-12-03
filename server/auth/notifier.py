"""
Notification service for suspensions, unsuspensions, invites, and account changes.
Sends SMTP email when configured in .env and always records notifications in SQLite.
"""

from email.message import EmailMessage
import os
import smtplib
from typing import Any, Dict, Optional

from server.db.database import Database


class Notifier:
    """Handles optional SMTP email delivery + persistent notification logging."""

    def __init__(self, db: Database):
        self.db = db

    def _try_send_smtp(self, to_email: str, subject: str, body: str) -> bool:
        smtp_host = os.getenv("SMTP_HOST", "").strip()
        if not smtp_host:
            return False

        smtp_port = int(os.getenv("SMTP_PORT", "587") or 587)
        smtp_user = os.getenv("SMTP_USER", "").strip()
        smtp_pass = os.getenv("SMTP_PASSWORD", "").strip()
        smtp_from = os.getenv("SMTP_FROM", smtp_user or "noreply@aodlf.local").strip()

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = smtp_from
        msg["To"] = to_email
        msg.set_content(body)

        try:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
                server.ehlo()
                if smtp_port in (587, 25):
                    try:
                        server.starttls()
                        server.ehlo()
                    except Exception:
                        pass
                if smtp_user and smtp_pass:
                    server.login(smtp_user, smtp_pass)
                server.send_message(msg)
            return True
        except Exception:
            return False

    def dispatch(
        self,
        email: str,
        kind: str,
        subject: str,
        body: str,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        sent = self._try_send_smtp(email, subject, body)
        return self.db.record_notification(
            email=email,
            kind=kind,
            subject=subject,
            body=body,
            user_id=user_id,
            email_sent=sent,
        )

    def notify_suspension(self, user: Dict[str, Any], reason: str, org_name: str = "AODLF") -> Dict[str, Any]:
        subject = f"[{org_name}] Your account has been suspended"
        body = (
            f"Hello {user.get('display_name', user['email'])},\n\n"
            f"Your {org_name} account ({user['email']}) has been suspended by an administrator.\n"
            f"Reason: {reason}\n\n"
            "Your stored data has not been deleted, but access is blocked until an administrator "
            "lifts the suspension."
        )
        return self.dispatch(
            email=user["email"],
            kind="suspension",
            subject=subject,
            body=body,
            user_id=user["id"],
        )

    def notify_unsuspension(self, user: Dict[str, Any], org_name: str = "AODLF") -> Dict[str, Any]:
        subject = f"[{org_name}] Your account has been reactivated"
        body = (
            f"Hello {user.get('display_name', user['email'])},\n\n"
            f"Your {org_name} account ({user['email']}) is active again. You may now sign in."
        )
        return self.dispatch(
            email=user["email"],
            kind="unsuspension",
            subject=subject,
            body=body,
            user_id=user["id"],
        )

    def notify_invite(
        self,
        email: str,
        invite_url: str,
        role_label: str,
        org_name: str = "AODLF",
    ) -> Dict[str, Any]:
        subject = f"[{org_name}] You have been invited as {role_label}"
        body = (
            f"Hello,\n\n"
            f"An administrator has invited you to join {org_name} with the role: {role_label}.\n"
            f"Open this link to create your account:\n{invite_url}\n"
        )
        return self.dispatch(
            email=email,
            kind="invite",
            subject=subject,
            body=body,
            user_id=None,
        )
