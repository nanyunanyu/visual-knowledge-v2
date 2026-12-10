"""SMTP configuration and durable production-alert email delivery."""
from __future__ import annotations

import json
import re
import smtplib
import ssl
from datetime import timedelta
from email.message import EmailMessage
from typing import Any

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from .. import config
from ..db import db_session, utcnow
from ..db.models import AlertEmailEvent

EMAIL_SETTINGS_KEY = "alerts.email.settings"
EMAIL_PASSWORD_KEY = "alerts.email.password_ciphertext"


class EmailSettingsInput(BaseModel):
    enabled: bool = False
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(ge=1, le=65535)
    security: str = Field(default="starttls", pattern="^(ssl|starttls)$")
    username: str = Field(default="", max_length=320)
    password: str = Field(default="", max_length=4096)
    clear_password: bool = False
    sender_email: str = Field(min_length=3, max_length=320)
    sender_name: str = Field(default="生产预警", max_length=100)
    recipients: list[str] = Field(min_length=1, max_length=100)

    @field_validator("host", "username", "sender_name")
    @classmethod
    def strip_strings(cls, value: str) -> str:
        normalized = value.strip()
        if "\r" in normalized or "\n" in normalized:
            raise ValueError("SMTP 配置不能包含换行符")
        return normalized

    @field_validator("host")
    @classmethod
    def validate_host(cls, value: str) -> str:
        if not value:
            raise ValueError("SMTP 主机不能为空")
        return value

    @field_validator("recipients")
    @classmethod
    def normalize_recipients(cls, value: list[str]) -> list[str]:
        normalized = list(dict.fromkeys(str(item).strip().lower() for item in value))
        if any(not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", item) for item in normalized):
            raise ValueError("收件人邮箱格式不正确")
        if not normalized:
            raise ValueError("至少需要一个通知邮箱")
        return normalized

    @field_validator("sender_email")
    @classmethod
    def validate_sender_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", normalized):
            raise ValueError("发件人邮箱格式不正确")
        return normalized


def _read_password() -> str:
    ciphertext = config.get_setting(EMAIL_PASSWORD_KEY, "")
    if not ciphertext:
        return ""
    try:
        return config.settings_cipher().decrypt(ciphertext.encode()).decode()
    except Exception as exc:
        raise RuntimeError("SMTP 密码无法解密，请检查 DATA_DIR/.secrets/provider.key") from exc


def email_settings() -> dict[str, Any]:
    try:
        data = json.loads(config.get_setting(EMAIL_SETTINGS_KEY, "{}"))
        data["password"] = ""
        data["password_configured"] = bool(config.get_setting(EMAIL_PASSWORD_KEY, ""))
        return data
    except Exception:
        return {"enabled": False, "host": "", "port": 587, "security": "starttls", "username": "", "sender_email": "", "sender_name": "生产预警", "recipients": [], "password": "", "password_configured": bool(config.get_setting(EMAIL_PASSWORD_KEY, ""))}


def save_email_settings(payload: EmailSettingsInput) -> dict[str, Any]:
    data = payload.model_dump(mode="json", exclude={"password", "clear_password"})
    data["recipients"] = [str(item).lower() for item in payload.recipients]
    config.set_setting(EMAIL_SETTINGS_KEY, json.dumps(data, ensure_ascii=False))
    if payload.clear_password:
        config.delete_setting(EMAIL_PASSWORD_KEY)
    elif payload.password:
        encrypted = config.settings_cipher(create=True).encrypt(payload.password.encode()).decode()
        config.set_setting(EMAIL_PASSWORD_KEY, encrypted)
    return email_settings()


def _deliver(*, recipients: list[str], subject: str, body: str, settings: dict[str, Any], password: str) -> None:
    message = EmailMessage()
    sender_name = settings.get("sender_name") or "生产预警"
    message["From"] = f"{sender_name} <{settings['sender_email']}>"
    message["To"] = ", ".join(recipients)
    message["Subject"] = subject
    message.set_content(body)
    context = ssl.create_default_context()
    if settings["security"] == "ssl":
        client = smtplib.SMTP_SSL(settings["host"], settings["port"], timeout=20, context=context)
    else:
        client = smtplib.SMTP(settings["host"], settings["port"], timeout=20)
    with client as smtp:
        if settings["security"] == "starttls":
            smtp.starttls(context=context)
        if settings.get("username"):
            smtp.login(settings["username"], password)
        smtp.send_message(message, to_addrs=recipients)


def send_test_email() -> dict[str, Any]:
    settings = email_settings()
    if not settings.get("host") or not settings.get("recipients") or not settings.get("sender_email"):
        raise ValueError("请先保存完整 SMTP 配置和至少一个收件人")
    _deliver(recipients=settings["recipients"], subject="生产预警 SMTP 测试", body="SMTP 测试邮件发送成功。", settings=settings, password=_read_password())
    return {"sent": True, "recipient_count": len(settings["recipients"])}


def dispatch_email_events(limit: int = 10) -> None:
    settings = email_settings()
    with db_session() as db:
        stale = db.scalars(select(AlertEmailEvent).where(AlertEmailEvent.status == "sending", AlertEmailEvent.created_at < utcnow() - timedelta(minutes=5))).all()
        for event in stale:
            event.status = "pending"
            event.next_attempt_at = utcnow()
        rows = db.scalars(select(AlertEmailEvent).where(AlertEmailEvent.status == "pending", AlertEmailEvent.next_attempt_at <= utcnow()).order_by(AlertEmailEvent.id).limit(limit).with_for_update(skip_locked=True)).all()
        if not rows:
            return
        ids = [row.id for row in rows]
        for row in rows:
            row.status = "sending"

    for event_id in ids:
        with db_session() as db:
            event = db.get(AlertEmailEvent, event_id)
            if not event:
                continue
            payload = dict(event.payload)
        if not settings.get("enabled") or not settings.get("recipients") or not settings.get("host"):
            with db_session() as db:
                row = db.get(AlertEmailEvent, event_id)
                if row and row.status == "sending":
                    row.status = "suppressed"
            continue
        try:
            subject = payload["subject"]
            body = payload["body"]
            _deliver(recipients=settings["recipients"], subject=subject, body=body, settings=settings, password=_read_password())
        except Exception as exc:
            with db_session() as db:
                row = db.get(AlertEmailEvent, event_id)
                if row:
                    row.attempts += 1
                    row.status = "pending"
                    row.last_error = str(exc)[:2000]
                    row.next_attempt_at = utcnow() + timedelta(seconds=min(3600, 30 * (2 ** min(row.attempts, 7))))
        else:
            with db_session() as db:
                row = db.get(AlertEmailEvent, event_id)
                if row:
                    row.attempts += 1
                    row.status = "sent"
                    row.sent_at = utcnow()
                    row.last_error = ""
