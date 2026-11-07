import os
import sys
import time
import threading
import webbrowser
import uvicorn
from pathlib import Path

# Ensure stdout handles UTF-8 on Windows
if sys.platform.startswith("win"):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

# Add current directory to path
sys.path.insert(0, os.path.abspath("."))

from backend.database.db import init_db, get_db_session
from backend.database.repository import CvRecordRepo
from backend.main import app, run_seeder
from backend.security.system_logger import SystemLogger

def free_port(port=8000):
    """Kills any stale process holding the port on Windows."""
    try:
        import subprocess
        res = subprocess.run(f"netstat -ano | findstr :{port}", shell=True, capture_output=True, text=True)
        my_pid = str(os.getpid())
        for line in res.stdout.strip().splitlines():
            if "LISTENING" in line:
                parts = line.split()
                pid = parts[-1]
                if pid and pid.isdigit() and pid != my_pid:
                    print(f"[INFO] Freeing stale process {pid} on port {port}...")
                    subprocess.run(f"taskkill /F /PID {pid}", shell=True, capture_output=True)
                    time.sleep(0.6)
    except Exception:
        pass

def start_server():
    """Runs Uvicorn FastAPI server in background."""
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")

def ensure_initial_seed():
    """Seeds synthetic test records if none exist."""
    with get_db_session() as db:
        records = CvRecordRepo.list_all(db, limit=1)
        if not records:
            print("[INFO] Seeding initial toy CVs for demonstration...")
            try:
                run_seeder(db)
            except Exception as e:
                print(f"[WARN] Auto-seeding note: {e}")

def main():
    print("=" * 65)
    print("      IranOilJob CV Copilot - Modernization v2.0")
    print("   Autonomous CV Verification & Site Sync with Zero-Risk Sandbox")
    print("=" * 65)

    free_port(8000)
    init_db()
    ensure_initial_seed()

    # Start AI background queue worker
    from backend.worker.ai_queue_worker import AiQueueWorker
    ai_worker = AiQueueWorker.get_instance()
    ai_worker.start()

    # Start FastAPI server in a background thread
    server_thread = threading.Thread(target=start_server, daemon=True)
    server_thread.start()
    time.sleep(1.2)

    url = "http://127.0.0.1:8000"
    print(f"\n[OK] Server running at: {url}")
    print("[INFO] Launching Desktop Application Window...")

    try:
        import webview
        window = webview.create_window(
            title="IranOilJob CV Copilot | دستیار هوشمند بررسی و همگام‌سازی رزومه‌ها",
            url=url,
            width=1400,
            height=900,
            min_size=(1024, 700)
        )
        webview.start()
    except Exception as e:
        print(f"[WARN] Native WebView2 window could not be opened directly: {e}")
        print("[INFO] Opening in default web browser instead...")
        webbrowser.open(url)
        print("\nPress Ctrl+C to stop the application server.")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            print("\nShutting down server...")

if __name__ == "__main__":
    main()
