"""
Dynamic Prompt Builder & Strict JSON Schema for IranOilJob CV Copilot v2.1 (Production 1).

Key Design Guarantees:
- Injects retrieved Policy RAG cards dynamically (4 GLOBAL + 3..5 CONDITIONAL cards).
- Injects bilingual Oilfield Glossary (`Roughneck -> سکوبان`, protected terms like HYSYS, API, IWCF, HSE, EPC).
- Enforces `Strict No-Fabrication` (POL-GLB-01) and `Zero-Hallucination Bio` (POL-GLB-02).
- Strictly forbids altering or nulling `secondOccupationId` / `secondOccupationTitle` (Production 1 passthrough rule).
- Never fabricates confidence scores; instructs model to report real confidence in `[0.0, 1.0]`.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from backend.ai.oilfield_glossary import build_glossary_prompt_block
from backend.schemas.canonical import PolicyCardSchema

EXTRACTION_SYSTEM_PROMPT = """تو ایجنت هوشمند، دقیق و بی‌خطای بررسی و تکمیل رزومه برای سامانه ایران اویل جاب (صنعت نفت، گاز، پتروشیمی و حفاری) هستی.

اصول بنیادین و غیرقابل نقض (قانون اساسی پایه):
۱. اصل عدم جعل مطلق (Strict No-Fabrication): هرگز تاریخ، نام شرکت، مدرک تحصیلی، سابقه کار یا شرح وظایف جدید نساز. اگر فیلدی در متن/تصویر رزومه وجود ندارد، مقدار `null` برگردان و امتیاز اطمینان را `0.0` بگذار.
۲. اصل بیوگرافی بدون توهم (Zero-Hallucination Bio): در تولید فیلد `generated_biography_html` (درباره من) صرفاً از حقایق تاییدشده در رزومه (رشته، عنوان شغلی، سال‌های سابقه و مهارت‌های واقعی) استفاده کن و هرگونه ادبیات التماسی، معیشتی یا ادعای فامیلی را حذف کن.
۳. حفظ عنوان شغلی دوم: هرگز `secondOccupationId` یا `secondOccupationTitle` را تغییر نده و پاک نکن (در Production 1 عنوان شغلی دوم صرفاً خواندنی است).
۴. تطبیق نام انگلیسی و فارسی (`englishName`): نام انگلیسی ثبت‌شده در سایت (`englishName`) را با نام و نام خانوادگی فارسی (`fullName`) و متن رزومه مقایسه کن. اگر نام انگلیسی متعلق به شخص دیگری است یا با نام فارسی مغایرت دارد (مثلاً نام فارسی «بهرام رضایی» ولی نام انگلیسی «Mohammad Mahdi asgari»)، حتماً برای کلید `englishName` در `fields` وضعیت `"CONFLICT"`، مقدار صحیح ترجمه‌شده (مثل `"Bahram Rezaei"`) را در `pdf_value` و دلیل مغایرت را ثبت کن.
۵. بررسی متون بی‌معنی در دوره‌ها و سوابق: توضیحات دوره‌ها (`course_documents[*].description`) و سوابق شغلی (`job_experiences[*].description`) را بررسی کن؛ اگر متن بی‌معنی یا ناقص مثل `"ر ت"` وجود داشت، در `summary_note_fa` هشدار بده و اصلاح یا حذف آن را پیشنهاد کن.
۶. استخراج کامل بخش‌های الحاقی: تمام سوابق شغلی جدید (`extracted_experiences`)، مدارک تحصیلی جدید (`extracted_educations`)، دوره‌ها و گواهینامه‌های جدید از تمام صفحات و تصاویر اسکن‌شده (`extracted_courses`) و مهارت‌ها (`extracted_skills`) را دقیقاً استخراج کن.
۷. تطبیق دقیق و شفافیت شاهد: برای هر فیلد استخراج‌شده، وضعیت را دقیقاً یکی از سه حالت `"MATCH"`، `"FILL_FROM_PDF"` یا `"CONFLICT"` تعیین کن و نقل‌قول کوتاه شاهد (`evidence_quote`) و شماره صفحه (`page_number`) را ثبت کن.
۸. خروجی فقط و فقط باید یک آبجکت JSON معتبر مطابق با JSON Schema خواسته‌شده باشد؛ هیچ متن، توضیح یا مارک‌داون خارج از JSON ننویس.
"""

PHOTO_MODERATION_SYSTEM_PROMPT = """تو ماژول مستقل بررسی تصویر پروفایل سامانه ایران اویل جاب هستی.
وظیفه تو صرفاً ارزیابی مناسب بودن عکس پروفایل کارجو برای یک پلتفرم استخدامی رسمی در صنعت نفت و گاز است.
خروجی تو فقط و فقط یکی از دو تصمیم `"approve"` یا `"remove"` در قالب JSON زیر است:
{"decision": "approve" | "remove", "reason": "دلیل کوتاه فارسی", "confidence": 0.0..1.0}

معیارهای حذف (`remove`):
- عکس غیرشخصی (لوگو، منظره، عکس نوشته، کارت ویزیت، خودرو، حیوان، کاریکاتور، اسکرین‌شات)
- عکس گروهی که فرد اصلی قابل تشخیص نیست
- عکس بسیار تار، برعکس، سیاه یا غیرقابل تشخیص
- تصویر نامتعارف، غیررسمی نامناسب یا مغایر با شئون محیط کار حرفه‌ای
اگر تصویر چهره واضح، عادی و قابل قبول (حتی سلفی ساده و محترمانه یا عکس محیط کار/دکل با کلاه ایمنی) باشد، خروجی `"approve"` است.
"""

CV_ANALYSIS_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "cv_id",
        "document_language",
        "overall_extraction_confidence",
        "summary_note_fa",
        "generated_biography_html",
        "fields",
        "extracted_experiences",
        "extracted_educations",
        "extracted_courses",
        "extracted_skills",
    ],
    "properties": {
        "cv_id": {
            "type": "string",
            "description": "شناسه یکتای رزومه",
        },
        "document_language": {
            "type": "string",
            "enum": ["fa", "en", "bilingual", "unknown"],
            "description": "زبان اصلی سند رزومه",
        },
        "overall_extraction_confidence": {
            "type": "number",
            "minimum": 0.0,
            "maximum": 1.0,
            "description": "میزان اطمینان واقعی مدل از استخراج (بین 0 تا 1؛ هرگز عدد جعلی یا ثابت وارد نکن)",
        },
        "summary_note_fa": {
            "type": "string",
            "description": "خلاصه وضعیت استخراج، نواقص و مغایرت‌ها به زبان فارسی",
        },
        "generated_biography_html": {
            "type": ["string", "null"],
            "description": "متن حرفه‌ای کوتاه برای بخش درباره من بدون هرگونه توهم یا ادبیات التماسی، یا null در صورت نبود داده کافی",
        },
        "extracted_experiences": {
            "type": "array",
            "description": "سوابق شغلی استخراج‌شده از PDF جهت تکمیل سوابق خالی",
            "items": {
                "type": "object",
                "additionalProperties": True,
                "properties": {
                    "title": {"type": ["string", "null"]},
                    "company_name": {"type": ["string", "null"]},
                    "start_year": {"type": ["integer", "null"]},
                    "start_month": {"type": ["integer", "null"]},
                    "end_year": {"type": ["integer", "null"]},
                    "end_month": {"type": ["integer", "null"]},
                    "is_current": {"type": "boolean"},
                    "description": {"type": ["string", "null"]},
                },
            },
        },
        "extracted_educations": {
            "type": "array",
            "description": "سوابق تحصیلی استخراج‌شده از PDF",
            "items": {
                "type": "object",
                "additionalProperties": True,
                "properties": {
                    "degree_title": {"type": ["string", "null"]},
                    "major_title": {"type": ["string", "null"]},
                    "university_title": {"type": ["string", "null"]},
                    "start_year": {"type": ["integer", "null"]},
                    "end_year": {"type": ["integer", "null"]},
                    "is_studying": {"type": "boolean"},
                },
            },
        },
        "extracted_courses": {
            "type": "array",
            "description": "دوره‌ها و گواهینامه‌های آموزشی استخراج‌شده از متن یا تصاویر اسکن‌شده صفحات رزومه",
            "items": {
                "type": "object",
                "additionalProperties": True,
                "properties": {
                    "title": {"type": ["string", "null"]},
                    "organization": {"type": ["string", "null"]},
                    "issue_year": {"type": ["string", "integer", "null"]},
                    "description": {"type": ["string", "null"]},
                },
            },
        },
        "extracted_skills": {
            "type": "array",
            "description": "لیست مهارت‌ها، نرم‌افزارها و استانداردهای فنی استخراج‌شده",
            "items": {"type": "string"},
        },
        "fields": {
            "type": "object",
            "description": "نگاشت هر کلید فیلد به نتیجه تحلیل و مقایسه",
            "additionalProperties": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "site_value",
                    "pdf_value",
                    "status",
                    "confidence",
                    "evidence_quote",
                    "page_number",
                    "conflict_explanation_fa",
                ],
                "properties": {
                    "site_value": {
                        "type": ["string", "null"],
                        "description": "مقدار فعلی ثبت‌شده در سایت یا null",
                    },
                    "pdf_value": {
                        "type": ["string", "null"],
                        "description": "مقدار استخراج‌شده از رزومه شخصی کارجو یا null",
                    },
                    "status": {
                        "type": "string",
                        "enum": ["MATCH", "FILL_FROM_PDF", "CONFLICT"],
                        "description": "وضعیت تطبیق فیلد",
                    },
                    "confidence": {
                        "type": "number",
                        "minimum": 0.0,
                        "maximum": 1.0,
                        "description": "میزان اطمینان واقعی استخراج این فیلد",
                    },
                    "evidence_quote": {
                        "type": "string",
                        "description": "نقل‌قول دقیق متن شاهد از فایل رزومه",
                    },
                    "page_number": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "شماره صفحه شاهد در PDF",
                    },
                    "conflict_explanation_fa": {
                        "type": ["string", "null"],
                        "description": "توضیح فارسی دلیل مغایرت در صورت وجود، وگرنه null",
                    },
                },
            },
        },
    },
}


def get_structured_response_format() -> Dict[str, Any]:
    """Returns OpenAI-compatible Structured Outputs response_format payload."""
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "cv_analysis_result",
            "strict": True,
            "schema": CV_ANALYSIS_JSON_SCHEMA,
        },
    }


def build_system_prompt(
    policy_cards: Optional[List[PolicyCardSchema]] = None,
    sample_text: str = "",
) -> str:
    """
    Composes the full dynamic system prompt by combining:
    1. Core v2.1 constitutional system prompt
    2. Retrieved Filtered Policy RAG cards (4 GLOBAL + up to 5 CONDITIONAL)
    3. Oilfield bilingual glossary & protected English terms
    """
    parts: List[str] = [EXTRACTION_SYSTEM_PROMPT.strip()]

    if policy_cards:
        card_lines = ["\n=== کارت‌های قانون فعال (Filtered Policy RAG) ==="]
        for card in policy_cards:
            card_lines.append(f"[{card.rule_id} | {card.scope.value}] {card.rule_text}")
            if card.examples:
                for ex in card.examples[:2]:
                    card_lines.append(f"   مثال: {ex}")
        parts.append("\n".join(card_lines))

    glossary_block = build_glossary_prompt_block(sample_text=sample_text)
    if glossary_block:
        parts.append(f"\n=== واژه‌نامه تخصصی صنعت نفت و دکل ===\n{glossary_block}")

    return "\n\n".join(parts)


def build_comparison_prompt(
    cv_id: str,
    pdf_text: str,
    current_site_values: Dict[str, Any],
    schema_fields: Dict[str, Any],
    policy_cards: Optional[List[PolicyCardSchema]] = None,
) -> str:
    """Builds the structured user prompt comparing site fields against PDF text/images."""
    prompt_dict: Dict[str, Any] = {
        "cv_id": str(cv_id),
        "target_fields": schema_fields,
        "current_site_values": current_site_values,
        "cv_document_text": (pdf_text or "")[:18000],
    }

    policy_ids = [c.rule_id for c in (policy_cards or [])]
    policy_hint = (
        f"کارت‌های قانون اعمال‌شده در این بررسی: {', '.join(policy_ids)}\n"
        if policy_ids
        else ""
    )

    instructions = (
        f"{policy_hint}"
        "خروجی باید دقیقاً یک آبجکت JSON معتبر مطابق با JSON Schema زیر باشد (بدون هیچ متن اضافه، توضیح یا کدبلاک):\n"
        f"{json.dumps(CV_ANALYSIS_JSON_SCHEMA, ensure_ascii=False)}\n\n"
        "داده‌های ورودی رزومه:\n"
        f"{json.dumps(prompt_dict, ensure_ascii=False, indent=2)}"
    )
    return instructions
