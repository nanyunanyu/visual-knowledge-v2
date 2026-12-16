"""Model catalog, task bindings, and the live projection of legacy settings."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Literal
from uuid import NAMESPACE_URL, uuid4, uuid5

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import or_, select

from . import config
from .db import advisory_lock, db_session
from .db.models import AppSetting
from .errors import BusinessError

Role = Literal["main", "sub", "vision", "audit"]
Modality = Literal["text", "image"]
LABELS = {"main": "主 Agent", "sub": "子 Agent", "vision": "视觉", "audit": "审核"}
LEGACY_NAMES = {"legacy-agent": "原 Agent 连接", "legacy-vision": "原视觉连接", "legacy-audit": "原审核连接"}
KEY = "llm.model_settings.v1"
CHECKS_KEY = "llm.model_checks.v1"


class ModelDetails(BaseModel):
    upstream_id: str = Field(min_length=1, max_length=200)
    name: str = Field(default="", max_length=200)
    model_type: Literal["chat", "image", "embedding"] = "chat"
    input_modalities: list[Modality] | None = None
    output_modalities: list[Modality] | None = None
    image_input: bool | None = None
    tools: bool | None = None
    reasoning: bool | None = None
    context_length: int | None = Field(default=None, gt=0, le=100_000_000)

    @field_validator("upstream_id", "name", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="before")
    @classmethod
    def read_legacy_modalities(cls, value):
        if isinstance(value, dict) and "input_modalities" not in value and isinstance(value.get("image_input"), bool):
            return {**value, "input_modalities": ["text", "image"] if value["image_input"] else ["text"]}
        return value

    @field_validator("input_modalities", "output_modalities")
    @classmethod
    def unique_modalities(cls, value):
        return list(dict.fromkeys(value)) if value is not None else None

    @model_validator(mode="after")
    def sync_image_input(self):
        self.image_input = "image" in self.input_modalities if self.input_modalities is not None else None
        return self

    def supports(self, role: Role) -> bool:
        if self.model_type != "chat" or (self.output_modalities is not None and "text" not in self.output_modalities):
            return False
        if self.input_modalities is not None and "text" not in self.input_modalities:
            return False
        return self.tools is not False if role in ("main", "sub") else self.image_input is not False


class Binding(BaseModel):
    model_id: str | None = None
    reasoning_effort: config.ReasoningEffort | None = None


class Revision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)


class BindingInput(Revision, Binding):
    pass


class ProviderInput(Revision):
    name: str | None = Field(default=None, max_length=100)
    base_url: str | None = Field(default=None, max_length=2000)
    api_key: str = Field(default="", max_length=8192, repr=False)
    clear_api_key: bool = False
    enabled: bool | None = None


class ModelsInput(Revision):
    add: list[ModelDetails] = Field(default_factory=list, max_length=500)
    remove: list[str] = Field(default_factory=list, max_length=500)


class ProviderSettings(BaseModel):
    name: str
    base_url: str | None = None
    key_ciphertext: str | None = Field(default=None, repr=False)
    key_url: str | None = None
    models: dict[str, ModelDetails] = Field(default_factory=dict)
    hidden_models: set[str] = Field(default_factory=set)
    enabled: bool = True


class Settings(BaseModel):
    revision: int = 0
    providers: dict[str, ProviderSettings] = Field(default_factory=dict)
    hidden_providers: set[str] = Field(default_factory=set)
    bindings: dict[Role, Binding] = Field(default_factory=dict)


class CheckResult(BaseModel):
    fingerprint: str
    started_at: datetime
    checked_at: datetime
    ok: bool
    protocols: list[Literal["responses", "chat_completions"]]
    message: str


@dataclass(frozen=True)
class Connection:
    id: str
    name: str
    base_url: str
    api_key: str = field(repr=False)
    enabled: bool = True


@dataclass(frozen=True)
class ResolvedModel:
    connection: Connection | None
    upstream_id: str
    reasoning_effort: str
    follows_vision: bool = False
    details: ModelDetails | None = None

    @property
    def model_id(self) -> str | None:
        if self.connection and self.upstream_id:
            return model_id(self.connection.id, self.upstream_id)
        return None

    @property
    def fingerprint(self) -> str:
        conn = self.connection
        fields = [
            self.model_id, canonical_url(conn.base_url) if conn else "", conn.api_key if conn else "",
            conn.enabled if conn else False, self.reasoning_effort, self.details.context_length if self.details else None,
        ]
        return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()

    @property
    def configured(self) -> bool:
        conn = self.connection
        return bool(self.upstream_id and conn and conn.enabled and conn.api_key and canonical_url(conn.base_url))

    def require_connection(self, role: Role) -> Connection:
        if not self.configured or self.connection is None:
            raise BusinessError(503, f"请先在模型管理页配置{LABELS[role]}模型与 API Key")
        return replace(self.connection, base_url=config.provider_base_url(self.connection.base_url))


def canonical_url(value: str) -> str:
    try:
        return config.provider_base_url(value)
    except BusinessError:
        return ""


def model_id(provider_id: str, upstream_id: str) -> str:
    return uuid5(NAMESPACE_URL, f"visual-knowledge:model:{provider_id}:{upstream_id}").hex


def _effort(rows: dict[str, str], kind: str) -> str:
    effort = rows.get(f"{kind}.reasoning_effort", "").strip().lower()
    if effort in config.AGENT_REASONING_EFFORTS:
        return effort
    return "" if kind == "audit" else "high"


class Catalog:
    def __init__(self, rows: dict[str, str]):
        self.settings = Settings.model_validate_json(rows.get(KEY, "{}"))
        self.checks = {
            key: CheckResult.model_validate(result)
            for key, result in json.loads(rows.get(CHECKS_KEY, "{}")).items()
        }
        self.legacy = {kind: config.profile(kind, stored=rows) for kind in ("agent", "vision", "audit")}
        self.efforts = {kind: _effort(rows, kind) for kind in self.legacy}
        agent, vision, audit = (self.legacy[kind] for kind in ("agent", "vision", "audit"))
        audit_base = audit["base_url"].strip() or vision["base_url"]
        audit_key = audit["api_key"]
        audit_key_overridden = rows.get("audit.key_override") == "1"
        self.independent_audit = bool(audit["base_url"].strip() or audit_key or (audit_key_overridden and audit["model"].strip()))
        self.connections = {
            "legacy-agent": self._connection("legacy-agent", agent["base_url"], agent["api_key"]),
            "legacy-vision": self._connection("legacy-vision", vision["base_url"], vision["api_key"]),
        }
        if not audit_key and not audit_key_overridden and config._same_provider(canonical_url(audit_base), vision["base_url"]):
            audit_key = self.connections["legacy-vision"].api_key if config._same_provider(
                canonical_url(audit_base), self.connections["legacy-vision"].base_url
            ) else vision["api_key"]
        self.connections["legacy-audit"] = self._connection("legacy-audit", audit_base, audit_key)
        self.connections.update({pid: self._connection(pid) for pid in self.settings.providers if pid not in LEGACY_NAMES})

        self.models: dict[str, dict[str, ModelDetails]] = {}
        for pid in self.connections:
            stored = self.settings.providers.get(pid)
            self.models[pid] = dict(stored.models) if stored else {}
        self.index = {mid: (pid, model) for pid, models in self.models.items() for mid, model in models.items()}
        bindings = self.settings.bindings
        self._project("legacy-agent", agent["main_agent_model"])
        self._project("legacy-agent", agent["sub_agent_model"])
        self._project("legacy-vision", vision["model"])
        self.targets = {
            "main": self._resolve("main", "legacy-agent", agent["main_agent_model"], self.efforts["agent"]),
            "sub": self._resolve("sub", "legacy-agent", agent["sub_agent_model"], self.efforts["agent"]),
            "vision": self._resolve("vision", "legacy-vision", vision["model"], self.efforts["vision"]),
        }
        if "sub" not in bindings and not self.targets["sub"].upstream_id:
            self.targets["sub"] = replace(self.targets["main"], reasoning_effort=self.efforts["agent"])
        effective_vision = self.targets["vision"]
        audit_model = audit["model"].strip()
        audit_provider = "legacy-audit" if self.independent_audit else (
            effective_vision.connection.id if effective_vision.connection else None
        )
        self._project(audit_provider, audit_model)
        self._project(audit_provider, audit_model or effective_vision.upstream_id)
        audit_binding = bindings.get("audit")
        if audit_binding is not None and audit_binding.model_id is None:
            self.targets["audit"] = replace(
                effective_vision,
                reasoning_effort=audit_binding.reasoning_effort or effective_vision.reasoning_effort,
                follows_vision=True,
            )
        else:
            target = self._resolve("audit", audit_provider, audit_model or effective_vision.upstream_id,
                                   self.efforts["audit"] or effective_vision.reasoning_effort)
            if audit_binding is not None and audit_binding.reasoning_effort is None:
                target = replace(target, reasoning_effort=effective_vision.reasoning_effort)
            self.targets["audit"] = replace(target, follows_vision=audit_binding is None and not self.independent_audit and not audit_model)

    def _connection(self, pid: str, legacy_url: str = "", legacy_key: str = "") -> Connection:
        override = self.settings.providers.get(pid)
        if override is None:
            return Connection(pid, LEGACY_NAMES[pid], legacy_url, legacy_key)
        base_url = override.base_url if override.base_url is not None else legacy_url
        if override.key_ciphertext is None:
            key = legacy_key if config._same_provider(canonical_url(base_url), legacy_url) else ""
        else:
            key = ""
            if override.key_ciphertext and config._same_provider(canonical_url(base_url), override.key_url or ""):
                key = config.decrypt_provider_key(override.key_ciphertext)
        return Connection(pid, override.name, base_url, key, override.enabled)

    def _project(self, pid: str | None, upstream_id: str) -> None:
        upstream_id = upstream_id.strip()
        if not pid or not upstream_id or len(upstream_id) > 200:
            return
        mid = model_id(pid, upstream_id)
        stored = self.settings.providers.get(pid)
        if mid not in self.index and (stored is None or mid not in stored.hidden_models):
            model = ModelDetails(upstream_id=upstream_id)
            self.models[pid][mid] = model
            self.index[mid] = (pid, model)

    def _resolve(self, role: Role, pid: str | None, upstream_id: str, effort: str) -> ResolvedModel:
        binding = self.settings.bindings.get(role)
        if binding is None:
            upstream_id = upstream_id.strip()
            return ResolvedModel(
                self.connections.get(pid) if pid else None, upstream_id, effort,
                details=self.models[pid].get(model_id(pid, upstream_id)) if pid else None,
            )
        if binding.model_id is None:
            return ResolvedModel(None, "", binding.reasoning_effort or effort)
        return self.select(role, binding, default_effort=effort)

    def select(self, role: Role, binding: Binding, *, default_effort: str) -> ResolvedModel:
        if role == "audit" and binding.model_id is None:
            vision = self.targets["vision"]
            return replace(vision, reasoning_effort=binding.reasoning_effort or vision.reasoning_effort,
                           follows_vision=True)
        entry = self.index.get(binding.model_id) if binding.model_id else None
        if entry is None:
            raise BusinessError(422, "请选择目录中的模型")
        pid, model = entry
        return ResolvedModel(self.connections[pid], model.upstream_id, binding.reasoning_effort or default_effort, details=model)

    def connection(self, pid: str) -> Connection:
        if pid not in self.visible_ids():
            raise BusinessError(404, "服务商连接不存在")
        return self.connections[pid]

    def visible_ids(self) -> set[str]:
        in_use = {target.connection.id for target in self.targets.values() if target.connection and target.upstream_id}
        listed = {
            pid for pid, conn in self.connections.items()
            if pid not in self.settings.hidden_providers and (
                pid in self.settings.providers or conn.api_key and (pid != "legacy-audit" or self.independent_audit)
                or self.models[pid]
            )
        }
        return in_use | listed

    def public(self) -> dict:
        visible = self.visible_ids()
        providers = [
            {
                "id": pid, "name": conn.name, "base_url": conn.base_url, "api_key_configured": bool(conn.api_key),
                "enabled": conn.enabled,
                "models": [{"id": mid, **model.model_dump()} for mid, model in sorted(
                    self.models[pid].items(), key=lambda item: item[1].upstream_id.casefold()
                )],
            }
            for pid, conn in self.connections.items() if pid in visible
        ]
        bindings = {}
        for role, target in self.targets.items():
            saved = self.settings.bindings.get(role)
            result = self.checks.get(f"{role}:{target.model_id}")
            check = None
            if result and result.fingerprint == target.fingerprint:
                check = result.model_dump(mode="json", exclude={"fingerprint", "started_at"})
            bindings[role] = {
                "model_id": target.model_id,
                "provider_id": target.connection.id if target.connection else None,
                "upstream_id": target.upstream_id,
                "reasoning_effort": target.reasoning_effort,
                "follows_vision": target.follows_vision,
                "inherits_effort": role == "audit" and (
                    saved.reasoning_effort is None if saved else not self.efforts["audit"]
                ),
                "legacy": saved is None,
                "configured": target.configured,
                "check": check,
            }
        return {"revision": self.settings.revision, "providers": providers, "bindings": bindings}


def _load(db) -> Catalog:
    rows = db.scalars(select(AppSetting).where(or_(
        AppSetting.key.in_((KEY, CHECKS_KEY)),
        *(AppSetting.key.like(f"{kind}.%") for kind in ("agent", "vision", "audit")),
    )))
    return Catalog({row.key: row.value for row in rows})


def load() -> Catalog:
    with db_session() as db:
        return _load(db)


def resolve(role: Role, *, pi: bool = False) -> ResolvedModel:
    catalog = load()
    target = catalog.targets[role]
    if pi and role == "main" and not target.upstream_id and "main" not in catalog.settings.bindings:
        sub = catalog.targets["sub"]
        if "sub" not in catalog.settings.bindings:
            return sub
    return target


def saved_secrets() -> set[str]:
    catalog = load()
    return {conn.api_key for conn in catalog.connections.values()} | {item["api_key"] for item in catalog.legacy.values()}


def legacy_status() -> dict[str, dict[str, Any]]:
    catalog = load()
    result = {}
    for kind, role in (("agent", "main"), ("vision", "vision"), ("audit", "audit")):
        target = catalog.targets[role]
        result[kind] = {
            "base_url": target.connection.base_url if target.connection else "",
            "model": target.upstream_id if kind != "agent" else "",
            "main_agent_model": target.upstream_id if kind == "agent" else "",
            "sub_agent_model": catalog.targets["sub"].upstream_id if kind == "agent" else "",
            "api_key_configured": bool(target.connection and target.connection.api_key),
            "reasoning_effort": target.reasoning_effort,
            "configured": target.configured,
        }
        if kind == "audit":
            raw_audit = catalog.legacy["audit"]
            result[kind].update(
                effective_base_url=result[kind]["base_url"],
                effective_model=target.upstream_id,
                effective_reasoning_effort=target.reasoning_effort,
                using_vision_fallback=(
                    not bool(raw_audit["model"].strip()) if "audit" not in catalog.settings.bindings
                    else target.follows_vision
                ),
            )
            if "audit" not in catalog.settings.bindings:
                result[kind].update(base_url=raw_audit["base_url"].strip(), model=raw_audit["model"].strip(),
                                    reasoning_effort=catalog.efforts["audit"], api_key_configured=bool(raw_audit["api_key"]))
    return result


def _begin_edit(db, revision: int) -> Catalog:
    advisory_lock(db, KEY)
    catalog = _load(db)
    if catalog.settings.revision != revision:
        raise BusinessError(409, "模型配置已更新，请重新载入后再保存")
    return catalog


def _save(db, previous: Catalog) -> dict:
    settings = previous.settings
    settings.revision += 1
    db.merge(AppSetting(key=KEY, value=settings.model_dump_json()))
    db.flush()
    updated = _load(db)
    reset = {
        role for role, target in updated.targets.items()
        if target.fingerprint != previous.targets[role].fingerprint
    }
    if reset:
        checks = {key: result for key, result in updated.checks.items() if key.partition(":")[0] not in reset}
        if checks != updated.checks:
            updated.checks = checks
            _write_checks(db, checks)
    return updated.public()


def save_provider(pid: str | None, payload: ProviderInput) -> dict:
    with db_session() as db:
        catalog = _begin_edit(db, payload.revision)
        old = catalog.connection(pid) if pid else None
        if pid and payload.enabled is False:
            _reject_referenced(catalog, set(catalog.models[pid]))
        name = (payload.name if payload.name is not None else old.name if old else "").strip()
        if not name:
            raise BusinessError(422, "请输入服务商名称")
        base = config.provider_base_url(payload.base_url) if payload.base_url is not None else old.base_url if old else ""
        if not base:
            raise BusinessError(422, "请输入 Base URL")
        key = payload.api_key.strip()
        if key and payload.clear_api_key:
            raise BusinessError(422, "请在更新和清除 API Key 中选择一项")
        if old and old.api_key and not (key or payload.clear_api_key) and not config._same_provider(base, old.base_url):
            raise BusinessError(422, "更换 Base URL 时请重新输入或清除 API Key")
        pid = pid or uuid4().hex
        provider = catalog.settings.providers.setdefault(pid, ProviderSettings(name=name))
        provider.name = name
        if payload.enabled is not None:
            provider.enabled = payload.enabled
        if payload.base_url is not None:
            provider.base_url = base
        if key:
            provider.key_ciphertext = config.settings_cipher(create=True).encrypt(key.encode()).decode()
            provider.key_url = canonical_url(base)
        elif payload.clear_api_key:
            provider.key_ciphertext = ""
            provider.key_url = None
        return {**_save(db, catalog), "saved_provider_id": pid}


def _reject_referenced(catalog: Catalog, model_ids: set[str]) -> None:
    used = [LABELS[role] for role, target in catalog.targets.items() if target.model_id in model_ids]
    if used:
        raise BusinessError(409, f"请先改绑以下用途：{'、'.join(used)}")


def delete_provider(pid: str, payload: Revision) -> dict:
    with db_session() as db:
        catalog = _begin_edit(db, payload.revision)
        catalog.connection(pid)
        _reject_referenced(catalog, set(catalog.models[pid]))
        catalog.settings.providers.pop(pid, None)
        if pid in LEGACY_NAMES:
            catalog.settings.hidden_providers.add(pid)
        _drop_checks(db, catalog, set(catalog.models[pid]))
        return _save(db, catalog)


def save_models(pid: str, payload: ModelsInput) -> dict:
    with db_session() as db:
        catalog = _begin_edit(db, payload.revision)
        connection = catalog.connection(pid)
        removed = set(payload.remove)
        _reject_referenced(catalog, removed)
        if not removed <= catalog.models[pid].keys():
            raise BusinessError(404, "模型不存在")
        stored = catalog.settings.providers.setdefault(pid, ProviderSettings(name=connection.name))
        for mid in removed:
            stored.models.pop(mid, None)
            if pid in LEGACY_NAMES:
                stored.hidden_models.add(mid)
        for model in payload.add:
            mid = model_id(pid, model.upstream_id)
            incompatible = [
                LABELS[role] for role, target in catalog.targets.items()
                if target.model_id == mid and target.details and target.details.supports(role) and not model.supports(role)
            ]
            if incompatible:
                raise BusinessError(409, f"请先改绑以下用途：{'、'.join(incompatible)}")
            stored.models[mid] = model
            stored.hidden_models.discard(mid)
        _drop_checks(db, catalog, removed)
        return _save(db, catalog)


def save_binding(role: Role, payload: BindingInput) -> dict:
    with db_session() as db:
        catalog = _begin_edit(db, payload.revision)
        binding = Binding(model_id=payload.model_id, reasoning_effort=payload.reasoning_effort)
        catalog.settings.bindings[role] = binding
        if binding.model_id:
            target = catalog.select(role, binding, default_effort=catalog.targets[role].reasoning_effort)
            assert target.connection is not None
            catalog.connection(target.connection.id)
            pid, model = catalog.index[binding.model_id]
            if not target.connection.enabled or not model.supports(role):
                raise BusinessError(422, "该模型所属连接已停用或模型能力不符合此用途")
            provider = catalog.settings.providers.setdefault(pid, ProviderSettings(name=target.connection.name))
            provider.models[binding.model_id] = model
        return _save(db, catalog)


def _write_checks(db, checks: dict[str, CheckResult]) -> None:
    db.merge(AppSetting(key=CHECKS_KEY, value=json.dumps({
        key: result.model_dump(mode="json") for key, result in checks.items()
    }, ensure_ascii=False)))


def _drop_checks(db, catalog: Catalog, removed: set[str]) -> None:
    if removed:
        _write_checks(db, {key: result for key, result in catalog.checks.items() if key.partition(":")[2] not in removed})


def record_check(role: Role, revision: int, target: ResolvedModel, result: CheckResult) -> dict:
    with db_session() as db:
        catalog = _begin_edit(db, revision)
        if catalog.targets[role].fingerprint != target.fingerprint:
            raise BusinessError(409, "测试期间生效配置发生变化，请重新测试")
        key = f"{role}:{target.model_id}"
        previous = catalog.checks.get(key)
        if previous is None or previous.started_at <= result.started_at:
            catalog.checks[key] = result
            _write_checks(db, catalog.checks)
        return catalog.public()
