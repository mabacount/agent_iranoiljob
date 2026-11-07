import sys
import os
sys.path.insert(0, os.path.abspath("."))
sys.stdout.reconfigure(encoding='utf-8')

from backend.database.db import init_db, SessionLocal
from backend.database.repository import CvRecordRepo, CvBackupRepo, CvFieldMappingRepo, SystemConfigRepo
from backend.ai.lmstudio_client import LmStudioClient
from backend.ai.conflict_resolver import ConflictResolver
from backend.rpa.writer import CvWriter
from backend.security.sandbox_guard import SandboxSecurityError

class MockElement:
    def __init__(self, key, data):
        self.key = key
        self.data = data

    def fill(self, val):
        self.data["value"] = val

    def select_option(self, value):
        self.data["value"] = value

    def check(self):
        self.data["value"] = True

    def uncheck(self):
        self.data["value"] = False

class MockBrowserPage:
    def __init__(self):
        self.elements = {
            "mobile_number": {"tag": "input", "type": "text", "value": "09121112233", "styles": {}},
            "education_degree": {"tag": "select", "type": "select", "value": "bachelor", "styles": {}},
            "total_experience_years": {"tag": "input", "type": "text", "value": "", "styles": {}}
        }

    def query_selector(self, selector):
        for k in self.elements.keys():
            if k in selector:
                return MockElement(k, self.elements[k])
        return None

    def evaluate(self, script, el=None):
        if hasattr(el, 'key'):
            k = el.key
            if "tagName" in script:
                return self.elements[k]["tag"]
            if "type" in script:
                return self.elements[k]["type"]
            if "border" in script:
                self.elements[k]["styles"]["border"] = "2px solid #10b981"
                return True
        return True

def test_pipeline():
    print("\n--- [آزمون جامع فازهای ۲، ۳ و ۴: پایپ‌لاین هوش مصنوعی، حل مغایرت و موتور تزریق] ---")
    
    init_db()
    db = SessionLocal()

    toy_cv_id = "999202"
    SystemConfigRepo.add_allowed_sandbox_id(db, toy_cv_id)

    # 1. Simulate Discovered & Downloaded CV
    CvRecordRepo.upsert(
        db=db,
        cv_id=toy_cv_id,
        source_url=f"https://iranoiljob.com/admin/job-management/cv/{toy_cv_id}",
        applicant_name="[TEST] علی رضایی",
        is_test_sandbox=True,
        pipeline_status="DOWNLOADED_WAITING_AI"
    )
    print(f"[✓] رزومه تستی {toy_cv_id} با موفقیت در وضعیت DOWNLOADED_WAITING_AI ثبت شد.")

    # 2. Test AI Extraction & Conflict Resolver
    schema_fields = {
        "mobile_number": {"label_fa": "شماره همراه", "selector": "#mobile_number", "type": "text"},
        "education_degree": {"label_fa": "مقطع تحصیلی", "selector": "#education_degree", "type": "select"},
        "total_experience_years": {"label_fa": "سابقه کار", "selector": "#total_experience_years", "type": "text"}
    }
    
    current_site_values = {
        "mobile_number": "09121112233",
        "education_degree": "کارشناسی",
        "total_experience_years": None  # Empty field on site
    }

    mock_pdf_text = """
    Ali Rezai - Senior Drilling Engineer
    Mobile: 09121112233
    Education: M.Sc. in Petroleum Drilling Engineering (کارشناسی ارشد)
    Work Experience: 8 Years in offshore drilling (۸ سال سابقه)
    """

    client = LmStudioClient()
    ai_data = client._fallback_rule_based_extractor(toy_cv_id, mock_pdf_text, current_site_values, schema_fields)
    
    res = ConflictResolver.process_ai_results(toy_cv_id, ai_data, schema_fields)
    assert res["status"] == "READY_FOR_REVIEW"
    assert res["auto_filled_count"] == 1  # total_experience_years
    assert res["conflict_count"] == 1    # education_degree (کارشناسی vs کارشناسی ارشد)
    print(f"[✓] موتور هوش مصنوعی و حل مغایرت با موفقیت اجرا شد:\n    - فیلدهای پرشده خودکار: {res['auto_filled_count']}\n    - مغایرت‌های شناسایی‌شده: {res['conflict_count']}")

    # 3. Create Golden Backup for toy CV
    CvBackupRepo.create(
        db=db,
        cv_id=toy_cv_id,
        dom_path="/tmp/test.html",
        screenshot_path="/tmp/test.png",
        form_state=current_site_values,
        state_hash="hash_123"
    )

    # 4. Test CvWriter in Dry-Run mode
    mock_page = MockBrowserPage()
    write_res = CvWriter.write_fields_to_site(
        page=mock_page,
        cv_id=toy_cv_id,
        fields_to_write={"total_experience_years": "8", "education_degree": "کارشناسی ارشد"},
        dry_run=True
    )
    assert write_res["mode"] == "DRY_RUN"
    assert write_res["injected_count"] >= 1
    print(f"[✓] آزمون موفق حالت شبیه‌سازی (Dry-Run): فیلدها با کادر سبز پر شدند اما دکمه ذخیره زده نشد.")

    # 5. Test Mutation block on non-sandbox CV ID
    real_cv_id = "127122"
    blocked = False
    try:
        CvWriter.write_fields_to_site(
            page=mock_page,
            cv_id=real_cv_id,
            fields_to_write={"mobile_number": "09999999999"},
            dry_run=False
        )
    except SandboxSecurityError:
        blocked = True
    assert blocked is True
    print(f"[✓] تایید مجدد سد دفاعی: تلاش برای تزریق به رزومه واقعی {real_cv_id} با موفقیت در نطفه خفه شد.")

    db.close()
    print("\n[✓✓✓] تمامی آزمون‌های فازهای ۲، ۳ و ۴ با موفقیت ۱۰۰٪ پاس شدند.")

if __name__ == "__main__":
    test_pipeline()
