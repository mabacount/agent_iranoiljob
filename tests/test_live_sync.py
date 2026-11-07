import os
import sys
import pytest
from fastapi.testclient import TestClient

if sys.platform.startswith("win"):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

sys.path.insert(0, os.path.abspath("."))

from backend.main import app
from backend.database.db import init_db

def test_live_site_sync_and_security_lock():
    init_db()
    client = TestClient(app)

    print("\n--- [آزمون اتصال زنده، ایندکس رزومه‌های بررسی‌نشده و سد دفاعی] ---")

    # 1. Trigger live sync
    print("1. فراخوانی اندپوینت همگام‌سازی زنده (/api/sync/unreviewed)...")
    res = client.post("/api/sync/unreviewed?limit=5")
    assert res.status_code == 200, f"Sync failed: {res.text}"
    data = res.json()
    assert data["success"] is True
    print(f"[✓] پیام سرور: {data['message']}")
    print(f"[✓] تعداد کل رزومه‌های بررسی‌نشده در سایت: {data['total_on_site']}")
    print(f"[✓] تعداد ایندکس‌شده در این اجرا: {data['indexed_count']}")

    # 2. Verify list contains real CVs
    list_res = client.get("/api/cvs")
    assert list_res.status_code == 200
    cv_list = list_res.json()
    assert len(cv_list) > 0
    
    real_cvs = [c for c in cv_list if not c["is_test_sandbox"]]
    assert len(real_cvs) > 0, "No real CVs indexed!"
    sample_real = real_cvs[0]
    real_id = sample_real["cv_id"]
    print(f"[✓] رزومه واقعی ایندکس‌شده: شناسه #{real_id} ({sample_real['applicant_name']})")

    # 3. Verify PDF is available
    pdf_res = client.get(f"/api/cvs/{real_id}/pdf")
    assert pdf_res.status_code == 200
    assert len(pdf_res.content) > 1000
    print(f"[✓] فایل PDF رزومه واقعی #{real_id} در دسترس است (حجم: {len(pdf_res.content)} بایت)")

    # 4. Critical Safety Guard: Attempt write/inject on this real CV
    print(f"4. آزمون سد قرنطینه: تلاش برای تزریق و ذخیره روی رزومه واقعی #{real_id}...")
    inject_res = client.post(f"/api/cvs/{real_id}/inject", json={"dry_run": False})
    assert inject_res.status_code == 403, "CRITICAL FLAW: Real CV was NOT blocked by sandbox!"
    print(f"[✓✓✓] سد امنیتی با موفقیت ویرایش رزومه واقعی را متوقف کرد: {inject_res.json()['detail']}")

    print("\n[SUCCESS] آزمون اتصال زنده و قرنطینه امنیتی با موفقیت ۱۰۰٪ پاس شد!")

if __name__ == "__main__":
    test_live_site_sync_and_security_lock()
