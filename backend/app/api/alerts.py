"""Production alert and email notification endpoints."""
from fastapi import APIRouter

from ..notifications import smtp as email_svc
from ..alerts import service as alert_svc
from ..alerts.contracts import ProductionAlertSettings
from ..alerts.rules_settings import rules_settings, save_rules_settings
from ..billing.catalog import BillingModelsInput, billing_models
from ..billing.settings import (
    BillingSettingsInput, BudgetInput, SharedRatesInput, billing_settings, save_billing_settings,
    update_billing_settings,
)
from ..errors import BusinessError
from ..usage_reports.service import enqueue_manual_report
from ..usage_reports.settings import UsageReportSettingsInput, report_settings, save_report_settings

router = APIRouter(prefix="/api/v1")


@router.get("/alerts")
def list_production_alerts():
    return {"items": alert_svc.list_alerts(limit=200)}


@router.post("/alerts/{alert_id}/acknowledge")
def acknowledge_production_alert(alert_id: int):
    return alert_svc.acknowledge_alert(alert_id)


@router.get("/alerts/email-settings")
def get_alert_email_settings():
    return email_svc.email_settings()


@router.get("/alerts/rules-settings", response_model=ProductionAlertSettings)
def get_production_rules_settings():
    return rules_settings()


@router.put("/alerts/rules-settings", response_model=ProductionAlertSettings)
def put_production_rules_settings(payload: ProductionAlertSettings):
    return save_rules_settings(payload)


@router.put("/alerts/email-settings")
def put_alert_email_settings(payload: email_svc.EmailSettingsInput):
    return email_svc.save_email_settings(payload)


@router.post("/alerts/email-settings/test")
def test_alert_email_settings():
    try:
        return email_svc.send_test_email()
    except Exception as exc:
        raise BusinessError(502, f"SMTP 测试邮件发送失败：{exc}") from exc


@router.get("/alerts/billing-settings")
def get_billing_settings():
    return billing_settings()


@router.put("/alerts/billing-settings")
def put_billing_settings(payload: BillingSettingsInput):
    return save_billing_settings(payload)


@router.patch("/alerts/billing-settings")
def save_budgets(payload: BudgetInput):
    return update_billing_settings(payload)


@router.put("/alerts/billing-rates")
def save_shared_rates(payload: SharedRatesInput):
    return update_billing_settings(payload)


@router.post("/alerts/billing-models")
def get_billing_models(payload: BillingModelsInput):
    return billing_models(payload)


@router.get("/alerts/usage-reports/settings")
def get_usage_report_settings():
    return report_settings()


@router.put("/alerts/usage-reports/settings")
def put_usage_report_settings(payload: UsageReportSettingsInput):
    return save_report_settings(payload)


@router.post("/alerts/usage-reports/send", status_code=202)
def send_usage_report():
    return enqueue_manual_report()
