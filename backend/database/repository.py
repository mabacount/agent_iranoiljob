"""
Database repositories for IranOilJob CV Copilot v2.1 (Production 1).

Fixes Audit Bugs:
- #3: `recover_stuck_ai_processing()` resets crashed `AI_PROCESSING` rows on startup.
- #14: Redirects any sensitive secret keys away from plaintext SQLite `SystemConfig` to `CredentialVault`.
- #16: State-machine-safe `upsert_from_site_sync()` creates `PRE_SYNC` snapshots and never overwrites
  protected operator pipeline states (`AWAITING_OPERATOR_REVIEW`, `APPROVED_BY_OPERATOR`, etc.).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import Integer, cast
from sqlalchemy.orm import Session

from backend.config import (
    SNAPSHOT_CONFIRM_DELETE_DAYS,
    SNAPSHOT_RETENTION_DAYS,
    SNAPSHOT_WARN_1_DAYS,
    SNAPSHOT_WARN_2_DAYS,
)
from backend.database.models import (
    AuditLog,
    CvBackup,
    CvFieldMapping,
    CvRecord,
    ManualActionQueue,
    PolicyCard,
    PolicyCardVersion,
    ResumeSnapshot,
    SmsDeliveryLog,
    SystemConfig,
)
from backend.schemas.canonical import (
    LocalPipelineStatus,
    PROTECTED_PIPELINE_STATUSES,
    SnapshotLifecycleStatus,
)
from backend.security.credential_vault import CredentialVault

SENSITIVE_CONFIG_KEYS = {
    "openai_api_key",
    "ai_api_key",
    "sms_api_key",
    "faraz_sms_api_key",
    "admin_password",
    "jwt_token",
}


class SystemConfigRepo:
    @staticmethod
    def get_value(db: Session, key: str, default: Optional[str] = None) -> Optional[str]:
        if key in SENSITIVE_CONFIG_KEYS:
            secret = CredentialVault.get_secret(key)
            return secret if secret is not None else default
        cfg = db.query(SystemConfig).filter(SystemConfig.key == key).first()
        return cfg.value if cfg else default

    @staticmethod
    def set_value(db: Session, key: str, value: str) -> None:
        # Audit Bug #14: never persist sensitive keys in plaintext SQLite
        if key in SENSITIVE_CONFIG_KEYS:
            CredentialVault.save_secret(key, str(value))
            existing = db.query(SystemConfig).filter(SystemConfig.key == key).first()
            if existing:
                db.delete(existing)
                db.commit()
            return

        cfg = db.query(SystemConfig).filter(SystemConfig.key == key).first()
        if cfg:
            cfg.value = str(value)
            cfg.updated_at = datetime.utcnow()
        else:
            cfg = SystemConfig(key=key, value=str(value))
            db.add(cfg)
        db.commit()

    @staticmethod
    def get_all_dict(db: Session) -> Dict[str, str]:
        rows = db.query(SystemConfig).all()
        return {r.key: r.value for r in rows if r.key not in SENSITIVE_CONFIG_KEYS}

    @staticmethod
    def is_sandbox_mode(db: Session) -> bool:
        val = SystemConfigRepo.get_value(db, "sandbox_mode", "true")
        return str(val).strip().lower() == "true"

    @staticmethod
    def is_pilot_mode(db: Session) -> bool:
        val = SystemConfigRepo.get_value(db, "pilot_mode", "true")
        return str(val).strip().lower() == "true"

    @staticmethod
    def get_allowed_sandbox_ids(db: Session) -> List[str]:
        val = SystemConfigRepo.get_value(db, "allowed_test_cv_ids", "[]")
        try:
            parsed = json.loads(val or "[]")
            return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            return []

    @staticmethod
    def add_allowed_sandbox_id(db: Session, cv_id: str) -> List[str]:
        ids = set(SystemConfigRepo.get_allowed_sandbox_ids(db))
        ids.add(str(cv_id).strip())
        id_list = sorted(list(ids))
        SystemConfigRepo.set_value(db, "allowed_test_cv_ids", json.dumps(id_list))
        return id_list

    @staticmethod
    def is_dry_run(db: Session) -> bool:
        val = SystemConfigRepo.get_value(db, "write_dry_run", "true")
        return str(val).strip().lower() == "true"


class CvRecordRepo:
    @staticmethod
    def get(db: Session, cv_id: str) -> Optional[CvRecord]:
        return db.query(CvRecord).filter(CvRecord.cv_id == str(cv_id)).first()

    @staticmethod
    def upsert(db: Session, cv_id: str, source_url: str, **kwargs: Any) -> CvRecord:
        rec = CvRecordRepo.get(db, cv_id)
        # Keep local_pipeline_status and legacy pipeline_status synchronized
        if "local_pipeline_status" in kwargs and "pipeline_status" not in kwargs:
            kwargs["pipeline_status"] = kwargs["local_pipeline_status"]
        elif "pipeline_status" in kwargs and "local_pipeline_status" not in kwargs:
            kwargs["local_pipeline_status"] = kwargs["pipeline_status"]

        if not rec:
            rec = CvRecord(cv_id=str(cv_id), source_url=source_url, **kwargs)
            db.add(rec)
        else:
            for k, v in kwargs.items():
                if hasattr(rec, k):
                    setattr(rec, k, v)
            rec.updated_at = datetime.utcnow()
        db.commit()
        db.refresh(rec)
        return rec

    @staticmethod
    def upsert_from_site_sync(
        db: Session,
        cv_id: str,
        source_url: str,
        site_status: int,
        canonical_dict: Dict[str, Any],
        raw_bundle_dict: Dict[str, Any],
        applicant_name: Optional[str] = None,
        job_seeker_id: Optional[int] = None,
        has_personal_cv: bool = False,
        personal_pdf_path: Optional[str] = None,
        oiljob_pdf_path: Optional[str] = None,
        personal_filename: Optional[str] = None,
        file_path: Optional[str] = None,
        is_valid_pdf: bool = False,
        desired_pipeline_status: str = LocalPipelineStatus.SYNCED.value,
    ) -> CvRecord:
        """
        State-machine-safe sync upsert (Audit Bug #16 fix):
        1. Captures a `PRE_SYNC` snapshot if an existing record's raw site data changed.
        2. Never overwrites protected operator workflow states (`AWAITING_OPERATOR_REVIEW`,
           `APPROVED_BY_OPERATOR`, `WRITING_TO_SITE`, `COMPLETED`, `AI_PROCESSING`).
        3. Always preserves both primary and secondary occupations from canonical data.
        """
        cv_id_str = str(cv_id)
        now = datetime.utcnow()
        canonical_str = json.dumps(canonical_dict, ensure_ascii=False)
        raw_bundle_str = json.dumps(raw_bundle_dict, ensure_ascii=False)

        career = canonical_dict.get("career") or {}
        identity = canonical_dict.get("identity") or {}

        existing = CvRecordRepo.get(db, cv_id_str)
        if existing is None:
            rec = CvRecord(
                cv_id=cv_id_str,
                job_seeker_id=job_seeker_id,
                source_url=source_url,
                applicant_name=applicant_name,
                site_status=int(site_status),
                local_pipeline_status=desired_pipeline_status,
                pipeline_status=desired_pipeline_status,
                app_sub_status="queue_pending_ai",
                occupation_id=career.get("occupation_id"),
                occupation_title=career.get("occupation_title"),
                second_occupation_id=career.get("second_occupation_id"),
                second_occupation_title=career.get("second_occupation_title"),
                second_job_position_type_ref_id=career.get("second_job_position_type_ref_id"),
                is_oil_tag=bool(career.get("is_oil_tag", False)),
                profile_image_url=identity.get("profile_image_url"),
                has_personal_cv=has_personal_cv,
                personal_pdf_path=personal_pdf_path,
                oiljob_pdf_path=oiljob_pdf_path,
                personal_filename=personal_filename,
                file_path=file_path,
                file_extension=".pdf" if file_path else None,
                is_valid_pdf=is_valid_pdf,
                canonical_json=canonical_str,
                raw_site_bundle_json=raw_bundle_str,
                last_synced_at=now,
                discovered_at=now,
                updated_at=now,
            )
            db.add(rec)
            db.commit()
            db.refresh(rec)
            return rec

        # Snapshot prior site state if raw bundle changed
        if existing.raw_site_bundle_json and existing.raw_site_bundle_json != raw_bundle_str:
            SnapshotRepo.create_snapshot(
                db=db,
                cv_id=cv_id_str,
                snapshot_type="PRE_SYNC",
                raw_site_bundle_json=existing.raw_site_bundle_json,
                canonical_json=existing.canonical_json,
                commit=False,
            )

        # Always refresh live site metadata (including primary & secondary job titles)
        existing.site_status = int(site_status)
        existing.job_seeker_id = job_seeker_id or existing.job_seeker_id
        if career.get("occupation_id") is not None:
            existing.occupation_id = career.get("occupation_id")
        if career.get("occupation_title"):
            existing.occupation_title = career.get("occupation_title")
        if career.get("second_occupation_id") is not None:
            existing.second_occupation_id = career.get("second_occupation_id")
        if career.get("second_occupation_title") is not None:
            existing.second_occupation_title = career.get("second_occupation_title")
        if career.get("second_job_position_type_ref_id") is not None:
            existing.second_job_position_type_ref_id = career.get("second_job_position_type_ref_id")
        existing.last_synced_at = now
        existing.updated_at = now

        # Protect operator work if in a protected pipeline state
        if existing.local_pipeline_status in PROTECTED_PIPELINE_STATUSES:
            existing.raw_site_bundle_json = raw_bundle_str
            db.commit()
            db.refresh(existing)
            return existing

        # Safe to update all fields when not in protected state
        existing.source_url = source_url
        if applicant_name:
            existing.applicant_name = applicant_name
        existing.occupation_id = career.get("occupation_id")
        existing.occupation_title = career.get("occupation_title")
        existing.second_occupation_id = career.get("second_occupation_id")
        existing.second_occupation_title = career.get("second_occupation_title")
        existing.second_job_position_type_ref_id = career.get("second_job_position_type_ref_id")
        existing.is_oil_tag = bool(career.get("is_oil_tag", False))
        existing.profile_image_url = identity.get("profile_image_url")
        existing.has_personal_cv = has_personal_cv
        if personal_pdf_path:
            existing.personal_pdf_path = personal_pdf_path
        if oiljob_pdf_path:
            existing.oiljob_pdf_path = oiljob_pdf_path
        if personal_filename:
            existing.personal_filename = personal_filename
        if file_path:
            existing.file_path = file_path
            existing.file_extension = ".pdf"
        existing.is_valid_pdf = is_valid_pdf
        existing.canonical_json = canonical_str
        existing.raw_site_bundle_json = raw_bundle_str
        existing.local_pipeline_status = desired_pipeline_status
        existing.pipeline_status = desired_pipeline_status
        db.commit()
        db.refresh(existing)
        return existing

    @staticmethod
    def list_all(
        db: Session,
        limit: int = 100,
        offset: int = 0,
        site_status: Optional[int] = None,
        local_pipeline_status: Optional[str] = None,
    ) -> List[CvRecord]:
        q = db.query(CvRecord)
        if site_status is not None:
            q = q.filter(CvRecord.site_status == int(site_status))
        if local_pipeline_status:
            q = q.filter(CvRecord.local_pipeline_status == local_pipeline_status)
        # Exact site order: SortColumn='Id', SortDirection='desc' (numeric CV ID descending)
        return q.order_by(cast(CvRecord.cv_id, Integer).desc(), CvRecord.discovered_at.desc()).offset(offset).limit(limit).all()

    @staticmethod
    def update_status(
        db: Session,
        cv_id: str,
        status: str,
        error_message: Optional[str] = None,
        app_sub_status: Optional[str] = None,
        site_status: Optional[int] = None,
    ) -> None:
        rec = CvRecordRepo.get(db, cv_id)
        if not rec:
            return
        rec.local_pipeline_status = status
        rec.pipeline_status = status
        if app_sub_status is not None:
            rec.app_sub_status = app_sub_status
        if site_status is not None:
            rec.site_status = int(site_status)
        if error_message is not None:
            rec.error_message = error_message
            rec.last_error_message = error_message
        rec.updated_at = datetime.utcnow()
        db.commit()

    @staticmethod
    def mark_operator_approved(
        db: Session,
        cv_id: str,
        approved_payload: Dict[str, Any],
        biography_html: Optional[str] = None,
    ) -> Optional[CvRecord]:
        rec = CvRecordRepo.get(db, cv_id)
        if not rec:
            return None
        rec.operator_approved_payload_json = json.dumps(approved_payload, ensure_ascii=False)
        if biography_html is not None:
            rec.biography_draft_html = biography_html
        rec.operator_approved_at = datetime.utcnow()
        rec.local_pipeline_status = LocalPipelineStatus.APPROVED_BY_OPERATOR.value
        rec.pipeline_status = LocalPipelineStatus.APPROVED_BY_OPERATOR.value
        rec.updated_at = datetime.utcnow()
        db.commit()
        db.refresh(rec)
        return rec

    @staticmethod
    def recover_stuck_ai_processing(db: Session) -> int:
        """Recovers any records left stuck in `AI_PROCESSING` after an unexpected shutdown (Bug #3)."""
        stuck = (
            db.query(CvRecord)
            .filter(CvRecord.local_pipeline_status == LocalPipelineStatus.AI_PROCESSING.value)
            .all()
        )
        now = datetime.utcnow()
        for rec in stuck:
            rec.local_pipeline_status = LocalPipelineStatus.AI_QUEUED.value
            rec.pipeline_status = LocalPipelineStatus.AI_QUEUED.value
            rec.last_error_message = "بازیابی خودکار پس از توقف غیرمنتظره سرور در حین پردازش AI"
            rec.updated_at = now
        if stuck:
            db.commit()
        return len(stuck)


class CvBackupRepo:
    @staticmethod
    def create(
        db: Session,
        cv_id: str,
        dom_path: str,
        screenshot_path: str,
        form_state: Dict[str, Any],
        state_hash: str,
        backup_type: str = "PRE_ACTION_INITIAL",
    ) -> CvBackup:
        payload_str = json.dumps(form_state, ensure_ascii=False)
        if not state_hash:
            state_hash = hashlib.sha256(payload_str.encode("utf-8")).hexdigest()
        backup = CvBackup(
            cv_id=str(cv_id),
            backup_type=backup_type,
            dom_snapshot_path=dom_path or "",
            screenshot_path=screenshot_path or "",
            form_state_json=payload_str,
            state_sha256_hash=state_hash,
            is_verified=True,
            created_at=datetime.utcnow(),
        )
        db.add(backup)
        db.commit()
        db.refresh(backup)
        return backup

    @staticmethod
    def get_latest(db: Session, cv_id: str) -> Optional[CvBackup]:
        return (
            db.query(CvBackup)
            .filter(CvBackup.cv_id == str(cv_id))
            .order_by(CvBackup.backup_id.desc())
            .first()
        )

    @staticmethod
    def has_verified_backup(db: Session, cv_id: str) -> bool:
        backup = CvBackupRepo.get_latest(db, cv_id)
        if backup is not None and backup.is_verified is True:
            return True
        snap = SnapshotRepo.get_latest_golden(db, cv_id)
        return snap is not None


class SnapshotRepo:
    @staticmethod
    def create_snapshot(
        db: Session,
        cv_id: str,
        snapshot_type: str,
        raw_site_bundle_json: Optional[str] = None,
        canonical_json: Optional[str] = None,
        applied_payloads_json: Optional[str] = None,
        archived_photo_url: Optional[str] = None,
        archived_photo_path: Optional[str] = None,
        photo_removal_reason: Optional[str] = None,
        applied_to_site_at: Optional[datetime] = None,
        retention_days: int = SNAPSHOT_RETENTION_DAYS,
        commit: bool = True,
    ) -> ResumeSnapshot:
        now = datetime.utcnow()
        base_time = applied_to_site_at or now
        expires_at = base_time + timedelta(days=int(retention_days))
        snap = ResumeSnapshot(
            cv_id=str(cv_id),
            snapshot_type=snapshot_type,
            raw_site_bundle_json=raw_site_bundle_json,
            canonical_json=canonical_json,
            applied_payloads_json=applied_payloads_json,
            archived_photo_url=archived_photo_url,
            archived_photo_path=archived_photo_path,
            photo_removal_reason=photo_removal_reason,
            lifecycle_status=SnapshotLifecycleStatus.ACTIVE_BACKUP.value,
            applied_to_site_at=applied_to_site_at,
            expires_at=expires_at,
            user_decision="PENDING",
            created_at=now,
        )
        db.add(snap)
        if commit:
            db.commit()
            db.refresh(snap)
        return snap

    @staticmethod
    def get_by_id(db: Session, snapshot_id: int) -> Optional[ResumeSnapshot]:
        return db.query(ResumeSnapshot).filter(ResumeSnapshot.id == int(snapshot_id)).first()

    @staticmethod
    def get_latest_golden(db: Session, cv_id: str) -> Optional[ResumeSnapshot]:
        return (
            db.query(ResumeSnapshot)
            .filter(
                ResumeSnapshot.cv_id == str(cv_id),
                ResumeSnapshot.snapshot_type == "GOLDEN_PRE_WRITE",
            )
            .order_by(ResumeSnapshot.id.desc())
            .first()
        )

    @staticmethod
    def list_by_cv(db: Session, cv_id: str) -> List[ResumeSnapshot]:
        return (
            db.query(ResumeSnapshot)
            .filter(ResumeSnapshot.cv_id == str(cv_id))
            .order_by(ResumeSnapshot.id.desc())
            .all()
        )

    @staticmethod
    def mark_user_confirmed(db: Session, snapshot_id: int, note: str = "") -> Optional[ResumeSnapshot]:
        snap = SnapshotRepo.get_by_id(db, snapshot_id)
        if not snap:
            return None
        now = datetime.utcnow()
        snap.user_decision = "CONFIRMED"
        snap.user_decision_note = note or None
        snap.user_confirmed_at = now
        snap.scheduled_purge_at = now + timedelta(days=int(SNAPSHOT_CONFIRM_DELETE_DAYS))
        snap.lifecycle_status = SnapshotLifecycleStatus.USER_CONFIRMED_PENDING_DELETE.value
        db.commit()
        db.refresh(snap)
        return snap

    @staticmethod
    def mark_user_rejected(
        db: Session,
        snapshot_id: int,
        note: str = "",
        export_path: Optional[str] = None,
    ) -> Optional[ResumeSnapshot]:
        snap = SnapshotRepo.get_by_id(db, snapshot_id)
        if not snap:
            return None
        snap.user_decision = "REJECTED"
        snap.user_decision_note = note or None
        snap.lifecycle_status = SnapshotLifecycleStatus.USER_REJECTED_ROLLED_BACK.value
        if export_path:
            snap.review_queue_export_path = export_path
        db.commit()
        db.refresh(snap)
        return snap

    @staticmethod
    def get_due_for_warn_14d(db: Session, now: Optional[datetime] = None) -> List[ResumeSnapshot]:
        ref = now or datetime.utcnow()
        threshold = ref + timedelta(days=int(SNAPSHOT_WARN_1_DAYS))
        return (
            db.query(ResumeSnapshot)
            .filter(
                ResumeSnapshot.snapshot_type == "GOLDEN_PRE_WRITE",
                ResumeSnapshot.lifecycle_status == SnapshotLifecycleStatus.ACTIVE_BACKUP.value,
                ResumeSnapshot.user_decision == "PENDING",
                ResumeSnapshot.warn_14d_sent_at.is_(None),
                ResumeSnapshot.expires_at.isnot(None),
                ResumeSnapshot.expires_at <= threshold,
            )
            .all()
        )

    @staticmethod
    def get_due_for_warn_7d(db: Session, now: Optional[datetime] = None) -> List[ResumeSnapshot]:
        ref = now or datetime.utcnow()
        threshold = ref + timedelta(days=int(SNAPSHOT_WARN_2_DAYS))
        return (
            db.query(ResumeSnapshot)
            .filter(
                ResumeSnapshot.snapshot_type == "GOLDEN_PRE_WRITE",
                ResumeSnapshot.lifecycle_status == SnapshotLifecycleStatus.ACTIVE_BACKUP.value,
                ResumeSnapshot.user_decision == "PENDING",
                ResumeSnapshot.warn_7d_sent_at.is_(None),
                ResumeSnapshot.expires_at.isnot(None),
                ResumeSnapshot.expires_at <= threshold,
            )
            .all()
        )

    @staticmethod
    def get_due_for_purge(db: Session, now: Optional[datetime] = None) -> List[ResumeSnapshot]:
        ref = now or datetime.utcnow()
        return (
            db.query(ResumeSnapshot)
            .filter(
                ResumeSnapshot.lifecycle_status == SnapshotLifecycleStatus.USER_CONFIRMED_PENDING_DELETE.value,
                ResumeSnapshot.scheduled_purge_at.isnot(None),
                ResumeSnapshot.scheduled_purge_at <= ref,
            )
            .all()
        )

    @staticmethod
    def get_due_for_finalize(db: Session, now: Optional[datetime] = None) -> List[ResumeSnapshot]:
        ref = now or datetime.utcnow()
        return (
            db.query(ResumeSnapshot)
            .filter(
                ResumeSnapshot.lifecycle_status == SnapshotLifecycleStatus.ACTIVE_BACKUP.value,
                ResumeSnapshot.expires_at.isnot(None),
                ResumeSnapshot.expires_at <= ref,
            )
            .all()
        )

    @staticmethod
    def purge_heavy_body(db: Session, snapshot_id: int, final_status: str) -> None:
        snap = SnapshotRepo.get_by_id(db, snapshot_id)
        if not snap:
            return
        snap.raw_site_bundle_json = None
        snap.canonical_json = None
        snap.lifecycle_status = final_status
        db.commit()


class SmsLogRepo:
    @staticmethod
    def create_log(
        db: Session,
        scenario: str,
        mobile: str,
        is_dry_run: bool,
        request_payload: Dict[str, Any],
        status: str,
        cv_id: Optional[str] = None,
        nudge_day: Optional[int] = None,
        http_status: Optional[int] = None,
        raw_response_json: Optional[str] = None,
        extracted_tracking_id: Optional[str] = None,
        error_message: Optional[str] = None,
    ) -> SmsDeliveryLog:
        entry = SmsDeliveryLog(
            cv_id=str(cv_id) if cv_id else None,
            scenario=scenario,
            nudge_day=nudge_day,
            mobile=mobile,
            is_dry_run=is_dry_run,
            request_payload_json=json.dumps(request_payload, ensure_ascii=False),
            http_status=http_status,
            raw_response_json=raw_response_json,
            extracted_tracking_id=extracted_tracking_id,
            status=status,
            error_message=error_message,
            created_at=datetime.utcnow(),
        )
        db.add(entry)
        db.commit()
        db.refresh(entry)
        return entry

    @staticmethod
    def list_recent(db: Session, limit: int = 50) -> List[SmsDeliveryLog]:
        return db.query(SmsDeliveryLog).order_by(SmsDeliveryLog.id.desc()).limit(limit).all()

    @staticmethod
    def list_by_cv(db: Session, cv_id: str) -> List[SmsDeliveryLog]:
        return (
            db.query(SmsDeliveryLog)
            .filter(SmsDeliveryLog.cv_id == str(cv_id))
            .order_by(SmsDeliveryLog.id.desc())
            .all()
        )


class PolicyCardRepo:
    @staticmethod
    def get_by_id(db: Session, rule_id: str) -> Optional[PolicyCard]:
        return db.query(PolicyCard).filter(PolicyCard.rule_id == rule_id).first()

    @staticmethod
    def list_all(db: Session, include_deprecated: bool = False) -> List[PolicyCard]:
        q = db.query(PolicyCard)
        if not include_deprecated:
            q = q.filter(PolicyCard.status == "active")
        return q.order_by(PolicyCard.scope.desc(), PolicyCard.rule_id.asc()).all()

    @staticmethod
    def upsert_card(
        db: Session,
        rule_id: str,
        scope: str,
        title: str,
        triggers: List[str],
        rule_text: str,
        examples: List[str],
        status: str = "active",
        updated_by: str = "operator",
        operation: Optional[str] = None,
    ) -> PolicyCard:
        existing = PolicyCardRepo.get_by_id(db, rule_id)
        now = datetime.utcnow()
        triggers_str = json.dumps(triggers, ensure_ascii=False)
        examples_str = json.dumps(examples, ensure_ascii=False)

        if existing is None:
            card = PolicyCard(
                rule_id=rule_id,
                scope=scope,
                title=title,
                triggers_json=triggers_str,
                rule_text=rule_text,
                examples_json=examples_str,
                status=status,
                version=1,
                updated_by=updated_by,
                updated_at=now,
            )
            db.add(card)
            op = operation or "CREATE"
            ver_num = 1
        else:
            existing.scope = scope
            existing.title = title
            existing.triggers_json = triggers_str
            existing.rule_text = rule_text
            existing.examples_json = examples_str
            existing.status = status
            existing.version = int(existing.version or 1) + 1
            existing.updated_by = updated_by
            existing.updated_at = now
            card = existing
            op = operation or ("DELETE" if status == "deprecated" else "UPDATE")
            ver_num = existing.version

        snapshot = {
            "rule_id": rule_id,
            "scope": scope,
            "title": title,
            "triggers": triggers,
            "rule_text": rule_text,
            "examples": examples,
            "status": status,
            "version": ver_num,
            "updated_by": updated_by,
            "updated_at": now.isoformat(),
        }
        db.add(
            PolicyCardVersion(
                rule_id=rule_id,
                version=ver_num,
                operation=op,
                snapshot_json=json.dumps(snapshot, ensure_ascii=False),
                updated_by=updated_by,
                created_at=now,
            )
        )
        db.commit()
        db.refresh(card)
        return card

    @staticmethod
    def list_versions(db: Session, rule_id: str) -> List[PolicyCardVersion]:
        return (
            db.query(PolicyCardVersion)
            .filter(PolicyCardVersion.rule_id == rule_id)
            .order_by(PolicyCardVersion.version.desc())
            .all()
        )


class ManualActionRepo:
    @staticmethod
    def enqueue_action(
        db: Session,
        cv_id: str,
        action_type: str,
        reason_fa: str,
        current_value: Optional[str] = None,
        recommended_value: Optional[str] = None,
        policy_id: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> ManualActionQueue:
        # Avoid duplicate pending entries of same type for same CV
        existing = (
            db.query(ManualActionQueue)
            .filter(
                ManualActionQueue.cv_id == str(cv_id),
                ManualActionQueue.action_type == action_type,
                ManualActionQueue.status == "PENDING",
            )
            .first()
        )
        if existing:
            existing.current_value = current_value
            existing.recommended_value = recommended_value
            existing.reason_fa = reason_fa
            existing.policy_id = policy_id
            existing.payload_json = json.dumps(payload, ensure_ascii=False) if payload else None
            db.commit()
            db.refresh(existing)
            return existing

        item = ManualActionQueue(
            cv_id=str(cv_id),
            action_type=action_type,
            status="PENDING",
            current_value=current_value,
            recommended_value=recommended_value,
            reason_fa=reason_fa,
            policy_id=policy_id,
            payload_json=json.dumps(payload, ensure_ascii=False) if payload else None,
            created_at=datetime.utcnow(),
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        return item

    @staticmethod
    def list_pending(db: Session, limit: int = 100) -> List[ManualActionQueue]:
        return (
            db.query(ManualActionQueue)
            .filter(ManualActionQueue.status == "PENDING")
            .order_by(ManualActionQueue.created_at.desc())
            .limit(limit)
            .all()
        )

    @staticmethod
    def list_by_cv(db: Session, cv_id: str) -> List[ManualActionQueue]:
        return (
            db.query(ManualActionQueue)
            .filter(ManualActionQueue.cv_id == str(cv_id))
            .order_by(ManualActionQueue.created_at.desc())
            .all()
        )

    @staticmethod
    def resolve_action(
        db: Session,
        action_id: int,
        status: str = "COMPLETED",
        resolved_by: str = "operator",
    ) -> Optional[ManualActionQueue]:
        item = db.query(ManualActionQueue).filter(ManualActionQueue.id == int(action_id)).first()
        if not item:
            return None
        item.status = status
        item.resolved_by = resolved_by
        item.resolved_at = datetime.utcnow()
        db.commit()
        db.refresh(item)
        return item


class CvFieldMappingRepo:
    @staticmethod
    def save_mappings(db: Session, cv_id: str, mappings: List[Dict[str, Any]]) -> None:
        for m in mappings:
            existing = (
                db.query(CvFieldMapping)
                .filter(
                    CvFieldMapping.cv_id == str(cv_id),
                    CvFieldMapping.field_key == m["field_key"],
                )
                .first()
            )
            if existing:
                for k, v in m.items():
                    if hasattr(existing, k):
                        setattr(existing, k, v)
                existing.updated_at = datetime.utcnow()
            else:
                mapping = CvFieldMapping(cv_id=str(cv_id), **m)
                db.add(mapping)
        db.commit()

    @staticmethod
    def get_by_cv_id(db: Session, cv_id: str) -> List[CvFieldMapping]:
        return db.query(CvFieldMapping).filter(CvFieldMapping.cv_id == str(cv_id)).all()


class AuditLogRepo:
    @staticmethod
    def log(
        db: Session,
        action_type: str,
        status: str,
        cv_id: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> AuditLog:
        enriched_details = dict(details) if isinstance(details, dict) else ({} if details is None else {"raw": details})
        if "operator" not in enriched_details:
            try:
                from backend.security.credential_vault import CredentialVault
                op_name = CredentialVault.get_secret("operator_display_name") or CredentialVault.get_secret("last_username")
                if op_name:
                    enriched_details["operator"] = op_name
            except Exception:
                pass
        item = AuditLog(
            cv_id=str(cv_id) if cv_id else None,
            action_type=action_type,
            status=status,
            details_json=json.dumps(enriched_details, ensure_ascii=False) if enriched_details else None,
            created_at=datetime.utcnow(),
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        return item
