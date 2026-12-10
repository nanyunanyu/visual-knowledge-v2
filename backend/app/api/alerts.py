"""Production alert and email notification endpoints."""
from fastapi import APIRouter

from ..alerts import email as email_svc
from ..alerts import service as alert_svc
from ..errors import BusinessError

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


@router.put("/alerts/email-settings")
def put_alert_email_settings(payload: email_svc.EmailSettingsInput):
    return email_svc.save_email_settings(payload)


@router.post("/alerts/email-settings/test")
def test_alert_email_settings():
    try:
        return email_svc.send_test_email()
    except Exception as exc:
        raise BusinessError(502, f"SMTP 测试邮件发送失败：{exc}") from exc
