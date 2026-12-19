"""
Decoupled Vision Moderation Gate for Profile Photos (v2.1 — POL-GLB-04 + G02.5).

Strict architectural guarantees:
1. Completely decoupled from resume text evaluation.
2. Strictly 2 outputs: `approve` or `remove`.
3. Removing an inappropriate photo NEVER rejects a valid resume (`approved_photo_removed`).
4. On `remove`:
   - Archives the original photo + removal reason in 90-day `ResumeSnapshot` (`PHOTO_REMOVED_ARCHIVE`).
   - Because no live photo-delete endpoint existed in HAR (G02.5), runs behind Feature Flag
     `ENABLE_LIVE_PHOTO_DELETE=False` and enqueues a `PHOTO_DELETE` entry in `ManualActionQueue`.
"""

from __future__ import annotations

import base64
import json
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Dict, Optional
import requests

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None

from backend.config import BACKUP_DIR, ENABLE_LIVE_PHOTO_DELETE, SNAPSHOT_RETENTION_DAYS
from backend.database.repository import ManualActionRepo, SnapshotRepo
from backend.schemas.canonical import PhotoModerationResult
from backend.security.system_logger import SystemLogger

REMOVED_PHOTOS_DIR: Path = BACKUP_DIR / "removed_photos"

PHOTO_MODERATION_PROMPT = (
    "شما ممیز مستقل عکس پروفایل در پلتفرم استخدامی صنعت نفت و گاز (ایران اویل جاب) هستید.\n"
    "فقط یکی از دو تصمیم دقیق `approve` یا `remove` را برگردانید:\n"
    "- `remove`: عکس با زیرپوش/لباس نامتعارف یا لباس استراحت کمپ، چهره کاملاً نامشخص/تار/برعکس، "
    "عکس متن/اسکرین‌شات/آگهی، یا تصویر غیرحرفه‌ای خارج از شئونات رزومه.\n"
    "- `approve`: عکس پرسنلی یا نیم‌تنه متعارف و حرفه‌ای (حتی با لباس کار صنعتی/کلاه ایمنی).\n"
    "خروجی را صرفاً به‌صورت JSON با کلیدهای `decision` (`approve` یا `remove`), "
    "`confidence` (عدد 0 تا 1) و `reason_fa` (دلیل کوتاه فارسی) برگردانید."
)


class DecoupledPhotoModerator:
    """Single-responsibility profile photo moderation gate."""

    @staticmethod
    def _download_photo_bytes(url: str, timeout: int = 15) -> Optional[bytes]:
        try:
            res = requests.get(url, timeout=timeout)
            if res.status_code == 200 and res.content and len(res.content) > 100:
                return res.content
        except Exception as exc:
            SystemLogger.warning(f"عدم موفقیت در دانلود عکس پروفایل ({url}): {exc}", module="PHOTO_MOD")
        return None

    @staticmethod
    def _basic_image_sanity(image_bytes: bytes) -> Optional[str]:
        """Fast deterministic checks before invoking Vision LLM."""
        if Image is None:
            return None
        try:
            img = Image.open(BytesIO(image_bytes))
            w, h = img.size
            if w < 60 or h < 60:
                return "کیفیت و ابعاد عکس پروفایل بسیار پایین و غیرقابل تشخیص است."
            aspect = max(w, h) / max(min(w, h), 1)
            if aspect > 4.0:
                return "نسبت ابعاد تصویر غیرمتعارف است (احتمالاً بنر یا اسکرین‌شات)."
        except Exception:
            return "فایل عکس پروفایل آسیب‌دیده یا غیرقابل نمایش است."
        return None

    @classmethod
    def _archive_removed_photo(
        cls,
        db: Any,
        cv_id: str,
        profile_image_url: str,
        image_bytes: Optional[bytes],
        reason_fa: str,
    ) -> Optional[str]:
        """Archives removed photo + reason in 90-day pre_edit_snapshot & disk backup."""
        REMOVED_PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        saved_path: Optional[str] = None
        if image_bytes:
            file_path = REMOVED_PHOTOS_DIR / f"{cv_id}_{ts}.jpg"
            file_path.write_bytes(image_bytes)
            saved_path = str(file_path)

        if db is not None:
            SnapshotRepo.create_snapshot(
                db=db,
                cv_id=str(cv_id),
                snapshot_type="PHOTO_REMOVED_ARCHIVE",
                archived_photo_url=profile_image_url,
                archived_photo_path=saved_path,
                photo_removal_reason=reason_fa,
                retention_days=SNAPSHOT_RETENTION_DAYS,
            )
            if not ENABLE_LIVE_PHOTO_DELETE:
                ManualActionRepo.enqueue_action(
                    db=db,
                    cv_id=str(cv_id),
                    action_type="PHOTO_DELETE",
                    current_value=profile_image_url,
                    recommended_value="REMOVE",
                    reason_fa=reason_fa,
                    policy_id="POL-GLB-04",
                    payload={
                        "profileImageUrl": profile_image_url,
                        "archived_photo_path": saved_path,
                    },
                )
        return saved_path

    @classmethod
    def moderate(
        cls,
        cv_id: str,
        profile_image_url: Optional[str],
        db: Any = None,
        vision_evaluator: Optional[Callable[[str, str], Dict[str, Any]]] = None,
        image_bytes: Optional[bytes] = None,
    ) -> PhotoModerationResult:
        """
        Evaluates a candidate's profile photo independently of resume text.
        `vision_evaluator(image_b64, prompt)` is an optional callable injected by the AI client.
        """
        if not profile_image_url or not str(profile_image_url).strip():
            return PhotoModerationResult(
                has_photo=False,
                profile_image_url=None,
                decision="approve",
                reason_fa="عکس پروفایل ثبت نشده است (اختیاری).",
                confidence=1.0,
                queued_for_manual_action=False,
            )

        url = str(profile_image_url).strip()
        raw_bytes = image_bytes if image_bytes is not None else cls._download_photo_bytes(url)
        if not raw_bytes:
            # Cannot verify photo due to network error -> do NOT blindly remove
            return PhotoModerationResult(
                has_photo=True,
                profile_image_url=url,
                decision="approve",
                reason_fa="امکان دانلود تصویر برای بررسی Vision فراهم نشد؛ عکس دست‌نخورده حفظ شد.",
                confidence=None,
                queued_for_manual_action=False,
            )

        # 1. Fast deterministic image sanity check
        sanity_issue = cls._basic_image_sanity(raw_bytes)
        if sanity_issue:
            archived_path = cls._archive_removed_photo(db, cv_id, url, raw_bytes, sanity_issue)
            return PhotoModerationResult(
                has_photo=True,
                profile_image_url=url,
                decision="remove",
                reason_fa=sanity_issue,
                confidence=0.95,
                queued_for_manual_action=(not ENABLE_LIVE_PHOTO_DELETE),
                archived_snapshot_path=archived_path,
            )

        # 2. Optional Vision LLM check
        if vision_evaluator is not None:
            try:
                b64 = base64.b64encode(raw_bytes).decode("ascii")
                verdict = vision_evaluator(b64, PHOTO_MODERATION_PROMPT) or {}
                raw_dec = str(verdict.get("decision", "approve")).strip().lower()
                decision = "remove" if raw_dec == "remove" else "approve"
                reason_fa = str(verdict.get("reason_fa") or "").strip()
                conf = verdict.get("confidence")
                conf_val = float(conf) if conf is not None else None

                if decision == "remove":
                    reason_final = reason_fa or "عدم انطباق عکس پروفایل با شئونات حرفه‌ای رزومه."
                    archived_path = cls._archive_removed_photo(db, cv_id, url, raw_bytes, reason_final)
                    return PhotoModerationResult(
                        has_photo=True,
                        profile_image_url=url,
                        decision="remove",
                        reason_fa=reason_final,
                        confidence=conf_val,
                        queued_for_manual_action=(not ENABLE_LIVE_PHOTO_DELETE),
                        archived_snapshot_path=archived_path,
                    )

                return PhotoModerationResult(
                    has_photo=True,
                    profile_image_url=url,
                    decision="approve",
                    reason_fa=reason_fa or "عکس پروفایل توسط ماژول مستقل Vision تایید شد.",
                    confidence=conf_val,
                    queued_for_manual_action=False,
                )
            except Exception as exc:
                SystemLogger.warning(f"خطا در ارزیابی Vision عکس پروفایل {cv_id}: {exc}", module="PHOTO_MOD")

        return PhotoModerationResult(
            has_photo=True,
            profile_image_url=url,
            decision="approve",
            reason_fa="عکس پروفایل سالم تشخیص داده شد.",
            confidence=None,
            queued_for_manual_action=False,
        )
