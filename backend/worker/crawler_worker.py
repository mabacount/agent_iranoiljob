import time
import threading
from typing import Optional
from backend.database.db import SessionLocal
from backend.database.models import CvRecord
from backend.database.repository import CvRecordRepo

class CrawlerWorker:
    """
    Independent background worker for downloading and indexing CVs.
    Runs asynchronously and decoupled from AI processing.
    """
    def __init__(self, check_interval: float = 3.0):
        self.check_interval = check_interval
        self._running = False
        self._thread: Optional[threading.Thread] = None

    def start(self):
        if not self._running:
            self._running = True
            self._thread = threading.Thread(target=self._run_loop, daemon=True)
            self._thread.start()

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=5)

    def _run_loop(self):
        while self._running:
            db = SessionLocal()
            try:
                # Find pending discovered records
                pending = db.query(CvRecord).filter(CvRecord.pipeline_status == "DISCOVERED").limit(5).all()
                if not pending:
                    time.sleep(self.check_interval)
                    continue

                for record in pending:
                    if not self._running:
                        break
                    # The browser will do the actual page fetch when page is available
                    # Worker ensures state tracking
                    pass
            except Exception as e:
                time.sleep(self.check_interval)
            finally:
                db.close()
            time.sleep(self.check_interval)
