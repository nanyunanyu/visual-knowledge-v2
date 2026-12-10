"""Password-only workbench access and signed session cookies."""
from __future__ import annotations

import hashlib
import hmac
import os
import time

from fastapi import APIRouter, Cookie, HTTPException, Request, Response
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/v1/auth")
COOKIE_NAME = "vk_v2_session"
SESSION_SECONDS = 14 * 24 * 60 * 60


class LoginInput(BaseModel):
    password: str = Field(min_length=1, max_length=1024)


def _password() -> str:
    return os.getenv("AUTH_PASSWORD", "")


def _signature(timestamp: str, password: str) -> str:
    key = hashlib.sha256(("visual-knowledge-v2-session:" + password).encode()).digest()
    return hmac.new(key, timestamp.encode(), hashlib.sha256).hexdigest()


def _valid_session(token: str | None) -> bool:
    password = _password()
    if not password:
        return True
    if not token:
        return False
    timestamp, separator, signature = token.partition(".")
    if not separator or not timestamp.isdigit() or len(signature) != 64:
        return False
    issued = int(timestamp)
    now = int(time.time())
    return issued <= now and now - issued < SESSION_SECONDS and hmac.compare_digest(
        signature, _signature(timestamp, password)
    )


@router.get("/status")
def status(vk_v2_session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    enabled = bool(_password())
    return {"enabled": enabled, "authenticated": not enabled or _valid_session(vk_v2_session)}


@router.post("/login")
def login(payload: LoginInput, request: Request, response: Response):
    password = _password()
    if not password:
        return {"enabled": False, "authenticated": True}
    if not hmac.compare_digest(payload.password.encode(), password.encode()):
        raise HTTPException(status_code=401, detail="密码不正确")
    timestamp = str(int(time.time()))
    secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    response.set_cookie(
        COOKIE_NAME,
        f"{timestamp}.{_signature(timestamp, password)}",
        max_age=SESSION_SECONDS,
        httponly=True,
        secure=secure,
        samesite="strict",
        path="/",
    )
    return {"enabled": True, "authenticated": True}


@router.post("/logout", status_code=204)
def logout(response: Response):
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, samesite="strict")


@router.get("/verify", status_code=204)
def verify(vk_v2_session: str | None = Cookie(default=None, alias=COOKIE_NAME)):
    if not _valid_session(vk_v2_session):
        raise HTTPException(status_code=401, detail="需要输入访问密码")

