import sys
import os
sys.path.insert(0, os.path.abspath("."))
sys.stdout.reconfigure(encoding='utf-8')

import fitz  # PyMuPDF
from backend.database.db import init_db, SessionLocal
from backend.database.repository import CvRecordRepo, CvBackupRepo, SystemConfigRepo
from backend.rpa.toy_seeder import ToySeeder
from backend.rpa.snapshot_manager import SnapshotManager
from backend.config import SYNTHETIC_DIR

class MockPage:
    """Mock Playwright Page for fast offline unit tests"""
    def __init__(self, initial_fields=None):
        self.fields = initial_fields or {
            "applicant_name": {"type": "text", "value": "علی رضایی"},
            "mobile_number": {"type": "text", "value": "09121112233"},
            "education_degree": {"type": "select", "value": "bachelor"},
            "total_experience_years": {"type": "text", "value": "8"}
        }

    def evaluate(self, script, arg=None):
        if "Object.entries(state)" in script and arg:
            # Restore simulation
            for k, v in arg.items():
                self.fields[k] = v
            return True
        return self.fields

    def content(self):
        return "<html><body><form><input name='applicant_name' value='علی رضایی'/></form></body></html>"

    def screenshot(self, path, full_page=True):
        with open(path, "wb") as f:
            f.write(b"MOCK_PNG_IMAGE_BYTES")

def test_phase_1():
    print("\n--- [آزمون فاز ۱: ساخت رزومه‌های اسباب‌بازی و مکانیزم بکاپ طلایی/رول‌بک] ---")
    
    init_db()
    db = SessionLocal()

    # 1. Test ReportLab Synthetic PDF generation
    pdf1, pdf2 = ToySeeder.generate_synthetic_pdfs()
    assert pdf1.exists() and pdf1.stat().st_size > 1000
    assert pdf2.exists() and pdf2.stat().st_size > 1000
    print(f"[✓] ۲ فایل PDF تستی با ReportLab ساخته شد:\n    - {pdf1.name} ({pdf1.stat().st_size} bytes)\n    - {pdf2.name} ({pdf2.stat().st_size} bytes)")

    # 2. Validate PDF headers using PyMuPDF (fitz)
    doc1 = fitz.open(str(pdf1))
    text1 = doc1[0].get_text()
    assert "Ali Rezai" in text1
    assert "Petroleum Drilling" in text1
    print(f"[✓] اعتبارسنجی هدر و محتوای متنی PDF تستی ۱ با PyMuPDF تایید شد.")

    doc2 = fitz.open(str(pdf2))
    text2 = doc2[0].get_text()
    assert "Reza Moradi" in text2
    print(f"[✓] اعتبارسنجی هدر و محتوای متنی PDF تستی ۲ با PyMuPDF تایید شد.")

    # 3. Test Golden Snapshot & Rollback
    toy_cv_id = "999101"
    SystemConfigRepo.add_allowed_sandbox_id(db, toy_cv_id)
    CvRecordRepo.upsert(db, toy_cv_id, source_url=f"https://iranoiljob.com/admin/job-management/cv/{toy_cv_id}", is_test_sandbox=True)

    mock_page = MockPage()
    res = SnapshotManager.capture_golden_snapshot(mock_page, toy_cv_id, original_file_path=str(pdf1))
    assert res["state_hash"] != ""
    assert res["field_count"] == 4
    print(f"[✓] پشتیبان طلایی ۴ لایه (JSON, HTML, PNG, PDF) برای رزومه {toy_cv_id} ثبت شد (هش: {res['state_hash'][:16]}...).")

    # 4. Simulate field modification
    mock_page.fields["education_degree"]["value"] = "phd_changed"
    assert mock_page.fields["education_degree"]["value"] == "phd_changed"

    # 5. Execute Rollback
    SnapshotManager.restore_golden_snapshot(mock_page, toy_cv_id)
    assert mock_page.fields["education_degree"]["value"] == "bachelor"
    print(f"[✓] آزمون موفق Rollback: مقدار فیلد تغییریافته دقیقاً به مقدار اولیه ('bachelor') بازگردانده شد.")

    db.close()
    print("\n[✓✓✓] تمامی آزمون‌های فاز ۱ (تولید داده مصنوعی و مدیریت بکاپ/رول‌بک) با موفقیت ۱۰۰٪ پاس شدند.")

if __name__ == "__main__":
    test_phase_1()
