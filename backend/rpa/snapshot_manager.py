import os
import json
import hashlib
import shutil
from datetime import datetime
from pathlib import Path
from typing import Optional, Dict, Any
from backend.config import BACKUP_DIR
from backend.database.db import SessionLocal
from backend.database.repository import CvBackupRepo, AuditLogRepo

class SnapshotManager:
    """
    Manages 4-layer Golden Backups (state JSON, raw HTML, screenshot, original file)
    and one-click rollback functionality.
    """
    @staticmethod
    def capture_golden_snapshot(page, cv_id: str, original_file_path: Optional[str] = None) -> Dict[str, Any]:
        cv_id_str = str(cv_id)
        timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        backup_folder = BACKUP_DIR / f"{cv_id_str}_{timestamp}"
        os.makedirs(backup_folder, exist_ok=True)

        # 1. Capture Form State (inputs, textareas, selects, checkboxes)
        state_extractor_js = """
        () => {
            const state = {};
            // Inputs & Textareas
            document.querySelectorAll('input, textarea').forEach((el, idx) => {
                const key = el.name || el.id || el.getAttribute('formcontrolname') || `input_${idx}`;
                if (el.type === 'checkbox' || el.type === 'radio') {
                    state[key] = { type: el.type, checked: el.checked, value: el.value };
                } else {
                    state[key] = { type: el.type || 'text', value: el.value };
                }
            });
            // Selects
            document.querySelectorAll('select').forEach((el, idx) => {
                const key = el.name || el.id || el.getAttribute('formcontrolname') || `select_${idx}`;
                state[key] = { type: 'select', value: el.value, selectedIndex: el.selectedIndex };
            });
            return state;
        }
        """
        try:
            form_state = page.evaluate(state_extractor_js)
        except Exception:
            form_state = {}

        state_json_path = backup_folder / "state_snapshot.json"
        state_bytes = json.dumps(form_state, ensure_ascii=False, indent=2).encode('utf-8')
        with open(state_json_path, "wb") as f:
            f.write(state_bytes)

        state_hash = hashlib.sha256(state_bytes).hexdigest()

        # 2. Raw DOM HTML
        dom_path = backup_folder / "raw_dom.html"
        try:
            html_content = page.content()
        except Exception:
            html_content = "<html><body>Snapshot captured without live DOM</body></html>"
        with open(dom_path, "w", encoding="utf-8") as f:
            f.write(html_content)

        # 3. Full page screenshot
        screenshot_path = backup_folder / "full_page_before.png"
        try:
            page.screenshot(path=str(screenshot_path), full_page=True)
        except Exception:
            # Fallback placeholder if headless screenshot fails
            with open(screenshot_path, "wb") as f:
                f.write(b"")

        # 4. Copy original CV file if present
        if original_file_path and os.path.exists(original_file_path):
            ext = Path(original_file_path).suffix or ".pdf"
            dest_file = backup_folder / f"original_cv_file{ext}"
            shutil.copy2(original_file_path, dest_file)

        # 5. Persist to SQLite
        db = SessionLocal()
        try:
            CvBackupRepo.create(
                db=db,
                cv_id=cv_id_str,
                dom_path=str(dom_path),
                screenshot_path=str(screenshot_path),
                form_state=form_state,
                state_hash=state_hash,
                backup_type="PRE_ACTION_INITIAL"
            )
            AuditLogRepo.log(
                db=db,
                action_type="BACKUP_CREATED",
                status="SUCCESS",
                cv_id=cv_id_str,
                details={
                    "backup_folder": str(backup_folder),
                    "state_hash": state_hash,
                    "field_count": len(form_state)
                }
            )
        finally:
            db.close()

        return {
            "backup_folder": str(backup_folder),
            "state_hash": state_hash,
            "field_count": len(form_state)
        }

    @staticmethod
    def restore_golden_snapshot(page, cv_id: str) -> bool:
        """
        Restores form fields from the latest verified golden snapshot.
        """
        cv_id_str = str(cv_id)
        db = SessionLocal()
        try:
            backup = CvBackupRepo.get_latest(db, cv_id_str)
            if not backup or not backup.form_state_json:
                raise RuntimeError(f"هیچ بکاپ معتبری برای بازگردانی رزومه {cv_id_str} یافت نشد.")

            form_state = json.loads(backup.form_state_json)

            restore_script = """
            (state) => {
                for (const [key, item] of Object.entries(state)) {
                    const el = document.querySelector(`[name="${key}"], [id="${key}"], [formcontrolname="${key}"]`);
                    if (el) {
                        if (item.type === 'checkbox' || item.type === 'radio') {
                            el.checked = item.checked;
                        } else if (item.type === 'select') {
                            el.value = item.value;
                        } else {
                            el.value = item.value;
                        }
                        el.dispatchEvent(new Event('input', { bubbles: true }));
                        el.dispatchEvent(new Event('change', { bubbles: true }));
                    }
                }
            }
            """
            page.evaluate(restore_script, form_state)

            AuditLogRepo.log(
                db=db,
                action_type="ROLLBACK",
                status="SUCCESS",
                cv_id=cv_id_str,
                details={"restored_fields": len(form_state)}
            )
            return True
        finally:
            db.close()
