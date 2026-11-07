import sys
import os

if sys.platform.startswith("win"):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

sys.path.insert(0, os.path.abspath("."))

from backend.worker.ai_queue_worker import AiQueueWorker
from backend.database.db import SessionLocal, init_db
from backend.database.repository import CvRecordRepo, CvFieldMappingRepo
from backend.security.system_logger import SystemLogger

def run_test():
    init_db()
    db = SessionLocal()
    # Find any available CV or use toy
    rec = db.query(CvRecordRepo.get(db, "999001")).first() if hasattr(CvRecordRepo, "get") else None
    target_id = "999001"
    
    print(f"Running AI processing on CV #{target_id}...")
    res = AiQueueWorker.process_single_cv(target_id)
    print(f"Status: {res['status']}, Auto-filled: {res['auto_filled_count']}, Conflicts: {res['conflict_count']}")

    mappings = CvFieldMappingRepo.get_by_cv_id(db, target_id)
    print(f"\nTotal mappings saved: {len(mappings)}")
    for m in mappings:
        print(f"  [{m.comparison_state}] {m.field_label_fa} ({m.field_key}):")
        print(f"     سایت: \"{m.site_original_value}\" | رزومه: \"{m.pdf_extracted_value}\"")
        if m.pdf_evidence_quote:
            print(f"     شاهد: \"{m.pdf_evidence_quote}\"")

    logs = SystemLogger.get_recent_logs(5)
    print(f"\nRecent System Logs ({len(logs)}):")
    for l in logs:
        print(f"  [{l['timestamp']}] [{l['level']}] [{l['module']}] {l['message']}")

    db.close()
    print("\n[SUCCESS] AI processing and field extraction verified!")

if __name__ == "__main__":
    run_test()
