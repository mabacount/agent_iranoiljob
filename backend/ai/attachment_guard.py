"""
Attachment Guard: Pre-parse file validator & content completeness checker (v2.1).

Prevents non-resume attachments (personal portrait photos, social-security insurance
screenshots, ID cards, pay stubs, corrupted files) from entering the heavy PDF/Vision
extraction pipeline, and scores resume completeness so partial attachments are flagged.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import List, Optional, Tuple

try:
    import fitz  # PyMuPDF
except ImportError:  # pragma: no cover
    fitz = None

from backend.schemas.canonical import AttachmentGuardResult

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".heic"}
INSURANCE_OR_NON_RESUME_KEYWORDS = [
    "سازمان تامین اجتماعی",
    "سابقه بیمه",
    "سوابق بیمه",
    "لیست بیمه",
    "فیش حقوقی",
    "حکم کارگزینی",
    "کارت ملی",
    "شناسنامه",
    "کارت پایان خدمت",
    "گواهی عدم سوء پیشینه",
    "تاییدیه تحصیلی",
    "ریز نمرات",
]

RESUME_SECTION_SIGNALS = {
    "identity_contact": [
        "موبایل", "تلفن", "همراه", "ایمیل", "پست الکترونیک", "@", "09",
        "phone", "mobile", "email", "contact", "address",
    ],
    "education": [
        "تحصیلات", "سوابق تحصیلی", "دانشگاه", "کارشناسی", "ارشد", "دکترا", "دیپلم", "رشته",
        "education", "university", "bachelor", "master", "degree", "b.sc", "m.sc",
    ],
    "experience": [
        "سوابق شغلی", "سابقه کار", "تجربیات کاری", "شرکت", "پروژه", "سمت",
        "experience", "employment", "work history", "career", "company", "position",
    ],
    "skills": [
        "مهارت", "نرم افزار", "نرم‌افزار", "دوره", "گواهینامه", "تخصص",
        "skills", "software", "certificates", "courses", "training",
    ],
}


def _detect_magic_kind(raw_head: bytes) -> str:
    if raw_head.startswith(b"%PDF"):
        return "pdf"
    if raw_head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if raw_head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if raw_head.startswith(b"RIFF") and b"WEBP" in raw_head[:16]:
        return "webp"
    return "unknown"


def _score_text_completeness(text: str) -> Tuple[float, List[str]]:
    """Scores how many core resume sections are detectable in extracted text."""
    low = (text or "").lower().replace("ي", "ی").replace("ك", "ک")
    hits = 0
    missing_hints: List[str] = []

    for section, keywords in RESUME_SECTION_SIGNALS.items():
        if any(kw in low for kw in keywords):
            hits += 1
        else:
            missing_hints.append(section)

    return round(hits / len(RESUME_SECTION_SIGNALS), 2), missing_hints


class AttachmentGuard:
    """Pre-parse gatekeeper for uploaded candidate attachments."""

    @staticmethod
    def inspect(
        file_path: Optional[str],
        original_filename: Optional[str] = None,
    ) -> AttachmentGuardResult:
        if not file_path or not os.path.exists(file_path):
            return AttachmentGuardResult(
                is_valid_resume=False,
                attachment_kind="missing_attachment",
                completeness_score=0.0,
                page_count=0,
                requires_vision=False,
                reason_fa="فایل پیوست رزومه در مسیر محلی یافت نشد.",
            )

        path = Path(file_path)
        file_size = path.stat().st_size
        if file_size < 100:
            return AttachmentGuardResult(
                is_valid_resume=False,
                attachment_kind="corrupt_or_unreadable",
                completeness_score=0.0,
                page_count=0,
                requires_vision=False,
                reason_fa="حجم فایل پیوست بسیار کم یا فایل خراب است.",
            )

        ext = path.suffix.lower()
        orig_ext = Path(original_filename).suffix.lower() if original_filename else ext
        raw_head = path.read_bytes()[:32]
        magic = _detect_magic_kind(raw_head)

        # 1. Misplaced personal photo or standalone image uploaded in CV attachment slot
        if magic in {"jpeg", "png", "webp"} or ext in IMAGE_EXTENSIONS or orig_ext in IMAGE_EXTENSIONS:
            orig_low = (original_filename or path.name).lower()
            if any(kw in orig_low for kw in ("bime", "insurance", "tamin", "screenshot", "screen")):
                return AttachmentGuardResult(
                    is_valid_resume=False,
                    attachment_kind="insurance_or_unrelated_screenshot",
                    completeness_score=0.0,
                    page_count=1,
                    requires_vision=False,
                    reason_fa="فایل پیوست یک اسکرین‌شات یا سند غیررزومه‌ای (بیمه/تصویر متفرقه) است و وارد پارس رزومه نمی‌شود.",
                )
            return AttachmentGuardResult(
                is_valid_resume=False,
                attachment_kind="personal_photo",
                completeness_score=0.0,
                page_count=1,
                requires_vision=False,
                reason_fa="فایل پیوست تصویر (احتمالاً عکس پرسنلی) است نه فایل PDF رزومه.",
            )

        # 2. Must be a readable PDF
        if magic != "pdf":
            return AttachmentGuardResult(
                is_valid_resume=False,
                attachment_kind="corrupt_or_unreadable",
                completeness_score=0.0,
                page_count=0,
                requires_vision=False,
                reason_fa="فرمت باینری فایل پیوست PDF معتبر نیست.",
            )

        if fitz is None:
            return AttachmentGuardResult(
                is_valid_resume=True,
                attachment_kind="valid_resume_pdf",
                completeness_score=0.5,
                page_count=1,
                requires_vision=True,
                reason_fa="PyMuPDF نصب نیست؛ فایل PDF برای پردازش Vision عبور داده شد.",
            )

        try:
            doc = fitz.open(str(path))
            page_count = len(doc)
            if page_count == 0:
                doc.close()
                return AttachmentGuardResult(
                    is_valid_resume=False,
                    attachment_kind="corrupt_or_unreadable",
                    completeness_score=0.0,
                    page_count=0,
                    requires_vision=False,
                    reason_fa="فایل PDF فاقد صفحه است.",
                )

            all_text_parts: List[str] = []
            first_page_image_count = 0
            for idx, page in enumerate(doc):
                all_text_parts.append(page.get_text("text") or "")
                if idx == 0:
                    first_page_image_count = len(page.get_images(full=False))
            doc.close()
        except Exception as exc:
            return AttachmentGuardResult(
                is_valid_resume=False,
                attachment_kind="corrupt_or_unreadable",
                completeness_score=0.0,
                page_count=0,
                requires_vision=False,
                reason_fa=f"فایل PDF آسیب‌دیده یا رمزگذاری‌شده است: {exc}",
            )

        full_text = "\n".join(all_text_parts).strip()
        norm_text = full_text.lower().replace("ي", "ی").replace("ك", "ک")
        clean_char_count = len(re.sub(r"\s+", "", full_text))

        # 3. Detect non-resume official documents (social security insurance, ID card, pay stub)
        matched_non_resume = [kw for kw in INSURANCE_OR_NON_RESUME_KEYWORDS if kw in norm_text]
        if matched_non_resume and clean_char_count < 1800:
            score_check, _ = _score_text_completeness(full_text)
            if score_check < 0.5:
                return AttachmentGuardResult(
                    is_valid_resume=False,
                    attachment_kind="insurance_or_unrelated_screenshot",
                    completeness_score=score_check,
                    page_count=page_count,
                    requires_vision=False,
                    reason_fa=f"فایل پیوست سند غیررزومه‌ای تشخیص داده شد ({', '.join(matched_non_resume[:2])}).",
                )

        # 4. Scanned / image-based PDF (low selectable text -> requires Multi-Page Vision)
        if clean_char_count < 80:
            warnings: List[str] = []
            if page_count == 1 and first_page_image_count == 1:
                warnings.append("PDF تک‌صفحه‌ای کاملاً تصویری است؛ احتمال عکس پرسنلی یا رزومه اسکن‌شده بررسی شود.")
            return AttachmentGuardResult(
                is_valid_resume=True,
                attachment_kind="scanned_resume_pdf",
                completeness_score=0.5,
                page_count=page_count,
                requires_vision=True,
                reason_fa="فایل PDF اسکن‌شده/تصویری است و باید با Vision چندصفحه‌ای خوانده شود.",
                warnings=warnings,
            )

        # 5. Text-based PDF -> check content completeness
        completeness, missing_sections = _score_text_completeness(full_text)
        if completeness < 0.5:
            return AttachmentGuardResult(
                is_valid_resume=True,
                attachment_kind="incomplete_attachment",
                completeness_score=completeness,
                page_count=page_count,
                requires_vision=False,
                reason_fa="فایل پیوست ناقص است و بخش‌های اصلی رزومه (هویت، تحصیلات یا سوابق) در آن کامل نیست.",
                warnings=[f"بخش‌های غایب در پیوست: {', '.join(missing_sections)}"],
            )

        return AttachmentGuardResult(
            is_valid_resume=True,
            attachment_kind="valid_resume_pdf",
            completeness_score=completeness,
            page_count=page_count,
            requires_vision=False,
            reason_fa="فایل پیوست PDF رزومه معتبر و قابل استخراج است.",
        )
