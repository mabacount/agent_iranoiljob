import os
import time
import json
import threading
from pathlib import Path
from typing import Optional, Dict, Any
from backend.config import AI_TIMEOUT_SECONDS
from backend.database.db import SessionLocal
from backend.database.models import CvRecord
from backend.database.repository import CvRecordRepo, CvBackupRepo
from backend.ai.pdf_processor import PdfProcessor
from backend.ai.lmstudio_client import LmStudioClient
from backend.ai.conflict_resolver import ConflictResolver
from backend.rpa.schema_inspector import SchemaInspector
from backend.security.system_logger import SystemLogger

class AiQueueWorker:
    """
    Background worker that manages the asynchronous AI extraction queue.
    Supports pause, resume, progress monitoring, and single CV processing.
    """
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

    def start(self):
        if not self._running:
            self._running = True
            self._is_paused = False
            self._thread = threading.Thread(target=self._run_loop, daemon=True)
            self._thread.start()
            SystemLogger.info("ورکر صف هوش مصنوعی با موفقیت فعال شد.", module="AI_WORKER")

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=5)

    def pause(self):
        self._is_paused = True
        SystemLogger.warning("صف پردازش هوش مصنوعی موقتاً متوقف شد.", module="AI_WORKER")

    def resume(self):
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
            waiting = db.query(CvRecord).filter(CvRecord.pipeline_status == "DOWNLOADED_WAITING_AI").count()
            processing = db.query(CvRecord).filter(CvRecord.pipeline_status == "AI_PROCESSING").count()
            ready = db.query(CvRecord).filter(CvRecord.pipeline_status == "READY_FOR_REVIEW").count()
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
                "total_count": total
            }
        finally:
            db.close()

    @classmethod
    def process_single_cv(cls, cv_id: str) -> Dict[str, Any]:
        """
        Processes a single CV through AI extraction and conflict resolver.
        Waits up to 10 minutes (600 seconds) for vision and reasoning models.
        """
        worker = cls.get_instance()
        cv_id_str = str(cv_id)
        db = SessionLocal()
        
        try:
            record = CvRecordRepo.get(db, cv_id_str)
            if not record:
                raise ValueError(f"رزومه برای شناسه {cv_id_str} یافت نشد.")

            worker._current_cv_id = cv_id_str
            worker._current_applicant_name = record.applicant_name or f"کارجو #{cv_id_str}"

            # Check if applicant uploaded a personal CV
            # As per strict requirement: The auto-generated OilJob report must NEVER be sent to AI as reference!
            if not record.has_personal_cv:
                SystemLogger.info(
                    f"رزومه #{cv_id_str} ({worker._current_applicant_name}) فاقد فایل شخصی آپلودشده است. اطلاعات فرم سایت مستقیماً معتبر و آماده ممیزی است.",
                    module="AI_WORKER"
                )
                CvRecordRepo.update_status(db, cv_id_str, "READY_FOR_REVIEW")
                worker._last_processed_id = cv_id_str
                return {
                    "status": "SUCCESS",
                    "has_personal_cv": False,
                    "auto_filled_count": 0,
                    "conflict_count": 0,
                    "message": "کارجو فایل شخصی پیوست نکرده است؛ اطلاعات پرتال سایت بدون مغایرت تایید شد."
                }

            # Personal CV exists -> process it with local AI model
            pdf_path_to_process = record.personal_pdf_path or record.file_path
            if not pdf_path_to_process or not os.path.exists(pdf_path_to_process):
                raise ValueError(f"فایل رزومه شخصی برای شناسه {cv_id_str} یافت نشد.")

            SystemLogger.info(
                f"شروع استخراج هوش مصنوعی از رزومه شخصی کارجو #{cv_id_str} ({record.personal_filename or ''}) [مهلت: ۱۰ دقیقه]...",
                module="AI_WORKER"
            )
            CvRecordRepo.update_status(db, cv_id_str, "AI_PROCESSING")

            # Extract text & pages (renders 150 DPI images for vision)
            text, images, _ = PdfProcessor.extract_text_and_pages(pdf_path_to_process)
            schema = SchemaInspector.load_cached_schema()
            fields_schema = schema.get("fields", {})

            # Get site original values from golden backup if available
            backup = CvBackupRepo.get_latest(db, cv_id_str)
            site_values = {}
            if backup and backup.form_state_json:
                try:
                    site_data = json.loads(backup.form_state_json)
                    js = site_data.get("jobSeeker") or {}
                    site_values = {
                        "fullName": f"{js.get('firstName', '')} {js.get('lastName', '')}".strip(),
                        "mobile": js.get("mobile") or "",
                        "email": js.get("email") or "",
                        "occupationTitle": site_data.get("occupationTitle") or "",
                        "experience_years": str(site_data.get("jobExperienceYear") or ""),
                        "stateCity": f"{site_data.get('stateTitle', '')} {site_data.get('cityTitle', '')}".strip(),
                        "linkedin": js.get("linkedinAddress") or ""
                    }
                except Exception:
                    pass

            ai_client = LmStudioClient()
            ai_data = ai_client.analyze_cv(
                cv_id=cv_id_str,
                pdf_text=text,
                current_site_values=site_values,
                schema_fields=fields_schema,
                base64_images=images,
                timeout=AI_TIMEOUT_SECONDS
            )

            res = ConflictResolver.process_ai_results(cv_id_str, ai_data, fields_schema)
            worker._last_processed_id = cv_id_str
            SystemLogger.success(
                f"پردازش رزومه #{cv_id_str} به پایان رسید: {res['auto_filled_count']} تکمیل خودکار، {res['conflict_count']} مغایرت شناسایی شد.",
                module="AI_WORKER"
            )
            return res
        except Exception as e:
            SystemLogger.error(f"خطا در پردازش هوش مصنوعی رزومه #{cv_id_str}", module="AI_WORKER", exc=e)
            raise
        finally:
            worker._current_cv_id = None
            worker._current_applicant_name = None
            db.close()

    def _run_loop(self):
        while self._running:
            if self._is_paused:
                time.sleep(self.check_interval)
                continue

            db = SessionLocal()
            try:
                # Find next CV waiting for AI
                record = db.query(CvRecord).filter(
                    CvRecord.pipeline_status == "DOWNLOADED_WAITING_AI"
                ).first()

                if not record:
                    time.sleep(self.check_interval)
                    continue

                cv_id = record.cv_id
                AiQueueWorker.process_single_cv(cv_id)
            except Exception as e:
                time.sleep(self.check_interval)
            finally:
                db.close()
            time.sleep(self.check_interval)
