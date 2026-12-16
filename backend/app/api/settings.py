"""Discovery and configuration routes."""
from __future__ import annotations

from fastapi import APIRouter, Response

from .. import config, model_settings, prompts
from ..billing import connection_rates
from ..collection import sandbox_client
from ..discovery import service as discovery_svc
from ..errors import BusinessError
from ..llm import checks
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
        **model_settings.legacy_status(),
        "collector": config.collector_options(),
        "discovery": discovery_svc.discovery_config(),
        "billing": billing_settings(),
        "sandbox": sandbox_client.check_health(),
        "prompts": prompts.get_prompts(),
    }


@router.get("/settings/llm")
def get_model_settings():
    return model_settings.load().public()


@router.post("/settings/llm/providers", status_code=201)
def add_provider(payload: model_settings.ProviderInput):
    return model_settings.save_provider(None, payload)


@router.patch("/settings/llm/providers/{provider_id}")
def update_provider(provider_id: str, payload: model_settings.ProviderInput):
    return model_settings.save_provider(provider_id, payload)


@router.delete("/settings/llm/providers/{provider_id}")
def delete_provider(provider_id: str, payload: model_settings.Revision):
    return model_settings.delete_provider(provider_id, payload)


@router.post("/settings/llm/providers/{provider_id}/catalog")
def fetch_provider_models(provider_id: str):
    return checks.fetch_catalog(provider_id)


@router.put("/settings/llm/providers/{provider_id}/models")
def save_provider_models(provider_id: str, payload: model_settings.ModelsInput):
    return model_settings.save_models(provider_id, payload)


@router.put("/settings/llm/bindings/{role}")
def save_model_binding(role: model_settings.Role, payload: model_settings.BindingInput):
    return model_settings.save_binding(role, payload)


@router.post("/settings/llm/checks/{role}")
def check_task_model(role: model_settings.Role, payload: model_settings.Revision):
    return checks.run(role, payload.revision)


@router.get("/settings/llm/rates")
def list_connection_rates():
    return connection_rates.list_rates()


@router.get("/settings/llm/rates/{provider_id}/{model_id}")
def get_connection_rate(provider_id: str, model_id: str):
    return connection_rates.get_rate(provider_id, model_id)


@router.put("/settings/llm/rates/{provider_id}/{model_id}")
def put_connection_rate(provider_id: str, model_id: str, payload: connection_rates.SaveRateInput):
    return connection_rates.save_rate(provider_id, model_id, payload)


@router.delete("/settings/llm/rates/{provider_id}/{model_id}", status_code=204)
def delete_connection_rate(provider_id: str, model_id: str, payload: connection_rates.RateRevision):
    connection_rates.delete_rate(provider_id, model_id, payload)
    return Response(status_code=204)


@router.post("/settings/agent")
@router.post("/settings/vision")
@router.post("/settings/audit")
def legacy_model_write():
    raise BusinessError(410, "模型配置已迁移，请使用 /api/v1/settings/llm 下的接口")


@router.post("/settings/collector")
def save_collector(payload: config.CollectorSettingsInput):
    return config.save_collector_options(payload)


@router.post("/settings/billing")
def save_billing(payload: BillingSettingsInput):
    return save_billing_settings(payload)


@router.post("/settings/{kind}/models")
@router.post("/settings/{kind}/test")
def legacy_model_action(kind: str):
    if kind not in {"agent", "vision", "audit"}:
        raise BusinessError(404, "未知模型类型")
    return legacy_model_write()


@router.post("/settings/prompts")
def save_prompts(payload: prompts.PromptsInput):
    return prompts.save_prompts(payload)


@router.post("/settings/prompts/reset")
def reset_prompts(payload: prompts.PromptResetInput | None = None):
    return prompts.reset_prompts(payload)
