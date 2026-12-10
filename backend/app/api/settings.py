"""Discovery and configuration routes."""
from __future__ import annotations

from fastapi import APIRouter

from .. import config, prompts
from ..collection import sandbox_client
from ..discovery import service as discovery_svc
from ..llm import client as llm_client
from ..usage import BillingSettingsInput, billing_settings, save_billing_settings

router = APIRouter(prefix="/api/v1")


@router.get("/discovery")
def list_discoveries():
    return {"config": discovery_svc.discovery_config(), "items": discovery_svc.list_discoveries()}


@router.post("/discovery", status_code=202)
def create_discovery(payload: discovery_svc.DiscoveryCreateInput):
    return discovery_svc.create_discovery(payload)


@router.get("/discovery/{discovery_id}")
def get_discovery(discovery_id: str):
    return discovery_svc.get_discovery(discovery_id)


@router.post("/discovery/search-check")
def check_discovery_search():
    return discovery_svc.test_search()


@router.get("/settings")
def get_settings():
    return {
        "agent": config.public_profile("agent"),
        "vision": config.public_profile("vision"),
        "audit": config.public_profile("audit"),
        "collector": config.collector_options(),
        "discovery": discovery_svc.discovery_config(),
        "billing": billing_settings(),
        "sandbox": sandbox_client.check_health(),
        "prompts": prompts.get_prompts(),
    }


@router.post("/settings/agent")
def save_agent(payload: config.AgentSettingsInput):
    return config.save_profile("agent", payload)


@router.post("/settings/vision")
def save_vision(payload: config.VisionSettingsInput):
    return config.save_profile("vision", payload)


@router.post("/settings/audit")
def save_audit(payload: config.AuditSettingsInput):
    return config.save_audit_profile(payload)


@router.post("/settings/collector")
def save_collector(payload: config.CollectorSettingsInput):
    return config.save_collector_options(payload)


@router.post("/settings/billing")
def save_billing(payload: BillingSettingsInput):
    return save_billing_settings(payload)


@router.post("/settings/{kind}/models")
def fetch_models(kind: str, payload: llm_client.ModelLookupInput):
    return llm_client.list_models(kind, payload)


@router.post("/settings/{kind}/test")
def test_model(kind: str, payload: llm_client.ModelTestInput):
    return llm_client.test_model_config(kind, payload)


@router.post("/settings/prompts")
def save_prompts(payload: prompts.PromptsInput):
    return prompts.save_prompts(payload)


@router.post("/settings/prompts/reset")
def reset_prompts(payload: prompts.PromptResetInput | None = None):
    return prompts.reset_prompts(payload)
