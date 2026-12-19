"""
90-Day Snapshot Retention & 45-Day Empty Profile TTL Lifecycle Worker (Production 1 — v2.1).

Runs periodically in the background (and exposes `run_once()` for manual triggers/tests):
1. **90-Day Snapshot Retention (`pre_edit_snapshot`, Retention = 90 days):**
   - Sends Day-76 (14 days before expiry) and Day-83 (7 days before expiry) SMS reminders via Faraz SMS v1 (`SMS_DRY_RUN=true` default).
   - Purges heavy JSON bodies & archived photos after Day 90 (`EXPIRED_PURGED`) or 7 days after user confirmation (`CONFIRMED_PURGED`).
2. **45-Day Empty/Incomplete Profile TTL (`EMPTY_PROFILE_TTL_DAYS=45`, VIP-Safe):**
   - Scans resumes in `SiteResumeStatus.AWAITING_USER_ANSWER` (`30`) with `awaiting_user_since` set.
   - Dispatches the 3-part offshore defect SMS on days **0, 7, 21, and 38** (tracked in `nudge_days_sent_json` to prevent duplicates).
   - After Day 45, transitions the resume to `20 / auto_expired_45d` via `CvWriter.change_status_on_site` (respecting `WRITE_DRY_RUN`).
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from backend.config import (
    EMPTY_PROFILE_NUDGE_DAYS,
    EMPTY_PROFILE_TTL_DAYS,
    FARAZ_SMS_PATTERN_WARN_14D,
    FARAZ_SMS_PATTERN_WARN_7D,
)
from backend.database.db import SessionLocal
from backend.database.models import CvRecord
from backend.database.repository import (
    AuditLogRepo,
    CvRecordRepo,
    SmsLogRepo,
    SnapshotRepo,
    SystemConfigRepo,
)
from backend.notifications.faraz_sms_client import FarazSmsClient
from backend.rpa.writer import CvWriter
from backend.schemas.canonical import AppSubStatus, SiteResumeStatus
from backend.security.system_logger import SystemLogger


def _as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _extract_mobile_from_record(record: CvRecord) -> Optional[str]:
    if record.canonical_json:
        try:
            data = json.loads(record.canonical_json)
            mobile = (data.get("contact") or {}).get("mobile")
            if mobile:
                return str(mobile)
        except Exception:
            pass
    if record.raw_site_bundle_json:
        try:
            raw = json.loads(record.raw_site_bundle_json)
            if raw.get("mobile"):
                return str(raw["mobile"])
        except Exception:
            pass
    return None


class SnapshotLifecycleWorker:
    """Periodic worker enforcing 90-day snapshot retention & 45-day VIP-Safe offshore SMS nudges."""

    _instance: Optional["SnapshotLifecycleWorker"] = None
    _lock = threading.Lock()

    def __init__(self, interval_seconds: int = 3600):
        self.interval_seconds = max(60, int(interval_seconds))
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._last_run_at: Optional[datetime] = None
        self._last_summary: Dict[str, Any] = {}

    @classmethod
    def get_instance(cls) -> "SnapshotLifecycleWorker":
        with cls._lock:
            if cls._instance is None:
                cls._instance = SnapshotLifecycleWorker()
            return cls._instance

    def start(self) -> None:
        if not self._running:
            self._running = True
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()
            SystemLogger.info(
                "ورکر چرخه عمر اسنپ‌شات ۹۰ روزه و تایمر ۴۵ روزه پیامک اقماری فعال شد.",
                module="LIFECYCLE",
            )

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=5)

    def get_status(self) -> Dict[str, Any]:
        return {
            "is_running": self._running,
            "interval_seconds": self.interval_seconds,
            "last_run_at": self._last_run_at.isoformat() if self._last_run_at else None,
            "last_summary": self._last_summary,
        }

    def run_once(self, now: Optional[datetime] = None) -> Dict[str, Any]:
        """Executes one full cycle of 90-day snapshot maintenance & 45-day TTL nudges."""
        current_now = _as_utc(now) or datetime.now(timezone.utc)
        sms_client = FarazSmsClient()
        db = SessionLocal()

        summary: Dict[str, Any] = {
            "ran_at": current_now.isoformat(),
            "warn_14d_sent": 0,
            "warn_7d_sent": 0,
            "snapshots_purged": 0,
            "offshore_nudges_sent": 0,
            "auto_expired_45d": 0,
        }

        try:
            # --------------------------------------------------------------
            # Part A: 90-Day Snapshot Retention Lifecycle
            # --------------------------------------------------------------
            for snap in SnapshotRepo.get_due_for_warn_14d(db, now=current_now):
                rec = CvRecordRepo.get(db, snap.cv_id)
                mobile = _extract_mobile_from_record(rec) if rec else None
                if mobile:
                    msg = (
                        f"{(rec.applicant_name or 'کارجوی گرامی') if rec else 'کارجوی گرامی'}، "
                        "۱۴ روز تا حذف خودکار نسخه پشتیبان (اسنپ‌شات ۹۰ روزه) رزومه شما در ایران اویل جاب باقی مانده است."
                    )
                    res = (
                        sms_client.send_pattern_sms(mobile, FARAZ_SMS_PATTERN_WARN_14D, {"name": rec.applicant_name or "کارجو"})
                        if FARAZ_SMS_PATTERN_WARN_14D
                        else sms_client.send_simple_sms(mobile, msg)
                    )
                    SmsLogRepo.create_log(
                        db,
                        scenario="snapshot_warn_14d",
                        mobile=res.recipient or mobile,
                        is_dry_run=res.dry_run,
                        request_payload={"snapshot_id": snap.id, "cv_id": snap.cv_id},
                        status="DRY_RUN" if res.dry_run else ("SENT" if res.success else "FAILED"),
                        cv_id=snap.cv_id,
                        http_status=res.http_status,
                        raw_response_json=res.raw_response_json,
                        extracted_tracking_id=res.request_id,
                        error_message=res.error_message,
                    )
                snap.warn_14d_sent_at = current_now
                summary["warn_14d_sent"] += 1
            db.commit()

            for snap in SnapshotRepo.get_due_for_warn_7d(db, now=current_now):
                rec = CvRecordRepo.get(db, snap.cv_id)
                mobile = _extract_mobile_from_record(rec) if rec else None
                if mobile:
                    msg = (
                        f"{(rec.applicant_name or 'کارجوی گرامی') if rec else 'کارجوی گرامی'}، "
                        "۷ روز تا حذف خودکار نسخه پشتیبان (اسنپ‌شات ۹۰ روزه) رزومه شما باقی مانده است."
                    )
                    res = (
                        sms_client.send_pattern_sms(mobile, FARAZ_SMS_PATTERN_WARN_7D, {"name": rec.applicant_name or "کارجو"})
                        if FARAZ_SMS_PATTERN_WARN_7D
                        else sms_client.send_simple_sms(mobile, msg)
                    )
                    SmsLogRepo.create_log(
                        db,
                        scenario="snapshot_warn_7d",
                        mobile=res.recipient or mobile,
                        is_dry_run=res.dry_run,
                        request_payload={"snapshot_id": snap.id, "cv_id": snap.cv_id},
                        status="DRY_RUN" if res.dry_run else ("SENT" if res.success else "FAILED"),
                        cv_id=snap.cv_id,
                        http_status=res.http_status,
                        raw_response_json=res.raw_response_json,
                        extracted_tracking_id=res.request_id,
                        error_message=res.error_message,
                    )
                snap.warn_7d_sent_at = current_now
                summary["warn_7d_sent"] += 1
            db.commit()

            # Purge expired 90-day snapshots & confirmed-delete snapshots
            purge_targets = [
                (snap, "CONFIRMED_PURGED") for snap in SnapshotRepo.get_due_for_purge(db, now=current_now)
            ] + [
                (snap, "EXPIRED_PURGED") for snap in SnapshotRepo.get_due_for_finalize(db, now=current_now)
            ]
            seen_ids = set()
            for snap, final_state in purge_targets:
                if snap.id in seen_ids:
                    continue
                seen_ids.add(snap.id)
                if snap.archived_photo_path and os.path.exists(snap.archived_photo_path):
                    try:
                        os.remove(snap.archived_photo_path)
                    except OSError:
                        pass
                SnapshotRepo.purge_heavy_body(db, snap.id, final_status=final_state)
                AuditLogRepo.log(
                    db,
                    action_type="SNAPSHOT_PURGED",
                    status="SUCCESS",
                    cv_id=snap.cv_id,
                    details={"snapshot_id": snap.id, "final_status": final_state},
                )
                summary["snapshots_purged"] += 1

            # --------------------------------------------------------------
            # Part B: 45-Day Empty/Incomplete Profile TTL & Offshore Nudges
            # --------------------------------------------------------------
            awaiting_records: List[CvRecord] = (
                db.query(CvRecord)
                .filter(
                    CvRecord.site_status == int(SiteResumeStatus.AWAITING_USER_ANSWER),
                    CvRecord.awaiting_user_since.isnot(None),
                )
                .all()
            )
            is_dry_run = SystemConfigRepo.is_dry_run(db)

            for rec in awaiting_records:
                since = _as_utc(rec.awaiting_user_since)
                if not since:
                    continue
                elapsed_days = (current_now - since).days

                # Auto-expire after Day 45 -> 20 / auto_expired_45d
                if elapsed_days >= EMPTY_PROFILE_TTL_DAYS:
                    CvWriter.change_status_on_site(
                        cv_id=rec.cv_id,
                        status_code=int(SiteResumeStatus.ADMIN_REJECTED),
                        dry_run=is_dry_run,
                    )
                    CvRecordRepo.update_status(
                        db,
                        rec.cv_id,
                        status=rec.local_pipeline_status or "READY_FOR_REVIEW",
                        app_sub_status=AppSubStatus.AUTO_EXPIRED_45D.value,
                        site_status=int(SiteResumeStatus.ADMIN_REJECTED),
                    )
                    AuditLogRepo.log(
                        db,
                        action_type="AUTO_EXPIRED_45D",
                        status="SUCCESS",
                        cv_id=rec.cv_id,
                        details={"elapsed_days": elapsed_days, "dry_run": is_dry_run},
                    )
                    summary["auto_expired_45d"] += 1
                    continue

                # Check scheduled nudge days [0, 7, 21, 38]
                try:
                    sent_days = json.loads(rec.nudge_days_sent_json or "[]")
                    if not isinstance(sent_days, list):
                        sent_days = []
                except Exception:
                    sent_days = []

                due_days = [d for d in EMPTY_PROFILE_NUDGE_DAYS if d <= elapsed_days and d not in sent_days]
                if not due_days:
                    continue

                target_day = max(due_days)
                mobile = _extract_mobile_from_record(rec)
                if not mobile:
                    continue

                try:
                    missing_sections = json.loads(rec.missing_sections_json or "[]")
                    if not isinstance(missing_sections, list):
                        missing_sections = []
                except Exception:
                    missing_sections = []

                res = sms_client.send_offshore_defect_nudge(
                    recipient_mobile=mobile,
                    candidate_name=rec.applicant_name,
                    missing_sections=missing_sections,
                    nudge_day=target_day,
                )
                SmsLogRepo.create_log(
                    db,
                    scenario="offshore_defect_nudge",
                    mobile=res.recipient or mobile,
                    is_dry_run=res.dry_run,
                    request_payload={
                        "cv_id": rec.cv_id,
                        "nudge_day": target_day,
                        "missing_sections": missing_sections,
                    },
                    status="DRY_RUN" if res.dry_run else ("SENT" if res.success else "FAILED"),
                    cv_id=rec.cv_id,
                    nudge_day=target_day,
                    http_status=res.http_status,
                    raw_response_json=res.raw_response_json,
                    extracted_tracking_id=res.request_id,
                    error_message=res.error_message,
                )
                sent_days.append(target_day)
                rec.nudge_days_sent_json = json.dumps(sorted(set(sent_days)))
                db.commit()
                summary["offshore_nudges_sent"] += 1

            self._last_run_at = current_now
            self._last_summary = summary
            return summary
        except Exception as exc:
            SystemLogger.error(f"خطا در اجرای چرخه عمر اسنپ‌شات/پیامک: {exc}", module="LIFECYCLE", exc=exc)
            raise
        finally:
            db.close()

    def _loop(self) -> None:
        while self._running:
            try:
                self.run_once()
            except Exception:
                pass
            for _ in range(self.interval_seconds):
                if not self._running:
                    break
                time.sleep(1)
