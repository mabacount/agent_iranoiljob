"""
AI Queue Background Worker (Production 1 — v2.1).

Orchestrates the full end-to-end v2.1 adjudication pipeline for each downloaded CV:
1. Startup crash recovery (`CvRecordRepo.recover_stuck_ai_processing`).
2. Loads `CanonicalResume` from DB (`canonical_json` or `raw_site_bundle_json`).
3. Runs `AttachmentGuard` + multi-page Vision `PdfProcessor.process_pdf` (NEVER sends auto-generated OilJob PDF!).
4. Runs `PolicyRagEngine.retrieve_relevant_policies` (4 GLOBAL + up to 5 CONDITIONAL).
5. Runs `GlobalFreeTextSanitizer.sanitize_resume` (POL-GLB-03).
6. Runs `DecoupledPhotoModerator.moderate` (completely independent of text evaluation).
7. Runs `LmStudioClient.analyze_cv` (when personal CV is valid; ZERO fake 95% fallback!).
8. Runs `ConflictResolver.process_ai_results` (preserving `secondOccupation*` read-only).
9. Runs `RulesEngine.evaluate` -> persists `rules_report_json`, `app_sub_status`, `missing_sections_json`,
   `awaiting_user_since` (for 45-day VIP-Safe TTL), and enqueues any `manual_actions_required`
   (`manual_photo_delete`, `manual_oil_tag_toggle`) into `ManualActionRepo`.
10. Stops at `READY_FOR_REVIEW` (Mandatory HITL Operator Gate — NEVER writes live without operator approval).
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from backend.ai.conflict_resolver import ConflictResolver
from backend.ai.lmstudio_client import LmStudioClient
from backend.ai.pdf_processor import PdfProcessor
from backend.ai.photo_moderator import DecoupledPhotoModerator
from backend.ai.rules_engine import RulesEngine
from backend.ai.text_sanitizer import GlobalFreeTextSanitizer
from backend.config import AI_AUTO_QUEUE_ON_STARTUP, AI_MAX_VISION_PAGES, AI_TIMEOUT_SECONDS
from backend.database.db import SessionLocal
from backend.database.models import CvRecord
from backend.database.repository import (
    AuditLogRepo,
    CvRecordRepo,
    ManualActionRepo,
    SystemConfigRepo,
)
from backend.policy.policy_rag import PolicyRagEngine
from backend.rpa.cv_parser import build_canonical_resume
from backend.rpa.schema_inspector import SchemaInspector
from backend.schemas.canonical import (
    AttachmentGuardResult,
    CanonicalResume,
    MetaSection,
    SiteResumeStatus,
)
from backend.security.system_logger import SystemLogger


class AiQueueWorker:
    """Background worker managing the v2.1 AI analysis & rules evaluation queue."""

    _instance: Optional["AiQueueWorker"] = None
    _lock = threading.Lock()

    def __init__(self, check_interval: float = 2.0):
        self.check_interval = check_interval
        self._running = False
        self._is_paused = False
        self._thread: Optional[threading.Thread] = None
        self._current_cv_id: Optional[str] = None
        self._current_applicant_name: Optional[str] = None
        self._last_processed_id: Optional[str] = None

    @classmethod
    def get_instance(cls) -> "AiQueueWorker":
        with cls._lock:
            if cls._instance is None:
                cls._instance = AiQueueWorker()
            return cls._instance

    def start(self) -> None:
        if not self._running:
            # Recover any rows left stuck in AI_PROCESSING from an unexpected shutdown
            db = SessionLocal()
            try:
                recovered = CvRecordRepo.recover_stuck_ai_processing(db)
                if recovered:
                    SystemLogger.warning(
                        f"تعداد {recovered} رزومه گیرکرده در حالت AI_PROCESSING بازیابی و به صف بازگردانده شد.",
                        module="AI_WORKER",
                    )
                PolicyRagEngine.get_instance().initialize(db)
            except Exception as exc:
                SystemLogger.warning(f"خطای جزئی در مقداردهی اولیه AI Worker: {exc}", module="AI_WORKER")
            finally:
                db.close()

            self._running = True
            self._is_paused = not AI_AUTO_QUEUE_ON_STARTUP
            self._thread = threading.Thread(target=self._run_loop, daemon=True)
            self._thread.start()
            mode_lbl = 'خودکار' if AI_AUTO_QUEUE_ON_STARTUP else 'تایید دستی اپراتور (دونه‌دونه)'
            SystemLogger.info(f"ورکر صف هوش مصنوعی نسخه ۲.۲ در حالت «{mode_lbl}» آماده شد.", module="AI_WORKER")

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=5)

    def pause(self) -> None:
        self._is_paused = True
        SystemLogger.warning("صف پردازش هوش مصنوعی موقتاً متوقف شد.", module="AI_WORKER")

    def resume(self) -> None:
        self._is_paused = False
        if not self._running:
            self.start()
        SystemLogger.info("صف پردازش هوش مصنوعی مجدداً فعال شد.", module="AI_WORKER")

    def is_paused(self) -> bool:
        return self._is_paused

    @classmethod
    def get_status_info(cls) -> Dict[str, Any]:
        worker = cls.get_instance()
        db = SessionLocal()
        try:
            waiting = (
                db.query(CvRecord)
                .filter(CvRecord.local_pipeline_status == "DOWNLOADED_WAITING_AI")
                .count()
            )
            processing = (
                db.query(CvRecord)
                .filter(CvRecord.local_pipeline_status == "AI_PROCESSING")
                .count()
            )
            ready = (
                db.query(CvRecord)
                .filter(CvRecord.local_pipeline_status == "READY_FOR_REVIEW")
                .count()
            )
            total = db.query(CvRecord).count()

            return {
                "is_running": worker._running,
                "is_paused": worker._is_paused,
                "current_cv_id": worker._current_cv_id,
                "current_applicant_name": worker._current_applicant_name,
                "last_processed_id": worker._last_processed_id,
                "waiting_count": waiting,
                "processing_count": processing,
                "ready_count": ready,
                "total_count": total,
            }
        finally:
            db.close()

    @staticmethod
    def _load_canonical(record: CvRecord) -> CanonicalResume:
        if record.canonical_json:
            try:
                return CanonicalResume.model_validate_json(record.canonical_json)
            except Exception:
                pass
        if record.raw_site_bundle_json:
            try:
                bundle = json.loads(record.raw_site_bundle_json)
                return build_canonical_resume(bundle)
            except Exception:
                pass

        canonical = CanonicalResume(
            meta=MetaSection(resume_id=int(record.cv_id) if str(record.cv_id).isdigit() else 0)
        )
        canonical.identity.full_name = record.applicant_name
        canonical.career.occupation_id = record.occupation_id
        canonical.career.occupation_title = record.occupation_title
        canonical.career.second_occupation_id = record.second_occupation_id
        canonical.career.second_occupation_title = record.second_occupation_title
        canonical.career.second_job_position_type_ref_id = record.second_job_position_type_ref_id
        canonical.career.is_oil_tag = bool(record.is_oil_tag)
        canonical.identity.profile_image_url = record.profile_image_url
        return canonical

    @classmethod
    def process_single_cv(cls, cv_id: str) -> Dict[str, Any]:
        """Runs the complete v2.1 pipeline on a single CV and halts at READY_FOR_REVIEW (HITL Gate)."""
        worker = cls.get_instance()
        cv_id_str = str(cv_id)
        db = SessionLocal()

        try:
            record = CvRecordRepo.get(db, cv_id_str)
            if not record:
                raise ValueError(f"رزومه برای شناسه {cv_id_str} یافت نشد.")

            worker._current_cv_id = cv_id_str
            worker._current_applicant_name = record.applicant_name or f"کارجو #{cv_id_str}"
            CvRecordRepo.update_status(db, cv_id_str, status="AI_PROCESSING")

            canonical = cls._load_canonical(record)
            schema = SchemaInspector.load_cached_schema()
            fields_schema = schema.get("fields", {})
            ai_client = LmStudioClient()

            # 1. Global Free-Text Sanitizer (POL-GLB-03)
            sanitization_res = GlobalFreeTextSanitizer.sanitize_resume(canonical)
            record.sanitization_report_json = sanitization_res.model_dump_json()

            # 2. Decoupled Photo Moderation Gate (completely independent from text judgment)
            photo_url = canonical.identity.profile_image_url or record.profile_image_url
            photo_res = DecoupledPhotoModerator.moderate(
                cv_id=cv_id_str,
                profile_image_url=photo_url,
                db=db,
                vision_evaluator=ai_client.evaluate_profile_photo if photo_url else None,
            )
            record.photo_moderation_json = photo_res.model_dump_json()

            # 3. Attachment Guard & Multi-page Vision PDF Processing
            # NEVER send auto-generated OilJob PDF to AI! Only inspect personal uploaded CV.
            pdf_text = ""
            base64_images = []
            attachment_guard_res: Optional[AttachmentGuardResult] = None
            ai_data: Dict[str, Any] = {
                "cv_id": cv_id_str,
                "ai_failed": False,
                "overall_extraction_confidence": 1.0,
                "summary_note_fa": "کارجو فایل رزومه شخصی پیوست نکرده است؛ بررسی بر اساس اطلاعات فرم سایت انجام شد.",
                "fields": {},
                "extracted_experiences": [],
                "extracted_educations": [],
                "extracted_skills": [],
            }

            if record.has_personal_cv:
                pdf_path = record.personal_pdf_path or record.file_path
                if pdf_path and os.path.exists(pdf_path):
                    pdf_proc = PdfProcessor.process_pdf(
                        pdf_path=pdf_path,
                        original_filename=record.personal_filename,
                        max_vision_pages=AI_MAX_VISION_PAGES,
                    )
                    attachment_guard_res = pdf_proc.guard
                    pdf_text = pdf_proc.full_text
                    base64_images = pdf_proc.base64_images
                else:
                    attachment_guard_res = AttachmentGuardResult(
                        is_valid_resume=False,
                        attachment_kind="missing_attachment",
                        completeness_score=0.0,
                        reason_fa="فایل PDF رزومه شخصی در حافظه محلی یافت نشد.",
                    )

            # 4. Filtered Policy RAG (2-Stage: Signal Extraction -> 4 GLOBAL + up to 5 CONDITIONAL)
            rag = PolicyRagEngine.get_instance()
            rag_result = rag.retrieve_relevant_policies(
                canonical=canonical,
                db=db,
                attachment_guard=attachment_guard_res,
                pdf_text=pdf_text,
                top_k=5,
            )
            selected_cards = rag_result["global_cards"] + rag_result["conditional_cards"]
            applied_policy_ids = [c.rule_id for c in selected_cards]

            # 5. AI Extraction (only when personal CV passed AttachmentGuard)
            if record.has_personal_cv and attachment_guard_res and attachment_guard_res.is_valid_resume:
                site_values = {
                    "fullName": canonical.identity.full_name,
                    "mobile": canonical.contact.mobile,
                    "email": canonical.contact.email,
                    "occupationTitle": canonical.career.occupation_title,
                    "secondOccupationTitle": canonical.career.second_occupation_title,
                    "stateCity": " ".join(filter(None, [canonical.identity.state_title, canonical.identity.city_title])) or None,
                    "aboutMe": canonical.descriptions.job_seeker_description_html,
                }
                ai_data = ai_client.analyze_cv(
                    cv_id=cv_id_str,
                    pdf_text=pdf_text,
                    current_site_values=site_values,
                    schema_fields=fields_schema,
                    base64_images=base64_images,
                    policy_cards=selected_cards,
                    timeout=AI_TIMEOUT_SECONDS,
                )

            # 6. Conflict Resolution & Non-Destructive Diff (preserves secondOccupation*)
            diff_res = ConflictResolver.process_ai_results(
                cv_id=cv_id_str,
                ai_data=ai_data,
                schema_fields=fields_schema,
                canonical=canonical,
                sanitization_result=sanitization_res,
            )

            # 7. v2.1 Business Rules Adjudication
            pilot_mode = SystemConfigRepo.is_pilot_mode(db)
            rules_report = RulesEngine.evaluate(
                canonical=canonical,
                ai_result=ai_data,
                attachment_guard=attachment_guard_res,
                photo_result=photo_res,
                sanitization_result=sanitization_res,
                applied_policy_ids=applied_policy_ids,
                is_major_edit=bool(diff_res.get("is_major_edit")),
                has_conflicts=bool(diff_res.get("conflict_count", 0) > 0),
                auto_filled_count=int(diff_res.get("auto_filled_count", 0)),
                pilot_mode=pilot_mode,
            )

            # Persist evaluation artifacts on CvRecord
            db.refresh(record)
            record.rules_report_json = rules_report.model_dump_json()
            record.app_sub_status = rules_report.suggested_sub_status.value
            record.missing_sections_json = json.dumps(rules_report.missing_mandatory_sections, ensure_ascii=False)
            if (
                rules_report.suggested_site_status == SiteResumeStatus.AWAITING_USER_ANSWER
                and record.awaiting_user_since is None
            ):
                record.awaiting_user_since = datetime.now(timezone.utc)
            db.commit()

            # 8. Enqueue Manual Actions (e.g., manual_photo_delete, manual_oil_tag_toggle)
            for action in rules_report.manual_actions_required:
                ManualActionRepo.enqueue_action(
                    db,
                    cv_id=cv_id_str,
                    action_type=action.get("action_type", "manual_review"),
                    reason_fa=action.get("reason_fa", ""),
                    current_value=str(canonical.career.is_oil_tag) if action.get("action_type") == "manual_oil_tag_toggle" else (photo_url or ""),
                    recommended_value=str(action.get("recommended_value", "remove")),
                    policy_id="POL-CND-10" if action.get("action_type") == "manual_oil_tag_toggle" else "POL-CND-09",
                    payload=action,
                )

            CvRecordRepo.update_status(
                db,
                cv_id_str,
                status="READY_FOR_REVIEW",
                app_sub_status=rules_report.suggested_sub_status.value,
            )

            AuditLogRepo.log(
                db,
                action_type="AI_PIPELINE_COMPLETED",
                status="SUCCESS",
                cv_id=cv_id_str,
                details={
                    "suggested_site_status": int(rules_report.suggested_site_status),
                    "suggested_sub_status": rules_report.suggested_sub_status.value,
                    "applied_policy_ids": applied_policy_ids,
                    "photo_decision": photo_res.decision,
                    "manual_actions": len(rules_report.manual_actions_required),
                    "pilot_mode_intercepted": rules_report.pilot_mode_intercepted,
                },
            )

            worker._last_processed_id = cv_id_str
            SystemLogger.success(
                f"تحلیل نسخه ۲.۱ رزومه #{cv_id_str} تکمیل شد -> پیشنهاد: {rules_report.suggested_site_status.value}/{rules_report.suggested_sub_status.value} (آماده تایید HITL اپراتور).",
                module="AI_WORKER",
            )
            return {
                "status": "SUCCESS",
                "cv_id": cv_id_str,
                "suggested_site_status": int(rules_report.suggested_site_status),
                "suggested_sub_status": rules_report.suggested_sub_status.value,
                "photo_decision": photo_res.decision,
                "auto_filled_count": diff_res.get("auto_filled_count", 0),
                "conflict_count": diff_res.get("conflict_count", 0),
                "manual_actions_count": len(rules_report.manual_actions_required),
                "applied_policy_ids": applied_policy_ids,
            }
        except Exception as exc:
            CvRecordRepo.update_status(db, cv_id_str, status="FAILED", error_message=str(exc))
            SystemLogger.error(f"خطا در پایپلاین نسخه ۲.۱ رزومه #{cv_id_str}: {exc}", module="AI_WORKER", exc=exc)
            raise
        finally:
            worker._current_cv_id = None
            worker._current_applicant_name = None
            db.close()

    def _run_loop(self) -> None:
        while self._running:
            if self._is_paused:
                time.sleep(self.check_interval)
                continue

            db = SessionLocal()
            try:
                record = (
                    db.query(CvRecord)
                    .filter(CvRecord.local_pipeline_status == "DOWNLOADED_WAITING_AI")
                    .first()
                )
                if not record:
                    time.sleep(self.check_interval)
                    continue
                cv_id = record.cv_id
            finally:
                db.close()

            try:
                AiQueueWorker.process_single_cv(cv_id)
            except Exception:
                pass
            time.sleep(self.check_interval)
