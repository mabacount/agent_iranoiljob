#!/usr/bin/env python3
"""
Wave 8 — Concurrent Non-Blocking Engine: Progressive Streaming Sync + Operator AI Queue (1-5 Batch + Auto-Enqueue)
Target repo: agent_iranoiljob (v2.3 Operator Studio + Wave 7 Hotfix 1)

Commander's Intent Upgrades:
1. True Multi-Tasking Concurrency:
   - SQLite `PRAGMA busy_timeout=15000` alongside WAL mode so background sync, AI worker, and operator UI never lock.
2. Progressive Streaming Portal Sync (Zero 25-CV Wait!):
   - `PortalSyncManager` runs downloads in a cancellable background thread (`POST /api/sync/start`, `GET /api/sync/progress`, `POST /api/sync/cancel`).
   - As soon as CV #1 is fetched, it appears immediately in the sidebar while #2..#25 stream in live.
   - Switching status filters mid-sync cancels the previous job cleanly and starts the new one immediately.
3. Smart Operator AI Queue (1-5 Batch Selection + Optional Auto-Enqueue + Live Queue Drawer):
   - Priority queue inside `AiQueueWorker` processes explicitly queued CVs immediately even when bulk auto-queue is paused.
   - Operator can tick 1-5 CVs (or click "انتخاب ۵ تای اول") and add them to the AI queue, OR toggle "ورود خودکار به صف پس از دریافت".
   - Clicking "ارسال به هوش مصنوعی" on any CV enqueues it at the front of the queue non-blockingly so operator can keep working on other CVs simultaneously.
   - Collapsible live 3-column Queue Drawer shows: (1) Processing Now, (2) Waiting in Queue (removable), (3) Analyzed & Ready for Diff/Review (clickable with conflict counts).
"""

from __future__ import annotations

import pathlib
import sys


def patch_file(path: pathlib.Path, replacements: list[tuple[str, str]], label: str) -> None:
    text = path.read_text(encoding="utf-8")
    changed = 0
    for old, new in replacements:
        if new in text:
            continue
        if old not in text:
            raise RuntimeError(f"[{label}] Could not find expected block in {path}:\n{old[:260]}")
        text = text.replace(old, new, 1)
        changed += 1
    path.write_text(text, encoding="utf-8")
    print(f"OK [{label}] {path.name} ({changed} patch(es) applied)")


def main() -> None:
    repo_root = pathlib.Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else pathlib.Path.cwd().resolve()
    print(f"Applying Wave 8 (Concurrent Progressive Sync & Operator AI Queue) to: {repo_root}")

    # ------------------------------------------------------------------
    # 1. backend/database/db.py — SQLite busy_timeout for true concurrency
    # ------------------------------------------------------------------
    db_path = repo_root / "backend" / "database" / "db.py"
    patch_file(
        db_path,
        [
            (
                '''    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA foreign_keys=ON")''',
                '''    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.execute("PRAGMA busy_timeout=15000")
    cursor.execute("PRAGMA foreign_keys=ON")''',
            ),
        ],
        "db.py",
    )

    # ------------------------------------------------------------------
    # 2. backend/worker/ai_queue_worker.py — Explicit Priority Queue + Details
    # ------------------------------------------------------------------
    worker_path = repo_root / "backend" / "worker" / "ai_queue_worker.py"
    patch_file(
        worker_path,
        [
            (
                "from typing import Any, Dict, Optional",
                "from typing import Any, Dict, List, Optional",
            ),
            (
                '''        self._current_cv_id: Optional[str] = None
        self._current_applicant_name: Optional[str] = None
        self._last_processed_id: Optional[str] = None''',
                '''        self._current_cv_id: Optional[str] = None
        self._current_applicant_name: Optional[str] = None
        self._current_started_at: Optional[str] = None
        self._last_processed_id: Optional[str] = None
        self._queue_lock = threading.Lock()
        self._priority_queue: List[str] = []
        self._auto_enqueue_on_sync: bool = False
        self._recent_failed: List[Dict[str, Any]] = []''',
            ),
            (
                '''    def is_paused(self) -> bool:
        return self._is_paused''',
                '''    def is_paused(self) -> bool:
        return self._is_paused

    def enqueue_batch(self, cv_ids: List[str], front: bool = False) -> Dict[str, Any]:
        """Adds 1..N CVs to the explicit operator priority AI queue (processed even while bulk auto-queue is paused)."""
        added: List[str] = []
        skipped: List[str] = []
        with self._queue_lock:
            clean_ids = [str(x).strip() for x in (cv_ids or []) if str(x).strip()]
            if front:
                clean_ids = list(reversed(clean_ids))
            for cid in clean_ids:
                if cid == self._current_cv_id:
                    skipped.append(cid)
                    continue
                if cid in self._priority_queue:
                    if front:
                        self._priority_queue.remove(cid)
                        self._priority_queue.insert(0, cid)
                    else:
                        skipped.append(cid)
                        continue
                else:
                    if front:
                        self._priority_queue.insert(0, cid)
                    else:
                        self._priority_queue.append(cid)
                added.append(cid)
            q_len = len(self._priority_queue)
            q_snapshot = list(self._priority_queue)

        if not self._running:
            self.start()
        if added:
            SystemLogger.info(
                f"تعداد {len(added)} رزومه به صف اولویت‌دار هوش مصنوعی اضافه شد: {', '.join(added[:6])}",
                module="AI_WORKER",
            )
        return {
            "status": "ok",
            "added": added,
            "skipped": skipped,
            "queue_length": q_len,
            "priority_queue_ids": q_snapshot,
        }

    def remove_from_queue(self, cv_id: str) -> Dict[str, Any]:
        cid = str(cv_id).strip()
        with self._queue_lock:
            removed = cid in self._priority_queue
            if removed:
                self._priority_queue.remove(cid)
            q_len = len(self._priority_queue)
        return {"status": "ok", "removed": removed, "cv_id": cid, "queue_length": q_len}

    def clear_queue(self) -> Dict[str, Any]:
        with self._queue_lock:
            cleared = len(self._priority_queue)
            self._priority_queue.clear()
        return {"status": "ok", "cleared": cleared, "queue_length": 0}

    def set_auto_enqueue(self, enabled: bool) -> Dict[str, Any]:
        self._auto_enqueue_on_sync = bool(enabled)
        SystemLogger.info(
            f"ورود خودکار رزومه‌های دریافتی به صف AI {'فعال' if self._auto_enqueue_on_sync else 'غیرفعال'} شد.",
            module="AI_WORKER",
        )
        return {"status": "ok", "auto_enqueue_on_sync": self._auto_enqueue_on_sync}

    @classmethod
    def get_queue_details(cls) -> Dict[str, Any]:
        worker = cls.get_instance()
        with worker._queue_lock:
            q_ids = list(worker._priority_queue)
            failed_list = list(worker._recent_failed[-15:])
            curr_id = worker._current_cv_id
            curr_name = worker._current_applicant_name
            curr_started = worker._current_started_at
            auto_enq = worker._auto_enqueue_on_sync

        db = SessionLocal()
        try:
            queued_items: List[Dict[str, Any]] = []
            if q_ids:
                rows = db.query(CvRecord).filter(CvRecord.cv_id.in_(q_ids)).all()
                by_id = {str(r.cv_id): r for r in rows}
                for idx, cid in enumerate(q_ids, start=1):
                    r = by_id.get(str(cid))
                    queued_items.append({
                        "position": idx,
                        "cv_id": str(cid),
                        "applicant_name": r.applicant_name if r else f"کارجو #{cid}",
                        "occupation_title": r.occupation_title if r else "",
                        "second_occupation_title": r.second_occupation_title if r else "",
                        "site_status": r.site_status if r else None,
                    })

            ready_rows = (
                db.query(CvRecord)
                .filter(CvRecord.local_pipeline_status == "READY_FOR_REVIEW")
                .order_by(CvRecord.updated_at.desc())
                .limit(30)
                .all()
            )
            ready_items = [
                {
                    "cv_id": str(r.cv_id),
                    "applicant_name": r.applicant_name or f"کارجو #{r.cv_id}",
                    "occupation_title": r.occupation_title or "",
                    "second_occupation_title": r.second_occupation_title or "",
                    "conflict_count": int(r.conflict_count or 0),
                    "auto_filled_count": int(r.auto_filled_count or 0),
                    "app_sub_status": r.app_sub_status,
                    "site_status": r.site_status,
                    "updated_at": r.updated_at.isoformat() if r.updated_at else None,
                }
                for r in ready_rows
            ]

            return {
                "is_running": worker._running,
                "is_paused": worker._is_paused,
                "auto_enqueue_on_sync": auto_enq,
                "current": (
                    {
                        "cv_id": curr_id,
                        "applicant_name": curr_name or f"کارجو #{curr_id}",
                        "started_at": curr_started,
                    }
                    if curr_id
                    else None
                ),
                "queued": queued_items,
                "ready_for_review": ready_items,
                "failed": list(reversed(failed_list)),
            }
        finally:
            db.close()''',
            ),
            (
                '''            return {
                "is_running": worker._running,
                "is_paused": worker._is_paused,
                "current_cv_id": worker._current_cv_id,
                "current_applicant_name": worker._current_applicant_name,
                "last_processed_id": worker._last_processed_id,
                "waiting_count": waiting,
                "processing_count": processing,
                "ready_count": ready,
                "total_count": total,
            }''',
                '''            with worker._queue_lock:
                pq_ids = list(worker._priority_queue)
            return {
                "is_running": worker._running,
                "is_paused": worker._is_paused,
                "auto_enqueue_on_sync": worker._auto_enqueue_on_sync,
                "current_cv_id": worker._current_cv_id,
                "current_applicant_name": worker._current_applicant_name,
                "last_processed_id": worker._last_processed_id,
                "priority_queue_count": len(pq_ids),
                "priority_queue_ids": pq_ids,
                "waiting_count": waiting,
                "processing_count": processing,
                "ready_count": ready,
                "total_count": total,
            }''',
            ),
            (
                '''            worker._current_cv_id = cv_id_str
            worker._current_applicant_name = record.applicant_name or f"کارجو #{cv_id_str}"''',
                '''            worker._current_cv_id = cv_id_str
            worker._current_applicant_name = record.applicant_name or f"کارجو #{cv_id_str}"
            worker._current_started_at = datetime.now(timezone.utc).isoformat()''',
            ),
            (
                '''        except Exception as exc:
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
            time.sleep(self.check_interval)''',
                '''        except Exception as exc:
            CvRecordRepo.update_status(db, cv_id_str, status="FAILED", error_message=str(exc))
            with worker._queue_lock:
                worker._recent_failed.append({
                    "cv_id": cv_id_str,
                    "applicant_name": worker._current_applicant_name or f"کارجو #{cv_id_str}",
                    "error": str(exc)[:240],
                    "at": datetime.now(timezone.utc).isoformat(),
                })
                worker._recent_failed = worker._recent_failed[-20:]
            SystemLogger.error(f"خطا در پایپلاین نسخه ۲.۱ رزومه #{cv_id_str}: {exc}", module="AI_WORKER", exc=exc)
            raise
        finally:
            worker._current_cv_id = None
            worker._current_applicant_name = None
            worker._current_started_at = None
            db.close()

    def _run_loop(self) -> None:
        while self._running:
            cv_id: Optional[str] = None
            # 1. Always process explicit operator priority queue first (even if bulk auto-queue is paused!)
            with self._queue_lock:
                if self._priority_queue:
                    cv_id = self._priority_queue.pop(0)

            # 2. If priority queue is empty and bulk auto-queue is active, pick next waiting record
            if not cv_id and not self._is_paused:
                db = SessionLocal()
                try:
                    record = (
                        db.query(CvRecord)
                        .filter(CvRecord.local_pipeline_status == "DOWNLOADED_WAITING_AI")
                        .first()
                    )
                    if record:
                        cv_id = record.cv_id
                finally:
                    db.close()

            if not cv_id:
                time.sleep(0.6)
                continue

            try:
                AiQueueWorker.process_single_cv(cv_id)
            except Exception:
                pass
            time.sleep(0.3)''',
            ),
        ],
        "ai_queue_worker.py",
    )

    # ------------------------------------------------------------------
    # 3. backend/rpa/crawler.py — Progressive Streaming Sync + PortalSyncManager
    # ------------------------------------------------------------------
    crawler_path = repo_root / "backend" / "rpa" / "crawler.py"
    patch_file(
        crawler_path,
        [
            (
                "import os\nfrom typing import Any, Dict, List, Optional",
                "import os\nimport threading\nimport uuid\nfrom datetime import datetime, timezone\nfrom typing import Any, Callable, Dict, List, Optional",
            ),
            (
                "    @staticmethod\n    def sync_unreviewed_resumes(limit: int = 50, status_filter: str = \"AUTO\") -> Dict[str, Any]:",
                "    @staticmethod\n    def sync_unreviewed_resumes(\n        limit: int = 50,\n        status_filter: str = \"AUTO\",\n        on_item_synced: Optional[Callable[[str, int, int, str, int], None]] = None,\n        cancel_event: Optional[threading.Event] = None,\n    ) -> Dict[str, Any]:",
            ),
            (
                '''        try:
            for item in items:
                cv_id = str(item["id"])
                synced_ids.append(cv_id)''',
                '''        total_batch = len(items)
        try:
            for item in items:
                if cancel_event is not None and cancel_event.is_set():
                    SystemLogger.info("دریافت قبلی از پرتال به درخواست کاربر لغو شد.", module="CRAWLER")
                    break
                cv_id = str(item["id"])
                synced_ids.append(cv_id)''',
            ),
            (
                '''                indexed_count += 1

            AuditLogRepo.log(''',
                '''                indexed_count += 1
                if on_item_synced is not None:
                    try:
                        on_item_synced(cv_id, indexed_count, total_batch, str(actual_status), int(total_on_site or 0))
                    except Exception:
                        pass

            AuditLogRepo.log(''',
            ),
        ],
        "crawler.py (streaming hooks)",
    )

    # Append PortalSyncManager at the end of backend/rpa/crawler.py if not already present
    crawler_text = crawler_path.read_text(encoding="utf-8")
    if "class PortalSyncManager:" not in crawler_text:
        sync_manager_code = '''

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
'''
        crawler_path.write_text(crawler_text + sync_manager_code, encoding="utf-8")
        print("OK [crawler.py] Appended PortalSyncManager")
    else:
        print("OK [crawler.py] PortalSyncManager already present")

    # ------------------------------------------------------------------
    # 4. backend/main.py — Non-blocking Sync & Priority Queue Endpoints
    # ------------------------------------------------------------------
    main_path = repo_root / "backend" / "main.py"
    patch_file(
        main_path,
        [
            (
                "from backend.rpa.crawler import CvCrawler",
                "from backend.rpa.crawler import CvCrawler, PortalSyncManager",
            ),
            (
                '''class SmsDryRunTestRequest(BaseModel):
    mobile: str
    candidate_name: Optional[str] = "کارجوی آزمایشی"
    missing_sections: List[str] = Field(default_factory=lambda: ["سوابق شغلی"])
    nudge_day: int = 0''',
                '''class SmsDryRunTestRequest(BaseModel):
    mobile: str
    candidate_name: Optional[str] = "کارجوی آزمایشی"
    missing_sections: List[str] = Field(default_factory=lambda: ["سوابق شغلی"])
    nudge_day: int = 0


class EnqueueBatchRequest(BaseModel):
    cv_ids: List[str] = Field(default_factory=list)
    front: bool = False


class AutoEnqueueModeRequest(BaseModel):
    enabled: bool = False''',
            ),
            (
                '''@app.post("/api/ai/queue/pause")
def pause_ai_queue():
    AiQueueWorker.get_instance().pause()
    return {"status": "paused"}


# ==============================================================================
# Portal Sync
# ==============================================================================
@app.get("/api/sync/portal-stats")
def get_portal_stats():
    return CvCrawler.get_portal_statistics()''',
                '''@app.post("/api/ai/queue/pause")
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
    return PortalSyncManager.get_instance().cancel_active_sync()''',
            ),
        ],
        "main.py",
    )

    # ------------------------------------------------------------------
    # 5. frontend/index.html — Streaming Sync UI, 1-5 Batch Queue Bar & Live Queue Drawer
    # ------------------------------------------------------------------
    html_path = repo_root / "frontend" / "index.html"
    patch_file(
        html_path,
        [
            # A. Live Activity Bar + Collapsible AI Queue Drawer
            (
                '''        <!-- LIVE ACTIVITY & NEXT-STEP GUIDANCE BAR -->
        <div id="liveActivityBar" class="bg-sky-50 border-b border-sky-200 px-5 py-2 flex items-center justify-between flex-wrap gap-2 text-xs">
            <div class="flex items-center gap-2">
                <span id="activitySpinner" class="hidden inline-block w-3.5 h-3.5 border-2 border-indigo-600 border-t-transparent rounded-full animate-spin"></span>
                <span id="activityStatusText" class="font-bold text-slate-800">وضعیت فعلی: آماده دریافت دستور شما</span>
            </div>
            <div class="flex items-center gap-3 flex-wrap">
                <span id="activityQueueBadge" class="badge bg-amber-100 text-amber-900">صف AI: دستی (ارسال دونه‌دونه با تایید شما)</span>
                <span id="activityNextStep" class="text-slate-600">گام بعدی: یک رزومه از ستون راست انتخاب کنید.</span>
            </div>
        </div>''',
                '''        <!-- LIVE ACTIVITY & NEXT-STEP GUIDANCE BAR -->
        <div id="liveActivityBar" class="bg-sky-50 border-b border-sky-200 px-5 py-2 flex items-center justify-between flex-wrap gap-2 text-xs">
            <div class="flex items-center gap-2">
                <span id="activitySpinner" class="hidden inline-block w-3.5 h-3.5 border-2 border-indigo-600 border-t-transparent rounded-full animate-spin"></span>
                <span id="activityStatusText" class="font-bold text-slate-800">وضعیت فعلی: آماده دریافت دستور شما</span>
            </div>
            <div class="flex items-center gap-2.5 flex-wrap">
                <button onclick="toggleAiQueueDrawer()" id="btnQueueDrawerToggle"
                        class="px-2.5 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-bold text-[11px] flex items-center gap-1.5 shadow-sm">
                    <span>📋 صف AI</span>
                    <span id="activityQueueSummary" class="mono">در صف: ۰ | آماده بررسی: ۰</span>
                </button>
                <span id="activityQueueBadge" class="badge bg-amber-100 text-amber-900">صف AI: آماده</span>
                <span id="activityNextStep" class="text-slate-600">گام بعدی: تا ۵ رزومه انتخاب کنید یا یکی را باز کنید.</span>
            </div>
        </div>

        <!-- COLLAPSIBLE LIVE AI QUEUE & READY-FOR-REVIEW DRAWER -->
        <div id="aiQueueDrawer" class="hidden bg-slate-900 text-slate-100 border-b border-slate-700 px-5 py-3 text-xs">
            <div class="flex items-center justify-between flex-wrap gap-2 mb-2.5">
                <div class="flex items-center gap-2">
                    <span class="font-black text-sm text-teal-300">⚡ مرکز کنترل همزمان صف هوش مصنوعی و رزومه‌های آماده مغایرت‌گیری</span>
                    <button onclick="toggleAutoEnqueueMode()" id="btnAutoEnqueueToggle"
                            class="px-2.5 py-1 rounded-lg bg-slate-700 hover:bg-slate-600 text-[11px] font-bold text-amber-300">
                        🤖 ورود خودکار بعد از دریافت: خاموش
                    </button>
                </div>
                <div class="flex items-center gap-2">
                    <button onclick="clearAiPriorityQueue()" class="px-2.5 py-1 rounded-lg bg-rose-700/80 hover:bg-rose-700 text-[11px] font-bold">🧹 پاک کردن صف انتظار</button>
                    <button onclick="toggleAiQueueDrawer()" class="px-2.5 py-1 rounded-lg bg-slate-700 hover:bg-slate-600 text-[11px] font-bold">بستن ✕</button>
                </div>
            </div>
            <div class="grid grid-cols-1 lg:grid-cols-3 gap-3">
                <div class="bg-slate-800/90 border border-slate-700 rounded-xl p-2.5 space-y-1.5">
                    <div class="font-bold text-sky-300 text-[11px]">⚙️ در حال تحلیل الآن</div>
                    <div id="qColCurrent" class="text-slate-400 text-[11px]">فعلاً رزومه‌ای در حال تحلیل نیست.</div>
                </div>
                <div class="bg-slate-800/90 border border-slate-700 rounded-xl p-2.5 space-y-1.5">
                    <div class="font-bold text-amber-300 text-[11px]">⏳ در صف انتظار (<span id="qColQueuedCount" class="mono">0</span>)</div>
                    <div id="qColQueued" class="space-y-1 max-h-36 overflow-y-auto text-[11px] text-slate-400">صف انتظار خالی است.</div>
                </div>
                <div class="bg-slate-800/90 border border-slate-700 rounded-xl p-2.5 space-y-1.5">
                    <div class="font-bold text-emerald-300 text-[11px]">✅ تحلیل‌شده و آماده مغایرت‌گیری (<span id="qColReadyCount" class="mono">0</span>)</div>
                    <div id="qColReady" class="space-y-1 max-h-36 overflow-y-auto text-[11px] text-slate-400">هنوز رزومه‌ای آماده بررسی نشده است.</div>
                </div>
            </div>
        </div>''',
            ),
            # B. Sidebar Progressive Sync Bar + 1-5 Batch Queue Bar
            (
                '''                <div id="cvListContainer" class="flex-1 overflow-y-auto divide-y divide-slate-100">
                    <div class="p-6 text-center text-xs text-slate-400">در حال بارگذاری لیست رزومه‌ها...</div>
                </div>''',
                '''                <!-- Progressive Streaming Sync Strip (Non-Blocking) -->
                <div id="syncProgressStrip" class="hidden px-3 py-2 bg-indigo-50 border-b border-indigo-200 space-y-1.5">
                    <div class="flex items-center justify-between gap-2 text-[11px]">
                        <div class="flex items-center gap-1.5 font-bold text-indigo-900 truncate">
                            <span class="inline-block w-3 h-3 border-2 border-indigo-600 border-t-transparent rounded-full animate-spin shrink-0"></span>
                            <span id="syncProgressText" class="truncate">در حال دریافت از پرتال...</span>
                        </div>
                        <button onclick="cancelPortalSync()" class="px-2 py-0.5 bg-rose-100 hover:bg-rose-200 text-rose-800 rounded text-[10px] font-bold shrink-0">⏹ توقف</button>
                    </div>
                    <div class="w-full h-1.5 bg-indigo-200 rounded-full overflow-hidden">
                        <div id="syncProgressBar" class="h-full bg-indigo-600 transition-all duration-300" style="width: 10%"></div>
                    </div>
                </div>

                <!-- Operator 1-5 Batch AI Queue Bar -->
                <div id="batchQueueBar" class="px-2.5 py-2 bg-slate-100/90 border-b border-slate-200 flex items-center justify-between gap-1.5 flex-wrap">
                    <div class="flex items-center gap-1">
                        <button onclick="selectTopFiveForAi()" class="px-2 py-1 bg-white hover:bg-slate-200 border border-slate-300 text-slate-700 rounded-lg text-[10px] font-bold" title="انتخاب ۵ رزومه اول تحلیل‌نشده">
                            ☑ ۵ تای اول
                        </button>
                        <button onclick="clearCvSelection()" class="px-1.5 py-1 bg-white hover:bg-rose-50 border border-slate-300 text-slate-500 rounded-lg text-[10px] font-bold" title="لغو انتخاب‌ها">
                            ✖
                        </button>
                    </div>
                    <button id="btnEnqueueSelected" onclick="enqueueSelectedCvs()"
                            class="px-2.5 py-1 bg-indigo-600 hover:bg-indigo-700 disabled:opacity-40 text-white rounded-lg text-[10px] font-black shadow-sm" disabled>
                        🚀 افزودن به صف AI (<span id="selectedBatchCount" class="mono">0</span>/5)
                    </button>
                </div>

                <div id="cvListContainer" class="flex-1 overflow-y-auto divide-y divide-slate-100">
                    <div class="p-6 text-center text-xs text-slate-400">در حال بارگذاری لیست رزومه‌ها...</div>
                </div>''',
            ),
            # C. Non-blocking syncPortalWithStatus + Live Poller
            (
                '''async function syncPortalWithStatus(statusCode = 'AUTO') {
    if (gIsSyncingPortal) {
        showToast('همگام‌سازی قبلی هنوز در حال دریافت از پرتال است، لطفاً چند ثانیه صبر کنید...');
        return;
    }
    gIsSyncingPortal = true;
    const statusLabel = STATUS_LABELS_FA[String(statusCode)] || `وضعیت ${statusCode}`;
    _highlightPortalStatBtn(statusCode);
    const listBox = document.getElementById('cvListContainer');
    if (listBox) {
        listBox.innerHTML = `
            <div class="p-6 text-center space-y-2.5">
                <div class="inline-block w-6 h-6 border-2 border-teal-600 border-t-transparent rounded-full animate-spin"></div>
                <div class="text-xs font-bold text-slate-700">در حال دریافت رزومه‌های «${escapeHtml(statusLabel)}» از پرتال...</div>
                <div class="text-[11px] text-slate-500">مرتب‌سازی مطابق ترتیب زنده سایت انجام می‌شود؛ لطفاً منتظر بمانید.</div>
            </div>
        `;
    }
    setActivityState(`🔄 در حال دریافت رزومه‌های «${statusLabel}» از پرتال ایران‌اویل‌جاب...`, 'لطفاً صبر کنید؛ اطلاعات زنده از سایت در حال دریافت است.', true);
    try {
        showToast(`در حال دریافت رزومه‌های «${statusLabel}» از پرتال...`);
        const res = await apiFetch(`/api/sync/unreviewed?limit=25&status=${encodeURIComponent(statusCode)}&mirror_portal=true`, { method: 'POST' });
        const syncedCount = res.synced_count ?? res.indexed_count ?? res.total_fetched ?? res.count ?? 0;
        const usedStatus = String(res.status_used || statusCode);
        document.getElementById('filterSiteStatus').value = (statusCode === 'AUTO' || statusCode === 'ALL')
            ? (usedStatus === '60' ? '60' : '')
            : String(statusCode);
        document.getElementById('filterSubStatus').value = '';
        document.getElementById('cvSearchInput').value = '';
        await loadSystemStatus();
        await loadPortalStats();
        await loadCvList();
        setActivityState(`✅ دریافت «${statusLabel}» انجام شد (${syncedCount} رزومه به ترتیب سایت).`, 'گام بعدی: یک رزومه از ستون راست انتخاب کنید.', false);
        showToast(`تعداد ${syncedCount} رزومه از بخش «${statusLabel}» دریافت و به ترتیب سایت نمایش داده شد.`);
    } catch (err) {
        setActivityState(`❌ خطا در دریافت از پرتال: ${err.message}`, 'اتصال اینترنت یا ورود به پرتال را بررسی کنید.', false);
        showToast(`خطا در همگام‌سازی: ${err.message}`, true);
        await loadCvList();
    } finally {
        gIsSyncingPortal = false;
    }
}''',
                '''let gSyncPollTimer = null;
let gLastSyncedSoFar = -1;
let gSelectedBatchIds = new Set();
let gQueueDetails = { current: null, queued: [], ready_for_review: [], failed: [], auto_enqueue_on_sync: false };
let gPrevSelectedPipelineStatus = null;

function _updateBatchBarUI() {
    const cnt = gSelectedBatchIds.size;
    const cntEl = document.getElementById('selectedBatchCount');
    const btnEl = document.getElementById('btnEnqueueSelected');
    if (cntEl) cntEl.textContent = String(cnt);
    if (btnEl) btnEl.disabled = cnt === 0;
}

function toggleCvSelection(cvId) {
    const id = String(cvId);
    if (gSelectedBatchIds.has(id)) {
        gSelectedBatchIds.delete(id);
    } else {
        if (gSelectedBatchIds.size >= 5) {
            showToast('در هر بسته حداکثر ۵ رزومه می‌توان انتخاب کرد (ابتدا همین ۵ مورد را به صف اضافه کنید).', true);
            renderCvList();
            return;
        }
        gSelectedBatchIds.add(id);
    }
    _updateBatchBarUI();
    renderCvList();
}

function selectTopFiveForAi() {
    gSelectedBatchIds.clear();
    const queuedSet = new Set((gQueueDetails.queued || []).map(x => String(x.cv_id)));
    const currId = gQueueDetails.current ? String(gQueueDetails.current.cv_id) : '';
    const candidates = gCvs.filter(cv => {
        const cid = String(cv.cv_id);
        return cv.local_pipeline_status !== 'READY_FOR_REVIEW' &&
               cv.local_pipeline_status !== 'APPROVED_BY_OPERATOR' &&
               cv.local_pipeline_status !== 'SYNCED_TO_SITE' &&
               !queuedSet.has(cid) &&
               cid !== currId;
    });
    const listToPick = candidates.length ? candidates : gCvs;
    listToPick.slice(0, 5).forEach(cv => gSelectedBatchIds.add(String(cv.cv_id)));
    _updateBatchBarUI();
    renderCvList();
    if (gSelectedBatchIds.size) {
        showToast(`${gSelectedBatchIds.size} رزومه انتخاب شد؛ روی «افزودن به صف AI» بزنید.`);
    }
}

function clearCvSelection() {
    gSelectedBatchIds.clear();
    _updateBatchBarUI();
    renderCvList();
}

async function enqueueSelectedCvs() {
    const ids = Array.from(gSelectedBatchIds);
    if (!ids.length) return;
    try {
        const res = await apiFetch('/api/ai/queue/enqueue', {
            method: 'POST',
            body: JSON.stringify({ cv_ids: ids, front: false }),
        });
        gSelectedBatchIds.clear();
        _updateBatchBarUI();
        showToast(`✅ ${res.added?.length || ids.length} رزومه به صف هوش مصنوعی اضافه شد و همزمان در پس‌زمینه پردازش می‌شود.`);
        const drawer = document.getElementById('aiQueueDrawer');
        if (drawer && drawer.classList.contains('hidden')) drawer.classList.remove('hidden');
        await pollAiQueueDetails();
        renderCvList();
    } catch (err) {
        showToast(`خطا در افزودن به صف: ${err.message}`, true);
    }
}

function toggleAiQueueDrawer() {
    const el = document.getElementById('aiQueueDrawer');
    if (el) el.classList.toggle('hidden');
    pollAiQueueDetails();
}

async function removeFromAiQueue(cvId) {
    try {
        await apiFetch(`/api/ai/queue/remove/${encodeURIComponent(cvId)}`, { method: 'POST' });
        await pollAiQueueDetails();
        renderCvList();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function clearAiPriorityQueue() {
    try {
        await apiFetch('/api/ai/queue/clear', { method: 'POST' });
        showToast('صف انتظار هوش مصنوعی پاک شد.');
        await pollAiQueueDetails();
        renderCvList();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function toggleAutoEnqueueMode() {
    const nextVal = !gQueueDetails.auto_enqueue_on_sync;
    try {
        await apiFetch('/api/ai/queue/auto-mode', {
            method: 'POST',
            body: JSON.stringify({ enabled: nextVal }),
        });
        showToast(nextVal ? '✅ ورود خودکار رزومه‌های جدید به صف AI روشن شد.' : 'ورود خودکار به صف AI خاموش شد (انتخاب دستی ۱ تا ۵ تایی).');
        await pollAiQueueDetails();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function pollAiQueueDetails() {
    try {
        const data = await apiFetch('/api/ai/queue/details');
        gQueueDetails = data || gQueueDetails;
        const curr = data.current;
        const queued = data.queued || [];
        const ready = data.ready_for_review || [];

        const sumEl = document.getElementById('activityQueueSummary');
        if (sumEl) {
            sumEl.textContent = `${curr ? 'در حال تحلیل: ۱ | ' : ''}در صف: ${queued.length} | آماده مغایرت‌گیری: ${ready.length}`;
        }
        const autoBtn = document.getElementById('btnAutoEnqueueToggle');
        if (autoBtn) {
            autoBtn.textContent = data.auto_enqueue_on_sync
                ? '🤖 ورود خودکار بعد از دریافت: روشن ✅'
                : '🤖 ورود خودکار بعد از دریافت: خاموش';
            autoBtn.className = data.auto_enqueue_on_sync
                ? 'px-2.5 py-1 rounded-lg bg-emerald-700 hover:bg-emerald-600 text-[11px] font-bold text-white'
                : 'px-2.5 py-1 rounded-lg bg-slate-700 hover:bg-slate-600 text-[11px] font-bold text-amber-300';
        }

        const cEl = document.getElementById('qColCurrent');
        if (cEl) {
            cEl.innerHTML = curr
                ? `<div class="p-2 rounded-lg bg-indigo-950/80 border border-indigo-500 flex items-center justify-between gap-2">
                       <div class="flex items-center gap-2 min-w-0">
                           <span class="inline-block w-3.5 h-3.5 border-2 border-sky-400 border-t-transparent rounded-full animate-spin shrink-0"></span>
                           <span class="font-bold text-white truncate">${escapeHtml(curr.applicant_name)}</span>
                       </div>
                       <span class="mono text-[10px] text-sky-300 shrink-0">#${escapeHtml(curr.cv_id)}</span>
                   </div>`
                : '<div class="text-slate-400 text-[11px]">فعلاً رزومه‌ای در حال تحلیل نیست.</div>';
        }

        const qCnt = document.getElementById('qColQueuedCount');
        if (qCnt) qCnt.textContent = String(queued.length);
        const qEl = document.getElementById('qColQueued');
        if (qEl) {
            qEl.innerHTML = queued.length
                ? queued.map(item => `
                    <div class="p-1.5 rounded-lg bg-slate-900/70 border border-slate-700 flex items-center justify-between gap-2">
                        <button onclick="selectCv('${escapeHtml(item.cv_id)}')" class="text-right truncate hover:text-teal-300">
                            <span class="mono text-amber-300">${item.position}.</span>
                            <span class="text-slate-100 font-bold">${escapeHtml(item.applicant_name)}</span>
                            <span class="mono text-[10px] text-slate-400">#${escapeHtml(item.cv_id)}</span>
                        </button>
                        <button onclick="removeFromAiQueue('${escapeHtml(item.cv_id)}')" class="px-1.5 py-0.5 bg-rose-900/70 hover:bg-rose-700 text-rose-200 rounded text-[10px] shrink-0">✕</button>
                    </div>`).join('')
                : '<div class="text-slate-400 text-[11px]">صف انتظار خالی است. از ستون راست ۱ تا ۵ رزومه تیک بزنید.</div>';
        }

        const rCnt = document.getElementById('qColReadyCount');
        if (rCnt) rCnt.textContent = String(ready.length);
        const rEl = document.getElementById('qColReady');
        if (rEl) {
            rEl.innerHTML = ready.length
                ? ready.map(item => `
                    <button onclick="selectCv('${escapeHtml(item.cv_id)}')" class="w-full p-1.5 rounded-lg bg-slate-900/70 hover:bg-teal-900/60 border border-slate-700 flex items-center justify-between gap-2 text-right transition">
                        <span class="truncate text-slate-100 font-bold">${escapeHtml(item.applicant_name)} <span class="mono text-[10px] text-slate-400">#${escapeHtml(item.cv_id)}</span></span>
                        <span class="badge ${item.conflict_count > 0 ? 'bg-rose-500/30 text-rose-200' : 'bg-emerald-500/30 text-emerald-200'} shrink-0">
                            ${item.conflict_count > 0 ? `${item.conflict_count} مغایرت` : 'آماده تایید'}
                        </span>
                    </button>`).join('')
                : '<div class="text-slate-400 text-[11px]">هنوز رزومه‌ای آماده بررسی نشده است.</div>';
        }

        // If the currently open CV just transitioned to READY_FOR_REVIEW in the background, refresh it live!
        if (gSelectedCvId) {
            const nowReady = ready.some(x => String(x.cv_id) === String(gSelectedCvId));
            if (nowReady && gPrevSelectedPipelineStatus && gPrevSelectedPipelineStatus !== 'READY_FOR_REVIEW') {
                gPrevSelectedPipelineStatus = 'READY_FOR_REVIEW';
                showToast(`✅ تحلیل هوش مصنوعی رزومه #${gSelectedCvId} تکمیل شد و مغایرت‌ها آماده بررسی هستند!`);
                await loadCvList();
                await selectCv(gSelectedCvId);
            }
        }
    } catch (err) {
        console.warn('Queue details poll error:', err);
    }
}

async function cancelPortalSync() {
    try {
        await apiFetch('/api/sync/cancel', { method: 'POST' });
        if (gSyncPollTimer) { clearInterval(gSyncPollTimer); gSyncPollTimer = null; }
        gIsSyncingPortal = false;
        const strip = document.getElementById('syncProgressStrip');
        if (strip) strip.classList.add('hidden');
        setActivityState('⏹ دریافت از پرتال متوقف شد.', 'رزومه‌های دریافت‌شده تا این لحظه در لیست قابل بررسی هستند.', false);
        showToast('دریافت رزومه‌ها متوقف شد.');
        await loadCvList();
    } catch (err) {
        showToast(err.message, true);
    }
}

async function syncPortalWithStatus(statusCode = 'AUTO') {
    const statusLabel = STATUS_LABELS_FA[String(statusCode)] || `وضعیت ${statusCode}`;
    _highlightPortalStatBtn(statusCode);

    // Immediately set dropdown filter and show whatever we already have locally while streaming new ones
    document.getElementById('filterSiteStatus').value = (statusCode === 'AUTO' || statusCode === 'ALL') ? '' : String(statusCode);
    document.getElementById('filterSubStatus').value = '';
    document.getElementById('cvSearchInput').value = '';

    const strip = document.getElementById('syncProgressStrip');
    const txtEl = document.getElementById('syncProgressText');
    const barEl = document.getElementById('syncProgressBar');
    if (strip) strip.classList.remove('hidden');
    if (txtEl) txtEl.textContent = `در حال دریافت «${statusLabel}»... (۰ از ۲۵)`;
    if (barEl) barEl.style.width = '8%';

    setActivityState(`🔄 در حال دریافت تدریجی «${statusLabel}» از پرتال...`, 'نیازی به صبر نیست؛ هر رزومه به‌محض دریافت نمایش داده می‌شود و می‌توانید همزمان کار کنید.', true);

    try {
        gIsSyncingPortal = true;
        gLastSyncedSoFar = -1;
        await apiFetch(`/api/sync/start?limit=25&status=${encodeURIComponent(statusCode)}&mirror_portal=true`, { method: 'POST' });
        await loadCvList();

        if (gSyncPollTimer) clearInterval(gSyncPollTimer);
        gSyncPollTimer = setInterval(async () => {
            try {
                const prog = await apiFetch('/api/sync/progress');
                const soFar = Number(prog.synced_so_far || 0);
                const target = Math.max(1, Number(prog.total_target || 25));
                const pct = Math.min(100, Math.max(8, Math.round((soFar / target) * 100)));
                if (txtEl) txtEl.textContent = `در حال دریافت «${statusLabel}»: ${soFar} از ${target} رزومه...`;
                if (barEl) barEl.style.width = `${pct}%`;

                if (soFar !== gLastSyncedSoFar) {
                    gLastSyncedSoFar = soFar;
                    await loadCvList();
                    await loadSystemStatus();
                }

                if (!prog.is_syncing) {
                    clearInterval(gSyncPollTimer);
                    gSyncPollTimer = null;
                    gIsSyncingPortal = false;
                    if (strip) strip.classList.add('hidden');
                    await loadPortalStats();
                    await loadSystemStatus();
                    await loadCvList();
                    if (prog.error) {
                        setActivityState(`❌ خطا در دریافت از پرتال: ${prog.error}`, 'اتصال اینترنت یا ورود به پرتال را بررسی کنید.', false);
                        showToast(`خطا در همگام‌سازی: ${prog.error}`, true);
                    } else {
                        setActivityState(`✅ دریافت «${statusLabel}» کامل شد (${soFar} رزومه به ترتیب سایت).`, 'تا ۵ رزومه انتخاب و به صف AI اضافه کنید یا یکی را باز کنید.', false);
                        showToast(`✅ ${soFar} رزومه از بخش «${statusLabel}» به ترتیب سایت دریافت شد.`);
                    }
                }
            } catch (pollErr) {
                console.warn('Sync progress poll warning:', pollErr);
            }
        }, 1200);
    } catch (err) {
        gIsSyncingPortal = false;
        if (strip) strip.classList.add('hidden');
        setActivityState(`❌ خطا در شروع دریافت: ${err.message}`, 'اتصال به سرور محلی را بررسی کنید.', false);
        showToast(`خطا در همگام‌سازی: ${err.message}`, true);
    }
}''',
            ),
            # D. Sidebar cards with Checkbox + Live Queue/Processing Badges
            (
                '''    container.innerHTML = filtered.map(cv => {
        const active = String(cv.cv_id) === String(gSelectedCvId);
        const pipeMap = {
            'DOWNLOADED_WAITING_AI': '<span class="badge bg-amber-100 text-amber-800">⏳ آماده ارسال به AI</span>',
            'AI_PROCESSING': '<span class="badge bg-indigo-100 text-indigo-800">⚙️ در حال تحلیل AI</span>',
            'READY_FOR_REVIEW': '<span class="badge bg-sky-100 text-sky-800">🤖 آماده تایید دونه‌دونه</span>',
            'APPROVED_BY_OPERATOR': '<span class="badge bg-emerald-100 text-emerald-800">✅ تایید HITL شد</span>',
            'SYNCED_TO_SITE': '<span class="badge bg-teal-100 text-teal-800">🚀 اعمال‌شده روی سایت</span>',
        };
        const hitlBadge = pipeMap[cv.local_pipeline_status] || '<span class="badge bg-slate-100 text-slate-600">در انتظار بررسی</span>';
        const conflictBadge = cv.conflict_count > 0
            ? `<span class="badge bg-rose-100 text-rose-700">${cv.conflict_count} مغایرت</span>`
            : '';
        return `
            <div onclick="selectCv('${escapeHtml(cv.cv_id)}')"
                 class="p-3 cursor-pointer transition ${active ? 'bg-teal-50 border-r-4 border-teal-600' : 'hover:bg-slate-50'}">
                <div class="flex items-center justify-between gap-2">
                    <div class="font-bold text-xs text-slate-800 truncate">${escapeHtml(cv.applicant_name || 'بدون نام')}</div>
                    <span class="mono text-[10px] text-slate-500">#${escapeHtml(cv.cv_id)}</span>
                </div>
                <div class="text-[11px] text-slate-600 truncate mt-0.5">${escapeHtml(cv.occupation_title || '—')}</div>
                ${cv.second_occupation_title ? `<div class="text-[10px] text-indigo-700 truncate mt-0.5">عنوان دوم: ${escapeHtml(cv.second_occupation_title)}</div>` : ''}
                <div class="flex items-center flex-wrap gap-1 mt-2">
                    <span class="badge bg-sky-100 text-sky-800">${escapeHtml(cv.site_status_label_fa)}</span>
                    ${cv.app_sub_status ? `<span class="badge bg-purple-100 text-purple-800 mono">${escapeHtml(cv.app_sub_status)}</span>` : ''}
                    ${hitlBadge}
                    ${conflictBadge}
                </div>
            </div>
        `;
    }).join('');''',
                '''    const queuedMap = new Map((gQueueDetails.queued || []).map(x => [String(x.cv_id), x.position]));
    const currAiId = gQueueDetails.current ? String(gQueueDetails.current.cv_id) : '';
    container.innerHTML = filtered.map(cv => {
        const cid = String(cv.cv_id);
        const active = cid === String(gSelectedCvId);
        const checked = gSelectedBatchIds.has(cid);
        const qPos = queuedMap.get(cid);
        const isAiNow = cid === currAiId || cv.local_pipeline_status === 'AI_PROCESSING';
        const pipeMap = {
            'DOWNLOADED_WAITING_AI': '<span class="badge bg-amber-100 text-amber-800">آماده ارسال به AI</span>',
            'AI_PROCESSING': '<span class="badge bg-indigo-600 text-white">⚙️ در حال تحلیل AI</span>',
            'READY_FOR_REVIEW': '<span class="badge bg-emerald-100 text-emerald-800">✅ آماده مغایرت‌گیری</span>',
            'APPROVED_BY_OPERATOR': '<span class="badge bg-teal-100 text-teal-800">✅ تایید HITL شد</span>',
            'SYNCED_TO_SITE': '<span class="badge bg-teal-600 text-white">🚀 اعمال‌شده روی سایت</span>',
        };
        let hitlBadge = pipeMap[cv.local_pipeline_status] || '<span class="badge bg-slate-100 text-slate-600">در انتظار بررسی</span>';
        if (isAiNow) {
            hitlBadge = '<span class="badge bg-indigo-600 text-white">⚙️ در حال تحلیل الآن</span>';
        } else if (qPos) {
            hitlBadge = `<span class="badge bg-amber-500 text-white">⏳ در صف AI (#${qPos})</span>`;
        }
        const conflictBadge = cv.conflict_count > 0
            ? `<span class="badge bg-rose-100 text-rose-700">${cv.conflict_count} مغایرت</span>`
            : '';
        return `
            <div onclick="selectCv('${escapeHtml(cid)}')"
                 class="p-3 cursor-pointer transition ${active ? 'bg-teal-50 border-r-4 border-teal-600' : (checked ? 'bg-indigo-50/60' : 'hover:bg-slate-50')}">
                <div class="flex items-center justify-between gap-2">
                    <div class="flex items-center gap-2 min-w-0">
                        <input type="checkbox" ${checked ? 'checked' : ''}
                               onclick="event.stopPropagation(); toggleCvSelection('${escapeHtml(cid)}')"
                               class="w-3.5 h-3.5 rounded accent-indigo-600 shrink-0 cursor-pointer"
                               title="انتخاب برای افزودن به صف هوش مصنوعی (۱ تا ۵ مورد)">
                        <div class="font-bold text-xs text-slate-800 truncate">${escapeHtml(cv.applicant_name || 'بدون نام')}</div>
                    </div>
                    <span class="mono text-[10px] text-slate-500 shrink-0">#${escapeHtml(cid)}</span>
                </div>
                <div class="text-[11px] text-slate-600 truncate mt-0.5 pr-5">${escapeHtml(cv.occupation_title || '—')}</div>
                ${cv.second_occupation_title ? `<div class="text-[10px] text-indigo-700 truncate mt-0.5 pr-5">عنوان دوم: ${escapeHtml(cv.second_occupation_title)}</div>` : ''}
                <div class="flex items-center flex-wrap gap-1 mt-2 pr-5">
                    <span class="badge bg-sky-100 text-sky-800">${escapeHtml(cv.site_status_label_fa)}</span>
                    ${hitlBadge}
                    ${conflictBadge}
                </div>
            </div>
        `;
    }).join('');''',
            ),
            # E. Track selected CV pipeline status + make analyzeCurrentCv non-blocking via priority queue!
            (
                '''    try {
        gSelectedDetail = await apiFetch(`/api/cvs/${encodeURIComponent(cvId)}`);
        renderCvDetail(gSelectedDetail);
    } catch (err) {''',
                '''    try {
        gSelectedDetail = await apiFetch(`/api/cvs/${encodeURIComponent(cvId)}`);
        gPrevSelectedPipelineStatus = gSelectedDetail?.summary?.local_pipeline_status || null;
        renderCvDetail(gSelectedDetail);
    } catch (err) {''',
            ),
            (
                '''async function analyzeCurrentCv() {
    if (!gSelectedCvId) return;
    setActivityState(`🤖 هوش مصنوعی در حال تحلیل رزومه #${gSelectedCvId} و خواندن PDF است... لطفاً صبر کنید.`, 'در حال استخراج پیشنهادها همراه با رفرنس قانونی...', true);
    try {
        showToast(`در حال ارسال رزومه #${gSelectedCvId} به هوش مصنوعی...`);
        await apiFetch(`/api/cvs/${encodeURIComponent(gSelectedCvId)}/analyze`, { method: 'POST' });
        showToast('تحلیل هوش مصنوعی انجام شد؛ لیست اقدامات پیشنهادی آماده تایید دونه‌دونه است.');
        gCvSubTab = 'ai';
        await loadCvList();
        await selectCv(gSelectedCvId);
    } catch (err) {
        setActivityState(`❌ خطا در تحلیل رزومه #${gSelectedCvId}`, err.message, false);
        showToast(`خطا در تحلیل: ${err.message}`, true);
    }
}''',
                '''async function analyzeCurrentCv() {
    if (!gSelectedCvId) return;
    const cid = String(gSelectedCvId);
    try {
        await apiFetch('/api/ai/queue/enqueue', {
            method: 'POST',
            body: JSON.stringify({ cv_ids: [cid], front: true }),
        });
        gPrevSelectedPipelineStatus = 'AI_PROCESSING';
        setActivityState(`⚡ رزومه #${cid} در اولویت صف هوش مصنوعی قرار گرفت.`, 'نیازی به صبر نیست؛ می‌توانید همزمان رزومه‌های دیگر را بررسی یا ویرایش کنید.', true);
        showToast(`🤖 رزومه #${cid} به صف اولویت AI ارسال شد — به‌محض اتمام، مغایرت‌ها خودکار نمایش داده می‌شوند.`);
        await pollAiQueueDetails();
        renderCvList();
    } catch (err) {
        setActivityState(`❌ خطا در ارسال رزومه #${cid} به صف AI`, err.message, false);
        showToast(`خطا در ارسال به صف: ${err.message}`, true);
    }
}''',
            ),
            # F. Non-blocking startup sync + 3-second background AI Queue polling
            (
                '''    if (gStatus?.live_sync_on_startup) {
        try {
            showToast('در حال دریافت خودکار رزومه‌های بررسی‌نشده جدید از پرتال...');
            await apiFetch('/api/sync/unreviewed?limit=25&status=AUTO', { method: 'POST' });
            await loadSystemStatus();
            await loadPortalStats();
        } catch (err) {
            console.warn('Startup auto-sync warning:', err);
        }
    }
    const bySt = gStatus?.counts?.by_site_status || {};
    document.getElementById('filterSiteStatus').value = (bySt['60'] || 0) > 0 ? '60' : '';
    await loadCvList();
    setInterval(loadSystemStatus, 15000);''',
                '''    const bySt = gStatus?.counts?.by_site_status || {};
    document.getElementById('filterSiteStatus').value = (bySt['60'] || 0) > 0 ? '60' : '';
    await loadCvList();
    await pollAiQueueDetails();
    if (gStatus?.live_sync_on_startup) {
        // Non-blocking background startup sync: resumes appear 1-by-1 without delaying the UI
        syncPortalWithStatus('AUTO');
    }
    setInterval(loadSystemStatus, 15000);
    setInterval(pollAiQueueDetails, 3000);''',
            ),
        ],
        "index.html",
    )

    print("\n✅ Wave 8 (Concurrent Progressive Sync & Operator AI Queue) applied successfully!")


if __name__ == "__main__":
    main()