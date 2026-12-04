"""Compose and send alert emails over SMTP."""
from __future__ import annotations

import html
import os
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr

from .config import Config, ConfigError


def email_settings(cfg: Config) -> dict:
    """Resolve SMTP settings: EMAIL_* env vars (from .env) win over config.yaml."""
    e = cfg.email
    env = os.environ
    to_env = env.get("EMAIL_TO", "")
    user = env.get("EMAIL_USER") or e.get("username") or ""
    return {
        "host": env.get("EMAIL_HOST") or e.get("smtp_host"),
        "port": int(env.get("EMAIL_PORT") or e.get("smtp_port") or 465),
        "user": user,
        "password": env.get("EMAIL_PASS") or env.get(e.get("password_env", "INCIDENT_WATCH_SMTP_PASSWORD"), ""),
        "to": [a.strip() for a in to_env.split(",") if a.strip()] or list(e.get("to_addrs") or []),
        "from": formataddr((e.get("from_name", "One-Eyed Raven"), user or e.get("from_addr", ""))),
    }


def send_email(cfg: Config, subject: str, text_body: str, html_body: str | None = None) -> None:
    s = email_settings(cfg)
    host, port, username, password, to_addrs = s["host"], s["port"], s["user"], s["password"], s["to"]
    if not host or not to_addrs or not username:
        raise ConfigError("Set EMAIL_HOST, EMAIL_USER and EMAIL_TO in .env (or the email section of config.yaml).")
    if not password:
        raise ConfigError("EMAIL_PASS is not set (put it in .env next to config.yaml).")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = s["from"]
    msg["To"] = ", ".join(to_addrs)
    msg.set_content(text_body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")

    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=ctx, timeout=30) as s:
            if username:
                s.login(username, password)
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.starttls(context=ctx)
            if username:
                s.login(username, password)
            s.send_message(msg)


def render_alert(*, kind: str, region: str, labels: list[str], items, trusted_count: int,
                 prefix: str) -> tuple[str, str, str]:
    """Return (subject, text, html) for an incident cluster."""
    tag = "UPDATE" if kind == "update" else "ALERT"
    what = " / ".join(labels)
    subject = f"{prefix} {tag}: {what} — {region} ({trusted_count} sources)"

    lines = [
        f"{tag}: possible large-scale incident in {region}",
        f"Type: {what}",
        f"Corroborated by {trusted_count} distinct trusted outlets.",
        "",
        "Reports (oldest first):",
    ]
    rows = []
    for it in items:
        when = it.published_at.astimezone().strftime("%b %d %I:%M %p %Z")
        mark = "" if it.trusted else " (untrusted, not counted)"
        lines.append(f"- [{when}] {it.source_name}{mark}: {it.title}\n  {it.link}")
        rows.append(
            f"<li><b>{html.escape(it.source_name)}</b>{html.escape(mark)} "
            f"<span style='color:#666'>{html.escape(when)}</span><br>"
            f"<a href='{html.escape(it.link, quote=True)}'>{html.escape(it.title)}</a></li>"
        )
    lines += ["", "Automated alert from One-Eyed Raven. Verify with official sources before acting."]
    text = "\n".join(lines)
    html_body = (
        f"<h2 style='margin:0 0 8px'>{tag}: {html.escape(what)}</h2>"
        f"<p style='margin:0 0 12px'><b>{html.escape(region)}</b> — corroborated by "
        f"<b>{trusted_count}</b> distinct trusted outlets.</p>"
        f"<ol>{''.join(rows)}</ol>"
        "<p style='color:#666;font-size:12px'>Automated alert from One-Eyed Raven. "
        "Verify with official sources before acting.</p>"
    )
    return subject, text, html_body
