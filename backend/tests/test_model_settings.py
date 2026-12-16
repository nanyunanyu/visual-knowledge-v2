"""Upgrade compatibility and exercised model configuration entry points."""
from __future__ import annotations

import hashlib
import io
import json
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import config, model_settings
from app.db import db_session
from app.db.models import AppSetting, ModelCallLog
from app.discovery import service as discovery
from app.errors import BusinessError
from app.llm import checks, client, pi_runner
from app.main import create_app

ROOT = "/api/v1/settings/llm"


@pytest.fixture
def settings_api(isolated_env, monkeypatch):
    for name in (
        "AGENT_API_BASE_URL", "AGENT_API_KEY", "AGENT_MAIN_MODEL", "AGENT_SUB_MODEL",
        "VISION_API_BASE_URL", "VISION_API_KEY", "VISION_MODEL",
        "AUDIT_API_BASE_URL", "AUDIT_API_KEY", "AUDIT_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
    return TestClient(create_app())


def add_connection(api, revision=0, name="Test", base="https://one.example/v1", key="test-provider-key"):
    response = api.post(f"{ROOT}/providers", json={"revision": revision, "name": name, "base_url": base, "api_key": key})
    assert response.status_code == 201, response.text
    state = response.json()
    return state, state["saved_provider_id"]


def add_model(api, state, pid, upstream_id):
    response = api.put(f"{ROOT}/providers/{pid}/models", json={
        "revision": state["revision"], "add": [{"upstream_id": upstream_id}],
    })
    assert response.status_code == 200, response.text
    return response.json(), model_settings.model_id(pid, upstream_id)


def bind(api, state, role, mid, effort=None):
    response = api.put(f"{ROOT}/bindings/{role}", json={
        "revision": state["revision"], "model_id": mid, "reasoning_effort": effort,
    })
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("audit_base,audit_model,audit_override", [
    ("", "", False),
    ("", "independent-review", False),
    ("https://vision.example/v1", "", False),
    ("https://audit.example/v1", "independent-review", False),
    ("", "independent-review", True),
    ("", "", True),
])
def test_legacy_projection_matches_effective_values_without_writing(settings_api, monkeypatch, audit_base, audit_model, audit_override):
    monkeypatch.setenv("VISION_API_BASE_URL", "https://vision.example/v1")
    monkeypatch.setenv("VISION_API_KEY", "legacy-vision-key")
    monkeypatch.setenv("VISION_MODEL", "vision-v1")
    config.set_setting("vision.reasoning_effort", "low")
    config.set_setting("audit.reasoning_effort", "medium")
    config.set_setting("audit.base_url", audit_base)
    config.set_setting("audit.model", audit_model)
    if audit_override:
        config.set_setting("audit.key_override", "1")
    raw = config.effective_audit_profile()
    target = model_settings.resolve("audit")
    assert (target.connection.base_url, target.connection.api_key, target.upstream_id, target.reasoning_effort) == (
        raw["effective_base_url"], raw["_api_key"], raw["effective_model"], raw["effective_reasoning_effort"],
    )
    public = settings_api.get(ROOT)
    assert public.status_code == 200
    assert "legacy-vision-key" not in public.text
    with db_session() as db:
        assert db.get(AppSetting, model_settings.KEY) is None


def test_connection_and_task_updates_keep_unmanaged_fields_live(settings_api, monkeypatch):
    api = settings_api
    monkeypatch.setenv("AGENT_API_BASE_URL", "https://legacy.example/v1")
    monkeypatch.setenv("AGENT_API_KEY", "legacy-credential")
    monkeypatch.setenv("AGENT_MAIN_MODEL", "legacy-main")
    monkeypatch.setenv("AGENT_SUB_MODEL", "legacy-sub")
    config.set_setting("agent.reasoning_effort", "low")
    assert model_settings.resolve("main").upstream_id == "legacy-main"
    config.set_setting("discovery.search_verified", hashlib.sha256(json.dumps((
        "https://legacy.example/v1", "legacy-credential", "legacy-main", "low",
    )).encode()).hexdigest())
    assert discovery.discovery_config()["search_verified"]

    state, pid = add_connection(api)
    state, mid = add_model(api, state, pid, "shared-name")
    state = bind(api, state, "main", mid, "xhigh")
    monkeypatch.setenv("AGENT_SUB_MODEL", "legacy-sub-updated")
    monkeypatch.setenv("AGENT_API_KEY", "legacy-rotated")
    assert not discovery.discovery_config()["search_verified"]
    main = model_settings.resolve("main")
    sub = model_settings.resolve("sub")
    assert (main.upstream_id, main.connection.api_key, main.reasoning_effort) == ("shared-name", "test-provider-key", "xhigh")
    assert (sub.upstream_id, sub.connection.api_key, sub.reasoning_effort) == ("legacy-sub-updated", "legacy-rotated", "low")

    saved = api.patch(f"{ROOT}/providers/legacy-agent", json={"revision": state["revision"], "name": "Legacy renamed"})
    assert saved.status_code == 200
    monkeypatch.setenv("AGENT_API_BASE_URL", "https://legacy-replacement.example/v1")
    assert model_settings.resolve("sub").connection.base_url == "https://legacy-replacement.example/v1"
    assert api.post("/api/v1/settings/agent", json={}).status_code == 410
    assert api.get("/api/v1/meta").json()["agent"]["sub_agent_model"] == "legacy-sub-updated"


def test_audit_follows_saved_vision_and_can_override_effort(settings_api):
    api = settings_api
    state, pid = add_connection(api)
    state, first = add_model(api, state, pid, "image-model")
    state = bind(api, state, "vision", first, "medium")
    state = bind(api, state, "audit", None, "low")
    assert state["bindings"]["audit"]["model_id"] == first
    assert state["bindings"]["audit"]["reasoning_effort"] == "low"
    state, other = add_connection(api, state["revision"], name="Other", base="https://two.example/v1")
    state, second = add_model(api, state, other, "image-model")
    assert first != second
    state = bind(api, state, "vision", second, "high")
    assert state["bindings"]["audit"]["provider_id"] == other
    assert state["bindings"]["audit"]["model_id"] == second
    assert state["bindings"]["audit"]["reasoning_effort"] == "low"
    state = bind(api, state, "audit", first, None)
    assert state["bindings"]["audit"]["provider_id"] == pid
    assert state["bindings"]["audit"]["reasoning_effort"] == "high"


def test_registry_rejects_conflicts_and_keeps_credentials_write_only(settings_api, monkeypatch):
    api = settings_api
    response = api.post(f"{ROOT}/providers", json={"revision": -1, "api_key": "sent-but-invalid"})
    assert response.status_code == 422 and "sent-but-invalid" not in response.text
    state, pid = add_connection(api)
    monkeypatch.setattr(client, "provider_catalog", lambda base, key: (base, [{
        "id": "img", "name": "Image model", "architecture": {"input_modalities": ["text", "image"]},
        "supported_parameters": ["tools", "reasoning"], "context_length": 16000,
    }]))
    fetched = api.post(f"{ROOT}/providers/{pid}/catalog").json()
    response = api.put(f"{ROOT}/providers/{pid}/models", json={"revision": fetched["revision"], "add": fetched["models"]})
    state = response.json()
    model = state["providers"][0]["models"][0]
    assert model["image_input"] and model["tools"] and model["reasoning"] and model["context_length"] == 16000
    assert "test-provider-key" not in response.text
    with db_session() as db:
        stored = db.get(AppSetting, model_settings.KEY).value
        assert "test-provider-key" not in stored
    state = bind(api, state, "vision", model["id"])
    assert api.request("DELETE", f"{ROOT}/providers/{pid}", json={"revision": state["revision"]}).status_code == 409
    assert api.put(f"{ROOT}/providers/{pid}/models", json={"revision": state["revision"], "remove": [model["id"]]}).status_code == 409
    assert api.patch(f"{ROOT}/providers/{pid}", json={"revision": state["revision"] - 1, "name": "Stale"}).status_code == 409
    assert api.patch(f"{ROOT}/providers/{pid}", json={
        "revision": state["revision"], "base_url": "https://other.example/v1",
    }).status_code == 422
    cleared = api.patch(f"{ROOT}/providers/{pid}", json={
        "revision": state["revision"], "base_url": "https://other.example/v1", "clear_api_key": True,
    })
    assert cleared.status_code == 200
    assert not cleared.json()["bindings"]["vision"]["configured"]


def test_simultaneous_registrations_cannot_overwrite_each_other(settings_api):
    def register(index):
        return settings_api.post(f"{ROOT}/providers", json={
            "revision": 0, "name": f"Connection {index}", "base_url": f"https://test{index}.example/v1",
        }).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(register, range(2))) == [201, 409]
    catalog = settings_api.get(ROOT).json()
    assert catalog["revision"] == len(catalog["providers"]) == 1


class ProviderResponse(io.BytesIO):
    status = 200
    headers = {"Content-Type": "application/json"}

    def __init__(self, payload):
        super().__init__(json.dumps(payload).encode())


def test_agent_check_requires_tool_round_trip_and_tracks_sessions(settings_api, monkeypatch):
    api = settings_api
    state, pid = add_connection(api)
    state, mid = add_model(api, state, pid, "agent")
    state = bind(api, state, "sub", mid, "medium")
    calls = []

    def fake_request(req, timeout):
        body = json.loads(req.data)
        calls.append(body)
        assert body["reasoning"]["effort"] == "medium"
        if len(calls) == 1:
            arg = int(body["input"][0]["content"].split("number ")[1].split(".")[0])
            return ProviderResponse({"output": [{
                "type": "function_call", "name": "read_check_value", "call_id": "tool1",
                "arguments": json.dumps({"number": arg}),
            }]})
        assert body["input"][-1]["call_id"] == "tool1"
        return ProviderResponse({"output": [{"type": "message", "content": [
            {"type": "output_text", "text": body["input"][-1]["output"]},
        ]}]})

    monkeypatch.setattr(client, "_open_url", fake_request)
    checked = api.post(f"{ROOT}/checks/sub", json={"revision": state["revision"]}).json()
    result = checked["bindings"]["sub"]["check"]
    assert result["ok"] and result["protocols"] == ["responses"]
    assert len(calls) == 2
    with db_session() as db:
        logs = db.scalars(select(ModelCallLog).order_by(ModelCallLog.attempt_no)).all()
        assert len(logs) == 2 and logs[0].logical_call_id == logs[1].logical_call_id
        assert logs[0].stage == "connection_test_sub"

    session = object.__new__(pi_runner.PiTaskClient)
    session.model_role = "sub"
    session.fingerprint = model_settings.resolve("sub").fingerprint
    session.close = lambda: None
    state = bind(api, state, "sub", mid, "low")
    assert state["bindings"]["sub"]["check"] is None
    with pytest.raises(BusinessError, match="配置在准备任务期间发生变化"):
        session.run("")
    state = bind(api, state, "sub", mid, "medium")
    assert state["bindings"]["sub"]["check"] is None

    monkeypatch.setattr(client, "_open_url", lambda *args: ProviderResponse({"output_text": "plain response"}))
    failed = api.post(f"{ROOT}/checks/sub", json={"revision": state["revision"]}).json()["bindings"]["sub"]["check"]
    assert not failed["ok"] and "工具调用" in failed["message"]


def test_visual_checks_require_known_answer_and_report_protocol(settings_api, monkeypatch):
    api = settings_api
    state, pid = add_connection(api)
    state, mid = add_model(api, state, pid, "images")
    state = bind(api, state, "vision", mid, "low")
    state = bind(api, state, "audit", None, None)
    answer = ["red", "green", "blue", "yellow"]
    monkeypatch.setattr(checks, "_test_image", lambda: ("data:image/jpeg;base64,AA==", answer))
    sent = []

    def fake_request(req, timeout):
        body = json.loads(req.data)
        sent.append(req.full_url)
        if req.full_url.endswith("/responses"):
            raise HTTPError(req.full_url, 404, "unsupported", {}, io.BytesIO())
        assert body["stream"] and body["messages"][0]["content"][1]["type"] == "image_url"
        value = {"colors": answer[::-1] if len(sent) == 3 else answer}
        return ProviderResponse({"choices": [{"message": {"content": json.dumps(value)}}]})

    monkeypatch.setattr(client, "_open_url", fake_request)
    checked = api.post(f"{ROOT}/checks/vision", json={"revision": state["revision"]}).json()
    assert checked["bindings"]["vision"]["check"]["ok"]
    assert checked["bindings"]["vision"]["check"]["protocols"] == ["responses", "chat_completions"]
    failure = api.post(f"{ROOT}/checks/audit", json={"revision": state["revision"]}).json()["bindings"]["audit"]["check"]
    assert not failure["ok"] and "颜色" in failure["message"]
    assert failure["protocols"] == ["chat_completions"]


def test_check_overlapping_an_edit_cannot_publish_stale_status(settings_api, monkeypatch):
    api = settings_api
    state, pid = add_connection(api)
    state, mid = add_model(api, state, pid, "images")
    state = bind(api, state, "vision", mid, "medium")

    def check_then_change(_request):
        bind(api, state, "vision", mid, "high")

    monkeypatch.setattr(checks, "_check_image", check_then_change)
    response = api.post(f"{ROOT}/checks/vision", json={"revision": state["revision"]})
    assert response.status_code == 409
    assert api.get(ROOT).json()["bindings"]["vision"]["check"] is None


@pytest.mark.parametrize("other_base,legacy", [
    ("https://one.example/v1", True),
    ("https://two.example/v1", True),
    ("https://two.example/v1", False),
])
def test_connection_prices_snapshot_actual_connection_and_fallback(settings_api, monkeypatch, other_base, legacy):
    from decimal import Decimal
    from sqlalchemy import select

    from app.db.models import ModelUsage
    from app.llm.agent import run_structured_prompt

    api = settings_api
    state, first = add_connection(api, name="Team A")
    state, first_model = add_model(api, state, first, "same")
    state, second = add_connection(api, state["revision"], name="Team B", base=other_base)
    state, second_model = add_model(api, state, second, "same")
    state = bind(api, state, "main", first_model)
    state = bind(api, state, "sub", second_model)
    shared = {"model": "same", "currency": "USD",
              "input_price_per_million": 2, "output_price_per_million": 4, "cache_read_price_per_million": 1}
    if legacy:
        shared["provider"] = "https://one.example/v1"
    assert api.put("/api/v1/alerts/billing-rates", json={"currency": "USD", "rates": [shared]}).status_code == 200
    route_a = f"{ROOT}/rates/{first}/{first_model}"
    route_b = f"{ROOT}/rates/{second}/{second_model}"
    assert api.get(route_a).json()["source"] == "shared"
    exclusive = {"revision": 0, "currency": "USD", "input_price_per_million": 5,
                 "output_price_per_million": 8, "cache_read_price_per_million": 2}
    saved = api.put(route_a, json=exclusive)
    assert saved.status_code == 200 and saved.json()["source"] == "connection"
    assert api.get(route_b).json()["source"] == "shared"
    assert api.patch("/api/v1/alerts/billing-settings", json={"daily_budget": 12}).json()["rates"][0]["model"] == "same"

    def fake_request(req, timeout):
        if req.full_url.endswith("/responses"):
            raise HTTPError(req.full_url, 404, "unsupported", {}, io.BytesIO())
        return ProviderResponse({
            "choices": [{"message": {"content": '{"ok":true}'}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": 20}},
        })

    monkeypatch.setattr(client, "_open_url", fake_request)
    for role in ("main", "sub"):
        assert run_structured_prompt("Check", schema_name="connection", schema={}, model_role=role) == {"ok": True}

    cleared = api.request("DELETE", route_a, json={"revision": saved.json()["revision"]})
    assert cleared.status_code == 204 and api.get(route_a).json()["source"] == "shared"
    changed = api.patch(f"{ROOT}/providers/{first}", json={"revision": state["revision"], "name": "Renamed A"}).json()
    changed = bind(api, changed, "main", None)
    assert api.request("DELETE", f"{ROOT}/providers/{first}", json={"revision": changed["revision"]}).status_code == 200
    with db_session() as db:
        rows = db.scalars(select(ModelUsage).where(ModelUsage.status == "succeeded").order_by(ModelUsage.id)).all()
        assert [(row.provider_connection_id, row.cost) for row in rows] == [
            (first, Decimal("0.00052000")), (second, Decimal("0.00022000")),
        ]
    response = api.get("/api/v1/model-calls", params={"provider_connection_id": first})
    assert response.status_code == 200
    records = response.json()["items"]
    assert len(records) == 2
    assert {row["provider_connection_name"] for row in records} == {"Team A"}
    assert {row["provider"] for row in records} == {"https://one.example/v1"}


def test_legacy_conflicts_stay_scoped_until_resolved(settings_api):
    from app.billing.connection_rates import effective_rate
    from app.billing.settings import BILLING_KEY

    one, two, third = "https://one.example", "https://two.example", "https://third.example"
    rates = [{"provider": base, "model": "same", "input_price_per_million": price, "output_price_per_million": 4}
             for base, price in [(one, 1), (two, 2)]]
    with db_session() as db:
        db.merge(AppSetting(key=BILLING_KEY, value=json.dumps({"rates": rates})))
    api = settings_api
    assert api.patch("/api/v1/alerts/billing-settings", json={"daily_budget": 12}).status_code == 200
    assert effective_rate(one, "same")[0].input_price_per_million == 1
    assert effective_rate(two, "same")[0].input_price_per_million == 2
    assert effective_rate(third, "same")[0] is None
    url = "/api/v1/alerts/billing-rates"
    assert api.put(url, json={"rates": rates}).status_code == 422
    generic = {"model": " same ", "input_price_per_million": 0, "output_price_per_million": 0}
    assert api.put(url, json={"rates": [generic, {**generic, "model": "same"}]}).status_code == 422
    assert api.put(url, json={"rates": [generic]}).json()["daily_budget"] == 12
    assert effective_rate(third, "same")[0].input_price_per_million == 0
    assert effective_rate(one, "other")[0] is None


def test_inactive_currency_price_is_kept_without_charging_it(settings_api):
    api = settings_api
    state, pid = add_connection(api)
    state, mid = add_model(api, state, pid, "test")
    rate = f"{ROOT}/rates/{pid}/{mid}"
    response = api.put(rate, json={"revision": 0, "currency": "USD", "input_price_per_million": 1,
                                  "output_price_per_million": 1})
    assert response.status_code == 200
    assert api.put("/api/v1/alerts/billing-rates", json={"currency": "CNY", "rates": []}).status_code == 200
    status = api.get(rate).json()
    assert status["currency"] == "CNY" and status["source"] == "unpriced"
    assert status["connection_rate"]["currency"] == "USD"
    assert api.put(rate, json={"revision": 1, "currency": "USD", "input_price_per_million": 0,
                              "output_price_per_million": 0}).status_code == 409


def test_capabilities_and_context_control_new_bindings(settings_api):
    api = settings_api
    state, pid = add_connection(api)
    image_request = {"revision": state["revision"], "add": [
        {"upstream_id": "image", "model_type": "image", "output_modalities": ["image"]},
        {"upstream_id": "small", "context_length": 8192, "input_modalities": ["text", "image"], "tools": True},
    ]}
    state = api.put(f"{ROOT}/providers/{pid}/models", json=image_request).json()
    image_id = model_settings.model_id(pid, "image")
    small_id = model_settings.model_id(pid, "small")
    assert api.put(f"{ROOT}/bindings/vision", json={"revision": state["revision"], "model_id": image_id}).status_code == 422
    state = bind(api, state, "sub", small_id)
    before = model_settings.resolve("sub")
    assert before.details.context_length == 8192
    assert api.patch(f"{ROOT}/providers/{pid}", json={"revision": state["revision"], "enabled": False}).status_code == 409
    updated = api.put(f"{ROOT}/providers/{pid}/models", json={"revision": state["revision"], "add": [
        {"upstream_id": "small", "context_length": 32000, "input_modalities": ["text", "image"], "tools": True},
    ]})
    assert updated.status_code == 200
    after = model_settings.resolve("sub")
    assert after.details.context_length == 32000 and after.fingerprint != before.fingerprint
    state = bind(api, updated.json(), "sub", None)
    disabled = api.patch(f"{ROOT}/providers/{pid}", json={"revision": state["revision"], "enabled": False})
    assert disabled.status_code == 200 and not disabled.json()["providers"][0]["enabled"]
    assert api.put(f"{ROOT}/bindings/sub", json={
        "revision": disabled.json()["revision"], "model_id": small_id,
    }).status_code == 422
