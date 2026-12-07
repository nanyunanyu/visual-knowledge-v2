"""Async multi-file & pasted-URL imports into the V2 sites catalog."""
from __future__ import annotations

import re
from collections import defaultdict
from pathlib import PurePosixPath
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from .. import constants, jobs
from ..db import advisory_lock, db_session, utcnow
from ..db.models import Job, Site, SiteAlias, SourceImport, SourceImportRow
from ..errors import BusinessError
from . import url_utils
from .import_parsing import FIELDS, FORMATS, canonical_url, extract, normalize, parse_pasted_urls, pasted_source_name, url_candidates

MAX_BYTES = 20 * 1024 * 1024
MAX_FILES = 5
STATUSES = ("inserted", "filled", "duplicate", "needs_review")


class PastedImport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=200_000)


class CorrectSource(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=1000)
    url: str = Field(min_length=1, max_length=4000)
    category: str = Field(default="", max_length=1000)
    disciplines: str = Field(default="", max_length=1000)
    image_types: str = Field(default="", max_length=1000)
    estimated_scale: str = Field(default="", max_length=1000)
    license: str = Field(default="", max_length=1000)
    acquisition: str = Field(default="", max_length=1000)
    priority: str = Field(default="", max_length=1000)
    notes: str = Field(default="", max_length=4000)


def file_info(filename: str | None) -> tuple[str, str]:
    clean_name = PurePosixPath((filename or "").replace("\\", "/")).name
    clean_name = "".join(ch for ch in clean_name if ch.isprintable())
    kind = clean_name.rpartition(".")[2].lower() if "." in clean_name else ""
    if kind not in FORMATS:
        raise BusinessError(400, "仅支持 XLSX、CSV、Markdown (.md) 和 TXT")
    return clean_name[-255:], kind


def queue_files(files: list[tuple[str, str, bytes]]) -> list[dict]:
    results = []
    with db_session() as db:
        for filename, kind, data in files:
            import_id = str(uuid4())
            job_id = jobs.submit(db, "source_import", scope=f"source-import:{import_id}", payload={"import_id": import_id})
            db.add(SourceImport(id=import_id, filename=filename, format=kind, content=data, job_id=job_id))
            results.append({"id": import_id, "job_id": job_id, "filename": filename, "status": "queued"})
    return results


def queue_pasted_text(payload: PastedImport) -> dict:
    lines = parse_pasted_urls(payload.text)
    valid = [line for line in lines if line.url]
    if not valid:
        raise BusinessError(422, "没有有效的公开 HTTP(S) 来源地址")
    return queue_files([("粘贴的来源地址", "urls", payload.text.encode("utf-8"))])[0]


def _parse_estimated_int(raw: str) -> int:
    m = re.search(r"(\d[\d,]*)", raw or "")
    if not m:
        return 0
    val = int(m.group(1).replace(",", ""))
    if "万" in (raw or "") and val < 10000:
        val *= 10000
    return val


class SiteCatalogMatcher:
    def __init__(self, session):
        self.db = session
        self.aliases = {
            a.normalized_url: a.site_id
            for a in session.scalars(select(SiteAlias).join(Site, Site.id == SiteAlias.site_id).where(Site.deleted_at.is_(None))).all()
        }
        self.entries: dict[str, set[str]] = defaultdict(set)
        for site in session.scalars(select(Site).where(Site.deleted_at.is_(None))).all():
            for raw_url in (site.entry_url, site.canonical_url):
                for u in url_candidates(raw_url):
                    self.entries[canonical_url(u)].add(site.id)

    def save(self, row: dict[str, str]) -> tuple[str, str, str | None]:
        key = canonical_url(row["url"])
        matches = {self.aliases[key]} if key in self.aliases else self.entries.get(key, set())
        if len(matches) > 1:
            return "needs_review", "该入口匹配多个现有站点，请确认唯一入口", None
        if matches:
            site_id = next(iter(matches))
            site = self.db.get(Site, site_id)
            if not site:
                return "needs_review", "目标站点不存在", None
            changed = False
            for attr in ("category", "image_types", "estimated_scale", "license", "acquisition", "priority", "notes"):
                if not getattr(site, attr) and row.get(attr):
                    setattr(site, attr, row[attr])
                    changed = True
            if not site.disciplines and row.get("disciplines"):
                site.disciplines = url_utils.parse_disciplines(row["disciplines"])
                changed = True
            if site.estimated_total == 0 and row.get("estimated_scale"):
                est = _parse_estimated_int(row["estimated_scale"])
                if est:
                    site.estimated_total = est
                    changed = True
            if changed:
                site.updated_at = utcnow()
            return ("filled" if changed else "duplicate"), "", site_id

        site_id = str(uuid4())
        disciplines = url_utils.parse_disciplines(row.get("disciplines"))
        subject = next((d for d in disciplines if d in constants.VISION_CATEGORIES), "")
        site = Site(
            id=site_id,
            slug=url_utils.make_slug(row["name"], f"{row['name']}:{key}:{site_id}"),
            name=row["name"].strip(),
            entry_url=row["url"].strip(),
            canonical_url=key,
            category=row.get("category", "").strip() or (constants.VISION_CATEGORIES.get(subject, "") if subject else ""),
            disciplines=disciplines,
            image_types=row.get("image_types", "").strip(),
            estimated_scale=row.get("estimated_scale", "").strip(),
            estimated_total=_parse_estimated_int(row.get("estimated_scale", "")),
            license=row.get("license", "").strip(),
            acquisition=row.get("acquisition", "").strip(),
            priority=row.get("priority", "").strip(),
            notes=row.get("notes", "").strip(),
            target_subject=subject,
            collection_status="discovered",
        )
        self.db.add(site)
        self.db.flush()
        self.db.add(SiteAlias(normalized_url=key, site_id=site_id))
        from .service import ensure_default_scope

        ensure_default_scope(self.db, site)
        self.aliases[key] = site_id
        self.entries[key].add(site_id)
        return "inserted", "", site_id


def run_import(import_id: str, job_id: str) -> dict:
    with db_session() as db:
        task = db.get(SourceImport, import_id)
        if not task or task.job_id != job_id or task.completed:
            return {"import_id": import_id}
        fmt = task.format
        raw_bytes = bytes(task.content or b"")

    if fmt == "urls":
        results = [
            (
                line.line,
                f"第 {line.line} 行",
                line.raw,
                {**dict.fromkeys(FIELDS, ""), "name": pasted_source_name(line.url) if line.url else "", "url": line.url},
                line.reason,
            )
            for line in parse_pasted_urls(raw_bytes.decode("utf-8"))
        ]
    else:
        results = [(ord_i, unit.location, unit.raw, row, reason) for ord_i, unit, row, reason in normalize(extract(fmt, raw_bytes))]

    with db_session() as db:
        advisory_lock(db, "sites-catalog", f"source-import:{import_id}")
        task = db.get(SourceImport, import_id)
        if not task or task.completed:
            return {"import_id": import_id}
        matcher = SiteCatalogMatcher(db)
        for ordinal, location, raw, row, reason in results:
            status, reason_msg, site_id = ("needs_review", reason, None) if reason else matcher.save(row)
            db.add(
                SourceImportRow(
                    import_id=import_id,
                    ordinal=ordinal,
                    location=location,
                    raw=raw,
                    values_json=row,
                    status=status,
                    reason=reason_msg,
                    site_id=site_id,
                )
            )
        task.completed = True
        task.content = None
    return {"import_id": import_id}


def list_imports(limit: int = 25, offset: int = 0) -> dict:
    with db_session() as db:
        total = db.scalar(select(func.count(SourceImport.id))) or 0
        rows = db.scalars(select(SourceImport).order_by(SourceImport.created_at.desc()).limit(limit).offset(offset)).all()
        items = []
        active = 0
        for imp in rows:
            job = db.get(Job, imp.job_id)
            st = "completed" if imp.completed else (job.status if job else "queued")
            if st in {"queued", "running"}:
                active += 1
            counts = dict.fromkeys(STATUSES, 0)
            for row_st, n in db.execute(
                select(SourceImportRow.status, func.count()).where(SourceImportRow.import_id == imp.id).group_by(SourceImportRow.status)
            ).all():
                counts[row_st] = n
            items.append(
                {
                    "id": imp.id,
                    "filename": imp.filename,
                    "format": imp.format,
                    "job_id": imp.job_id,
                    "status": st,
                    "error": "" if imp.completed else (job.error if job else ""),
                    "counts": counts,
                    "created_at": imp.created_at.isoformat(),
                }
            )
        return {"items": items, "total": total, "active": active}


def import_detail(import_id: str, status: str = "", limit: int = 50, offset: int = 0) -> dict:
    with db_session() as db:
        imp = db.get(SourceImport, import_id)
        if not imp:
            raise BusinessError(404, "导入任务不存在")
        stmt = select(SourceImportRow).where(SourceImportRow.import_id == import_id)
        if status:
            stmt = stmt.where(SourceImportRow.status == status)
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(stmt.order_by(SourceImportRow.ordinal).limit(limit).offset(offset)).all()
        return {
            "id": imp.id,
            "filename": imp.filename,
            "completed": imp.completed,
            "total": total,
            "items": [
                {
                    "ordinal": r.ordinal,
                    "location": r.location,
                    "raw": r.raw,
                    "values": r.values_json,
                    "status": r.status,
                    "reason": r.reason,
                    "site_id": r.site_id,
                }
                for r in rows
            ],
        }


def correct_row(import_id: str, ordinal: int, payload: CorrectSource) -> dict:
    row = payload.model_dump()
    try:
        row["url"] = url_utils.normalized_url(row["url"], strip_tracking=False)
        if len(url_candidates(row["url"])) != 1:
            raise ValueError
    except (ValueError, UnicodeError) as exc:
        raise BusinessError(422, "请填写有效的单个 HTTP(S) 网址") from exc

    with db_session() as db:
        advisory_lock(db, "sites-catalog", f"source-import:{import_id}")
        item = db.get(SourceImportRow, (import_id, ordinal))
        if not item:
            raise BusinessError(404, "导入条目不存在")
        if item.status != "needs_review":
            raise BusinessError(409, "该条目已处理")
        status, reason, site_id = SiteCatalogMatcher(db).save(row)
        item.values_json = row
        item.status = status
        item.reason = reason
        item.site_id = site_id
        return {"ordinal": ordinal, "values": row, "status": status, "reason": reason, "site_id": site_id}


def _handle_source_import(job: dict):
    return "completed", "", run_import(job["payload"]["import_id"], job["id"])


def register_jobs() -> None:
    jobs.register("source_import", _handle_source_import)
