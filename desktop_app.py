"""
IranOilJob CV Copilot — Windows Desktop Launcher (Production 1 — v2.1).

Clean startup:
- Frees stale port 8000 on Windows if needed.
- Starts Uvicorn FastAPI server (whose `lifespan` initializes DB, seeds 14 Policy RAG cards,
  recovers stuck AI jobs, and starts `AiQueueWorker` + `SnapshotLifecycleWorker`).
- Removes legacy toy-CV auto-seeder pollution on startup.
- Opens native PyWebView2 desktop window with graceful browser fallback.
"""

from __future__ import annotations

import os
import sys
import threading
import time
import webbrowser

import uvicorn

# Ensure stdout handles UTF-8 on Windows
if sys.platform.startswith("win"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

sys.path.insert(0, os.path.abspath("."))

from backend.main import app


def free_port(port: int = 8000) -> None:
    """Kills any stale process holding the port on Windows."""
    if not sys.platform.startswith("win"):
        return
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


def start_server() -> None:
    """Runs Uvicorn FastAPI server in background thread (lifespan manages DB & workers)."""
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")


def main() -> None:
    print("=" * 68)
    print("      IranOilJob CV Copilot — Production 1 (v2.1)")
    print("   Policy RAG | Multi-Page Vision | 90d Snapshot | Mandatory HITL")
    print("=" * 68)

    free_port(8000)

    server_thread = threading.Thread(target=start_server, daemon=True)
    server_thread.start()
    time.sleep(1.5)

    url = "http://127.0.0.1:8000"
    print(f"\n[OK] Server running at: {url}")
    print("[INFO] Launching Desktop Application Window...")

    try:
        import webview

        webview.create_window(
            title="IranOilJob CV Copilot v2.1 | دستیار هوشمند بررسی و تایید رزومه",
            url=url,
            width=1440,
            height=920,
            min_size=(1080, 720),
        )
        webview.start()
    except Exception as exc:
        print(f"[WARN] Native WebView2 window could not be opened directly: {exc}")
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
