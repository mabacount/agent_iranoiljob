from typing import Dict, Any, Optional
from playwright.sync_api import Page
from backend.security.sandbox_guard import enforce_edit_sandbox
from backend.rpa.snapshot_manager import SnapshotManager
from backend.database.db import SessionLocal
from backend.database.repository import CvRecordRepo, AuditLogRepo

class CvWriter:
    """
    Handles form field population on the website, guarded by @enforce_edit_sandbox.
    Supports Dry-Run (visual green borders without clicking Save) and Rollback.
    """
    @staticmethod
    @enforce_edit_sandbox
    def write_fields_to_site(page: Page, cv_id: str, fields_to_write: Dict[str, str], dry_run: bool = True) -> Dict[str, Any]:
        """
        Populates approved fields into the live page.
        If dry_run is True, highlights fields with green borders and DOES NOT click save.
        """
        cv_id_str = str(cv_id)
        db = SessionLocal()

        injected_count = 0
        try:
            for field_key, value in fields_to_write.items():
                if value is None:
                    continue

                # Locate element by formcontrolname, id or name
                selector = f'[formcontrolname="{field_key}"], [name="{field_key}"], #{field_key}'
                el = page.query_selector(selector)
                if not el:
                    continue

                tag_name = page.evaluate("(el) => el.tagName.toLowerCase()", el)
                input_type = page.evaluate("(el) => el.type || ''", el).lower()

                # Value injection
                if tag_name == "select":
                    el.select_option(value=str(value))
                elif input_type in ["checkbox", "radio"]:
                    if str(value).lower() in ["true", "1", "yes"]:
                        el.check()
                    else:
                        el.uncheck()
                else:
                    el.fill(str(value))

                # Visual Feedback: Apply Green border for operator visual confirmation
                highlight_js = """
                (el) => {
                    el.style.border = '2px solid #10b981';
                    el.style.backgroundColor = '#ecfdf5';
                    el.style.transition = 'all 0.3s ease';
                }
                """
                page.evaluate(highlight_js, el)
                injected_count += 1

            if dry_run:
                AuditLogRepo.log(
                    db=db,
                    action_type="WRITE_DRY_RUN",
                    status="SUCCESS",
                    cv_id=cv_id_str,
                    details={"injected_count": injected_count, "fields": list(fields_to_write.keys())}
                )
                return {
                    "success": True,
                    "mode": "DRY_RUN",
                    "injected_count": injected_count,
                    "message": "مقادیر با کادر سبز در مرورگر پر شدند. دکمه ذخیره زده نشد (حالت شبیه‌سازی)."
                }
            else:
                # Live Write Mode on Sandbox CV: Click Save button
                save_btn_selector = 'button[type="submit"], button:has-text("ذخیره"), button:has-text("ویرایش")'
                save_btn = page.query_selector(save_btn_selector)
                if save_btn:
                    save_btn.click()
                    page.wait_for_timeout(2500)

                CvRecordRepo.update_status(db, cv_id_str, "COMPLETED")
                AuditLogRepo.log(
                    db=db,
                    action_type="LIVE_WRITE",
                    status="SUCCESS",
                    cv_id=cv_id_str,
                    details={"injected_count": injected_count, "saved": True}
                )
                return {
                    "success": True,
                    "mode": "LIVE_WRITE",
                    "injected_count": injected_count,
                    "message": "تغییرات با موفقیت در سایت ثبت و ذخیره گردید."
                }
        finally:
            db.close()

    @staticmethod
    @enforce_edit_sandbox
    def rollback(page: Page, cv_id: str) -> Dict[str, Any]:
        """
        Executes one-click rollback to the original pre-action snapshot.
        """
        cv_id_str = str(cv_id)
        db = SessionLocal()
        try:
            SnapshotManager.restore_golden_snapshot(page, cv_id_str)
            CvRecordRepo.update_status(db, cv_id_str, "ROLLED_BACK")
            return {
                "success": True,
                "message": f"تمامی فیلدهای رزومه {cv_id_str} با موفقیت به مقادیر نسخه پشتیبان بازگردانده شدند."
            }
        finally:
            db.close()
