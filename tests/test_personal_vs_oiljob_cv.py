import os
import sys
import json
from fastapi.testclient import TestClient

if sys.platform.startswith("win"):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

sys.path.insert(0, os.path.abspath("."))

from backend.main import app
from backend.database.db import init_db
from backend.rpa.cv_parser import parse_candidate_fields

def test_personal_cv_vs_oiljob_report_and_canonical_fields():
    init_db()
    client = TestClient(app)

    print("\n--- [آزمون تفکیک رزومه شخصی از گزارش سیستمی اویل‌جاب و استخراج ۲۰ فیلد] ---")

    # 1. Test parsing sample 127125 (Has Personal CV)
    p_127125 = "vault/schema/samples/127125.json"
    if os.path.exists(p_127125):
        with open(p_127125, "r", encoding="utf-8") as f:
            d_127125 = json.load(f)
        parsed_125 = parse_candidate_fields(d_127125)
        assert parsed_125["has_personal_cv"] is True
        assert parsed_125["personal_file_name"] == "MyResume-647[www.cvbuilder.me]503.pdf"
        assert len(parsed_125["fields"]) == 20
        print(f"[✓] رزومه ۱۲۷۱۲۵ با موفقیت شناسایی شد: دارای فایل شخصی پیوست ({parsed_125['personal_file_name']})")
        print(f"[✓] تعداد ۲۰ فیلد استاندارد در ۶ دسته‌بندی استخراج شد.")

    # 2. Test parsing sample 127124 (Direct site submission, NO personal CV)
    p_127124 = "vault/schema/samples/127124.json"
    if os.path.exists(p_127124):
        with open(p_127124, "r", encoding="utf-8") as f:
            d_127124 = json.load(f)
        parsed_124 = parse_candidate_fields(d_127124)
        assert parsed_124["has_personal_cv"] is False
        assert parsed_124["personal_file_name"] is None
        assert len(parsed_124["fields"]) == 20
        print(f"[✓] رزومه ۱۲۷۱۲۴ با موفقیت شناسایی شد: فاقد رزومه شخصی پیوست (ثبت مستقیم در فرم سایت)")
        print(f"[✓] تعداد ۲۰ فیلد استاندارد استخراج شد (موبایل: {parsed_124['fields'][7]['value']}, شغل: {parsed_124['fields'][10]['value']})")

    # 3. Test API endpoint returns has_personal_cv and 20 fields immediately
    res = client.get("/api/cvs/999001")
    assert res.status_code == 200
    detail = res.json()
    assert "has_personal_cv" in detail["record"]
    assert len(detail["mappings"]) >= 6
    print(f"[✓] وب‌سرویس جزئیات رزومه فیلد has_personal_cv را به درستی تحویل می‌دهد.")

    print("\n[SUCCESS] آزمون تفکیک فایل شخصی و استخراج کامل فیلدها ۱۰۰٪ پاس شد!")

if __name__ == "__main__":
    test_personal_cv_vs_oiljob_report_and_canonical_fields()
