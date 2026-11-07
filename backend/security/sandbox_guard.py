import functools
import inspect
from typing import Callable, Any
from backend.database.db import SessionLocal
from backend.database.repository import SystemConfigRepo, CvBackupRepo, AuditLogRepo

class SandboxSecurityError(PermissionError):
    """Raised when a mutation is attempted on a non-sandbox CV ID while in sandbox mode."""
    pass

class BackupMissingError(RuntimeError):
    """Raised when a mutation is attempted without a verified pre-action golden backup."""
    pass

def check_can_mutate(cv_id: str, db=None) -> bool:
    """
    Validates whether the given cv_id is permitted for edit/mutation operations:
    1. If sandbox_mode is True, cv_id MUST be in allowed_test_cv_ids.
    2. A verified backup MUST exist on disk & database.
    """
    close_db = False
    if db is None:
        db = SessionLocal()
        close_db = True

    try:
        cv_id_str = str(cv_id)
        is_sandbox = SystemConfigRepo.is_sandbox_mode(db)
        allowed_ids = SystemConfigRepo.get_allowed_sandbox_ids(db)

        if is_sandbox:
            if cv_id_str not in allowed_ids:
                error_msg = (
                    f"[خطای امنیتی بحرانی - سد قرنطینه] تلاش برای ویرایش رزومه واقعی شناسه {cv_id_str}! "
                    f"سیستم در حالت ساندباکس (ایمن) فعال است و صرفاً و منحصراً مجاز به ویرایش شناسه‌های تستی "
                    f"{allowed_ids} می‌باشد."
                )
                AuditLogRepo.log(
                    db=db,
                    action_type="SECURITY_VIOLATION_MUTATION_BLOCKED",
                    status="BLOCKED",
                    cv_id=cv_id_str,
                    details={"error": error_msg, "allowed_ids": allowed_ids}
                )
                raise SandboxSecurityError(error_msg)

        # Check Golden Snapshot existence
        if not CvBackupRepo.has_verified_backup(db, cv_id_str):
            error_msg = (
                f"[خطای ایمنی داده] نسخه پشتیبان طلایی (Golden Backup) تاییدشده‌ای برای رزومه {cv_id_str} یافت نشد. "
                f"طبق پروتکل ایمنی، اعمال تغییر پیش از ثبت ۴ لایه بکاپ ممنوع است."
            )
            AuditLogRepo.log(
                db=db,
                action_type="SECURITY_VIOLATION_NO_BACKUP",
                status="BLOCKED",
                cv_id=cv_id_str,
                details={"error": error_msg}
            )
            raise BackupMissingError(error_msg)

        return True
    finally:
        if close_db:
            db.close()

def enforce_edit_sandbox(func: Callable) -> Callable:
    """
    Decorator for all RPA write/update/delete operations.
    Guarantees that no production CV can ever be touched.
    """
    if inspect.iscoroutinefunction(func):
        @functools.wraps(func)
        async def async_wrapper(*args, **kwargs):
            cv_id = kwargs.get("cv_id")
            if cv_id is None and len(args) > 0:
                cv_id = args[0]
            check_can_mutate(str(cv_id))
            return await func(*args, **kwargs)
        return async_wrapper
    else:
        @functools.wraps(func)
        def sync_wrapper(*args, **kwargs):
            cv_id = kwargs.get("cv_id")
            if cv_id is None and len(args) > 0:
                cv_id = args[0]
            check_can_mutate(str(cv_id))
            return func(*args, **kwargs)
        return sync_wrapper
