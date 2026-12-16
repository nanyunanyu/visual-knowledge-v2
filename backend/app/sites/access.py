"""Access barriers take precedence over the underlying collection stage."""
from sqlalchemy import and_, case

from ..db.models import Site

MANUAL_ACCESS_REASON = "站点仅允许人工接入"


def access_gate_message(notes: object) -> str:
    return f"站点需要登录或人工接入：{str(notes or '').strip() or '访问受限'}"


def access_block_reason(site: Site) -> str:
    return MANUAL_ACCESS_REASON if site.access_policy == "manual" else site.access_block_reason


def automated_access_allowed():
    return and_(Site.access_policy != "manual", Site.access_block_reason == "")


def effective_collection_status():
    return case((automated_access_allowed(), Site.collection_status), else_="blocked")
