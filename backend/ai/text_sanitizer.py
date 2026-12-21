"""
Global Free-Text Sanitizer (v2.1 — POL-GLB-03 + Strict No-Fabrication POL-GLB-01).

Scans ALL free-text fields across a resume:
- `descriptions.job_seeker_description_html` (درباره من)
- `descriptions.resume_description` (توضیحات)
- `descriptions.second_description`
- `descriptions.other_description`
- `job_experiences[].description` (شرح شغل)

Removes begging/financial-hardship language and irrelevant family/nepotism claims
WITHOUT fabricating or inventing any replacement job duties.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from backend.schemas.canonical import CanonicalResume, SanitizationChange, SanitizationResult

# Patterns for begging / financial-hardship / emotional pleas (POL-GLB-03)
BEGGING_PATTERNS: List[Tuple[str, str]] = [
    (r"(?:زیر|تحت)\s*پوشش\s*(?:کمیته(?:\s*امداد)?|بهزیستی)[^.!؟\n]*", "ادبیات معیشتی/کمیته"),
    (r"(?:تو\s*رو\s*خدا|توروخدا|بخدا|به\s*خدا|قسم\s*می[‌\s]?دم|التماس\s*می[‌\s]?کنم)[^.!؟\n]*", "ادبیات التماسی"),
    (r"(?:خیلی\s*)?(?:گرفتارم|بدبختم|مستاجرم|مستأجرم|اجاره[‌\s]?نشین(?:م|ی)?|بدهکارم|بیچاره[‌\s]?ام|مریض\s*دارم)[^.!؟\n]*", "ادبیات معیشتی"),
    (r"(?:نان[‌\s]?آور\s*خانواده|سرپرست\s*خانوار\s*بی[‌\s]?بضاعت|(?:بسیار|شدیدا|شدیداً|به\s*شدت|خیلی)\s*نیازمند\s*(?:به\s*)?کار|نیازمند\s*شدید\s*(?:به\s*)?کار)[^.!؟\n]*", "ادبیات معیشتی"),
    (r"(?:به\s*دلیل\s*)?(?:مشکلات\s*مالی|مشکلات\s*معیشتی|تنگدستی|فشار\s*مالی|قسط\s*و\s*بدهی)[^.!؟\n]*", "ادبیات معیشتی"),
    (r"(?:دست[‌\s]?بوس|خاک\s*پای|دعاتون\s*می[‌\s]?کنم|نذر\s*کردم)[^.!؟\n]*", "ادبیات التماسی/نذر"),
    (r"(?:کار\s*بدین|کار\s*بدید|هوامو\s*داشته\s*باشید|رحم\s*کنید|تقاضای\s*کمک\s*دارم)[^.!؟\n]*", "ادبیات التماسی"),
]

# Patterns for irrelevant family / nepotism claims (POL-GLB-03)
FAMILY_CLAIM_PATTERNS: List[Tuple[str, str]] = [
    (
        r"(?:پدربزرگم|پدرم|بابام|عموم|داییم|برادرم|شوهرم|پسرعموم|فامیلمون|آشنا\s*دارم)"
        r"[^.!؟\n]*(?:رئیس\s*دستگاه|شرکت\s*نفت|بازنشسته|حفار|مدیر|دکل|پالایشگاه|آشنا|پارتی)[^.!؟\n]*",
        "ادعای فامیلی/انتسابی نامرتبط",
    ),
]

ALL_SANITIZE_PATTERNS: List[Tuple[re.Pattern, str]] = [
    (re.compile(pat, flags=re.IGNORECASE), label)
    for pat, label in (BEGGING_PATTERNS + FAMILY_CLAIM_PATTERNS)
]


def _normalize_persian_chars(text: str) -> str:
    return text.replace("ي", "ی").replace("ك", "ک")


def _is_gibberish_or_junk(text: Optional[str]) -> Optional[str]:
    """
    Detects meaningless/gibberish text in course or job descriptions (e.g. 'ر ت', 'aaa', '---', '...').
    Returns a short reason label if junk, otherwise None.
    """
    if not text or not str(text).strip():
        return None
    plain = re.sub(r"<[^>]+>", "", _normalize_persian_chars(str(text))).strip()
    if not plain:
        return None

    # Punctuation-only or repeated single character (e.g. '...', '---', 'aaa', 'ررر')
    if re.fullmatch(r"[\W_.\-؟!،؛]+", plain) or len(set(plain.replace(" ", ""))) <= 1 and len(plain.replace(" ", "")) >= 2:
        return f"[متن بی‌معنی/نامعتبر] {plain[:60]}"

    # Disconnected 1-2 character tokens like 'ر ت' or 'ر تت' or 'ا ب ج'
    tokens = plain.split()
    if 1 <= len(tokens) <= 4 and all(len(tok) <= 2 for tok in tokens):
        if not (len(tokens) == 1 and re.fullmatch(r"[A-Za-z0-9#+]{2}", tokens[0])):
            return f"[متن بی‌معنی/ناقص] {plain[:60]}"

    # Very short meaningless filler (<= 3 chars, not a known acronym like Ex, AI, IT, C#, QA)
    if len(plain) <= 3 and not re.fullmatch(r"[A-Za-z0-9#+]{2,3}", plain):
        return f"[متن بی‌معنی/خیلی کوتاه] {plain[:60]}"

    return None


def sanitize_single_text(text: Optional[str], check_gibberish: bool = False) -> Tuple[Optional[str], List[str]]:
    """
    Sanitizes a single free-text field while strictly respecting `Strict No-Fabrication`.
    If all text was non-professional begging/family claims (or gibberish when `check_gibberish=True`),
    returns `(None, removed_phrases)`.
    """
    if not text or not str(text).strip():
        return text, []

    if check_gibberish:
        junk_label = _is_gibberish_or_junk(text)
        if junk_label:
            return None, [junk_label]

    working = _normalize_persian_chars(str(text))
    removed_phrases: List[str] = []

    for regex, label in ALL_SANITIZE_PATTERNS:
        matches = regex.findall(working)
        if matches:
            for m in matches:
                excerpt = m.strip() if isinstance(m, str) else str(m).strip()
                if excerpt:
                    removed_phrases.append(f"[{label}] {excerpt[:120]}")
            working = regex.sub(" ", working)

    if not removed_phrases:
        return text, []

    # Clean up empty HTML tags and extra whitespace left behind
    working = re.sub(r"<p>\s*</p>", "", working, flags=re.IGNORECASE)
    working = re.sub(r"[ \t]{2,}", " ", working)
    working = re.sub(r"\n{3,}", "\n\n", working)
    working = re.sub(r"\s+([.،؛!؟])", r"\1", working)
    cleaned = working.strip(" \t\n\r،؛.-")

    # Strip bare empty HTML wrappers
    plain_check = re.sub(r"<[^>]+>", "", cleaned).strip()
    if not plain_check:
        return None, removed_phrases

    return cleaned, removed_phrases


class GlobalFreeTextSanitizer:
    """Applies POL-GLB-03 across all free-text fields of a CanonicalResume."""

    @staticmethod
    def sanitize_resume(canonical: CanonicalResume) -> SanitizationResult:
        cleaned_fields: Dict[str, Optional[str]] = {}
        changes: List[SanitizationChange] = []

        free_text_targets = [
            ("descriptions.job_seeker_description_html", canonical.descriptions.job_seeker_description_html),
            ("descriptions.resume_description", canonical.descriptions.resume_description),
            ("descriptions.second_description", canonical.descriptions.second_description),
            ("descriptions.other_description", canonical.descriptions.other_description),
        ]

        for idx, exp in enumerate(canonical.job_experiences):
            if exp.description:
                free_text_targets.append((f"job_experiences[{idx}].description", exp.description, True))

        for idx, course in enumerate(canonical.course_documents):
            if course.description:
                free_text_targets.append((f"course_documents[{idx}].description", course.description, True))

        for item in free_text_targets:
            if len(item) == 3:
                field_path, orig_val, chk_junk = item
            else:
                field_path, orig_val = item
                chk_junk = False
            if not orig_val:
                continue
            cleaned_val, removed = sanitize_single_text(orig_val, check_gibberish=chk_junk)
            if removed:
                cleaned_fields[field_path] = cleaned_val
                changes.append(
                    SanitizationChange(
                        field_path=field_path,
                        removed_phrases=removed,
                        original_excerpt=orig_val[:200],
                        cleaned_excerpt=(cleaned_val or "")[:200],
                    )
                )

        return SanitizationResult(
            was_modified=(len(changes) > 0),
            cleaned_fields=cleaned_fields,
            changes=changes,
        )
