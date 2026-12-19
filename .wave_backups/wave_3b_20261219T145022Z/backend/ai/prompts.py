import json
from typing import Dict, Any

EXTRACTION_SYSTEM_PROMPT = """تو یک سیستم هوشمند، دقیق و بی‌خطا برای استخراج و تطبیق اطلاعات رزومه در صنعت نفت و گاز هستی.
وظیفه تو این است که محتوای فایل رزومه کارجو (PDF) را با فیلدهای موجود در وب‌سایت مقایسه کنی.

قوانین کلیدی:
۱. فقط و فقط خروجی را در قالب JSON معتبر طبق اسکیمای خواسته‌شده ارسال کن. هیچ توضیح اضافه یا متنی خارج از JSON ننویس.
۲. وضعیت فیلدها را بر اساس این سه حالت تعیین کن:
   - "MATCH": مقدار سایت و رزومه یکسان یا هم‌معنی هستند.
   - "FILL_FROM_PDF": فیلد در سایت خالی یا نال بوده، اما در رزومه موجود است.
   - "CONFLICT": مقدار در سایت با مقدار رزومه تفاوت و مغایرت معنایی دارد.
۳. برای هر مقدار استخراج‌شده، نقل‌قول دقیق متن شاهد (evidence_quote) و شماره صفحه را ثبت کن.
"""

CV_ANALYSIS_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "cv_id",
        "document_language",
        "overall_extraction_confidence",
        "summary_note_fa",
        "fields"
    ],
    "properties": {
        "cv_id": {
            "type": "string",
            "description": "شناسه یکتای رزومه"
        },
        "document_language": {
            "type": "string",
            "enum": ["fa", "en", "bilingual"],
            "description": "زبان اصلی سند رزومه"
        },
        "overall_extraction_confidence": {
            "type": "number",
            "minimum": 0.0,
            "maximum": 1.0,
            "description": "میزان اطمینان کلی مدل از استخراج (بین 0 تا 1)"
        },
        "summary_note_fa": {
            "type": "string",
            "description": "خلاصه وضعیت استخراج و مغایرت‌ها به زبان فارسی"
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
                    "conflict_explanation_fa"
                ],
                "properties": {
                    "site_value": {
                        "type": ["string", "null"],
                        "description": "مقدار فعلی ثبت‌شده در سایت یا null"
                    },
                    "pdf_value": {
                        "type": ["string", "null"],
                        "description": "مقدار استخراج‌شده از رزومه شخصی کارجو یا null"
                    },
                    "status": {
                        "type": "string",
                        "enum": ["MATCH", "FILL_FROM_PDF", "CONFLICT"],
                        "description": "وضعیت تطبیق فیلد"
                    },
                    "confidence": {
                        "type": "number",
                        "minimum": 0.0,
                        "maximum": 1.0,
                        "description": "میزان اطمینان استخراج این فیلد"
                    },
                    "evidence_quote": {
                        "type": "string",
                        "description": "نقل‌قول دقیق متن شاهد از فایل رزومه"
                    },
                    "page_number": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "شماره صفحه شاهد در PDF"
                    },
                    "conflict_explanation_fa": {
                        "type": ["string", "null"],
                        "description": "توضیح فارسی دلیل مغایرت در صورت وجود، وگرنه null"
                    }
                }
            }
        }
    }
}

def get_structured_response_format() -> Dict[str, Any]:
    """Returns OpenAI-compatible Structured Outputs response_format payload."""
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "cv_analysis_result",
            "strict": True,
            "schema": CV_ANALYSIS_JSON_SCHEMA
        }
    }

def build_comparison_prompt(cv_id: str, pdf_text: str, current_site_values: Dict[str, Any], schema_fields: Dict[str, Any]) -> str:
    prompt_dict = {
        "cv_id": str(cv_id),
        "target_fields": schema_fields,
        "current_site_values": current_site_values,
        "cv_document_text": pdf_text
    }

    instructions = f"""
خروجی باید دقیقاً یک آبجکت JSON معتبر مطابق با JSON Schema زیر باشد (بدون هیچ متن اضافه):
{json.dumps(CV_ANALYSIS_JSON_SCHEMA, ensure_ascii=False, indent=2)}
"""
    return f"{instructions}\n\nاطلاعات ورودی:\n{json.dumps(prompt_dict, ensure_ascii=False, indent=2)}"
