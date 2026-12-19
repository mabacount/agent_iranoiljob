"""
IranOilJob Business Rules Engine (Production 1 — v2.1).

Implements the complete deterministic + AI hybrid adjudication matrix:
- 6 official SiteResumeStatus codes (60, 30, 40, 50, 10, 20) & 19 AppSubStatus tags.
- 4 mandatory fields union check across site + AI-extracted PDF data.
- VIP-Safe empty/incomplete profile routing -> `30 / empty_profile_nudge` (NEVER immediate reject!).
- Rig career ladder verification (`POL-CND-06`) -> `30 / rig_ladder_incomplete`.
- Non-oil homonym detection (`POL-CND-07`) -> `40 / hitl_suggested_reject` (never silent reject without HITL).
- `POL-CND-10` (`isOilTag`) Production 1 locked rule:
    * NEVER granted to 100% operational oil/rig roles (Company Man, Drilling Area Manager, Driller, Toolpusher, Roughneck, etc.) — deferred to future backlog.
    * Evaluated EXCLUSIVELY for cross-industry roles (project control, HSE, civil, mechanical, electrical, welding, technical technicians) based on actual operational/EPC oil & gas experience substance (beyond title).
    * Always queued in `manual_actions_required` behind `ENABLE_LIVE_OIL_TAG_WRITE=false`.
- `StatusLog` bounce-count escalation (>= 3 bounces -> `50 / supervisor_review`).
- Decoupled Photo Moderation integration:
    * If resume text is healthy & photo decision == "remove" -> `10 / approved_photo_removed` (+ manual photo-delete action when `ENABLE_LIVE_PHOTO_DELETE=false`).
    * If resume text has defects & photo decision == "remove" -> queue photo removal + stop/route for text defects.
- `PILOT_MODE=true` guardrail: intercepts auto-approval / major edits into QA (`50 / ai_major_edit_qa` or `40 / hitl_red_flag`).
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from backend.config import (
    CONFIDENCE_THRESHOLD,
    ENABLE_LIVE_OIL_TAG_WRITE,
    ENABLE_LIVE_PHOTO_DELETE,
    PILOT_MODE,
)
from backend.schemas.canonical import (
    AppSubStatus,
    AttachmentGuardResult,
    CanonicalResume,
    PhotoModerationResult,
    RuleCheckItem,
    RulesEvaluationReport,
    SUB_STATUS_TO_SITE_STATUS,
    SanitizationResult,
    SiteResumeStatus,
)

# 100% operational oil/gas/drilling roles excluded from `isOilTag` in Production 1 (POL-CND-10)
PURE_OIL_OPERATIONAL_KEYWORDS: Tuple[str, ...] = (
    "کمپانی من",
    "کمپانی‌من",
    "company man",
    "drilling area manager",
    "مدیر منطقه حفاری",
    "رئیس دستگاه حفاری",
    "toolpusher",
    "تولپوشر",
    "حفار",
    "driller",
    "سکوبان",
    "roughneck",
    "دکل‌بان",
    "دکل بان",
    "derrickman",
    "گل‌شناس",
    "mud engineer",
    "مهندس حفاری",
    "drilling engineer",
    "مهندس بهره‌برداری",
    "مهندس مخزن",
    "reservoir engineer",
    "پتروفیزیک",
    "مهندس نفت",
    "petroleum engineer",
    "کارشناس دکل",
    "سرپرست دکل",
    "چاه‌پیمایی",
    "wireline",
    "سیمان‌کاری چاه",
    "wellhead",
)

# Cross-industry roles eligible for `isOilTag` ONLY when substantive oil/gas/EPC experience exists
CROSS_INDUSTRY_ELIGIBLE_KEYWORDS: Tuple[str, ...] = (
    "کنترل پروژه",
    "project control",
    "برنامه‌ریزی و کنترل پروژه",
    "hse",
    "ایمنی",
    "بهداشت و محیط زیست",
    "عمران",
    "civil",
    "مکانیک",
    "mechanical",
    "برق",
    "ابزار دقیق",
    "instrument",
    "جوشکار",
    "welder",
    "لوله‌کش",
    "piping",
    "تکنسین",
    "technician",
    "بازرس فنی",
    "qc",
    "qa",
    "تدارکات",
    "procurement",
    "حسابدار",
    "مالی",
    "منابع انسانی",
    "اداری",
    "راننده",
    "آشپز",
    "تاسیسات",
    "کامپیوتر",
    "it",
)

# Substance keywords proving real operational/EPC oil, gas, petrochemical, or rig experience
OIL_GAS_SUBSTANCE_KEYWORDS: Tuple[str, ...] = (
    "پالایشگاه",
    "پتروشیمی",
    "دکل حفاری",
    "حفاری",
    "پارس جنوبی",
    "عسلویه",
    "مناطق نفت‌خیز",
    "نفتخیز",
    "شرکت ملی نفت",
    "شرکت ملی حفاری",
    "نفت فلات قاره",
    "پالایش گاز",
    "فازهای پارس",
    "epc",
    "offshore",
    "onshore",
    "refinery",
    "petrochemical",
    "oil & gas",
    "oil and gas",
    "nioc",
    "nidc",
    "iooc",
    "pogc",
    "خطوط لوله نفت",
    "تاسیسات سرچاهی",
    "بهره‌برداری نفت",
    "بهره‌برداری گاز",
)

# Non-oil homonym false-positives (POL-CND-07)
NON_OIL_HOMONYM_KEYWORDS: Tuple[str, ...] = (
    "پمپ بنزین",
    "جایگاه سوخت",
    "تعویض روغنی",
    "اتوسرویس",
    "مکانیک خودرو",
    "تعمیرگاه ماشین",
    "سوپرمارکت",
    "فروشنده لباس",
    "آرایشگر",
    "پیک موتوری",
    "اسنپ",
    "تپسی",
    "نانوایی",
    "کافه",
    "باریستا",
    "املاک",
    "مشاور املاک",
)

# Rig career ladder senior titles requiring verified prior rig progression (POL-CND-06)
SENIOR_RIG_TITLES: Tuple[str, ...] = (
    "حفار",
    "driller",
    "کمک حفار",
    "assistant driller",
    "تولپوشر",
    "toolpusher",
    "رئیس دستگاه",
    "کمپانی من",
    "کمپانی‌من",
    "company man",
    "دکل‌بان",
    "derrickman",
)


def _norm(text: Optional[str]) -> str:
    if not text:
        return ""
    return str(text).replace("ي", "ی").replace("ك", "ک").strip().lower()


def _contains_any(text: str, keywords: Tuple[str, ...]) -> Optional[str]:
    norm_t = _norm(text)
    for kw in keywords:
        if _norm(kw) in norm_t:
            return kw
    return None


class RulesEngine:
    """
    Production 1 v2.1 Business Rules Adjudicator.
    Produces a structured `RulesEvaluationReport` mapping directly onto the 6 official
    site statuses and 19 internal `AppSubStatus` tags.
    """

    @classmethod
    def evaluate(
        cls,
        canonical: CanonicalResume,
        ai_result: Optional[Dict[str, Any]] = None,
        attachment_guard: Optional[AttachmentGuardResult] = None,
        photo_result: Optional[PhotoModerationResult] = None,
        sanitization_result: Optional[SanitizationResult] = None,
        applied_policy_ids: Optional[List[str]] = None,
        is_major_edit: bool = False,
        has_conflicts: bool = False,
        auto_filled_count: int = 0,
        pilot_mode: Optional[bool] = None,
    ) -> RulesEvaluationReport:
        active_pilot = PILOT_MODE if pilot_mode is None else bool(pilot_mode)
        ai_data = ai_result or {}
        checks: List[RuleCheckItem] = []
        manual_actions: List[Dict[str, Any]] = []
        policy_ids = list(applied_policy_ids or [])

        # ------------------------------------------------------------------
        # 1. Bounce count from StatusLog (repeated back-and-forth)
        # ------------------------------------------------------------------
        bounce_count = sum(
            1
            for log in (canonical.status_logs or [])
            if log.new_status in (
                SiteResumeStatus.AWAITING_USER_ANSWER,
                SiteResumeStatus.AWAITING_CONFIRMATION,
                SiteResumeStatus.ADMIN_REJECTED,
            )
        )
        if bounce_count >= 3:
            checks.append(
                RuleCheckItem(
                    code="BOUNCE_LIMIT_EXCEEDED",
                    status="WARN",
                    message_fa=f"این رزومه {bounce_count} بار در چرخه بررسی/برگشت قرار گرفته است؛ نیازمند بررسی سرپرست.",
                    policy_id="POL-GLB-04",
                    details={"bounce_count": bounce_count},
                )
            )
        else:
            checks.append(
                RuleCheckItem(
                    code="BOUNCE_COUNT_OK",
                    status="PASS",
                    message_fa=f"تعداد رفت‌وبرگشت‌های قبلی رزومه ({bounce_count}) در محدوده عادی است.",
                    details={"bounce_count": bounce_count},
                )
            )

        # ------------------------------------------------------------------
        # 2. Decoupled Photo Moderation Gate (separate from text judgment!)
        # ------------------------------------------------------------------
        photo_removed = bool(photo_result and photo_result.decision == "remove")
        if photo_removed:
            reason_fa = (photo_result.reason_fa if photo_result else "") or "تصویر پروفایل نامناسب تشخیص داده شد."
            checks.append(
                RuleCheckItem(
                    code="PHOTO_MODERATION_REMOVE",
                    status="WARN",
                    message_fa=f"عکس پروفایل باید حذف شود: {reason_fa}",
                    policy_id="POL-CND-09",
                    details={
                        "archived_path": getattr(photo_result, "archived_photo_path", None),
                        "live_delete_enabled": ENABLE_LIVE_PHOTO_DELETE,
                    },
                )
            )
            if not ENABLE_LIVE_PHOTO_DELETE:
                manual_actions.append(
                    {
                        "action_type": "manual_photo_delete",
                        "title_fa": "حذف دستی عکس پروفایل در پنل سایت",
                        "reason_fa": reason_fa,
                        "feature_flag": "ENABLE_LIVE_PHOTO_DELETE=false",
                        "archived_photo_path": getattr(photo_result, "archived_photo_path", None),
                    }
                )
        else:
            checks.append(
                RuleCheckItem(
                    code="PHOTO_MODERATION_OK",
                    status="PASS",
                    message_fa="وضعیت عکس پروفایل تایید شده (یا بدون عکس) است.",
                    policy_id="POL-CND-09",
                )
            )

        # ------------------------------------------------------------------
        # 3. Free-Text Sanitization Check (POL-GLB-03)
        # ------------------------------------------------------------------
        if sanitization_result and sanitization_result.was_modified:
            checks.append(
                RuleCheckItem(
                    code="FREE_TEXT_SANITIZED",
                    status="WARN",
                    message_fa=f"ادبیات غیرحرفه‌ای/معیشتی یا ادعای فامیلی در {len(sanitization_result.changes)} فیلد متنی پاکسازی شد.",
                    policy_id="POL-GLB-03",
                    details={"changed_fields": list(sanitization_result.cleaned_fields.keys())},
                )
            )

        # ------------------------------------------------------------------
        # 4. 4 Mandatory Fields Union Check (Site + AI-extracted PDF)
        # ------------------------------------------------------------------
        ai_fields = ai_data.get("fields") or {}

        def _has_value(site_val: Any, ai_key: str) -> bool:
            if site_val is not None and str(site_val).strip():
                return True
            f_obj = ai_fields.get(ai_key) or {}
            pdf_v = f_obj.get("pdf_value")
            conf = float(f_obj.get("confidence", 0.0) or 0.0)
            return bool(pdf_v is not None and str(pdf_v).strip() and conf >= CONFIDENCE_THRESHOLD)

        has_identity = bool(
            (canonical.identity.first_name and canonical.identity.last_name)
            or canonical.identity.full_name
            or _has_value(None, "fullName")
        )
        has_occupation = _has_value(canonical.career.occupation_title, "occupationTitle")
        has_contact = bool(
            canonical.contact.mobile
            or canonical.contact.email
            or _has_value(None, "mobile")
            or _has_value(None, "email")
        )
        has_education = bool(
            len(canonical.educational_records) > 0
            or len(ai_data.get("extracted_educations") or []) > 0
            or _has_value(None, "education")
        )
        has_experience = bool(
            len(canonical.job_experiences) > 0
            or len(ai_data.get("extracted_experiences") or []) > 0
            or _has_value(None, "jobExperience")
        )
        has_skills = bool(
            len(canonical.skills) > 0
            or len(ai_data.get("extracted_skills") or []) > 0
        )

        missing_mandatory: List[str] = []
        if not has_identity:
            missing_mandatory.append("نام و نام خانوادگی")
        if not has_occupation:
            missing_mandatory.append("عنوان شغلی اصلی")
        if not has_contact:
            missing_mandatory.append("اطلاعات تماس (موبایل یا ایمیل)")
        if not (has_education or has_experience):
            missing_mandatory.append("سوابق تحصیلی یا سوابق شغلی")

        is_completely_empty_profile = (
            not has_occupation and not has_education and not has_experience
        )

        if missing_mandatory:
            checks.append(
                RuleCheckItem(
                    code="MANDATORY_FIELDS_MISSING",
                    status="FAIL",
                    message_fa=f"فیلدهای الزامی ناقص هستند: {'، '.join(missing_mandatory)}.",
                    policy_id="POL-CND-01",
                    details={"missing": missing_mandatory},
                )
            )
        else:
            checks.append(
                RuleCheckItem(
                    code="MANDATORY_FIELDS_OK",
                    status="PASS",
                    message_fa="تمامی ۴ رکن الزامی رزومه (هویت، عنوان شغلی، تماس، تحصیلات/سابقه) موجود است.",
                    policy_id="POL-CND-01",
                )
            )

        # ------------------------------------------------------------------
        # 5. Non-Oil Homonym Detection (POL-CND-07)
        # ------------------------------------------------------------------
        combined_profile_text = " ".join(
            filter(
                None,
                [
                    canonical.career.occupation_title,
                    canonical.descriptions.resume_description,
                    canonical.descriptions.job_seeker_description_html,
                    " ".join(
                        f"{e.title or ''} {e.location or ''} {e.job_position_type_ref_title or ''} {getattr(e, 'company_name', '') or ''} {e.description or ''}"
                        for e in canonical.job_experiences
                    ),
                ],
            )
        )
        homonym_hit = _contains_any(combined_profile_text, NON_OIL_HOMONYM_KEYWORDS)
        oil_substance_hit = _contains_any(combined_profile_text, OIL_GAS_SUBSTANCE_KEYWORDS)
        is_non_oil_homonym = bool(homonym_hit and not oil_substance_hit)

        if is_non_oil_homonym:
            checks.append(
                RuleCheckItem(
                    code="NON_OIL_HOMONYM_DETECTED",
                    status="FAIL",
                    message_fa=f"تشابه اسمی غیرنفتی شناسایی شد («{homonym_hit}») بدون سابقه مرتبط نفت و گاز؛ پیشنهادی برای رد در صف اپراتور.",
                    policy_id="POL-CND-07",
                    details={"matched_term": homonym_hit},
                )
            )

        # ------------------------------------------------------------------
        # 6. Rig Career Ladder Verification (POL-CND-06)
        # ------------------------------------------------------------------
        occ_norm = _norm(canonical.career.occupation_title)
        is_senior_rig = _contains_any(occ_norm, SENIOR_RIG_TITLES) is not None
        rig_ladder_incomplete = bool(is_senior_rig and len(canonical.job_experiences) == 0 and len(ai_data.get("extracted_experiences") or []) == 0)
        if rig_ladder_incomplete:
            checks.append(
                RuleCheckItem(
                    code="RIG_LADDER_INCOMPLETE",
                    status="FAIL",
                    message_fa="عنوان شغلی ارشد دکل بدون ثبت پیشینه/سابقه عملیاتی دکل قابل تایید مستقیم نیست.",
                    policy_id="POL-CND-06",
                )
            )

        # ------------------------------------------------------------------
        # 7. POL-CND-10 (isOilTag) — Production 1 Locked Business Rule
        # ------------------------------------------------------------------
        oil_tag_rec, oil_tag_reason = cls._evaluate_is_oil_tag(canonical, combined_profile_text)
        if oil_tag_rec is not None:
            checks.append(
                RuleCheckItem(
                    code="OIL_TAG_EVALUATION",
                    status="PASS" if oil_tag_rec else "WARN",
                    message_fa=oil_tag_reason,
                    policy_id="POL-CND-10",
                    details={
                        "recommended_is_oil_tag": oil_tag_rec,
                        "current_is_oil_tag": canonical.career.is_oil_tag,
                        "live_write_enabled": ENABLE_LIVE_OIL_TAG_WRITE,
                    },
                )
            )
            if oil_tag_rec and not canonical.career.is_oil_tag and not ENABLE_LIVE_OIL_TAG_WRITE:
                manual_actions.append(
                    {
                        "action_type": "manual_oil_tag_toggle",
                        "title_fa": "اعطای دستی تیک نفتی (isOilTag) در پنل سایت",
                        "reason_fa": oil_tag_reason,
                        "feature_flag": "ENABLE_LIVE_OIL_TAG_WRITE=false",
                        "recommended_value": True,
                    }
                )

        # ------------------------------------------------------------------
        # 8. AI Extraction Failure / Unreadable PDF / Low Confidence Check
        # ------------------------------------------------------------------
        ai_failed = bool(ai_data.get("ai_failed", False))
        overall_conf = ai_data.get("overall_extraction_confidence")
        has_pdf_attachment = bool(canonical.attachments)
        unreadable_pdf = bool(
            attachment_guard
            and has_pdf_attachment
            and attachment_guard.attachment_kind in ("corrupt_or_unreadable", "personal_photo", "insurance_or_unrelated_screenshot")
        )
        low_confidence = bool(
            has_pdf_attachment
            and not ai_failed
            and overall_conf is not None
            and float(overall_conf) < CONFIDENCE_THRESHOLD
        )

        if ai_failed:
            checks.append(
                RuleCheckItem(
                    code="AI_EXTRACTION_FAILED",
                    status="FAIL",
                    message_fa=ai_data.get("error_reason_fa") or "استخراج هوش مصنوعی با خطا مواجه شد (ارجاع به اپراتور).",
                    policy_id="POL-GLB-01",
                )
            )
        elif unreadable_pdf and attachment_guard:
            checks.append(
                RuleCheckItem(
                    code="UNREADABLE_OR_INVALID_ATTACHMENT",
                    status="WARN",
                    message_fa=attachment_guard.reason_fa,
                    policy_id="POL-CND-08",
                )
            )
        elif low_confidence:
            checks.append(
                RuleCheckItem(
                    code="LOW_AI_CONFIDENCE",
                    status="WARN",
                    message_fa=f"اطمینان استخراج ({float(overall_conf):.2f}) کمتر از آستانه مجاز ({CONFIDENCE_THRESHOLD:.2f}) است.",
                    policy_id="POL-GLB-01",
                )
            )

        # ------------------------------------------------------------------
        # 9. Final Status & Sub-Status Routing (Priority Order)
        # ------------------------------------------------------------------
        sub_status: AppSubStatus
        note_fa: str
        pilot_intercepted = False

        if is_non_oil_homonym:
            # Never auto-reject without HITL operator confirmation!
            sub_status = AppSubStatus.HITL_SUGGESTED_REJECT
            note_fa = f"پیشنهاد رد به‌علت تشابه اسمی غیرنفتی («{homonym_hit}»)؛ نیازمند تایید نهایی اپراتور."
        elif is_completely_empty_profile:
            # VIP-Safe: NEVER reject empty profiles immediately -> 45-day TTL nudge queue!
            sub_status = AppSubStatus.EMPTY_PROFILE_NUDGE
            note_fa = "پروفایل کارجو فاقد اطلاعات پایه (عنوان شغلی/تحصیلات/سابقه) است؛ ورود به چرخه پیامک یادآوری ۴۵ روزه (VIP-Safe)."
        elif rig_ladder_incomplete:
            sub_status = AppSubStatus.RIG_LADDER_INCOMPLETE
            note_fa = "عنوان شغلی ارشد دکل بدون ثبت سابقه عملیاتی دکل؛ نیازمند تکمیل سابقه توسط کارجو."
        elif missing_mandatory:
            if missing_mandatory == ["سوابق تحصیلی یا سوابق شغلی"]:
                sub_status = AppSubStatus.INCOMPLETE_HISTORY_OR_EDU
                note_fa = "سوابق تحصیلی و شغلی در پروفایل خالی است؛ ارسال پیامک تکمیل اطلاعات."
            else:
                sub_status = AppSubStatus.MISSING_MANDATORY_FIELDS
                note_fa = f"فیلدهای الزامی ناقص هستند ({'، '.join(missing_mandatory)})؛ ارسال به در انتظار پاسخ کاربر."
        elif ai_failed or unreadable_pdf:
            sub_status = AppSubStatus.HITL_UNREADABLE_PDF
            note_fa = "فایل پیوست ناخوانا/نامرتبط یا استخراج هوش مصنوعی ناموفق بود؛ نیازمند بررسی اپراتور."
        elif has_conflicts or low_confidence:
            sub_status = AppSubStatus.HITL_RED_FLAG
            note_fa = "مغایرت داده یا اطمینان زیر آستانه شناسایی شد؛ نیازمند بررسی و تایید اپراتور."
        elif bounce_count >= 3:
            sub_status = AppSubStatus.SUPERVISOR_REVIEW
            note_fa = f"رزومه دارای {bounce_count} بار رفت‌وبرگشت قبلی است؛ ارجاع به بررسی سرپرست."
        elif is_major_edit:
            if active_pilot:
                sub_status = AppSubStatus.AI_MAJOR_EDIT_QA
                note_fa = "ویرایش عمده توسط ایجنت انجام شده (حالت پایلوت فعال)؛ ارجاع به تایید نهایی QA."
                pilot_intercepted = True
            else:
                sub_status = AppSubStatus.AI_ENRICHED_MAJOR
                note_fa = "رزومه با ویرایش عمده تکمیل و آماده تایید است."
        else:
            # Resume text is healthy!
            if photo_removed:
                sub_status = AppSubStatus.APPROVED_PHOTO_REMOVED
                note_fa = "متن رزومه سالم و قابل تایید است؛ عکس پروفایل جهت حذف ثبت شد (جدایی سرنوشت عکس از متن)."
            elif not has_skills:
                sub_status = AppSubStatus.APPROVED_MISSING_SKILLS
                note_fa = "رزومه سالم است اما بخش مهارت‌ها خالی است؛ قابل تایید با تگ کمبود مهارت."
            elif auto_filled_count > 0:
                sub_status = AppSubStatus.AI_ENRICHED_MINOR
                note_fa = f"رزومه با تکمیل جزئی ({auto_filled_count} فیلد از PDF) آماده تایید است."
            else:
                sub_status = AppSubStatus.AI_AUTO_APPROVED
                note_fa = "رزومه کامل، استاندارد و آماده تایید است."

            if active_pilot and sub_status in (
                AppSubStatus.AI_AUTO_APPROVED,
                AppSubStatus.AI_ENRICHED_MINOR,
                AppSubStatus.APPROVED_MISSING_SKILLS,
                AppSubStatus.APPROVED_PHOTO_REMOVED,
            ):
                # In PILOT_MODE we keep the recommended sub_status for operator visibility,
                # while flagging `pilot_mode_intercepted=True` so mandatory HITL applies.
                pilot_intercepted = True

        site_status = SUB_STATUS_TO_SITE_STATUS[sub_status]

        return RulesEvaluationReport(
            checks=checks,
            bounce_count=bounce_count,
            missing_mandatory_sections=missing_mandatory,
            suggested_site_status=site_status,
            suggested_sub_status=sub_status,
            suggested_operator_note=note_fa,
            is_oil_tag_recommendation=oil_tag_rec,
            is_oil_tag_reason_fa=oil_tag_reason,
            manual_actions_required=manual_actions,
            pilot_mode_intercepted=pilot_intercepted,
            applied_policy_ids=policy_ids,
        )

    @staticmethod
    def _evaluate_is_oil_tag(
        canonical: CanonicalResume,
        combined_text: str,
    ) -> Tuple[Optional[bool], str]:
        """
        Exact Production 1 `POL-CND-10` implementation:
        - Pure 100% operational oil/rig roles (e.g., Company Man, Drilling Area Manager, Driller) ->
          do NOT grant `isOilTag` in Production 1 (deferred to future phase backlog).
        - Cross-industry roles (project control, HSE, civil, mechanical, welding, technicians) ->
          recommend `isOilTag=True` ONLY when actual operational/EPC oil & gas experience substance exists.
        """
        occ_title = canonical.career.occupation_title or ""
        pure_hit = _contains_any(occ_title, PURE_OIL_OPERATIONAL_KEYWORDS)
        if pure_hit:
            return (
                False,
                f"طبق قانون POL-CND-10 (فاز Production 1)، شغل ۱۰۰٪ عملیاتی نفت/دکل («{pure_hit}») تیک نفتی دریافت نمی‌کند (بازنگری در بک‌لاگ فازهای بعدی).",
            )

        cross_hit = _contains_any(occ_title, CROSS_INDUSTRY_ELIGIBLE_KEYWORDS)
        if cross_hit:
            substance_hit = _contains_any(combined_text, OIL_GAS_SUBSTANCE_KEYWORDS)
            if substance_hit and len(canonical.job_experiences) > 0:
                return (
                    True,
                    f"شغل میان‌صنعتی («{cross_hit}») دارای ماهیت سابقه واقعی نفت/گاز/EPC («{substance_hit}») است؛ اعطای تیک نفتی (isOilTag) پیشنهاد می‌شود.",
                )
            return (
                False,
                f"شغل میان‌صنعتی («{cross_hit}») فاقد سابقه عملیاتی/EPC تاییدشده در صنعت نفت و گاز است؛ تیک نفتی پیشنهاد نمی‌شود.",
            )

        return (
            None,
            "نیازی به تغییر وضعیت تیک نفتی (isOilTag) تشخیص داده نشد.",
        )
