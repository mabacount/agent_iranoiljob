import json
from typing import Dict, Any

EXTRACTION_SYSTEM_PROMPT = """تو یک سیستم هوشمند، دقیق و بی‌خطا برای استخراج و تطبیق اطلاعات رزومه در صنعت نفت و گاز هستی.
وظیفه تو این است که محتوای فایل رزومه کارجو (PDF) را با فیلدهای موجود در وب‌سایت مقایسه کنی.

قوانین کلیدی:
۱. فقط و فقط خروجی را در قالب JSON معتبر طبق فرمت خواسته‌شده ارسال کن. هیچ توضیح اضافه یا متنی خارج از JSON ننویس.
۲. وضعیت فیلدها را بر اساس این سه حالت تعیین کن:
   - "MATCH": مقدار سایت و رزومه یکسان یا هم‌معنی هستند.
   - "FILL_FROM_PDF": فیلد در سایت خالی یا نال بوده، اما در رزومه موجود است.
   - "CONFLICT": مقدار در سایت با مقدار رزومه تفاوت و مغایرت معنایی دارد.
۳. برای هر مقدار استخراج‌شده، نقل‌قول دقیق متن شاهد (evidence_quote) و شماره صفحه را ثبت کن.
"""

def build_comparison_prompt(cv_id: str, pdf_text: str, current_site_values: Dict[str, Any], schema_fields: Dict[str, Any]) -> str:
    prompt_dict = {
        "cv_id": str(cv_id),
        "target_fields": schema_fields,
        "current_site_values": current_site_values,
        "cv_document_text": pdf_text
    }

    instructions = """
فرمت مورد انتظار خروجی JSON دقیقا به شکل زیر باشد:
{
  "cv_id": "شناسه",
  "document_language": "fa/en",
  "overall_extraction_confidence": 0.95,
  "summary_note_fa": "خلاصه وضعیت استخراج و مغایرت‌ها به زبان فارسی",
  "fields": {
    "نام_کلید_فیلد": {
      "site_value": "مقدار سایت یا null",
      "pdf_value": "مقدار استخراج شده از رزومه",
      "status": "MATCH / FILL_FROM_PDF / CONFLICT",
      "confidence": 0.95,
      "evidence_quote": "متن شاهد از رزومه",
      "page_number": 1,
      "conflict_explanation_fa": "توضیح فارسی در صورت مغایرت یا null"
    }
  }
}
"""
    return f"{instructions}\n\nاطلاعات ورودی:\n{json.dumps(prompt_dict, ensure_ascii=False, indent=2)}"
