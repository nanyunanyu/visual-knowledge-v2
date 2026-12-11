"""Persist production-rule settings independently of evaluation and delivery."""
from pydantic import ValidationError

from .. import config
from .contracts import ProductionAlertSettings

RULES_SETTINGS_KEY = "alerts.production_rules"


def rules_settings() -> ProductionAlertSettings:
    raw = config.get_setting(RULES_SETTINGS_KEY, "{}")
    try:
        return ProductionAlertSettings.model_validate_json(raw)
    except ValidationError:
        return ProductionAlertSettings()


def save_rules_settings(payload: ProductionAlertSettings) -> ProductionAlertSettings:
    config.set_setting(RULES_SETTINGS_KEY, payload.model_dump_json())
    return payload
