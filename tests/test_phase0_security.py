import sys
import os
sys.path.insert(0, os.path.abspath("."))
sys.stdout.reconfigure(encoding='utf-8')

import pytest
from backend.database.db import init_db, SessionLocal
from backend.database.models import CvBackup, CvRecord
from backend.database.repository import SystemConfigRepo, CvBackupRepo, AuditLogRepo
from backend.security.sandbox_guard import enforce_edit_sandbox, SandboxSecurityError, BackupMissingError
from backend.security.credential_vault import CredentialVault

def test_phase_0_security_and_sandbox():
    print("\n--- [آزمون فاز ۰: راستی‌آزمایی دیتابیس و سد امنیتی ساندباکس] ---")
    
    # 1. Initialize DB
    init_db()
    db = SessionLocal()
    try:
        assert SystemConfigRepo.is_sandbox_mode(db) is True
        print("[✓] دیتابیس SQLite راه‌اندازی شد و ساندباکس به طور پیش‌فرض فعال است.")

        # 2. Add a toy CV ID
        test_toy_id = "999001"
        allowed = SystemConfigRepo.add_allowed_sandbox_id(db, test_toy_id)
        assert test_toy_id in allowed
        print(f"[✓] شناسه اسباب‌بازی {test_toy_id} به لیست مجاز اضافه شد: {allowed}")

        # 3. Test mock mutate function with decorator
        @enforce_edit_sandbox
        def mock_edit_action(cv_id: str, new_val: str):
            return f"Updated {cv_id} with {new_val}"

        # 4. Attempt to edit real production CV (e.g., 127122) -> MUST RAISE SandboxSecurityError!
        real_cv_id = "127122"
        blocked = False
        try:
            mock_edit_action(cv_id=real_cv_id, new_val="bad_data")
        except SandboxSecurityError as e:
            blocked = True
            print(f"[✓] تست موفق سد امنیتی: ویرایش رزومه واقعی {real_cv_id} مسدود شد:\n    {e}")

        assert blocked is True, "CRITICAL: enforce_edit_sandbox failed to block non-sandbox CV ID!"

        # 5. Attempt to edit toy CV without golden backup -> MUST RAISE BackupMissingError!
        unbacked_toy_id = "999888"
        SystemConfigRepo.add_allowed_sandbox_id(db, unbacked_toy_id)
        db.query(CvBackup).filter(CvBackup.cv_id == unbacked_toy_id).delete()
        db.commit()

        backup_blocked = False
        try:
            mock_edit_action(cv_id=unbacked_toy_id, new_val="data")
        except BackupMissingError as e:
            backup_blocked = True
            print(f"[✓] تست موفق سد پشتیبان‌گیری: ویرایش رزومه تستی بدون بکاپ طلایی مسدود شد:\n    {e}")

        assert backup_blocked is True, "CRITICAL: Allowed edit without golden backup!"

        # 6. Create CV record first (for foreign key), then create verified backup for toy CV and re-test edit -> MUST SUCCEED!
        from backend.database.repository import CvRecordRepo
        CvRecordRepo.upsert(db, unbacked_toy_id, source_url=f"https://iranoiljob.com/admin/job-management/cv/{unbacked_toy_id}", applicant_name="[TEST] رزومه آزمایشی", is_test_sandbox=True)

        CvBackupRepo.create(
            db=db,
            cv_id=unbacked_toy_id,
            dom_path="/tmp/mock.html",
            screenshot_path="/tmp/mock.png",
            form_state={"field": "old"},
            state_hash="mock_sha256"
        )
        result = mock_edit_action(cv_id=unbacked_toy_id, new_val="good_data")
        assert "Updated" in result
        print(f"[✓] تست موفق ویرایش رزومه اسباب‌بازی پس از ثبت بکاپ طلایی: {result}")

        # 7. Test Credential Vault DPAPI
        CredentialVault.store_credentials("test_mock_user@example.com", "SecretPass123!@#")
        u, p = CredentialVault.get_credentials()
        assert u == "test_mock_user@example.com"
        assert p == "SecretPass123!@#"
        print("[✓] رمزگذاری ویندوز (Windows Credential Manager / DPAPI) با موفقیت بررسی شد.")
        CredentialVault.clear_credentials()

        print("\n[✓✓✓] تمامی آزمون‌های فاز ۰ (زیرساخت، امنیت و سد قرنطینه) با موفقیت ۱۰۰٪ پاس شدند.")
    finally:
        db.close()

if __name__ == "__main__":
    test_phase_0_security_and_sandbox()
