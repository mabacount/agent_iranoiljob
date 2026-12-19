"""
Sandbox & Mandatory HITL Guard for all site write/rollback operations.

Fixes Audit Bug #5:
- Extracts `cv_id` / `resume_id` reliably using `inspect.signature(func).bind_partial(*args, **kwargs)`
  regardless of whether the decorated function is a method (`self, cv_id`), free function,
  positional call, or keyword call.
- Enforces Mandatory Operator Approval Gate (`APPROVED_BY_OPERATOR`) before any live site write
  (unless explicitly invoked in rollback mode).
"""

from __future__ import annotations

import functools
import inspect
from typing import Any, Callable, Optional, Union

from backend.database.db import SessionLocal
from backend.database.repository import AuditLogRepo, CvBackupRepo, SystemConfigRepo
from backend.schemas.canonical import LocalPipelineStatus


class SandboxSecurityError(PermissionError):
    """Raised when a mutation is attempted on a non-sandbox CV ID while in sandbox mode."""


class BackupMissingError(RuntimeError):
    """Raised when a mutation is attempted without a verified pre-action golden backup."""


class OperatorApprovalMissingError(PermissionError):
    """Raised when a live write is attempted without explicit operator approval (HITL Gate)."""


def _extract_cv_id(func: Callable, args: tuple, kwargs: dict) -> str:
    """Reliably extracts `cv_id` or `resume_id` via `inspect.signature`."""
    try:
        sig = inspect.signature(func)
        bound = sig.bind_partial(*args, **kwargs)
        for param_name in ("cv_id", "resume_id"):
            if param_name in bound.arguments and bound.arguments[param_name] is not None:
                return str(bound.arguments[param_name]).strip()
    except Exception:
        pass

    for key in ("cv_id", "resume_id"):
        if key in kwargs and kwargs[key] is not None:
            return str(kwargs[key]).strip()

    raise ValueError(
        f"[خطای امنیتی] پارامتر `cv_id` یا `resume_id` در فراخوانی `{func.__name__}` یافت نشد."
    )


def _check_operator_approval(db: Any, cv_id_str: str) -> None:
    """
    Verifies Mandatory HITL Gate: the CV must be explicitly approved by a human operator
    (`APPROVED_BY_OPERATOR` or `WRITING_TO_SITE`) prior to live site write-back.
    """
    try:
        from backend.database.models import CvRecord
    except Exception:
        return

    record = db.query(CvRecord).filter(CvRecord.cv_id == cv_id_str).first()
    if record is None:
        return

    # Support both v2.1 `local_pipeline_status` and legacy `status` during wave transitions
    pipeline_status = getattr(record, "local_pipeline_status", None) or getattr(record, "status", None)
    allowed_write_states = {
        LocalPipelineStatus.APPROVED_BY_OPERATOR.value,
        LocalPipelineStatus.WRITING_TO_SITE.value,
        "APPROVED",  # Legacy compatibility before Wave 2 DB migration
    }
    if pipeline_status not in allowed_write_states:
        error_msg = (
            f"[قفل تایید اجباری اپراتور - HITL] اعمال تغییر زنده روی رزومه {cv_id_str} مسدود شد! "
            f"وضعیت فعلی پایپ‌لاین `{pipeline_status}` است؛ ابتدا باید تایید صریح اپراتور "
            f"(`{LocalPipelineStatus.APPROVED_BY_OPERATOR.value}`) ثبت شود."
        )
        AuditLogRepo.log(
            db=db,
            action_type="SECURITY_VIOLATION_HITL_APPROVAL_MISSING",
            status="BLOCKED",
            cv_id=cv_id_str,
            details={"error": error_msg, "current_status": str(pipeline_status)},
        )
        raise OperatorApprovalMissingError(error_msg)


def check_can_mutate(
    cv_id: Union[str, int],
    db: Any = None,
    require_operator_approval: bool = True,
    allow_rollback: bool = False,
) -> bool:
    """
    Validates whether `cv_id` is permitted for edit/mutation/rollback operations:
    1. If sandbox_mode is True, `cv_id` MUST be in `allowed_test_cv_ids`.
    2. A verified pre-action backup / golden snapshot MUST exist.
    3. Unless `allow_rollback=True` or `require_operator_approval=False`,
       explicit operator approval (`APPROVED_BY_OPERATOR`) MUST be recorded.
    """
    close_db = False
    if db is None:
        db = SessionLocal()
        close_db = True

    try:
        cv_id_str = str(cv_id).strip()
        if not cv_id_str:
            raise SandboxSecurityError("[خطای امنیتی] شناسه رزومه (`cv_id`) نامعتبر یا خالی است.")

        is_sandbox = SystemConfigRepo.is_sandbox_mode(db)
        allowed_ids = [str(x).strip() for x in (SystemConfigRepo.get_allowed_sandbox_ids(db) or [])]

        if is_sandbox and cv_id_str not in allowed_ids:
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
                details={"error": error_msg, "allowed_ids": allowed_ids},
            )
            raise SandboxSecurityError(error_msg)

        if not CvBackupRepo.has_verified_backup(db, cv_id_str):
            error_msg = (
                f"[خطای ایمنی داده] نسخه پشتیبان طلایی (Golden Backup) تاییدشده‌ای برای رزومه {cv_id_str} یافت نشد. "
                f"طبق پروتکل ایمنی، اعمال تغییر پیش از ثبت اسنپ‌شات ۹۰ روزه ممنوع است."
            )
            AuditLogRepo.log(
                db=db,
                action_type="SECURITY_VIOLATION_NO_BACKUP",
                status="BLOCKED",
                cv_id=cv_id_str,
                details={"error": error_msg},
            )
            raise BackupMissingError(error_msg)

        if require_operator_approval and not allow_rollback:
            _check_operator_approval(db, cv_id_str)

        return True
    finally:
        if close_db:
            db.close()


def enforce_edit_sandbox(
    _func: Optional[Callable] = None,
    *,
    require_operator_approval: bool = True,
    allow_rollback: bool = False,
) -> Callable:
    """
    Decorator for all site write/update/rollback operations.
    Supports both `@enforce_edit_sandbox` and `@enforce_edit_sandbox(allow_rollback=True)`.
    """

    def decorator(func: Callable) -> Callable:
        if inspect.iscoroutinefunction(func):
            @functools.wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                cv_id = _extract_cv_id(func, args, kwargs)
                check_can_mutate(
                    cv_id,
                    require_operator_approval=require_operator_approval,
                    allow_rollback=allow_rollback,
                )
                return await func(*args, **kwargs)

            return async_wrapper

        @functools.wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            cv_id = _extract_cv_id(func, args, kwargs)
            check_can_mutate(
                cv_id,
                require_operator_approval=require_operator_approval,
                allow_rollback=allow_rollback,
            )
            return func(*args, **kwargs)

        return sync_wrapper

    if _func is not None and callable(_func):
        return decorator(_func)
    return decorator
