"""
IranOilJob CV Copilot — FastAPI Backend (Production 1 — v2.1).

Audit Fixes & v2.1 Features:
- Uses FastAPI `lifespan` context manager (no deprecated `@app.on_event`).
- Zero `MockTargetPage` or fake toy seeder pollution in production API.
- Returns explicit HTTP `404` when a CV PDF file is missing.
- Mandatory HITL Gate: `/api/cvs/{cv_id}/inject` requires explicit prior `/api/cvs/{cv_id}/operator-approve`.
- Full 6-status / 19-sub-status filtering, Policy RAG CRUD (preview + conflict check + commit + versions),
  90-day Snapshot retention endpoints, Manual Action Queue endpoints, and Faraz SMS Dry-Run/logs API.
"""

from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.ai.lmstudio_client import LmStudioClient
from backend.config import (
    AI_TIMEOUT_SECONDS,
    CONFIDENCE_THRESHOLD,
    EMPTY_PROFILE_TTL_DAYS,
    ENABLE_LIVE_OIL_TAG_WRITE,
    ENABLE_LIVE_PHOTO_DELETE,
    PILOT_MODE,
    ROOT_DIR,
    SMS_DRY_RUN,
    SNAPSHOT_RETENTION_DAYS,
)
from backend.database.db import SessionLocal, get_db, init_db
from backend.database.models import AuditLog, CvRecord
from backend.database.repository import (
    AuditLogRepo,
    CvFieldMappingRepo,
    CvRecordRepo,
    ManualActionRepo,
    PolicyCardRepo,
    SmsLogRepo,
    SnapshotRepo,
    SystemConfigRepo,
)
from backend.notifications.faraz_sms_client import FarazSmsClient
from backend.policy.policy_rag import PolicyRagEngine
from backend.policy.seed_cards import ensure_seed_policies_loaded
from backend.rpa.crawler import CvCrawler
from backend.rpa.writer import CvWriter
from backend.schemas.canonical import (
    AppSubStatus,
    SITE_STATUS_LABELS_FA,
    SiteResumeStatus,
)
from backend.security.sandbox_guard import (
    BackupMissingError,
    OperatorApprovalMissingError,
    SandboxSecurityError,
    check_can_mutate,
)
from backend.security.system_logger import SystemLogger
from backend.worker.ai_queue_worker import AiQueueWorker
from backend.worker.snapshot_lifecycle_worker import SnapshotLifecycleWorker


# ==============================================================================
# FastAPI Lifespan (Startup & Graceful Shutdown)
# ==============================================================================
@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    db = SessionLocal()
    try:
        seeded = ensure_seed_policies_loaded(db)
        loaded = PolicyRagEngine.get_instance().initialize(db)
        SystemLogger.info(
            f"راه‌اندازی نسخه ۲.۱: {seeded} کارت قانون جدید بارگذاری و {loaded} کارت در موتور Policy RAG نمایه‌سازی شد.",
            module="SYSTEM",
        )
    except Exception as exc:
        SystemLogger.warning(f"هشدار در مقداردهی اولیه Policy RAG: {exc}", module="SYSTEM")
    finally:
        db.close()

    AiQueueWorker.get_instance().start()
    SnapshotLifecycleWorker.get_instance().start()
    try:
        yield
    finally:
        AiQueueWorker.get_instance().stop()
        SnapshotLifecycleWorker.get_instance().stop()


app = FastAPI(
    title="IranOilJob CV Copilot API",
    version="2.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ==============================================================================
# Request Schemas
# ==============================================================================
class ApproveFieldRequest(BaseModel):
    field_key: str
    approved_value: Optional[str] = None


class OperatorApproveRequest(BaseModel):
    approved_fields: Dict[str, Any] = Field(default_factory=dict)
    biography_html: Optional[str] = None
    target_site_status: Optional[int] = None
    operator_note: Optional[str] = None


class InjectRequest(BaseModel):
    dry_run: Optional[bool] = None
    change_status_to: Optional[int] = None


class ChangeStatusRequest(BaseModel):
    status_code: int
    app_sub_status: Optional[str] = None
    dry_run: Optional[bool] = None


class RollbackRequest(BaseModel):
    snapshot_id: Optional[int] = None
    reason: str = "درخواست بازگشت اپراتور"
    dry_run: Optional[bool] = None


class SnapshotDecisionRequest(BaseModel):
    note: str = ""


class ConfigUpdateRequest(BaseModel):
    sandbox_mode: Optional[bool] = None
    write_dry_run: Optional[bool] = None
    pilot_mode: Optional[bool] = None
    sandbox_allowed_cv_ids: Optional[List[str]] = None
    llm_provider: Optional[str] = None
    ai_endpoint: Optional[str] = None
    ai_model_name: Optional[str] = None
    ai_api_key: Optional[str] = None
    ai_use_vision: Optional[bool] = None
    ai_timeout_seconds: Optional[int] = None
    antigravity_cli_cmd: Optional[str] = None


class SelectModelRequest(BaseModel):
    model_id: str
    provider: Optional[str] = None
    use_vision: Optional[bool] = None


class PolicyChangeRequest(BaseModel):
    rule_id: str
    scope: str = "CONDITIONAL"
    title: str
    triggers: List[str] = Field(default_factory=list)
    rule_text: str
    examples: List[str] = Field(default_factory=list)
    status: str = "active"
    updated_by: str = "operator"


class ResolveManualActionRequest(BaseModel):
    status: str = "COMPLETED"
    resolved_by: str = "operator"


class SmsDryRunTestRequest(BaseModel):
    mobile: str
    candidate_name: Optional[str] = "کارجوی آزمایشی"
    missing_sections: List[str] = Field(default_factory=lambda: ["سوابق شغلی"])
    nudge_day: int = 0


# ==============================================================================
# Helper Serialization
# ==============================================================================
def _safe_json_load(raw: Optional[str], default: Any = None) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _serialize_cv_summary(rec: CvRecord) -> Dict[str, Any]:
    return {
        "cv_id": rec.cv_id,
        "job_seeker_id": rec.job_seeker_id,
        "applicant_name": rec.applicant_name,
        "source_url": rec.source_url,
        "site_status": rec.site_status,
        "site_status_label_fa": SITE_STATUS_LABELS_FA.get(rec.site_status, str(rec.site_status)),
        "local_pipeline_status": rec.local_pipeline_status,
        "pipeline_status": rec.pipeline_status,
        "app_sub_status": rec.app_sub_status,
        "occupation_id": rec.occupation_id,
        "occupation_title": rec.occupation_title,
        "second_occupation_id": rec.second_occupation_id,
        "second_occupation_title": rec.second_occupation_title,
        "is_oil_tag": bool(rec.is_oil_tag),
        "has_personal_cv": bool(rec.has_personal_cv),
        "has_conflicts": bool(rec.has_conflicts),
        "auto_filled_count": rec.auto_filled_count or 0,
        "conflict_count": rec.conflict_count or 0,
        "operator_approved": rec.operator_approved_at is not None,
        "operator_approved_at": rec.operator_approved_at.isoformat() if rec.operator_approved_at else None,
        "awaiting_user_since": rec.awaiting_user_since.isoformat() if rec.awaiting_user_since else None,
        "error_message": rec.error_message,
        "updated_at": rec.updated_at.isoformat() if rec.updated_at else None,
    }


# ==============================================================================
# System Status, Config, Logs & Audit
# ==============================================================================
@app.get("/api/status")
def get_system_status(db: Session = Depends(get_db)):
    ai_client = LmStudioClient()
    total_cvs = db.query(CvRecord).count()
    pending_review = (
        db.query(CvRecord)
        .filter(CvRecord.local_pipeline_status == "READY_FOR_REVIEW")
        .count()
    )
    approved_hitl = (
        db.query(CvRecord)
        .filter(CvRecord.local_pipeline_status == "APPROVED_BY_OPERATOR")
        .count()
    )
    synced_count = (
        db.query(CvRecord)
        .filter(CvRecord.local_pipeline_status == "SYNCED_TO_SITE")
        .count()
    )
    pending_manual_actions = len(ManualActionRepo.list_pending(db, limit=500))

    status_counts: Dict[str, int] = {}
    for st in SiteResumeStatus:
        status_counts[str(int(st))] = db.query(CvRecord).filter(CvRecord.site_status == int(st)).count()

    return {
        "version": "2.1.0-production1",
        "sandbox_mode": SystemConfigRepo.is_sandbox_mode(db),
        "write_dry_run": SystemConfigRepo.is_dry_run(db),
        "pilot_mode": SystemConfigRepo.is_pilot_mode(db),
        "sms_dry_run": SMS_DRY_RUN,
        "confidence_threshold": CONFIDENCE_THRESHOLD,
        "snapshot_retention_days": SNAPSHOT_RETENTION_DAYS,
        "empty_profile_ttl_days": EMPTY_PROFILE_TTL_DAYS,
        "feature_flags": {
            "enable_live_photo_delete": ENABLE_LIVE_PHOTO_DELETE,
            "enable_live_oil_tag_write": ENABLE_LIVE_OIL_TAG_WRITE,
        },
        "sandbox_allowed_cv_ids": SystemConfigRepo.get_allowed_sandbox_ids(db),
        "ai": {
            "provider": ai_client.provider,
            "model_name": ai_client.model_name,
            "use_vision": ai_client.use_vision,
            "available": ai_client.is_available(),
            "timeout_seconds": ai_client.default_timeout,
        },
        "counts": {
            "total_cvs": total_cvs,
            "ready_for_review": pending_review,
            "approved_by_operator": approved_hitl,
            "synced_to_site": synced_count,
            "pending_manual_actions": pending_manual_actions,
            "by_site_status": status_counts,
        },
        "site_status_labels": {str(k): v for k, v in SITE_STATUS_LABELS_FA.items()},
        "sub_statuses": [s.value for s in AppSubStatus],
        "ai_queue": AiQueueWorker.get_status_info(),
        "lifecycle": SnapshotLifecycleWorker.get_instance().get_status(),
    }


@app.post("/api/config")
def update_config(req: ConfigUpdateRequest, db: Session = Depends(get_db)):
    updates: Dict[str, str] = {}
    if req.sandbox_mode is not None:
        updates["sandbox_mode"] = "true" if req.sandbox_mode else "false"
    if req.write_dry_run is not None:
        updates["write_dry_run"] = "true" if req.write_dry_run else "false"
    if req.pilot_mode is not None:
        updates["pilot_mode"] = "true" if req.pilot_mode else "false"
    if req.sandbox_allowed_cv_ids is not None:
        updates["allowed_test_cv_ids"] = json.dumps([str(x).strip() for x in req.sandbox_allowed_cv_ids if str(x).strip()])
    if req.llm_provider is not None:
        updates["llm_provider"] = req.llm_provider.strip().lower()
    if req.ai_endpoint is not None:
        updates["ai_endpoint"] = req.ai_endpoint.strip()
    if req.ai_model_name is not None:
        updates["ai_model_name"] = req.ai_model_name.strip()
    if req.ai_api_key is not None:
        updates["ai_api_key"] = req.ai_api_key.strip()
    if req.ai_use_vision is not None:
        updates["ai_use_vision"] = "true" if req.ai_use_vision else "false"
    if req.ai_timeout_seconds is not None:
        updates["ai_timeout_seconds"] = str(max(30, int(req.ai_timeout_seconds)))
    if req.antigravity_cli_cmd is not None:
        updates["antigravity_cli_cmd"] = req.antigravity_cli_cmd.strip()

    for k, v in updates.items():
        SystemConfigRepo.set_value(db, k, v)

    AuditLogRepo.log(db, action_type="CONFIG_UPDATED", status="SUCCESS", details={"keys": list(updates.keys())})
    return {"status": "ok", "updated_keys": list(updates.keys())}


@app.get("/api/logs")
def get_system_logs(limit: int = 80, level: Optional[str] = None):
    return {"logs": SystemLogger.get_recent_logs(limit=limit, level=level)}


@app.post("/api/logs/clear")
def clear_system_logs():
    SystemLogger.clear()
    return {"status": "ok", "message": "لاگ‌های حافظه پاک شدند."}


@app.get("/api/audit")
def list_audit_logs(limit: int = 50, db: Session = Depends(get_db)):
    rows = db.query(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit).all()
    return {
        "logs": [
            {
                "log_id": r.log_id,
                "cv_id": r.cv_id,
                "action_type": r.action_type,
                "status": r.status,
                "details": _safe_json_load(r.details_json, r.details_json),
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    }


# ==============================================================================
# AI Models & Queue Management
# ==============================================================================
@app.get("/api/ai/models")
def get_ai_models():
    client = LmStudioClient()
    return {
        "current_provider": client.provider,
        "current_model": client.model_name,
        "use_vision": client.use_vision,
        "models": client.get_available_models(),
    }


@app.post("/api/ai/select-model")
def select_ai_model(req: SelectModelRequest, db: Session = Depends(get_db)):
    provider = req.provider
    if not provider:
        provider = "antigravity_cli" if req.model_id.startswith("agy:") else "local"
    SystemConfigRepo.set_value(db, "llm_provider", provider)
    SystemConfigRepo.set_value(db, "ai_model_name", req.model_id)
    if req.use_vision is not None:
        SystemConfigRepo.set_value(db, "ai_use_vision", "true" if req.use_vision else "false")
    AuditLogRepo.log(
        db,
        action_type="AI_MODEL_SELECTED",
        status="SUCCESS",
        details={"provider": provider, "model_id": req.model_id},
    )
    return {"status": "ok", "provider": provider, "model_id": req.model_id}


@app.post("/api/ai/test-model")
def test_ai_model():
    client = LmStudioClient()
    return client.test_model_response()


@app.get("/api/ai/queue/status")
def get_ai_queue_status():
    return AiQueueWorker.get_status_info()


@app.post("/api/ai/queue/start")
def start_ai_queue():
    AiQueueWorker.get_instance().resume()
    return {"status": "running"}


@app.post("/api/ai/queue/pause")
def pause_ai_queue():
    AiQueueWorker.get_instance().pause()
    return {"status": "paused"}


# ==============================================================================
# Portal Sync
# ==============================================================================
@app.get("/api/sync/portal-stats")
def get_portal_stats():
    return CvCrawler.get_portal_statistics()


@app.post("/api/sync/unreviewed")
def sync_unreviewed_resumes(limit: int = 25, status: str = "AUTO"):
    return CvCrawler.sync_unreviewed_resumes(limit=limit, status_filter=status)


# ==============================================================================
# CV List, Detail, PDF (404 on missing), HITL Approval & Write-Back
# ==============================================================================
@app.get("/api/cvs")
def list_cvs(
    site_status: Optional[int] = Query(default=None),
    local_pipeline_status: Optional[str] = Query(default=None),
    app_sub_status: Optional[str] = Query(default=None),
    limit: int = 100,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    records = CvRecordRepo.list_all(
        db,
        limit=limit,
        offset=offset,
        site_status=site_status,
        local_pipeline_status=local_pipeline_status,
    )
    if app_sub_status:
        records = [r for r in records if r.app_sub_status == app_sub_status]
    return {
        "total": len(records),
        "items": [_serialize_cv_summary(r) for r in records],
    }


@app.get("/api/cvs/{cv_id}")
def get_cv_detail(cv_id: str, db: Session = Depends(get_db)):
    rec = CvRecordRepo.get(db, str(cv_id))
    if not rec:
        raise HTTPException(status_code=404, detail=f"رزومه #{cv_id} یافت نشد.")

    mappings = CvFieldMappingRepo.get_by_cv_id(db, str(cv_id))
    snapshots = SnapshotRepo.list_by_cv(db, str(cv_id))
    manual_actions = ManualActionRepo.list_by_cv(db, str(cv_id))
    sms_logs = SmsLogRepo.list_by_cv(db, str(cv_id))

    return {
        "summary": _serialize_cv_summary(rec),
        "canonical": _safe_json_load(rec.canonical_json, {}),
        "rules_report": _safe_json_load(rec.rules_report_json, {}),
        "photo_moderation": _safe_json_load(rec.photo_moderation_json, {}),
        "sanitization_report": _safe_json_load(rec.sanitization_report_json, {}),
        "ai_extraction": _safe_json_load(rec.ai_extraction_json, {}),
        "biography_draft_html": rec.biography_draft_html,
        "missing_sections": _safe_json_load(rec.missing_sections_json, []),
        "nudge_days_sent": _safe_json_load(rec.nudge_days_sent_json, []),
        "field_mappings": [
            {
                "id": m.id,
                "field_key": m.field_key,
                "field_label_fa": m.field_label_fa,
                "category": m.category,
                "site_original_value": m.site_original_value,
                "pdf_extracted_value": m.pdf_extracted_value,
                "pdf_confidence": m.pdf_confidence,
                "pdf_evidence_quote": m.pdf_evidence_quote,
                "comparison_state": m.comparison_state,
                "final_approved_value": m.final_approved_value,
                "read_only": m.field_key in ("secondOccupationId", "secondOccupationTitle", "secondJobPositionTypeRefId"),
            }
            for m in mappings
        ],
        "snapshots": [
            {
                "id": s.id,
                "snapshot_type": s.snapshot_type,
                "lifecycle_status": s.lifecycle_status,
                "applied_to_site_at": s.applied_to_site_at.isoformat() if s.applied_to_site_at else None,
                "expires_at": s.expires_at.isoformat() if s.expires_at else None,
                "user_decision": s.user_decision,
                "photo_removal_reason": s.photo_removal_reason,
                "archived_photo_path": s.archived_photo_path,
                "created_at": s.created_at.isoformat() if s.created_at else None,
            }
            for s in snapshots
        ],
        "manual_actions": [
            {
                "id": a.id,
                "action_type": a.action_type,
                "status": a.status,
                "current_value": a.current_value,
                "recommended_value": a.recommended_value,
                "reason_fa": a.reason_fa,
                "policy_id": a.policy_id,
                "created_at": a.created_at.isoformat() if a.created_at else None,
                "resolved_at": a.resolved_at.isoformat() if a.resolved_at else None,
            }
            for a in manual_actions
        ],
        "sms_logs": [
            {
                "id": l.id,
                "scenario": l.scenario,
                "nudge_day": l.nudge_day,
                "mobile": l.mobile,
                "is_dry_run": bool(l.is_dry_run),
                "status": l.status,
                "http_status": l.http_status,
                "created_at": l.created_at.isoformat() if l.created_at else None,
            }
            for l in sms_logs
        ],
    }


@app.get("/api/cvs/{cv_id}/pdf")
def get_cv_pdf(cv_id: str, view_type: str = "auto", db: Session = Depends(get_db)):
    rec = CvRecordRepo.get(db, str(cv_id))
    if not rec:
        raise HTTPException(status_code=404, detail=f"رزومه #{cv_id} یافت نشد.")

    candidate_path: Optional[str] = None
    if view_type == "personal":
        candidate_path = rec.personal_pdf_path
    elif view_type == "oiljob":
        candidate_path = rec.oiljob_pdf_path
    else:
        candidate_path = rec.personal_pdf_path or rec.oiljob_pdf_path or rec.file_path

    if not candidate_path or not os.path.exists(candidate_path):
        raise HTTPException(status_code=404, detail=f"فایل PDF برای رزومه #{cv_id} موجود نیست.")

    return FileResponse(candidate_path, media_type="application/pdf", filename=Path(candidate_path).name)


@app.post("/api/cvs/{cv_id}/analyze")
def analyze_single_cv(cv_id: str):
    try:
        return AiQueueWorker.process_single_cv(str(cv_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/cvs/{cv_id}/approve")
def approve_single_field(cv_id: str, req: ApproveFieldRequest, db: Session = Depends(get_db)):
    if req.field_key in ("secondOccupationId", "secondOccupationTitle", "secondJobPositionTypeRefId"):
        raise HTTPException(
            status_code=400,
            detail="فیلد عنوان شغلی دوم در فاز Production 1 فقط خواندنی است و قابل تغییر نیست.",
        )
    mappings = CvFieldMappingRepo.get_by_cv_id(db, str(cv_id))
    updated = False
    for m in mappings:
        if m.field_key == req.field_key:
            m.final_approved_value = req.approved_value
            m.comparison_state = "OPERATOR_APPROVED"
            updated = True
            break
    if not updated:
        raise HTTPException(status_code=404, detail=f"فیلد {req.field_key} برای رزومه #{cv_id} یافت نشد.")
    db.commit()
    return {"status": "ok", "cv_id": str(cv_id), "field_key": req.field_key, "approved_value": req.approved_value}


@app.post("/api/cvs/{cv_id}/operator-approve")
def operator_approve_cv(cv_id: str, req: OperatorApproveRequest, db: Session = Depends(get_db)):
    """Mandatory HITL Gate: explicitly approves Diff + biography before any live site write."""
    rec = CvRecordRepo.get(db, str(cv_id))
    if not rec:
        raise HTTPException(status_code=404, detail=f"رزومه #{cv_id} یافت نشد.")

    # Guard against mutating read-only secondOccupation fields
    sanitized_fields = {
        k: v
        for k, v in (req.approved_fields or {}).items()
        if k not in ("secondOccupationId", "secondOccupationTitle", "secondJobPositionTypeRefId")
    }

    approved_payload = {
        "fields": sanitized_fields,
        "target_site_status": req.target_site_status,
        "operator_note": req.operator_note,
    }
    CvRecordRepo.mark_operator_approved(
        db,
        cv_id=str(cv_id),
        approved_payload=approved_payload,
        biography_html=req.biography_html,
    )
    AuditLogRepo.log(
        db,
        action_type="OPERATOR_HITL_APPROVED",
        status="SUCCESS",
        cv_id=str(cv_id),
        details={"approved_field_count": len(sanitized_fields), "target_site_status": req.target_site_status},
    )
    return {"status": "ok", "cv_id": str(cv_id), "local_pipeline_status": "APPROVED_BY_OPERATOR"}


@app.post("/api/cvs/{cv_id}/inject")
def inject_to_site(cv_id: str, req: InjectRequest, db: Session = Depends(get_db)):
    """Executes write-back (PUT /Resume, PUT /JobSeeker, PUT /contactAccount, POSTs) behind HITL + SandboxGuard."""
    rec = CvRecordRepo.get(db, str(cv_id))
    if not rec:
        raise HTTPException(status_code=404, detail=f"رزومه #{cv_id} یافت نشد.")

    is_dry = SystemConfigRepo.is_dry_run(db) if req.dry_run is None else bool(req.dry_run)
    if not is_dry:
        try:
            check_can_mutate(str(cv_id), db=db, require_operator_approval=True, allow_rollback=False)
        except (SandboxSecurityError, BackupMissingError, OperatorApprovalMissingError) as exc:
            raise HTTPException(status_code=403, detail=str(exc))

    return CvWriter.apply_approved_changes(
        cv_id=str(cv_id),
        dry_run=is_dry,
        change_status_to=req.change_status_to,
    )


@app.post("/api/cvs/{cv_id}/change-status")
def change_cv_status(cv_id: str, req: ChangeStatusRequest, db: Session = Depends(get_db)):
    is_dry = SystemConfigRepo.is_dry_run(db) if req.dry_run is None else bool(req.dry_run)
    if not is_dry:
        try:
            check_can_mutate(str(cv_id), db=db, require_operator_approval=False, allow_rollback=False)
        except (SandboxSecurityError, BackupMissingError, OperatorApprovalMissingError) as exc:
            raise HTTPException(status_code=403, detail=str(exc))
    res = CvWriter.change_status_on_site(cv_id=str(cv_id), status_code=req.status_code, dry_run=is_dry)
    if req.app_sub_status:
        CvRecordRepo.update_status(
            db,
            str(cv_id),
            status="SYNCED_TO_SITE" if not is_dry else "READY_FOR_REVIEW",
            app_sub_status=req.app_sub_status,
            site_status=req.status_code,
        )
    return res


@app.post("/api/cvs/{cv_id}/rollback")
def rollback_cv(cv_id: str, req: RollbackRequest, db: Session = Depends(get_db)):
    is_dry = SystemConfigRepo.is_dry_run(db) if req.dry_run is None else bool(req.dry_run)
    if not is_dry:
        try:
            check_can_mutate(str(cv_id), db=db, require_operator_approval=False, allow_rollback=True)
        except (SandboxSecurityError, BackupMissingError, OperatorApprovalMissingError) as exc:
            raise HTTPException(status_code=403, detail=str(exc))
    return CvWriter.rollback_to_snapshot(
        cv_id=str(cv_id),
        snapshot_id=req.snapshot_id,
        reason=req.reason,
        dry_run=is_dry,
    )


# ==============================================================================
# 90-Day Snapshot Retention Endpoints
# ==============================================================================
@app.get("/api/cvs/{cv_id}/snapshots")
def list_cv_snapshots(cv_id: str, db: Session = Depends(get_db)):
    snaps = SnapshotRepo.list_by_cv(db, str(cv_id))
    return {
        "cv_id": str(cv_id),
        "snapshots": [
            {
                "id": s.id,
                "snapshot_type": s.snapshot_type,
                "lifecycle_status": s.lifecycle_status,
                "applied_to_site_at": s.applied_to_site_at.isoformat() if s.applied_to_site_at else None,
                "expires_at": s.expires_at.isoformat() if s.expires_at else None,
                "user_decision": s.user_decision,
                "user_decision_note": s.user_decision_note,
                "photo_removal_reason": s.photo_removal_reason,
                "archived_photo_path": s.archived_photo_path,
                "created_at": s.created_at.isoformat() if s.created_at else None,
            }
            for s in snaps
        ],
    }


@app.post("/api/snapshots/{snapshot_id}/confirm")
def confirm_snapshot(snapshot_id: int, req: SnapshotDecisionRequest, db: Session = Depends(get_db)):
    snap = SnapshotRepo.mark_user_confirmed(db, snapshot_id=snapshot_id, note=req.note)
    if not snap:
        raise HTTPException(status_code=404, detail="اسنپ‌شات یافت نشد.")
    return {"status": "ok", "snapshot_id": snap.id, "lifecycle_status": snap.lifecycle_status}


@app.post("/api/snapshots/{snapshot_id}/reject")
def reject_snapshot(snapshot_id: int, req: SnapshotDecisionRequest, db: Session = Depends(get_db)):
    snap = SnapshotRepo.mark_user_rejected(db, snapshot_id=snapshot_id, note=req.note)
    if not snap:
        raise HTTPException(status_code=404, detail="اسنپ‌شات یافت نشد.")
    return {"status": "ok", "snapshot_id": snap.id, "lifecycle_status": snap.lifecycle_status}


# ==============================================================================
# Policy RAG CRUD API (Preview Conflict + Diff -> Commit + Instant Re-index)
# ==============================================================================
@app.get("/api/policies")
def list_policies(include_deprecated: bool = False, db: Session = Depends(get_db)):
    cards = PolicyCardRepo.list_all(db, include_deprecated=include_deprecated)
    return {
        "total": len(cards),
        "cards": [
            {
                "rule_id": c.rule_id,
                "scope": c.scope,
                "title": c.title,
                "triggers": _safe_json_load(c.triggers_json, []),
                "rule_text": c.rule_text,
                "examples": _safe_json_load(c.examples_json, []),
                "status": c.status,
                "version": c.version,
                "updated_by": c.updated_by,
                "updated_at": c.updated_at.isoformat() if c.updated_at else None,
            }
            for c in cards
        ],
    }


@app.post("/api/policies/preview")
def preview_policy_change(req: PolicyChangeRequest, db: Session = Depends(get_db)):
    rag = PolicyRagEngine.get_instance()
    preview = rag.preview_policy_change(
        db=db,
        rule_id=req.rule_id,
        scope=req.scope,
        title=req.title,
        triggers=req.triggers,
        rule_text=req.rule_text,
        examples=req.examples,
        status=req.status,
    )
    return preview.model_dump()


@app.post("/api/policies/commit")
def commit_policy_change(req: PolicyChangeRequest, db: Session = Depends(get_db)):
    rag = PolicyRagEngine.get_instance()
    saved = rag.commit_policy_change(
        db=db,
        rule_id=req.rule_id,
        scope=req.scope,
        title=req.title,
        triggers=req.triggers,
        rule_text=req.rule_text,
        examples=req.examples,
        status=req.status,
        updated_by=req.updated_by,
    )
    return {"status": "ok", "card": saved.model_dump()}


@app.get("/api/policies/{rule_id}/versions")
def list_policy_versions(rule_id: str, db: Session = Depends(get_db)):
    versions = PolicyCardRepo.list_versions(db, rule_id)
    return {
        "rule_id": rule_id,
        "versions": [
            {
                "id": v.id,
                "version": v.version,
                "operation": v.operation,
                "updated_by": v.updated_by,
                "snapshot": _safe_json_load(v.snapshot_json, {}),
                "created_at": v.created_at.isoformat() if v.created_at else None,
            }
            for v in versions
        ],
    }


# ==============================================================================
# Manual Action Queue API (isOilTag & Photo Delete Feature-Flag Queue)
# ==============================================================================
@app.get("/api/manual-actions")
def list_manual_actions(limit: int = 100, db: Session = Depends(get_db)):
    actions = ManualActionRepo.list_pending(db, limit=limit)
    return {
        "total": len(actions),
        "items": [
            {
                "id": a.id,
                "cv_id": a.cv_id,
                "action_type": a.action_type,
                "status": a.status,
                "current_value": a.current_value,
                "recommended_value": a.recommended_value,
                "reason_fa": a.reason_fa,
                "policy_id": a.policy_id,
                "payload": _safe_json_load(a.payload_json, {}),
                "created_at": a.created_at.isoformat() if a.created_at else None,
            }
            for a in actions
        ],
    }


@app.post("/api/manual-actions/{action_id}/resolve")
def resolve_manual_action(action_id: int, req: ResolveManualActionRequest, db: Session = Depends(get_db)):
    action = ManualActionRepo.resolve_action(db, action_id=action_id, status=req.status, resolved_by=req.resolved_by)
    if not action:
        raise HTTPException(status_code=404, detail="اقدام دستی یافت نشد.")
    return {"status": "ok", "action_id": action.id, "new_status": action.status}


# ==============================================================================
# Faraz SMS & Lifecycle Worker Endpoints
# ==============================================================================
@app.get("/api/sms/logs")
def list_sms_logs(limit: int = 50, db: Session = Depends(get_db)):
    logs = SmsLogRepo.list_recent(db, limit=limit)
    return {
        "sms_dry_run_default": SMS_DRY_RUN,
        "logs": [
            {
                "id": l.id,
                "cv_id": l.cv_id,
                "scenario": l.scenario,
                "nudge_day": l.nudge_day,
                "mobile": l.mobile,
                "is_dry_run": bool(l.is_dry_run),
                "status": l.status,
                "http_status": l.http_status,
                "extracted_tracking_id": l.extracted_tracking_id,
                "error_message": l.error_message,
                "created_at": l.created_at.isoformat() if l.created_at else None,
            }
            for l in logs
        ],
    }


@app.post("/api/sms/test-dry-run")
def test_sms_dry_run(req: SmsDryRunTestRequest, db: Session = Depends(get_db)):
    client = FarazSmsClient(dry_run=True)
    res = client.send_offshore_defect_nudge(
        recipient_mobile=req.mobile,
        candidate_name=req.candidate_name,
        missing_sections=req.missing_sections,
        nudge_day=req.nudge_day,
    )
    SmsLogRepo.create_log(
        db,
        scenario="manual_dry_run_test",
        mobile=res.recipient or req.mobile,
        is_dry_run=True,
        request_payload=res.raw_response_json,
        status="DRY_RUN",
        nudge_day=req.nudge_day,
        http_status=res.http_status,
        raw_response_json=res.raw_response_json,
        extracted_tracking_id=res.request_id,
        error_message=res.error_message,
    )
    return {
        "success": res.success,
        "dry_run": res.dry_run,
        "recipient": res.recipient,
        "raw_response": res.raw_response_json,
        "error": res.error_message,
    }


@app.get("/api/lifecycle/status")
def get_lifecycle_status():
    return SnapshotLifecycleWorker.get_instance().get_status()


@app.post("/api/lifecycle/run-once")
def trigger_lifecycle_once():
    return SnapshotLifecycleWorker.get_instance().run_once()


# ==============================================================================
# Frontend Dashboard Entrypoint
# ==============================================================================
@app.get("/", response_class=HTMLResponse)
def get_dashboard():
    index_path = ROOT_DIR / "frontend" / "index.html"
    if not index_path.exists():
        return HTMLResponse("<h1>IranOilJob CV Copilot v2.1 — frontend/index.html not found</h1>", status_code=200)
    return HTMLResponse(index_path.read_text(encoding="utf-8"))
