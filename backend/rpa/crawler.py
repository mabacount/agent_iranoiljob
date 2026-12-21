"""
Live Resume Crawler & 6-Endpoint Synchronizer for IranOilJob CV Copilot v2.1 (Production 1).

Fixes Audit Bugs:
- #4: Uses official 6-value `SiteResumeStatus` enum (60, 30, 40, 50, 10, 20).
- #16: Uses `CvRecordRepo.upsert_from_site_sync()` to capture `PRE_SYNC` snapshots and
       protect operator review/approval states from re-crawl overwrites.
- #20: Fetches complete 6-endpoint bundle (`GetById`, `EducationalRecord`, `StatusLog`,
       `JobSeekerSkill`, `contactAccount`, `CourseDocument`) for every resume.
- Preserves `secondOccupationId`, `secondOccupationTitle`, and `secondJobPositionTypeRefId`.
"""

from __future__ import annotations

import os
import threading
import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional
import fitz  # PyMuPDF

if TYPE_CHECKING:
    from playwright.sync_api import Page

from backend.config import BASE_URL, LIVE_SYNC_ON_STARTUP, PDFS_DIR
from backend.database.db import SessionLocal
from backend.database.repository import (
    AuditLogRepo,
    CvBackupRepo,
    CvFieldMappingRepo,
    CvRecordRepo,
)
from backend.rpa.api_client import IranOilJobApiClient
from backend.rpa.cv_parser import build_canonical_resume, parse_candidate_fields
from backend.schemas.canonical import (
    LocalPipelineStatus,
    PROTECTED_PIPELINE_STATUSES,
    SITE_STATUS_LABELS_FA,
    SiteResumeStatus,
)
from backend.security.system_logger import SystemLogger


class CvCrawler:
    """Fetches live resumes, 6-endpoint canonical bundles, and PDFs from iranoiljob.com."""

    @staticmethod
    def get_auth_token() -> str:
        return IranOilJobApiClient().get_auth_token()

    @staticmethod
    def get_portal_statistics() -> Dict[str, Any]:
        client = IranOilJobApiClient()
        try:
            data = client.list_resumes(page=1, page_size=1)
            return data.get("statusStatistics") or {}
        except Exception as exc:
            SystemLogger.warning(f"عدم موفقیت در دریافت آمار زنده پرتال: {exc}", module="CRAWLER")
            return {}

    @staticmethod
    def sync_on_startup(limit: int = 30) -> Dict[str, Any]:
        """Executes live site sync on app startup when `LIVE_SYNC_ON_STARTUP=true`."""
        if not LIVE_SYNC_ON_STARTUP:
            return {"success": True, "skipped": True, "message": "LIVE_SYNC_ON_STARTUP غیرفعال است."}
        try:
            return CvCrawler.sync_unreviewed_resumes(limit=limit, status_filter="AUTO")
        except Exception as exc:
            SystemLogger.warning(f"همگام‌سازی زنده اولیه ناموفق بود: {exc}", module="CRAWLER")
            return {"success": False, "error": str(exc)}

    @staticmethod
    def sync_unreviewed_resumes(
        limit: int = 50,
        status_filter: str = "AUTO",
        on_item_synced: Optional[Callable[[str, int, int, str, int], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        """
        Synchronizes resumes from iranoiljob.com using official 6 status codes:
        - "AUTO": Tries `60` (بررسی نشده) first; if empty, falls back to latest overall (`ALL`).
        - "60": بررسی نشده (NotReviewed)
        - "30": در انتظار پاسخ کاربر (AwaitingUserAnswer)
        - "40": در انتظار تایید (AwaitingConfirmation)
        - "50": در انتظار تایید نهایی (AwaitingFinalConfirmation)
        - "10": تایید شده (AdminApproved)
        - "20": رد شده (AdminRejected)
        - "ALL": جدیدترین رزومه‌های پرتال صرف‌نظر از وضعیت
        """
        client = IranOilJobApiClient()
        actual_status = status_filter
        items: List[Dict[str, Any]] = []
        total_on_site = 0

        if status_filter == "AUTO":
            data_60 = client.list_resumes(page=1, page_size=limit, status=SiteResumeStatus.NOT_REVIEWED)
            items_60 = (data_60.get("data") or {}).get("result") or []
            total_60 = (data_60.get("data") or {}).get("totalCount", 0)
            if items_60:
                items = items_60
                total_on_site = total_60
                actual_status = str(int(SiteResumeStatus.NOT_REVIEWED))
            else:
                SystemLogger.info(
                    "رزومه بررسی‌نشده (کد ۶۰) وجود ندارد؛ دریافت جدیدترین رزومه‌های ثبت‌شده پرتال...",
                    module="CRAWLER",
                )
                data_latest = client.list_resumes(page=1, page_size=limit, status=None)
                items = (data_latest.get("data") or {}).get("result") or []
                total_on_site = (data_latest.get("data") or {}).get("totalCount", 0)
                actual_status = "LATEST_ALL"
        elif status_filter == "ALL":
            data_all = client.list_resumes(page=1, page_size=limit, status=None)
            items = (data_all.get("data") or {}).get("result") or []
            total_on_site = (data_all.get("data") or {}).get("totalCount", 0)
            actual_status = "ALL"
        else:
            code_int = int(status_filter)
            data_s = client.list_resumes(page=1, page_size=limit, status=code_int)
            items = (data_s.get("data") or {}).get("result") or []
            total_on_site = (data_s.get("data") or {}).get("totalCount", 0)
            actual_status = str(code_int)

        if not items:
            status_label_empty = (
                SITE_STATUS_LABELS_FA.get(int(actual_status), f"کد {actual_status}")
                if str(actual_status).isdigit()
                else str(actual_status)
            )
            return {
                "success": True,
                "indexed_count": 0,
                "synced_count": 0,
                "synced_ids": [],
                "new_count": 0,
                "total_on_site": int(total_on_site or 0),
                "status_used": str(actual_status),
                "message": f"در حال حاضر رزومه‌ای در بخش «{status_label_empty}» روی سایت وجود ندارد.",
            }

        os.makedirs(PDFS_DIR, exist_ok=True)
        db = SessionLocal()
        indexed_count = 0
        new_count = 0
        synced_ids: List[str] = []

        total_batch = len(items)
        try:
            for item in items:
                if cancel_event is not None and cancel_event.is_set():
                    SystemLogger.info("دریافت قبلی از پرتال به درخواست کاربر لغو شد.", module="CRAWLER")
                    break
                cv_id = str(item["id"])
                synced_ids.append(cv_id)
                existing = CvRecordRepo.get(db, cv_id)
                if not existing:
                    new_count += 1

                # Fetch full 6-endpoint bundle (Audit Bug #20 fix)
                try:
                    bundle = client.fetch_full_resume_bundle(cv_id)
                except Exception as exc:
                    SystemLogger.warning(f"خطا در دریافت باندل کامل رزومه {cv_id}: {exc}", module="CRAWLER")
                    bundle = {"resume_get_by_id": item}

                canonical = build_canonical_resume(bundle)
                parsed_ui = parse_candidate_fields(bundle)

                applicant_name = canonical.identity.full_name or f"کارجو #{cv_id}"
                if canonical.career.occupation_title:
                    applicant_name = f"{applicant_name} ({canonical.career.occupation_title})"

                # Download personal attachment & system report
                has_personal_cv = len(canonical.attachments) > 0
                personal_pdf_path: Optional[str] = None
                personal_filename: Optional[str] = None
                oiljob_pdf_path: Optional[str] = None

                if has_personal_cv:
                    att = canonical.attachments[0]
                    personal_filename = att.original_file_name or "personal_cv.pdf"
                    if att.id is not None:
                        try:
                            raw_bytes = client.download_attachment(att.id, resume_id=cv_id)
                            if raw_bytes and len(raw_bytes) > 200:
                                ext = os.path.splitext(personal_filename)[1].lower() or ".pdf"
                                p_path = PDFS_DIR / f"{cv_id}_personal{ext}"
                                p_path.write_bytes(raw_bytes)
                                personal_pdf_path = str(p_path)
                        except Exception as exc:
                            SystemLogger.warning(f"خطا در دانلود پیوست رزومه {cv_id}: {exc}", module="CRAWLER")

                try:
                    rep_bytes = client.download_system_report(cv_id)
                    if rep_bytes and len(rep_bytes) > 500:
                        o_path = PDFS_DIR / f"{cv_id}_oiljob.pdf"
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

                desired_pipeline_status = (
                    LocalPipelineStatus.AI_QUEUED.value
                    if (has_personal_cv or canonical.meta.site_status == SiteResumeStatus.NOT_REVIEWED)
                    else LocalPipelineStatus.SYNCED.value
                )

                rec = CvRecordRepo.upsert_from_site_sync(
                    db=db,
                    cv_id=cv_id,
                    source_url=f"{BASE_URL}/admin/job-management/cv/{cv_id}",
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
                    desired_pipeline_status=desired_pipeline_status,
                )

                # Create initial baseline CvBackup if none exists
                if not CvBackupRepo.has_verified_backup(db, cv_id):
                    CvBackupRepo.create(
                        db=db,
                        cv_id=cv_id,
                        dom_path=str(primary_pdf_path or ""),
                        screenshot_path="",
                        form_state=bundle,
                        state_hash="",
                        backup_type="PRE_ACTION_INITIAL",
                    )

                # Do not overwrite operator field mappings if record is in a protected pipeline state
                if rec.local_pipeline_status not in PROTECTED_PIPELINE_STATUSES:
                    initial_mappings = []
                    for fld in parsed_ui["fields"]:
                        is_passthrough = bool(fld.get("read_only_passthrough"))
                        cmp_state = (
                            "READ_ONLY_PASSTHROUGH"
                            if is_passthrough
                            else ("WAITING_AI" if has_personal_cv else "KEEP_SITE")
                        )
                        initial_mappings.append(
                            {
                                "field_key": fld["key"],
                                "field_label_fa": fld["label_fa"],
                                "category": fld["category"],
                                "dom_selector": f"input[name='{fld['key']}']",
                                "field_type": "text",
                                "site_original_value": fld["value"],  # Real None preserved
                                "pdf_extracted_value": None,
                                "pdf_confidence": 0.0,
                                "pdf_evidence_quote": "",
                                "comparison_state": cmp_state,
                                "final_approved_value": fld["value"] if is_passthrough else None,
                            }
                        )
                    CvFieldMappingRepo.save_mappings(db, cv_id, initial_mappings)

                indexed_count += 1
                if on_item_synced is not None:
                    try:
                        on_item_synced(cv_id, indexed_count, total_batch, str(actual_status), int(total_on_site or 0))
                    except Exception:
                        pass

            AuditLogRepo.log(
                db=db,
                action_type="LIVE_SITE_SYNC",
                status="SUCCESS",
                details={
                    "indexed_count": indexed_count,
                    "newly_discovered": new_count,
                    "total_on_site": total_on_site,
                    "status_filter": actual_status,
                },
            )

            status_label_fa = (
                SITE_STATUS_LABELS_FA.get(int(actual_status), f"کد {actual_status}")
                if actual_status.isdigit()
                else ("جدیدترین رزومه‌های پرتال" if actual_status in {"ALL", "LATEST_ALL"} else actual_status)
            )
            SystemLogger.success(
                f"همگام‌سازی زنده تکمیل شد: {indexed_count} رزومه از بخش «{status_label_fa}» دریافت شد.",
                module="CRAWLER",
            )
            return {
                "success": True,
                "indexed_count": indexed_count,
                "synced_count": indexed_count,
                "synced_ids": synced_ids,
                "new_count": new_count,
                "total_on_site": total_on_site,
                "status_used": actual_status,
                "message": f"تعداد {indexed_count} رزومه از بخش «{status_label_fa}» با باندل کامل ۶ اندپوینتی همگام‌سازی شد.",
            }
        finally:
            db.close()

    # ------------------------------------------------------------------
    # Preserved Playwright Helper Methods (Backward Compatibility)
    # ------------------------------------------------------------------
    @staticmethod
    def extract_cv_links_from_page(page: "Page") -> List[Dict[str, str]]:
        links_data = page.evaluate(
            """
            () => {
                const results = [];
                const regex = /\\/admin\\/job-management\\/cv\\/(\\d+)/;
                document.querySelectorAll('a[href]').forEach(a => {
                    const href = a.getAttribute('href');
                    const match = regex.exec(href);
                    if (match) {
                        const row = a.closest('tr') || a.closest('.row') || a.closest('li');
                        let name = '';
                        if (row) {
                            const nameEl = row.querySelector('.applicant-name, .title, td:nth-child(2)');
                            if (nameEl) name = nameEl.innerText.trim();
                        }
                        results.push({
                            cv_id: match[1],
                            url: a.href,
                            applicant_name: name || a.innerText.trim()
                        });
                    }
                });
                return results;
            }
            """
        )
        unique_links = {item["cv_id"]: item for item in links_data}
        return list(unique_links.values())

    @staticmethod
    def register_discovered_cvs(cv_list: List[Dict[str, str]]) -> int:
        db = SessionLocal()
        new_count = 0
        try:
            for item in cv_list:
                cv_id = item["cv_id"]
                if not CvRecordRepo.get(db, cv_id):
                    CvRecordRepo.upsert(
                        db=db,
                        cv_id=cv_id,
                        source_url=item["url"],
                        applicant_name=item.get("applicant_name"),
                        local_pipeline_status=LocalPipelineStatus.NEW.value,
                    )
                    new_count += 1
            if new_count > 0:
                AuditLogRepo.log(
                    db=db,
                    action_type="CRAWLER_DISCOVERY",
                    status="SUCCESS",
                    details={"newly_discovered": new_count},
                )
        finally:
            db.close()
        return new_count

    @staticmethod
    def download_and_validate_cv_file(
        page: Page, cv_id: str, download_url: Optional[str] = None
    ) -> Dict[str, Any]:
        os.makedirs(PDFS_DIR, exist_ok=True)
        cv_id_str = str(cv_id)
        target_path = PDFS_DIR / f"{cv_id_str}.pdf"
        db = SessionLocal()
        try:
            if not download_url:
                download_url = page.evaluate(
                    """
                    () => {
                        const dlBtn = document.querySelector('a[download], a[href*="download"], a[href*="resume"], a[href*=".pdf"]');
                        return dlBtn ? dlBtn.href : null;
                    }
                    """
                )
            if not download_url:
                CvRecordRepo.update_status(db, cv_id_str, LocalPipelineStatus.AI_FAILED.value, error_message="No download link found")
                return {"success": False, "error": "No download link found"}

            response = page.context.request.get(download_url)
            if response.status != 200:
                CvRecordRepo.update_status(db, cv_id_str, LocalPipelineStatus.AI_FAILED.value, error_message=f"HTTP {response.status}")
                return {"success": False, "error": f"HTTP {response.status}"}

            target_path.write_bytes(response.body())
            doc = fitz.open(str(target_path))
            page_count = len(doc)
            doc.close()
            if page_count > 0:
                CvRecordRepo.upsert(
                    db=db,
                    cv_id=cv_id_str,
                    source_url=page.url,
                    file_path=str(target_path),
                    file_extension=".pdf",
                    is_valid_pdf=True,
                    local_pipeline_status=LocalPipelineStatus.AI_QUEUED.value,
                )
                return {"success": True, "pages": page_count, "path": str(target_path)}
            return {"success": False, "error": "Invalid PDF"}
        finally:
            db.close()


class PortalSyncManager:
    """
    Non-blocking background portal sync manager.
    Streams resumes into SQLite 1-by-1 so the UI displays CV #1 immediately without waiting for all 25.
    Cancels any in-flight sync cleanly when the operator switches to another status filter.
    """

    _instance: Optional["PortalSyncManager"] = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self._state_lock = threading.Lock()
        self._cancel_event: Optional[threading.Event] = None
        self._thread: Optional[threading.Thread] = None
        self._state: Dict[str, Any] = {
            "is_syncing": False,
            "job_id": None,
            "status_filter": "AUTO",
            "status_used": "AUTO",
            "synced_so_far": 0,
            "total_target": 0,
            "total_on_site": 0,
            "last_cv_id": None,
            "synced_ids": [],
            "error": None,
            "started_at": None,
            "finished_at": None,
        }

    @classmethod
    def get_instance(cls) -> "PortalSyncManager":
        with cls._lock:
            if cls._instance is None:
                cls._instance = PortalSyncManager()
            return cls._instance

    def get_progress(self) -> Dict[str, Any]:
        with self._state_lock:
            return dict(self._state)

    def cancel_active_sync(self) -> Dict[str, Any]:
        with self._state_lock:
            if self._cancel_event is not None:
                self._cancel_event.set()
            self._state["is_syncing"] = False
            self._state["finished_at"] = datetime.now(timezone.utc).isoformat()
            return dict(self._state)

    def start_async_sync(
        self,
        limit: int = 25,
        status_filter: str = "AUTO",
        mirror_portal: bool = True,
    ) -> Dict[str, Any]:
        # Cancel any previous in-flight sync immediately
        with self._state_lock:
            if self._cancel_event is not None:
                self._cancel_event.set()
            cancel_ev = threading.Event()
            self._cancel_event = cancel_ev
            job_id = uuid.uuid4().hex[:10]
            self._state = {
                "is_syncing": True,
                "job_id": job_id,
                "status_filter": str(status_filter),
                "status_used": str(status_filter),
                "synced_so_far": 0,
                "total_target": int(limit),
                "total_on_site": 0,
                "last_cv_id": None,
                "synced_ids": [],
                "error": None,
                "started_at": datetime.now(timezone.utc).isoformat(),
                "finished_at": None,
            }

        def _worker() -> None:
            from backend.database.models import CvRecord
            from backend.worker.ai_queue_worker import AiQueueWorker

            def _on_item(cv_id: str, idx: int, total_batch: int, status_used: str, total_site: int) -> None:
                if cancel_ev.is_set():
                    return
                with self._state_lock:
                    if self._state.get("job_id") != job_id:
                        return
                    self._state["synced_so_far"] = idx
                    self._state["total_target"] = total_batch
                    self._state["status_used"] = status_used
                    self._state["total_on_site"] = total_site
                    self._state["last_cv_id"] = str(cv_id)
                    self._state["synced_ids"] = list(self._state.get("synced_ids") or []) + [str(cv_id)]

                # Optional auto-enqueue into AI Queue as each resume arrives
                try:
                    ai_worker = AiQueueWorker.get_instance()
                    if getattr(ai_worker, "_auto_enqueue_on_sync", False):
                        ai_worker.enqueue_batch([str(cv_id)])
                except Exception:
                    pass

            try:
                res = CvCrawler.sync_unreviewed_resumes(
                    limit=limit,
                    status_filter=status_filter,
                    on_item_synced=_on_item,
                    cancel_event=cancel_ev,
                )
                if not cancel_ev.is_set() and mirror_portal and isinstance(res, dict) and res.get("success", True):
                    live_ids = {str(x) for x in (res.get("synced_ids") or [])}
                    total_on_site = res.get("total_on_site")
                    indexed_cnt = res.get("indexed_count", res.get("synced_count", 0))
                    status_str = str(status_filter).strip().upper()
                    can_prune = bool(live_ids) or (total_on_site == 0 and indexed_cnt == 0)
                    if status_str.isdigit() and can_prune:
                        db = SessionLocal()
                        try:
                            st_int = int(status_str)
                            removed = 0
                            for row in db.query(CvRecord).filter(CvRecord.site_status == st_int).all():
                                if str(row.cv_id) not in live_ids:
                                    db.delete(row)
                                    removed += 1
                            if removed:
                                db.commit()
                        finally:
                            db.close()

                with self._state_lock:
                    if self._state.get("job_id") == job_id:
                        self._state["is_syncing"] = False
                        self._state["status_used"] = str(res.get("status_used") or status_filter)
                        self._state["synced_so_far"] = int(res.get("synced_count", res.get("indexed_count", self._state["synced_so_far"])))
                        self._state["total_on_site"] = int(res.get("total_on_site", self._state["total_on_site"]) or 0)
                        self._state["finished_at"] = datetime.now(timezone.utc).isoformat()
            except Exception as exc:
                SystemLogger.warning(f"خطا در همگام‌سازی پس‌زمینه پرتال: {exc}", module="CRAWLER")
                with self._state_lock:
                    if self._state.get("job_id") == job_id:
                        self._state["is_syncing"] = False
                        self._state["error"] = str(exc)
                        self._state["finished_at"] = datetime.now(timezone.utc).isoformat()

        t = threading.Thread(target=_worker, daemon=True)
        self._thread = t
        t.start()
        return self.get_progress()
