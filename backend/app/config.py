"""Runtime configuration, encrypted secrets, and provider profiles."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from . import constants
from .db import ROOT, db_session
from .db.models import AppSetting
from .errors import BusinessError

COLLECTOR_POLICIES = {"open", "strict"}
ReasoningEffort = Literal["minimal", "low", "medium", "high", "xhigh"]
AGENT_REASONING_EFFORTS = {"minimal", "low", "medium", "high", "xhigh"}


def data_dir() -> Path:
    return Path(os.getenv("DATA_DIR", str(ROOT / "data"))).resolve()


def image_dir() -> Path:
    return data_dir() / "images"


def v1_images_dir() -> Path | None:
    raw = os.getenv("V1_IMAGES_DIR", "").strip()
    if not raw:
        return None
    path = Path(raw).resolve()
    return path if path.is_dir() else None


def settings_cipher(create: bool = False):
    try:
        from cryptography.fernet import Fernet
    except ImportError as exc:
        raise BusinessError(503, "缺少密钥加密依赖 cryptography") from exc
    path = data_dir() / ".secrets" / "provider.key"
    if create and not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        key = Fernet.generate_key()
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "wb") as stream:
                stream.write(key)
    try:
        return Fernet(path.read_bytes())
    except OSError as exc:
        raise BusinessError(503, "本地密钥文件不可用") from exc


def get_setting(key: str, default: str = "") -> str:
    with db_session() as db:
        row = db.get(AppSetting, key)
        return row.value if row else default


def set_setting(key: str, value: str) -> None:
    with db_session() as db:
        row = db.get(AppSetting, key)
        if row:
            row.value = value
        else:
            db.add(AppSetting(key=key, value=value))


def delete_setting(key: str) -> None:
    with db_session() as db:
        db.execute(delete(AppSetting).where(AppSetting.key == key))


def _same_provider(base_url: str, saved_url: str) -> bool:
    try:
        return base_url == provider_base_url(saved_url)
    except BusinessError:
        return False


def provider_base_url(value: str) -> str:
    base_url = value.strip().rstrip("/")
    try:
        url = urlparse(base_url)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username is not None
            or url.query
            or url.fragment
            or url.params
            or any(ch.isspace() for ch in base_url)
        ):
            raise ValueError
        _ = url.port
    except ValueError as exc:
        raise BusinessError(422, "Base URL 必须是有效的 HTTP(S) API 地址，不能包含凭据或查询参数") from exc
    for endpoint in ("/chat/completions", "/responses", "/models"):
        if url.path.endswith(endpoint):
            return base_url.removesuffix(endpoint).rstrip("/")
    return base_url


def agent_reasoning_effort() -> str:
    val = get_setting("agent.reasoning_effort", "high").strip().lower()
    return val if val in AGENT_REASONING_EFFORTS else "high"


def vision_reasoning_effort() -> str:
    val = get_setting("vision.reasoning_effort", "high").strip().lower()
    return val if val in AGENT_REASONING_EFFORTS else "high"


def audit_reasoning_effort() -> str:
    val = get_setting("audit.reasoning_effort", "").strip().lower()
    return val if val in AGENT_REASONING_EFFORTS else ""


def profile(kind: str, *, stored: dict[str, str] | None = None) -> dict[str, str]:
    defaults: dict[str, dict[str, str]] = {
        "agent": {
            "base_url": os.getenv("AGENT_API_BASE_URL", "https://api.openai.com/v1"),
            "main_agent_model": os.getenv("AGENT_MAIN_MODEL", ""),
            "sub_agent_model": os.getenv("AGENT_SUB_MODEL", ""),
        },
        "vision": {
            "base_url": os.getenv("VISION_API_BASE_URL", "https://api.openai.com/v1"),
            "model": os.getenv("VISION_MODEL", ""),
        },
        "audit": {
            "base_url": os.getenv("AUDIT_API_BASE_URL", ""),
            "model": os.getenv("AUDIT_MODEL", ""),
        },
    }
    res = defaults[kind].copy()
    if stored is None:
        with db_session() as db:
            rows = db.scalars(select(AppSetting).where(AppSetting.key.like(f"{kind}.%"))).all()
            stored = {r.key: r.value for r in rows}
    for key in list(res):
        if f"{kind}.{key}" in stored:
            res[key] = stored[f"{kind}.{key}"]
    overridden = stored.get(f"{kind}.key_override") == "1"
    encrypted = stored.get(f"{kind}.api_key_ciphertext", "")
    env_key = {"agent": "AGENT_API_KEY", "vision": "VISION_API_KEY", "audit": "AUDIT_API_KEY"}[kind]
    if encrypted:
        res["api_key"] = decrypt_provider_key(encrypted)
    elif not overridden:
        res["api_key"] = os.getenv(env_key, "")
    else:
        res["api_key"] = ""
    return res


def decrypt_provider_key(ciphertext: str) -> str:
    try:
        return settings_cipher().decrypt(ciphertext.encode()).decode()
    except Exception:
        return ""


def effective_audit_profile() -> dict[str, Any]:
    raw = profile("audit")
    vis = profile("vision")
    raw_base = raw["base_url"].strip()
    raw_model = raw["model"].strip()
    raw_key = raw["api_key"]
    raw_effort = audit_reasoning_effort()
    using_vision = not bool(raw_model)
    eff_base = raw_base or vis["base_url"]
    eff_model = vis["model"] if using_vision else raw_model
    overridden = get_setting("audit.key_override") == "1"
    if raw_key:
        eff_key = raw_key
    elif using_vision and not raw_base:
        eff_key = vis["api_key"]
    elif not overridden and _same_provider(eff_base, vis["base_url"]):
        eff_key = vis["api_key"]
    else:
        eff_key = ""
    return {
        "base_url": raw_base,
        "model": raw_model,
        "reasoning_effort": raw_effort,
        "api_key_configured": bool(raw_key),
        "using_vision_fallback": using_vision,
        "effective_base_url": eff_base,
        "effective_model": eff_model,
        "effective_reasoning_effort": raw_effort or vision_reasoning_effort(),
        "configured": bool(eff_key and eff_model),
        "_api_key": eff_key,
    }


def public_profile(kind: str) -> dict[str, Any]:
    if kind == "audit":
        eff = effective_audit_profile()
        return {k: v for k, v in eff.items() if k != "_api_key"}
    val = profile(kind)
    model_key = "main_agent_model" if kind == "agent" else "model"
    out: dict[str, Any] = {
        "base_url": val["base_url"],
        "main_agent_model": val.get("main_agent_model", ""),
        "sub_agent_model": val.get("sub_agent_model", ""),
        "model": val.get("model", ""),
        "api_key_configured": bool(val["api_key"]),
        "configured": bool(val["api_key"] and val.get(model_key)),
    }
    if kind == "agent":
        out["reasoning_effort"] = agent_reasoning_effort()
    elif kind == "vision":
        out["reasoning_effort"] = vision_reasoning_effort()
    return out


def redaction_keys(*request_keys: str) -> tuple[str, ...]:
    from . import model_settings

    secrets = [*request_keys, *(os.getenv(name, "") for name in ("AGENT_API_KEY", "VISION_API_KEY", "AUDIT_API_KEY"))]
    try:
        secrets.extend(model_settings.saved_secrets())
    except Exception:
        pass
    return tuple(sorted(set(filter(None, secrets)), key=len, reverse=True))


def redact_secrets(value: str, *request_keys: str) -> str:
    for sec in redaction_keys(*request_keys):
        value = value.replace(sec, "[REDACTED]")
    return value


def collector_options() -> dict[str, Any]:
    with db_session() as db:
        rows = db.scalars(select(AppSetting).where(AppSetting.key.like("collector.%"))).all()
        raw = {r.key.removeprefix("collector."): r.value for r in rows}

    def num(key: str, default: int, maximum: int) -> int:
        try:
            return min(max(int(raw.get(key, default)), 1), maximum)
        except ValueError:
            return default

    try:
        max_repairs = min(max(int(raw.get("prepare_max_repairs", "4")), 0), 4)
    except ValueError:
        max_repairs = 4
    policy = raw.get("policy", "open").strip().lower()
    mode = raw.get("resolution_mode", "any")
    if mode not in {"any", "custom", *constants.RESOLUTION_PRESETS}:
        mode = "any"
    long_edge = num("custom_long_edge", 1280, constants.MAX_RESOLUTION_EDGE)
    short_edge = min(num("custom_short_edge", 720, constants.MAX_RESOLUTION_EDGE), long_edge)
    return {
        "policy": policy if policy in COLLECTOR_POLICIES else "open",
        "allow_private_hosts": raw.get("allow_private_hosts", "0").strip().lower() in {"1", "true", "yes", "on"},
        "max_image_mib": num("max_image_mib", constants.DEFAULT_IMAGE_DOWNLOAD_MIB, constants.MAX_IMAGE_DOWNLOAD_MIB),
        "resolution_mode": mode,
        "custom_long_edge": long_edge,
        "custom_short_edge": short_edge,
        "max_pages_per_run": num("max_pages_per_run", 120, 2000),
        **{key: num(key, default, maximum) for key, (default, maximum) in PREPARATION_LIMITS.items()},
        "prepare_max_repairs": max_repairs,
    }


def site_credentials(site_id: str) -> dict[str, Any]:
    token = get_setting(f"site.creds.{site_id}")
    if not token:
        return {}
    try:
        val = json.loads(settings_cipher().decrypt(token.encode()).decode())
        return val if isinstance(val, dict) else {}
    except Exception:
        return {}


def save_site_credentials(site_id: str, headers: dict[str, str], cookies: str, *, clear: bool = False) -> bool:
    key = f"site.creds.{site_id}"
    if clear:
        delete_setting(key)
        return False
    clean = {str(k).strip(): str(v) for k, v in headers.items() if str(k).strip()}
    blob = json.dumps({"headers": clean, "cookies": cookies.strip()}, ensure_ascii=False)
    token = settings_cipher(create=True).encrypt(blob.encode()).decode()
    set_setting(key, token)
    return bool(clean or cookies.strip())


class AgentSettingsInput(BaseModel):
    base_url: str = Field(min_length=8, max_length=2000)
    api_key: str = Field(default="", max_length=8192)
    clear_api_key: bool = False
    main_agent_model: str = Field(min_length=1, max_length=200)
    sub_agent_model: str = Field(min_length=1, max_length=200)
    reasoning_effort: ReasoningEffort | None = None


class VisionSettingsInput(BaseModel):
    base_url: str = Field(min_length=8, max_length=2000)
    api_key: str = Field(default="", max_length=8192)
    clear_api_key: bool = False
    model: str = Field(min_length=1, max_length=200)
    reasoning_effort: ReasoningEffort | None = None


class AuditSettingsInput(BaseModel):
    base_url: str = Field(default="", max_length=2000)
    api_key: str = Field(default="", max_length=8192)
    clear_api_key: bool = False
    model: str = Field(default="", max_length=200)
    reasoning_effort: ReasoningEffort | Literal[""] | None = None


PREPARATION_LIMITS = {
    "prepare_timeout_minutes": (60, 90),
    "prepare_model_timeout_seconds": (300, 600),
    "prepare_probe_limit": (120, 120),
    "prepare_mapping_probe_limit": (80, 80),
    "prepare_author_probe_limit": (60, 60),
    "prepare_turn_limit": (120, 120),
    "prepare_turns_per_loop": (50, 120),
    "prepare_trial_limit": (8, 12),
    "verify_scope_target": (8, 12),
    "verify_scope_limit": (20, 24),
}


class CollectorSettingsInput(BaseModel):
    policy: str = Field(default="open", pattern="^(open|strict)$")
    allow_private_hosts: bool = False
    max_image_mib: int = Field(default=constants.DEFAULT_IMAGE_DOWNLOAD_MIB, ge=1, le=constants.MAX_IMAGE_DOWNLOAD_MIB)
    resolution_mode: Literal["any", "720p", "1080p", "custom"] = "any"
    custom_long_edge: int = Field(default=1280, ge=1, le=constants.MAX_RESOLUTION_EDGE)
    custom_short_edge: int = Field(default=720, ge=1, le=constants.MAX_RESOLUTION_EDGE)
    max_pages_per_run: int = Field(default=120, ge=5, le=2000)
    prepare_timeout_minutes: int = Field(default=60, ge=2, le=90)
    prepare_model_timeout_seconds: int = Field(default=300, ge=30, le=600)
    prepare_probe_limit: int = Field(default=120, ge=4, le=120)
    prepare_mapping_probe_limit: int = Field(default=80, ge=2, le=80)
    prepare_author_probe_limit: int = Field(default=60, ge=2, le=60)
    prepare_turn_limit: int = Field(default=120, ge=4, le=120)
    prepare_turns_per_loop: int = Field(default=50, ge=4, le=120)
    prepare_trial_limit: int = Field(default=8, ge=1, le=12)
    prepare_max_repairs: int = Field(default=4, ge=0, le=4)
    verify_scope_target: int = Field(default=8, ge=1, le=12)
    verify_scope_limit: int = Field(default=20, ge=1, le=24)


def save_profile(kind: Literal["agent", "vision"], payload: AgentSettingsInput | VisionSettingsInput) -> dict[str, Any]:
    curr = profile(kind)
    base = provider_base_url(payload.base_url)
    if curr["api_key"] and not payload.api_key.strip() and not payload.clear_api_key and not _same_provider(base, curr["base_url"]):
        raise BusinessError(422, "更换 Base URL 时请重新输入 API Key")
    pairs: dict[str, str] = {"base_url": base}
    if kind == "agent":
        assert isinstance(payload, AgentSettingsInput)
        pairs["main_agent_model"] = payload.main_agent_model.strip()
        pairs["sub_agent_model"] = payload.sub_agent_model.strip()
        pairs["reasoning_effort"] = payload.reasoning_effort or agent_reasoning_effort()
    else:
        assert isinstance(payload, VisionSettingsInput)
        pairs["model"] = payload.model.strip()
        pairs["reasoning_effort"] = payload.reasoning_effort or vision_reasoning_effort()
    with db_session() as db:
        for k, v in pairs.items():
            full = f"{kind}.{k}"
            row = db.get(AppSetting, full)
            if row:
                row.value = v
            else:
                db.add(AppSetting(key=full, value=v))
        if payload.api_key.strip():
            token = settings_cipher(create=True).encrypt(payload.api_key.strip().encode()).decode()
            for k, v in ((f"{kind}.api_key_ciphertext", token), (f"{kind}.key_override", "1")):
                row = db.get(AppSetting, k)
                if row:
                    row.value = v
                else:
                    db.add(AppSetting(key=k, value=v))
        elif payload.clear_api_key:
            db.execute(delete(AppSetting).where(AppSetting.key == f"{kind}.api_key_ciphertext"))
            row = db.get(AppSetting, f"{kind}.key_override")
            if row:
                row.value = "1"
            else:
                db.add(AppSetting(key=f"{kind}.key_override", value="1"))
    return public_profile(kind)


def save_audit_profile(payload: AuditSettingsInput) -> dict[str, Any]:
    curr = profile("audit")
    raw_base = payload.base_url.strip()
    base = provider_base_url(raw_base) if raw_base else ""
    if curr["api_key"] and not payload.api_key.strip() and not payload.clear_api_key and base and curr["base_url"] and not _same_provider(base, curr["base_url"]):
        raise BusinessError(422, "更换 Base URL 时请重新输入 API Key")
    effort = audit_reasoning_effort() if payload.reasoning_effort is None else payload.reasoning_effort
    pairs = {"base_url": base, "model": payload.model.strip(), "reasoning_effort": effort}
    with db_session() as db:
        for k, v in pairs.items():
            full = f"audit.{k}"
            row = db.get(AppSetting, full)
            if row:
                row.value = v
            else:
                db.add(AppSetting(key=full, value=v))
        if payload.api_key.strip():
            token = settings_cipher(create=True).encrypt(payload.api_key.strip().encode()).decode()
            for k, v in (("audit.api_key_ciphertext", token), ("audit.key_override", "1")):
                row = db.get(AppSetting, k)
                if row:
                    row.value = v
                else:
                    db.add(AppSetting(key=k, value=v))
        elif payload.clear_api_key:
            db.execute(delete(AppSetting).where(AppSetting.key == "audit.api_key_ciphertext"))
            if not base and not pairs["model"]:
                db.execute(delete(AppSetting).where(AppSetting.key == "audit.key_override"))
            else:
                row = db.get(AppSetting, "audit.key_override")
                if row:
                    row.value = "1"
                else:
                    db.add(AppSetting(key="audit.key_override", value="1"))
    return public_profile("audit")


def cors_allow_origins() -> list[str]:
    raw = os.getenv("CORS_ALLOW_ORIGINS", "").strip()
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


def vision_analyze_token() -> str:
    return os.getenv("VISION_ANALYZE_TOKEN", "").strip()


def save_collector_options(payload: CollectorSettingsInput) -> dict[str, Any]:
    if payload.custom_short_edge > payload.custom_long_edge:
        raise BusinessError(422, "自定义分辨率短边不能大于长边")
    if payload.verify_scope_target > payload.verify_scope_limit:
        raise BusinessError(422, "验收栏目目标数不能超过栏目上限")
    pairs = {k: str(v) for k, v in payload.model_dump().items()}
    pairs["allow_private_hosts"] = "1" if payload.allow_private_hosts else "0"
    with db_session() as db:
        for k, v in pairs.items():
            full = f"collector.{k}"
            row = db.get(AppSetting, full)
            if row:
                row.value = v
            else:
                db.add(AppSetting(key=full, value=v))
    return collector_options()
