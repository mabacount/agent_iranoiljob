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
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.ai.lmstudio_client import LmStudioClient
from backend.config import (
    AI_AUTO_QUEUE_ON_STARTUP,
    AI_TIMEOUT_SECONDS,
    CONFIDENCE_THRESHOLD,
    DB_PATH,
    EMPTY_PROFILE_TTL_DAYS,
    ENABLE_LIVE_OIL_TAG_WRITE,
    ENABLE_LIVE_PHOTO_DELETE,
    IS_FROZEN,
    LIVE_SYNC_ON_STARTUP,
    PILOT_MODE,
    ROOT_DIR,
    SMS_DRY_RUN,
    SNAPSHOT_RETENTION_DAYS,
    USE_LOCALAPPDATA,
    VAULT_DIR,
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
from backend.rpa.api_client import IranOilJobApiClient, IranOilJobApiError
from backend.rpa.crawler import CvCrawler, PortalSyncManager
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


@app.middleware("http")
async def enforce_site_auth_middleware(request: Request, call_next):
    path = request.url.path
    if (
        path.startswith("/api/")
        and not path.startswith("/api/auth/")
        and path != "/api/health"
    ):
        st = IranOilJobApiClient.get_session_status()
        if not st.get("authenticated"):
            return JSONResponse(status_code=401, content={"detail": "AUTH_REQUIRED"})
    return await call_next(request)


# ==============================================================================
# Authentication Gate & Session Management (Wave 11.5)
# ==============================================================================
class SiteLoginRequest(BaseModel):
    username: str
    password: str


@app.get("/api/health")
def get_health():
    return {"status": "ok"}


@app.get("/api/auth/session")
def get_auth_session():
    return IranOilJobApiClient.get_session_status()


@app.post("/api/auth/login")
def post_auth_login(req: SiteLoginRequest, db: Session = Depends(get_db)):
    try:
        st = IranOilJobApiClient().login_with_credentials(req.username, req.password)
        AuditLogRepo.log(
            db,
            action_type="OPERATOR_LOGIN",
            status="SUCCESS",
            details={"username": st.get("username"), "display_name": st.get("display_name")},
        )
        return st
    except IranOilJobApiError as exc:
        raise HTTPException(status_code=401, detail=str(exc))


@app.post("/api/auth/logout")
def post_auth_logout(db: Session = Depends(get_db)):
    AuditLogRepo.log(db, action_type="OPERATOR_LOGOUT", status="SUCCESS")
    IranOilJobApiClient.clear_auth_session()
    return {"status": "ok", "authenticated": False}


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


class OperatorFeedbackRequest(BaseModel):
    field_key: str = "general"
    action_title: Optional[str] = None
    feedback_note: str
    create_policy_card: bool = True
    scope: str = "GLOBAL"


class ResolveManualActionRequest(BaseModel):
    status: str = "COMPLETED"
    resolved_by: str = "operator"


class SmsDryRunTestRequest(BaseModel):
    mobile: str
    candidate_name: Optional[str] = "کارجوی آزمایشی"
    missing_sections: List[str] = Field(default_factory=lambda: ["سوابق شغلی"])
    nudge_day: int = 0


class EnqueueBatchRequest(BaseModel):
    cv_ids: List[str] = Field(default_factory=list)
    front: bool = False


class AutoEnqueueModeRequest(BaseModel):
    enabled: bool = False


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
    second_occ_id = rec.second_occupation_id
    second_occ_title = rec.second_occupation_title
    if not second_occ_title and rec.canonical_json:
        c_obj = _safe_json_load(rec.canonical_json, {})
        c_career = (c_obj or {}).get("career") or {}
        if c_career.get("second_occupation_title"):
            second_occ_title = c_career.get("second_occupation_title")
        if second_occ_id is None and c_career.get("second_occupation_id") is not None:
            second_occ_id = c_career.get("second_occupation_id")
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
        "second_occupation_id": second_occ_id,
        "second_occupation_title": second_occ_title,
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


def _norm_txt(val: Any) -> str:
    return " ".join(str(val or "").strip().lower().split())


def _build_action_plan(
    rec: CvRecord,
    canonical: Dict[str, Any],
    mappings: List[Any],
    rules_report: Dict[str, Any],
    sanitization_report: Dict[str, Any],
    ai_extraction: Dict[str, Any],
    manual_actions: List[Any],
) -> List[Dict[str, Any]]:
    """
    Builds a transparent, operator-controlled Action Plan where every proposed change
    includes its exact reason/reference (policy_id + PDF evidence/sanitizer source),
    editable proposed value, and default approval state.
    """
    actions: List[Dict[str, Any]] = []
    san_changes = (sanitization_report or {}).get("changes") or []
    san_by_field = {}
    for ch in san_changes:
        fp = str(ch.get("field_path") or "")
        san_by_field[fp] = ch

    # 1. Scalar field mappings (skip aboutMe since biography card handles it richly; skip courses/skills summaries handled below)
    for m in mappings:
        fk = m.field_key
        if fk in ("aboutMe", "biography_html", "courses", "skills", "job_experiences", "work_experience", "work_experiences", "experience", "educational_records", "education", "educations"):
            continue
        is_ro = fk in ("secondOccupationId", "secondOccupationTitle", "secondJobPositionTypeRefId")
        site_val = m.site_original_value
        pdf_val = m.pdf_extracted_value
        final_val = m.final_approved_value if m.final_approved_value not in (None, "") else (pdf_val if pdf_val not in (None, "") else site_val)
        changed = _norm_txt(site_val) != _norm_txt(final_val) and bool(str(final_val or "").strip())
        if not changed and not is_ro and m.comparison_state not in ("CONFLICT_DETECTED", "AUTO_FILLED_FROM_PDF"):
            continue

        policy_id = "POL-GLB-01"
        if fk == "englishName":
            policy_id = "POL-GLB-02"
        elif fk == "occupationTitle":
            policy_id = "POL-CND-02"
        elif is_ro:
            policy_id = "POL-GLB-04"

        ref_parts = []
        if is_ro:
            ref_parts.append("هوش مصنوعی به عنوان شغلی دوم دست نمی‌زند؛ در صورت نیاز می‌توانید به‌صورت دستی آن را ویرایش و تایید کنید.")
        elif fk == "englishName":
            ref_parts.append("مغایرت نام انگلیسی ثبت‌شده در سایت با نام فارسی کارجو.")
        elif m.pdf_evidence_quote:
            ref_parts.append(f"شاهد استخراج‌شده از PDF: «{m.pdf_evidence_quote}»")
        else:
            ref_parts.append("تطبیق فرم سایت با فایل PDF شخصی کارجو.")

        actions.append({
            "action_id": f"field:{fk}",
            "kind": "field",
            "field_key": fk,
            "title_fa": f"اصلاح {m.field_label_fa}",
            "current_value": site_val or "—",
            "proposed_value": final_val or "",
            "policy_id": policy_id,
            "reference_fa": " | ".join(ref_parts),
            "confidence": float(m.pdf_confidence or 0.0),
            "editable": True,
            "read_only": False,
            "ai_hands_off": is_ro,
            "default_approved": (not is_ro) and (changed or m.comparison_state in ("CONFLICT_DETECTED", "AUTO_FILLED_FROM_PDF", "OPERATOR_APPROVED")),
        })

    # 2. Biography / About Me (POL-GLB-03)
    curr_bio = ((canonical or {}).get("descriptions") or {}).get("job_seeker_description_html") or ""
    draft_bio = rec.biography_draft_html or ""
    if draft_bio.strip() and _norm_txt(curr_bio) != _norm_txt(draft_bio):
        bio_refs = ["بازنویسی حرفه‌ای بدون توهم (Zero-Hallucination Bio) بر اساس فایل PDF و سوابق."]
        if sanitization_report and sanitization_report.get("was_modified"):
            removed_all = []
            for ch in san_changes:
                removed_all.extend(ch.get("removed_phrases") or [])
            if removed_all:
                bio_refs.append(f"پاکسازی عبارات غیرحرفه‌ای/نامعتبر: {', '.join(str(x) for x in removed_all[:4])}")
        actions.append({
            "action_id": "biography:aboutMe",
            "kind": "biography",
            "field_key": "biography_html",
            "title_fa": "به‌روزرسانی و پاکسازی بخش «درباره من»",
            "current_value": curr_bio or "—",
            "proposed_value": draft_bio,
            "policy_id": "POL-GLB-03",
            "reference_fa": " | ".join(bio_refs),
            "confidence": float((ai_extraction or {}).get("overall_extraction_confidence") or 0.9),
            "editable": True,
            "read_only": False,
            "default_approved": True,
        })

    # 3. New Job Experiences from PDF (POST /JobExperience)
    existing_exp_titles = {
        _norm_txt(e.get("title") or e.get("job_title"))
        for e in ((canonical or {}).get("work_experiences") or [])
        if isinstance(e, dict)
    }
    ext_exps = (ai_extraction or {}).get("work_experiences") or (ai_extraction or {}).get("extracted_work_experiences") or []
    new_exps = []
    for ex in ext_exps:
        if not isinstance(ex, dict):
            continue
        t = str(ex.get("title") or ex.get("job_title") or "").strip()
        comp = str(ex.get("company") or ex.get("organization") or "").strip()
        if not t:
            continue
        if _norm_txt(t) in existing_exp_titles:
            continue
        new_exps.append({
            "title": f"{t} — {comp}" if comp and comp not in t else t,
            "startYear": ex.get("start_year") or ex.get("startYear"),
            "endYear": ex.get("end_year") or ex.get("endYear"),
            "isWorking": bool(ex.get("is_current") or ex.get("isWorking") or False),
            "description": str(ex.get("description") or comp or "").strip(),
            "location": str(ex.get("location") or "").strip(),
        })
    if new_exps:
        actions.append({
            "action_id": "subsection:new_job_experiences",
            "kind": "new_job_experiences",
            "field_key": "new_job_experiences",
            "title_fa": f"افزودن {len(new_exps)} سابقه شغلی جدید از PDF (POST /JobExperience)",
            "current_value": f"{len((canonical or {}).get('work_experiences') or [])} سابقه ثبت‌شده در سایت",
            "proposed_value": json.dumps(new_exps, ensure_ascii=False, indent=2),
            "structured_payload": new_exps,
            "policy_id": "POL-CND-01",
            "reference_fa": "سوابق شغلی استخراج‌شده از PDF شخصی کارجو که در فرم سایت ثبت نشده‌اند.",
            "confidence": float((ai_extraction or {}).get("overall_extraction_confidence") or 0.9),
            "editable": True,
            "read_only": False,
            "default_approved": True,
        })

    # 4. New Educational Records from PDF (POST /EducationalRecord)
    existing_edu_keys = {
        (_norm_txt(e.get("degree") or e.get("education_level_title")), _norm_txt(e.get("university") or e.get("university_title")))
        for e in ((canonical or {}).get("educations") or [])
        if isinstance(e, dict)
    }
    ext_edus = (ai_extraction or {}).get("educations") or (ai_extraction or {}).get("extracted_educations") or []
    new_edus = []
    for ed in ext_edus:
        if not isinstance(ed, dict):
            continue
        deg = str(ed.get("degree") or ed.get("education_level") or ed.get("title") or "").strip()
        major = str(ed.get("major") or ed.get("field_of_study") or ed.get("majorsrefTitle") or "").strip()
        uni = str(ed.get("university") or ed.get("universityRefTitle") or "").strip()
        if not (deg or major or uni):
            continue
        if (_norm_txt(deg), _norm_txt(uni)) in existing_edu_keys:
            continue
        new_edus.append({
            "title": f"{deg} {major}".strip() or deg or major,
            "educationLevel": deg,
            "majorsrefTitle": major,
            "universityRefTitle": uni,
            "startYear": ed.get("start_year") or ed.get("startYear"),
            "endYear": ed.get("end_year") or ed.get("endYear"),
        })
    if new_edus:
        actions.append({
            "action_id": "subsection:new_educational_records",
            "kind": "new_educational_records",
            "field_key": "new_educational_records",
            "title_fa": f"افزودن {len(new_edus)} مدرک تحصیلی جدید از PDF (POST /EducationalRecord)",
            "current_value": f"{len((canonical or {}).get('educations') or [])} مدرک ثبت‌شده در سایت",
            "proposed_value": json.dumps(new_edus, ensure_ascii=False, indent=2),
            "structured_payload": new_edus,
            "policy_id": "POL-CND-01",
            "reference_fa": "مدارک تحصیلی استخراج‌شده از PDF شخصی کارجو که در فرم سایت وجود ندارند.",
            "confidence": float((ai_extraction or {}).get("overall_extraction_confidence") or 0.9),
            "editable": True,
            "read_only": False,
            "default_approved": True,
        })

    # 5. New Course Documents from PDF / Vision Page 2 (POST /CourseDocument)
    existing_course_titles = {
        _norm_txt(c.get("title"))
        for c in ((canonical or {}).get("course_documents") or [])
        if isinstance(c, dict)
    }
    ext_courses = (ai_extraction or {}).get("extracted_courses") or (ai_extraction or {}).get("courses") or []
    new_courses = []
    for c in ext_courses:
        if isinstance(c, str) and c.strip():
            if _norm_txt(c) not in existing_course_titles:
                new_courses.append({"title": c.strip(), "issueYear": None, "organization": "", "description": ""})
        elif isinstance(c, dict):
            ct = str(c.get("title") or c.get("name") or "").strip()
            if not ct or _norm_txt(ct) in existing_course_titles:
                continue
            new_courses.append({
                "title": ct,
                "issueYear": str(c.get("issue_year") or c.get("issueYear") or c.get("year") or "").strip() or None,
                "organization": str(c.get("organization") or c.get("issuer") or "").strip(),
                "description": str(c.get("description") or "").strip(),
            })
    if new_courses:
        course_ref = "دوره‌ها و گواهینامه‌های استخراج‌شده از PDF / تصاویر پیوست (Vision)."
        if any("course_documents" in str(k) for k in san_by_field):
            course_ref += " | هشدار: در دوره‌های فعلی سایت متن بی‌معنی/ناقص شناسایی شده است."
        actions.append({
            "action_id": "subsection:new_course_documents",
            "kind": "new_course_documents",
            "field_key": "new_course_documents",
            "title_fa": f"افزودن {len(new_courses)} دوره و گواهینامه جدید از PDF (POST /CourseDocument)",
            "current_value": f"{len((canonical or {}).get('course_documents') or [])} دوره ثبت‌شده در سایت",
            "proposed_value": json.dumps(new_courses, ensure_ascii=False, indent=2),
            "structured_payload": new_courses,
            "policy_id": "POL-GLB-03",
            "reference_fa": course_ref,
            "confidence": float((ai_extraction or {}).get("overall_extraction_confidence") or 0.9),
            "editable": True,
            "read_only": False,
            "default_approved": True,
        })

    # 6. Status Change Proposal (GET /Resume/ChangeStatus)
    suggested_st = (rules_report or {}).get("suggested_site_status")
    if suggested_st is not None:
        curr_st_lbl = SITE_STATUS_LABELS_FA.get(rec.site_status, str(rec.site_status))
        sug_st_lbl = SITE_STATUS_LABELS_FA.get(int(suggested_st), str(suggested_st))
        triggered_pols = [
            str(c.get("policy_id"))
            for c in ((rules_report or {}).get("checks") or [])
            if c.get("policy_id") and c.get("status") in ("FAIL", "WARN")
        ]
        pol_ref = ", ".join(dict.fromkeys(triggered_pols)) or "POL-CND-01"
        note_ref = (rules_report or {}).get("suggested_operator_note") or "بر اساس ارزیابی موتور قوانین نسخه ۲.۲"
        actions.append({
            "action_id": "status:target_site_status",
            "kind": "status_change",
            "field_key": "target_site_status",
            "title_fa": f"تغییر وضعیت رزومه روی سایت ({curr_st_lbl} ← {sug_st_lbl})",
            "current_value": f"{rec.site_status} — {curr_st_lbl}",
            "proposed_value": str(int(suggested_st)),
            "policy_id": pol_ref,
            "reference_fa": note_ref,
            "confidence": 1.0,
            "editable": True,
            "read_only": False,
            "default_approved": int(suggested_st) != int(rec.site_status or 0),
        })

    # 7. Manual Actions (Photo Delete / Oil Tag)
    for a in manual_actions:
        if a.status != "PENDING":
            continue
        actions.append({
            "action_id": f"manual:{a.id}",
            "kind": "manual_action",
            "field_key": a.action_type,
            "title_fa": f"اقدام دستی در پنل سایت: {a.action_type}",
            "current_value": str(a.current_value or "—"),
            "proposed_value": str(a.recommended_value or "—"),
            "policy_id": a.policy_id or "POL-CND-09",
            "reference_fa": a.reason_fa or "نیازمند اقدام دستی اپراتور در پنل ادمین سایت.",
            "confidence": 1.0,
            "editable": False,
            "read_only": True,
            "default_approved": False,
        })

    return actions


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
        "version": "2.2.0-operator-workflow",
        "vault_dir": str(VAULT_DIR),
        "is_frozen": IS_FROZEN,
        "use_localappdata": USE_LOCALAPPDATA,
        "live_sync_on_startup": LIVE_SYNC_ON_STARTUP,
        "ai_auto_queue_on_startup": AI_AUTO_QUEUE_ON_STARTUP,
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
            "endpoint": ai_client.base_url,
            "model_name": ai_client.model_name,
            "use_vision": ai_client.use_vision,
            "has_api_key": bool(ai_client.api_key),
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


@app.post("/api/ai/queue/enqueue")
def enqueue_ai_batch(req: EnqueueBatchRequest):
    if not req.cv_ids:
        raise HTTPException(status_code=400, detail="هیچ رزومه‌ای برای افزودن به صف انتخاب نشده است.")
    return AiQueueWorker.get_instance().enqueue_batch(req.cv_ids, front=req.front)


@app.post("/api/ai/queue/remove/{cv_id}")
def remove_from_ai_queue(cv_id: str):
    return AiQueueWorker.get_instance().remove_from_queue(cv_id)


@app.post("/api/ai/queue/clear")
def clear_ai_queue():
    return AiQueueWorker.get_instance().clear_queue()


@app.post("/api/ai/queue/auto-mode")
def set_ai_auto_enqueue_mode(req: AutoEnqueueModeRequest):
    return AiQueueWorker.get_instance().set_auto_enqueue(req.enabled)


@app.get("/api/ai/queue/details")
def get_ai_queue_details():
    return AiQueueWorker.get_queue_details()


# ==============================================================================
# Portal Sync (Streaming Non-Blocking + Legacy Sync)
# ==============================================================================
@app.get("/api/sync/portal-stats")
def get_portal_stats():
    return CvCrawler.get_portal_statistics()


@app.post("/api/sync/start")
def start_async_portal_sync(
    limit: int = 25,
    status: str = "AUTO",
    mirror_portal: bool = True,
):
    return PortalSyncManager.get_instance().start_async_sync(
        limit=limit,
        status_filter=status,
        mirror_portal=mirror_portal,
    )


@app.get("/api/sync/progress")
def get_async_portal_sync_progress():
    return PortalSyncManager.get_instance().get_progress()


@app.post("/api/sync/cancel")
def cancel_async_portal_sync():
    return PortalSyncManager.get_instance().cancel_active_sync()


# ==============================================================================
# Live Site Reference Lookups (States, Cities, Occupations, Positions, Majors, Universities)
# ==============================================================================
_LOOKUP_CACHE: Dict[str, Any] = {}


def _norm_lookup_items(raw_list: Any, limit: int = 50) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if not isinstance(raw_list, list):
        return out
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        iid = item.get("id") if item.get("id") is not None else item.get("value")
        title = item.get("title") or item.get("name") or item.get("text") or ""
        title = str(title).strip()
        if iid is None or not title:
            continue
        out.append({"id": iid, "title": title})
        if len(out) >= limit:
            break
    return out


@app.get("/api/lookups/education-levels")
def lookup_education_levels():
    from backend.schemas.canonical import EDUCATION_LEVEL_LABELS_FA
    order = [40, 80, 50, 60, 70, 0]
    items = [{"id": code, "title": EDUCATION_LEVEL_LABELS_FA[code]} for code in order if code in EDUCATION_LEVEL_LABELS_FA]
    return {"items": items}


@app.get("/api/lookups/job-positions")
def lookup_job_positions():
    from backend.schemas.canonical import JOB_POSITION_TYPE_LABELS_FA
    cached = _LOOKUP_CACHE.get("job_positions")
    if cached:
        return {"items": cached}
    try:
        items = _norm_lookup_items(IranOilJobApiClient().get_job_position_types(), limit=100)
        if items:
            _LOOKUP_CACHE["job_positions"] = items
            return {"items": items}
    except Exception:
        pass
    fallback = [{"id": k, "title": v} for k, v in JOB_POSITION_TYPE_LABELS_FA.items()]
    return {"items": fallback}


@app.get("/api/lookups/states")
def lookup_states():
    cached = _LOOKUP_CACHE.get("states")
    if cached:
        return {"items": cached}
    try:
        items = _norm_lookup_items(IranOilJobApiClient().get_all_states(), limit=100)
        if items:
            _LOOKUP_CACHE["states"] = items
        return {"items": items}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"خطا در استعلام لیست استان‌ها از سایت: {exc}")


@app.get("/api/lookups/cities")
def lookup_cities(state_id: int = Query(...)):
    cache_key = f"cities:{int(state_id)}"
    cached = _LOOKUP_CACHE.get(cache_key)
    if cached is not None:
        return {"items": cached}
    try:
        items = _norm_lookup_items(IranOilJobApiClient().get_cities_by_state(int(state_id)), limit=300)
        _LOOKUP_CACHE[cache_key] = items
        return {"items": items}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"خطا در استعلام شهرهای استان {state_id}: {exc}")


@app.get("/api/lookups/occupations")
def lookup_occupations(q: str = Query(default="")):
    query = q.strip()
    cache_key = f"occ:{query.lower()}"
    if cache_key in _LOOKUP_CACHE:
        return {"items": _LOOKUP_CACHE[cache_key]}
    try:
        items = _norm_lookup_items(IranOilJobApiClient().get_occupations(title=query or None), limit=40)
        _LOOKUP_CACHE[cache_key] = items
        return {"items": items}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"خطا در جستجوی عنوان شغلی از سایت: {exc}")


@app.get("/api/lookups/majors")
def lookup_majors(q: str = Query(default="")):
    query = q.strip()
    cache_key = f"maj:{query.lower()}"
    if cache_key in _LOOKUP_CACHE:
        return {"items": _LOOKUP_CACHE[cache_key]}
    try:
        items = _norm_lookup_items(IranOilJobApiClient().get_majors(title=query or None), limit=40)
        _LOOKUP_CACHE[cache_key] = items
        return {"items": items}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"خطا در جستجوی رشته تحصیلی از سایت: {exc}")


@app.get("/api/lookups/universities")
def lookup_universities(q: str = Query(default="")):
    query = q.strip()
    if len(query) < 2:
        return {"items": []}
    cache_key = f"uni:{query.lower()}"
    if cache_key in _LOOKUP_CACHE:
        return {"items": _LOOKUP_CACHE[cache_key]}
    try:
        items = _norm_lookup_items(IranOilJobApiClient().search_universities(title=query), limit=40)
        _LOOKUP_CACHE[cache_key] = items
        return {"items": items}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"خطا در جستجوی دانشگاه از سایت: {exc}")


@app.get("/api/lookups/skills")
def lookup_skills(q: str = Query(default="")):
    query = q.strip()
    if len(query) < 2:
        return {"items": []}
    cache_key = f"skill:{query.lower()}"
    if cache_key in _LOOKUP_CACHE:
        return {"items": _LOOKUP_CACHE[cache_key]}
    try:
        items = _norm_lookup_items(IranOilJobApiClient().search_skills(title=query, page=1, page_size=25), limit=25)
        _LOOKUP_CACHE[cache_key] = items
        return {"items": items}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"خطا در جستجوی مهارت از سایت: {exc}")


@app.get("/api/portal/search")
def portal_global_search(
    q: str = Query(default=""),
    status: Optional[int] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """Live server-side search & pagination directly against iranoiljob.com/api/fa/Resume."""
    query = q.strip()
    client = IranOilJobApiClient()
    results_map: Dict[str, Dict[str, Any]] = {}
    total_count = 0

    def _add_raw_item(raw: Dict[str, Any]) -> None:
        cid = str(raw.get("id") or "")
        if not cid:
            return
        js = raw.get("jobSeeker") if isinstance(raw.get("jobSeeker"), dict) else {}
        fn = (js.get("firstName") or raw.get("firstName") or "").strip()
        ln = (js.get("lastName") or raw.get("lastName") or "").strip()
        full_name = (f"{fn} {ln}".strip()) or raw.get("fullName") or f"کارجو #{cid}"
        occ = raw.get("occupationTitle") or ""
        if occ:
            full_name = f"{full_name} ({occ})"
        st_code = raw.get("status")
        results_map[cid] = {
            "cv_id": cid,
            "applicant_name": full_name,
            "mobile": js.get("mobile") or raw.get("mobile") or "",
            "occupation_title": occ,
            "second_occupation_title": raw.get("secondOccupationTitle") or "",
            "site_status": st_code,
            "site_status_label_fa": SITE_STATUS_LABELS_FA.get(st_code, str(st_code)),
            "is_oil_tag": bool(raw.get("isOilTag")),
            "in_local_db": CvRecordRepo.get(db, cid) is not None,
        }

    try:
        if query.isdigit() and 3 <= len(query) <= 8:
            try:
                by_id = client.get_resume_by_id(query)
                if isinstance(by_id, dict) and by_id.get("id"):
                    _add_raw_item(by_id)
            except Exception:
                pass

        is_mobile_like = query.isdigit() and len(query) >= 4
        def _extract_items_and_total(r_obj: Any) -> tuple:
            if not isinstance(r_obj, dict):
                return [], 0
            inner = r_obj.get("data") if isinstance(r_obj.get("data"), dict) else r_obj
            if isinstance(inner, list):
                return inner, len(inner)
            items_arr = inner.get("result") or inner.get("items") or inner.get("data") or []
            tot = int(inner.get("totalCount") or inner.get("total") or len(items_arr) or 0)
            return (items_arr if isinstance(items_arr, list) else []), tot

        if is_mobile_like:
            resp = client.list_resumes(page=page, page_size=page_size, status=status, mobile=query)
            raw_items, total_count = _extract_items_and_total(resp)
        elif query:
            resp = client.list_resumes(page=page, page_size=page_size, status=status, name=query)
            raw_items, total_count = _extract_items_and_total(resp)
            if not raw_items:
                resp = client.list_resumes(page=page, page_size=page_size, status=status, title=query)
                raw_items, total_count = _extract_items_and_total(resp)
        else:
            resp = client.list_resumes(page=page, page_size=page_size, status=status)
            raw_items, total_count = _extract_items_and_total(resp)

        for item in raw_items:
            if isinstance(item, dict):
                _add_raw_item(item)

        items_list = list(results_map.values())
        return {
            "items": items_list,
            "total": max(total_count, len(items_list)),
            "page": page,
            "page_size": page_size,
        }
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"خطا در جستجوی زنده پورتال: {exc}")


@app.post("/api/portal/fetch-one/{cv_id}")
def portal_fetch_single_resume(cv_id: str, db: Session = Depends(get_db)):
    """Immediately fetches full 6-endpoint bundle for a single CV ID from live portal and stores in SQLite."""
    from backend.config import BASE_URL, PDFS_DIR
    from backend.rpa.cv_parser import build_canonical_resume, parse_candidate_fields
    from backend.schemas.canonical import LocalPipelineStatus, SiteResumeStatus
    import fitz

    cv_id_str = str(cv_id).strip()
    client = IranOilJobApiClient()
    try:
        bundle = client.fetch_full_resume_bundle(cv_id_str)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"خطا در دریافت رزومه #{cv_id_str} از سایت: {exc}")

    if not (bundle.get("resume_get_by_id") or {}).get("id"):
        raise HTTPException(status_code=404, detail=f"رزومه #{cv_id_str} در سایت یافت نشد.")

    canonical = build_canonical_resume(bundle)
    parsed_ui = parse_candidate_fields(bundle)
    applicant_name = canonical.identity.full_name or f"کارجو #{cv_id_str}"
    if canonical.career.occupation_title:
        applicant_name = f"{applicant_name} ({canonical.career.occupation_title})"

    has_personal_cv = len(canonical.attachments) > 0
    personal_pdf_path = None
    personal_filename = None
    oiljob_pdf_path = None
    PDFS_DIR.mkdir(parents=True, exist_ok=True)
    if has_personal_cv:
        att = canonical.attachments[0]
        personal_filename = att.original_file_name or "personal_cv.pdf"
        if att.id is not None:
            try:
                raw_bytes = client.download_attachment(att.id, resume_id=cv_id_str)
                if raw_bytes and len(raw_bytes) > 200:
                    ext = os.path.splitext(personal_filename)[1].lower() or ".pdf"
                    p_path = PDFS_DIR / f"{cv_id_str}_personal{ext}"
                    p_path.write_bytes(raw_bytes)
                    personal_pdf_path = str(p_path)
            except Exception:
                pass
    try:
        rep_bytes = client.download_system_report(cv_id_str)
        if rep_bytes and len(rep_bytes) > 500:
            o_path = PDFS_DIR / f"{cv_id_str}_oiljob.pdf"
            o_path.write_bytes(rep_bytes)
            oiljob_pdf_path = str(o_path)
    except Exception:
        pass

    primary_pdf_path = personal_pdf_path if (has_personal_cv and personal_pdf_path) else oiljob_pdf_path
    is_valid_pdf = False
    if primary_pdf_path and os.path.exists(primary_pdf_path) and primary_pdf_path.lower().endswith(".pdf"):
        try:
            doc = fitz.open(primary_pdf_path)
            is_valid_pdf = len(doc) > 0
            doc.close()
        except Exception:
            is_valid_pdf = False

    rec = CvRecordRepo.upsert_from_site_sync(
        db=db,
        cv_id=cv_id_str,
        source_url=f"{BASE_URL}/admin/job-management/cv/{cv_id_str}",
        site_status=canonical.meta.site_status or SiteResumeStatus.NOT_REVIEWED,
        canonical_dict=canonical.model_dump(),
        raw_bundle_dict=bundle,
        applicant_name=applicant_name,
        job_seeker_id=canonical.meta.job_seeker_id,
        has_personal_cv=has_personal_cv,
        personal_pdf_path=personal_pdf_path,
        oiljob_pdf_path=oiljob_pdf_path,
        personal_filename=personal_filename,
        file_path=primary_pdf_path,
        is_valid_pdf=is_valid_pdf,
        desired_pipeline_status=LocalPipelineStatus.SYNCED.value,
    )
    if rec.local_pipeline_status not in ("READY_FOR_REVIEW", "APPROVED_BY_OPERATOR", "COMPLETED"):
        initial_mappings = []
        for fld in parsed_ui["fields"]:
            is_passthrough = bool(fld.get("read_only_passthrough"))
            cmp_state = "READ_ONLY_PASSTHROUGH" if is_passthrough else ("WAITING_AI" if has_personal_cv else "KEEP_SITE")
            initial_mappings.append({
                "field_key": fld["key"],
                "field_label_fa": fld["label_fa"],
                "category": fld["category"],
                "dom_selector": f"input[name='{fld['key']}']",
                "field_type": "text",
                "site_original_value": fld["value"],
                "pdf_extracted_value": None,
                "pdf_confidence": 0.0,
                "pdf_evidence_quote": "",
                "comparison_state": cmp_state,
                "final_approved_value": fld["value"] if is_passthrough else None,
            })
        CvFieldMappingRepo.save_mappings(db, cv_id_str, initial_mappings)

    return {"status": "ok", "cv_id": cv_id_str, "applicant_name": applicant_name}


@app.post("/api/cvs/{cv_id}/delete-photo")
def manual_delete_profile_photo(cv_id: str, req: InjectRequest, db: Session = Depends(get_db)):
    """Explicit operator two-step confirmed photo deletion (clears profileImageUrl on PUT /JobSeeker)."""
    cv_id_str = str(cv_id)
    rec = CvRecordRepo.get(db, cv_id_str)
    if not rec:
        raise HTTPException(status_code=404, detail=f"رزومه #{cv_id_str} یافت نشد.")

    is_dry = SystemConfigRepo.is_dry_run(db) if req.dry_run is None else bool(req.dry_run)
    if not is_dry:
        try:
            check_can_mutate(cv_id_str, db=db, require_operator_approval=False, allow_rollback=False)
        except (SandboxSecurityError, BackupMissingError, OperatorApprovalMissingError) as exc:
            raise HTTPException(status_code=403, detail=str(exc))

    approved = json.loads(rec.operator_approved_payload_json) if rec.operator_approved_payload_json else {"fields": {}}
    if isinstance(approved, dict) and isinstance(approved.get("fields"), dict):
        approved["fields"]["profileImageUrl"] = None
        approved["fields"]["manual_photo_delete_confirmed"] = True
    else:
        approved = {"fields": {"profileImageUrl": None, "manual_photo_delete_confirmed": True}}

    CvRecordRepo.mark_operator_approved(db, cv_id=cv_id_str, approved_payload=approved)
    return CvWriter.apply_approved_changes(cv_id=cv_id_str, dry_run=is_dry)


@app.post("/api/sync/unreviewed")
def sync_unreviewed_resumes(
    limit: int = 25,
    status: str = "AUTO",
    mirror_portal: bool = True,
    db: Session = Depends(get_db),
):
    res = CvCrawler.sync_unreviewed_resumes(limit=limit, status_filter=status)
    # Reconcile stale local CvRecords so the sidebar mirrors the live portal accurately
    # (cv_snapshots, policy_cards, and audit_logs are NEVER deleted).
    if mirror_portal and isinstance(res, dict) and res.get("success", True) and res.get("status") != "error":
        live_ids = {str(x) for x in (res.get("synced_ids") or res.get("cv_ids") or [])}
        total_on_site = res.get("total_on_site")
        indexed_cnt = res.get("indexed_count", res.get("synced_count", 0))
        status_str = str(status).strip().upper()
        # Safe mirror pruning: only prune when we have verified live_ids OR site truly reports 0 records
        can_prune = bool(live_ids) or (total_on_site == 0 and indexed_cnt == 0)
        if status_str.isdigit() and can_prune:
            st_int = int(status_str)
            stale_q = db.query(CvRecord).filter(CvRecord.site_status == st_int)
            removed = 0
            for row in stale_q.all():
                if str(row.cv_id) not in live_ids:
                    db.delete(row)
                    removed += 1
            if removed:
                db.commit()
                res["pruned_stale_count"] = removed
        elif status_str == "AUTO":
            # If live portal has 0 NotReviewed (60), prune stale local status=60 rows
            try:
                pstats = CvCrawler.get_portal_statistics()
                st_map = (pstats.get("stats") if isinstance(pstats, dict) else {}) or pstats or {}
                live_unreviewed = int(st_map.get("NotReviewed", st_map.get("notReviewed", -1)))
                if live_unreviewed == 0:
                    removed = db.query(CvRecord).filter(CvRecord.site_status == 60).delete(synchronize_session=False)
                    if removed:
                        db.commit()
                        res["pruned_stale_unreviewed"] = removed
            except Exception:
                pass
    return res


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
    canonical_obj = _safe_json_load(rec.canonical_json, {})
    rules_obj = _safe_json_load(rec.rules_report_json, {})
    san_obj = _safe_json_load(rec.sanitization_report_json, {})
    ai_ext_obj = _safe_json_load(rec.ai_extraction_json, {})
    action_plan = _build_action_plan(
        rec=rec,
        canonical=canonical_obj,
        mappings=mappings,
        rules_report=rules_obj,
        sanitization_report=san_obj,
        ai_extraction=ai_ext_obj,
        manual_actions=manual_actions,
    )
    cv_audit_rows = (
        db.query(AuditLog)
        .filter(AuditLog.cv_id == str(cv_id))
        .order_by(AuditLog.created_at.desc())
        .limit(20)
        .all()
    )

    return {
        "action_plan": action_plan,
        "recent_audit_logs": [
            {
                "log_id": r.log_id,
                "action_type": r.action_type,
                "status": r.status,
                "details": _safe_json_load(r.details_json, r.details_json),
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in cv_audit_rows
        ],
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
    # AI never auto-modifies secondOccupation*, but explicit operator manual edit is permitted.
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


@app.post("/api/cvs/{cv_id}/feedback")
def submit_operator_feedback(cv_id: str, req: OperatorFeedbackRequest, db: Session = Depends(get_db)):
    """
    Closed-Loop Operator Learning: saves operator correction note and immediately
    promotes it to an active Policy RAG card (`POL-LRN-XX`) + re-indexes PolicyRagEngine
    so the AI does not repeat the same error on future resumes.
    """
    note = (req.feedback_note or "").strip()
    if len(note) < 4:
        raise HTTPException(status_code=400, detail="متن نکته یا قانون اصلاحی باید حداقل ۴ کاراکتر باشد.")

    created_rule_id = None
    reindexed_count = 0

    if req.create_policy_card:
        existing_cards = PolicyCardRepo.list_all(db, include_deprecated=True)
        max_num = 0
        for c in existing_cards:
            m = re.match(r"^POL-LRN-(\d+)$", str(c.rule_id or ""))
            if m:
                max_num = max(max_num, int(m.group(1)))
        created_rule_id = f"POL-LRN-{max_num + 1:02d}"
        title_str = (req.action_title or f"قانون یادگیری اپراتور ({req.field_key})").strip()[:110]
        triggers = [t for t in [req.field_key, "operator_feedback", "learned_rule"] if t]
        PolicyRagEngine.get_instance().commit_policy_change(
            db=db,
            operation="CREATE",
            card_data={
                "rule_id": created_rule_id,
                "scope": req.scope if req.scope in ("GLOBAL", "CONDITIONAL") else "GLOBAL",
                "title": title_str,
                "triggers": triggers,
                "rule_text": note,
                "examples": [f"ثبت‌شده توسط اپراتور هنگام بررسی رزومه #{cv_id}"],
                "status": "active",
            },
            updated_by="operator_feedback",
        )
        reindexed_count = PolicyRagEngine.get_instance().reindex(db)

    AuditLogRepo.log(
        db=db,
        action_type="OPERATOR_FEEDBACK_LEARNED",
        status="SUCCESS",
        cv_id=str(cv_id),
        details={
            "field_key": req.field_key,
            "feedback_note": note,
            "created_rule_id": created_rule_id,
            "reindexed_count": reindexed_count,
        },
    )
    SystemLogger.success(
        f"بازخورد یادگیری اپراتور برای رزومه #{cv_id} ثبت شد"
        + (f" و کارت قانون {created_rule_id} در موتور Policy RAG فعال شد." if created_rule_id else "."),
        module="POLICY_LEARNING",
    )
    return {
        "status": "ok",
        "cv_id": str(cv_id),
        "rule_id": created_rule_id,
        "reindexed_cards": reindexed_count,
        "message": (
            f"قانون جدید {created_rule_id} در حافظه Policy RAG ثبت و فوری نمایه‌سازی شد."
            if created_rule_id
            else "نکته اپراتور در لاگ ثبت شد."
        ),
    }


@app.post("/api/cvs/{cv_id}/operator-approve")
def operator_approve_cv(cv_id: str, req: OperatorApproveRequest, db: Session = Depends(get_db)):
    """Mandatory HITL Gate: explicitly approves Diff + biography before any live site write."""
    rec = CvRecordRepo.get(db, str(cv_id))
    if not rec:
        raise HTTPException(status_code=404, detail=f"رزومه #{cv_id} یافت نشد.")

    # Operator may explicitly edit any field including secondOccupationTitle (AI remains hands-off)
    sanitized_fields = dict(req.approved_fields or {})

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
# Wave 12: 1-Click Sanitized Operator Data & Weekly Report Export (ZIP)
# ==============================================================================
@app.get("/api/export/operator-package")
def export_operator_package(db: Session = Depends(get_db)):
    """
    Exports a sanitized operator report ZIP containing:
    - cv_copilot_sanitized.db (via SQLite online backup API, with sensitive keys stripped)
    - learned_policies.json (custom/edited/learned policy cards including POL-LRN-*)
    - audit_logs.json
    - operator_summary.json (totals, approved, rejected, avg conflicts, daily breakdown)
    - recent_system_logs.txt
    NEVER includes credentials, tokens, JWTs, .env, or API keys.
    """
    import io
    import sqlite3
    import tempfile
    import zipfile
    from collections import defaultdict
    from datetime import datetime
    from fastapi.responses import Response
    from backend.database.models import PolicyCard

    now_str = datetime.now().strftime("%Y%m%d_%H%M")
    zip_filename = f"IranOilJob_Operator_Export_{now_str}.zip"

    # 1. Learned / customized policy cards
    policy_rows = db.query(PolicyCard).order_by(PolicyCard.rule_id.asc()).all()
    learned_policies = []
    for p in policy_rows:
        is_learned = (
            str(p.rule_id or "").startswith("POL-LRN-")
            or (p.version or 1) > 1
            or (p.updated_by and p.updated_by not in ("system_seed", "seed"))
        )
        if is_learned:
            learned_policies.append({
                "rule_id": p.rule_id,
                "scope": p.scope,
                "title": p.title,
                "triggers": _safe_json_load(p.triggers_json, []),
                "rule_text": p.rule_text,
                "examples": _safe_json_load(p.examples_json, []),
                "status": p.status,
                "version": p.version,
                "updated_by": p.updated_by,
                "updated_at": p.updated_at.isoformat() if p.updated_at else None,
            })

    # 2. Audit logs & daily breakdown
    audit_rows = db.query(AuditLog).order_by(AuditLog.created_at.desc()).limit(2000).all()
    audit_logs = []
    by_day: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for a in audit_rows:
        day_key = a.created_at.strftime("%Y-%m-%d") if a.created_at else "unknown"
        by_day[day_key][a.action_type or "UNKNOWN"] += 1
        by_day[day_key]["_total"] += 1
        audit_logs.append({
            "log_id": a.log_id,
            "cv_id": a.cv_id,
            "action_type": a.action_type,
            "status": a.status,
            "details": _safe_json_load(a.details_json, a.details_json),
            "created_at": a.created_at.isoformat() if a.created_at else None,
        })

    # 3. Operator summary
    all_cvs = db.query(CvRecord).all()
    total_cvs = len(all_cvs)
    reviewed_count = sum(1 for c in all_cvs if c.local_pipeline_status in ("READY_FOR_REVIEW", "APPROVED_BY_OPERATOR", "COMPLETED", "SYNCED_TO_SITE"))
    approved_count = sum(1 for c in all_cvs if c.operator_approved_at is not None or c.site_status == 10)
    rejected_count = sum(1 for c in all_cvs if c.site_status == 20)
    avg_conflicts = round(sum(int(c.conflict_count or 0) for c in all_cvs) / total_cvs, 2) if total_cvs else 0.0
    operator_summary = {
        "generated_at": datetime.utcnow().isoformat(),
        "vault_dir": str(VAULT_DIR),
        "total_cvs_in_db": total_cvs,
        "reviewed_cvs": reviewed_count,
        "approved_cvs": approved_count,
        "rejected_cvs": rejected_count,
        "average_conflicts_per_cv": avg_conflicts,
        "learned_policies_count": len(learned_policies),
        "total_audit_events": len(audit_logs),
        "daily_actions": {k: dict(v) for k, v in sorted(by_day.items(), reverse=True)},
    }

    # 4. Recent system logs
    sys_logs = SystemLogger.get_recent_logs(limit=500)
    sys_logs_txt = "\n".join(
        f"[{l.get('timestamp', '')}] [{l.get('level', '')}] [{l.get('module', '')}] {l.get('message', '')}"
        for l in sys_logs
    )

    # 5. Sanitized SQLite DB copy using online backup API
    zip_buf = io.BytesIO()
    with tempfile.TemporaryDirectory() as tmpdir:
        sanitized_db_path = Path(tmpdir) / "cv_copilot_sanitized.db"
        src_conn = sqlite3.connect(str(DB_PATH))
        dst_conn = sqlite3.connect(str(sanitized_db_path))
        try:
            src_conn.backup(dst_conn)
            dst_conn.execute(
                "DELETE FROM system_config WHERE "
                "lower(key) LIKE '%key%' OR lower(key) LIKE '%token%' OR "
                "lower(key) LIKE '%secret%' OR lower(key) LIKE '%password%' OR "
                "lower(key) LIKE '%auth%'"
            )
            dst_conn.commit()
            dst_conn.execute("VACUUM")
        finally:
            dst_conn.close()
            src_conn.close()

        with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(sanitized_db_path, arcname="cv_copilot_sanitized.db")
            zf.writestr("learned_policies.json", json.dumps(learned_policies, ensure_ascii=False, indent=2))
            zf.writestr("audit_logs.json", json.dumps(audit_logs, ensure_ascii=False, indent=2))
            zf.writestr("operator_summary.json", json.dumps(operator_summary, ensure_ascii=False, indent=2))
            zf.writestr("recent_system_logs.txt", sys_logs_txt)

    AuditLogRepo.log(db, action_type="OPERATOR_EXPORT_PACKAGE", status="SUCCESS", details={"filename": zip_filename})
    return Response(
        content=zip_buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{zip_filename}"'},
    )


# ==============================================================================
# Frontend Dashboard Entrypoint
# ==============================================================================
@app.get("/", response_class=HTMLResponse)
def get_dashboard():
    index_path = ROOT_DIR / "frontend" / "index.html"
    if not index_path.exists():
        return HTMLResponse("<h1>IranOilJob CV Copilot v2.1 — frontend/index.html not found</h1>", status_code=200)
    return HTMLResponse(index_path.read_text(encoding="utf-8"))
