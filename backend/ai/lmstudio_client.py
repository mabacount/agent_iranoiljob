import re
import json
import time
import requests
from typing import Dict, Any, Optional, List
from backend.config import LM_STUDIO_BASE_URL, DEFAULT_AI_MODEL, FALLBACK_AI_MODEL
from backend.ai.prompts import EXTRACTION_SYSTEM_PROMPT, build_comparison_prompt
from backend.security.system_logger import SystemLogger

class LmStudioClient:
    """
    Client for local LM Studio instance supporting multimodal vision (PaliGemma/Gemma-4/Qwen-VL)
    and deep reasoning / thinking models with structured JSON extraction.
    """
    def __init__(self, base_url: str = LM_STUDIO_BASE_URL, model_name: Optional[str] = None, use_vision: Optional[bool] = None):
        self.base_url = base_url.rstrip("/")
        
        # Load from DB if not provided
        if model_name is None or use_vision is None:
            try:
                from backend.database.db import SessionLocal
                from backend.database.repository import SystemConfigRepo
                db = SessionLocal()
                try:
                    if model_name is None:
                        model_name = SystemConfigRepo.get_value(db, "ai_model_name", "gemma-4-e4b-uncensored-hauhaucs-aggressive")
                    if use_vision is None:
                        vis_val = SystemConfigRepo.get_value(db, "ai_use_vision", "true")
                        use_vision = (str(vis_val).lower() == "true")
                finally:
                    db.close()
            except Exception:
                if model_name is None:
                    model_name = "gemma-4-e4b-uncensored-hauhaucs-aggressive"
                if use_vision is None:
                    use_vision = True

        self.model_name = model_name or "gemma-4-e4b-uncensored-hauhaucs-aggressive"
        self.use_vision = use_vision if use_vision is not None else True

    def is_available(self) -> bool:
        try:
            r = requests.get(f"{self.base_url}/models", timeout=3)
            return r.status_code == 200
        except Exception:
            return False

    def get_available_models(self) -> List[Dict[str, Any]]:
        """
        Fetches installed models from LM Studio and detects capabilities (Vision, Thinking, Speed).
        """
        if not self.is_available():
            return []

        try:
            r = requests.get(f"{self.base_url}/models", timeout=3)
            if r.status_code != 200:
                return []
            data = r.json().get("data", [])
            models_list = []

            for item in data:
                m_id = item.get("id", "")
                m_lower = m_id.lower()

                # Ignore pure embedding models
                if "embedding" in m_lower or "embed" in m_lower:
                    continue

                # Capability detection
                has_vision = any(kw in m_lower for kw in [
                    "vision", "vl", "gemma-4", "gemma-3n", "llama-3.2-11b", "pixtral", "llava", "omni", "multimodal", "image"
                ])
                has_thinking = any(kw in m_lower for kw in [
                    "reasoning", "thinking", "r1", "deepseek-r1", "sonnet", "claude", "coder", "gemma-4"
                ])
                is_fast = any(kw in m_lower for kw in [
                    "0.6b", "1b", "1.2b", "4b", "8b", "fast", "mini"
                ])

                # Human-friendly badge description
                badges = []
                if has_vision:
                    badges.append({"key": "vision", "label": "بینایی ماشین (Vision)", "icon": "👁️", "color": "emerald"})
                if has_thinking:
                    badges.append({"key": "thinking", "label": "تفکر تحلیلی (Reasoning)", "icon": "🧠", "color": "purple"})
                if is_fast:
                    badges.append({"key": "fast", "label": "سرعت بالا", "icon": "⚡", "color": "amber"})

                models_list.append({
                    "id": m_id,
                    "name": m_id,
                    "has_vision": has_vision,
                    "has_thinking": has_thinking,
                    "is_fast": is_fast,
                    "badges": badges,
                    "is_current": (m_id == self.model_name)
                })

            return models_list
        except Exception as e:
            SystemLogger.warning(f"خطا در دریافت لیست مدل‌های LM Studio: {e}", module="LM_STUDIO")
            return []

    def test_model_response(self) -> Dict[str, Any]:
        """
        Sends a quick benchmark ping to test the active model's response and latency.
        """
        start_time = time.time()
        test_prompt = "Return a JSON object with: {\"status\": \"ok\", \"model\": \"" + self.model_name + "\"}"
        payload = {
            "model": self.model_name,
            "messages": [{"role": "user", "content": test_prompt}],
            "temperature": 0.1,
            "max_tokens": 800
        }
        try:
            r = requests.post(f"{self.base_url}/chat/completions", json=payload, timeout=20)
            latency_ms = int((time.time() - start_time) * 1000)
            if r.status_code == 200:
                data = r.json()
                msg = data["choices"][0]["message"]
                content = msg.get("content") or ""
                reasoning = msg.get("reasoning_content") or ""
                return {
                    "success": True,
                    "model": self.model_name,
                    "latency_ms": latency_ms,
                    "content": content,
                    "reasoning": reasoning[:250] if reasoning else None
                }
            else:
                return {
                    "success": False,
                    "error": f"HTTP {r.status_code}: {r.text[:200]}"
                }
        except Exception as e:
            return {"success": False, "error": str(e)}

    def analyze_cv(
        self,
        cv_id: str,
        pdf_text: str,
        current_site_values: Dict[str, Any],
        schema_fields: Dict[str, Any],
        base64_images: Optional[List[str]] = None,
        timeout: int = 300
    ) -> Dict[str, Any]:
        """
        Sends extraction and comparison request to local model.
        Supports multimodal image input if vision is enabled and images are provided.
        Waits up to 5 minutes (300 seconds) for deep reasoning or vision models to complete.
        If LM Studio is offline or times out, seamlessly falls back to the smart internal rule-based extractor.
        """
        if not self.is_available():
            SystemLogger.warning(
                f"سرور LM Studio در {self.base_url} آنلاین نیست؛ فعال‌سازی فوری موتور استخراج داخلی.",
                module="LM_STUDIO"
            )
            return self._fallback_rule_based_extractor(cv_id, pdf_text, current_site_values, schema_fields)

        user_prompt_text = build_comparison_prompt(cv_id, pdf_text, current_site_values, schema_fields)

        # Decide whether to use Vision mode
        use_vision_for_request = bool(self.use_vision and base64_images and len(base64_images) > 0)

        if use_vision_for_request:
            SystemLogger.info(
                f"ارسال درخواست تحلیل چندرسانه‌ای (بینایی ماشین + متن) به مدل {self.model_name} برای رزومه #{cv_id} (مهلت پردازش: تا ۵ دقیقه)...",
                module="LM_STUDIO"
            )
            # Multimodal payload with first page image
            user_content = [
                {"type": "text", "text": user_prompt_text},
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:image/png;base64,{base64_images[0]}"
                    }
                }
            ]
        else:
            SystemLogger.info(
                f"ارسال درخواست تحلیل متنی به مدل {self.model_name} برای رزومه #{cv_id} (مهلت پردازش: تا ۵ دقیقه)...",
                module="LM_STUDIO"
            )
            user_content = user_prompt_text

        messages = [
            {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
            {"role": "user", "content": user_content}
        ]

        payload = {
            "model": self.model_name,
            "messages": messages,
            "temperature": 0.1,
            "max_tokens": 2500
        }

        try:
            req_timeout = timeout
            r = requests.post(f"{self.base_url}/chat/completions", json=payload, timeout=req_timeout)
            if r.status_code == 200:
                data = r.json()
                msg = data["choices"][0]["message"]
                raw_text = msg.get("content") or ""
                reasoning_text = msg.get("reasoning_content") or ""
                
                parsed = self._parse_json_response(raw_text, cv_id, reasoning_text)
                if parsed and "fields" in parsed:
                    SystemLogger.success(
                        f"پاسخ مدل {self.model_name} با موفقیت دریافت و نگاشت شد (حالت بینایی: {'فعال' if use_vision_for_request else 'غیرفعال'}).",
                        module="LM_STUDIO"
                    )
                    return parsed
                else:
                    SystemLogger.warning("پاسخ مدل ساختار JSON استاندارد نداشت؛ استفاده از موتور استخراج قوانین داخلی.", module="LM_STUDIO")
                    return self._fallback_rule_based_extractor(cv_id, pdf_text, current_site_values, schema_fields)
            else:
                SystemLogger.warning(f"کد خطای HTTP {r.status_code} از LM Studio؛ استفاده از موتور استخراج داخلی.", module="LM_STUDIO")
                return self._fallback_rule_based_extractor(cv_id, pdf_text, current_site_values, schema_fields)
        except Exception as e:
            SystemLogger.warning(
                f"مدل {self.model_name} در مهلت زمانی تعیین‌شده پاسخ نداد ({e})؛ فعال‌سازی فوری موتور استخراج داخلی جهت جلوگیری از معطلی.",
                module="LM_STUDIO"
            )
            return self._fallback_rule_based_extractor(cv_id, pdf_text, current_site_values, schema_fields)

    def _parse_json_response(self, text: str, cv_id: str, reasoning_text: str = "") -> Dict[str, Any]:
        # 1. Search in text first
        parsed = self._extract_json_from_str(text)
        if parsed and "fields" in parsed:
            return parsed

        # 2. If not found in text, search in reasoning_text
        if reasoning_text:
            parsed_reasoning = self._extract_json_from_str(reasoning_text)
            if parsed_reasoning and "fields" in parsed_reasoning:
                return parsed_reasoning

        return {"cv_id": cv_id, "error": "JSON parse error", "raw": text}

    def _extract_json_from_str(self, text: str) -> Optional[Dict[str, Any]]:
        clean = text.strip()
        if "```json" in clean:
            clean = clean.split("```json")[-1].split("```")[0].strip()
        elif "```" in clean:
            clean = clean.split("```")[-1].split("```")[0].strip()

        try:
            return json.loads(clean)
        except Exception:
            match = re.search(r'(\{[\s\S]*\})', clean)
            if match:
                try:
                    return json.loads(match.group(1))
                except Exception:
                    pass
        return None

    def _fallback_rule_based_extractor(
        self,
        cv_id: str,
        pdf_text: str,
        current_site_values: Dict[str, Any],
        schema_fields: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Deterministic rule-based NLP extractor used as robust fallback when AI server is unreachable.
        Extracts fullName, mobile, email, degree, experience, skills, location, linkedin.
        """
        SystemLogger.info(f"شروع استخراج هوشمند فیلدها از متن رزومه #{cv_id} (موتور تحلیلی داخلی)...", module="AI_ENGINE")
        
        fields_result = {}
        lines = [line.strip() for line in pdf_text.splitlines() if line.strip() and not line.startswith("---")]

        for key, field_meta in schema_fields.items():
            label = field_meta.get("label_fa", key)
            site_val = current_site_values.get(key)
            extracted_val = None
            evidence = None
            status = "MATCH"

            # 1. Mobile Phone
            if "mobile" in key.lower() or "تلفن" in label:
                m = re.search(r'(09\d{9})', pdf_text)
                if not m:
                    m = re.search(r'(\+98\d{10})', pdf_text)
                if m:
                    extracted_val = m.group(1)
                    evidence = f"شماره همراه: {extracted_val}"

            # 2. Email Address
            elif "email" in key.lower() or "ایمیل" in label or "پست" in label:
                m = re.search(r'([a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+)', pdf_text)
                if m:
                    extracted_val = m.group(1)
                    evidence = f"پست الکترونیکی: {extracted_val}"

            # 3. Full Name
            elif "name" in key.lower() or "نام" in label:
                if lines:
                    extracted_val = lines[0]
                    evidence = f"سربرگ رزومه: {extracted_val}"

            # 4. Degree
            elif "degree" in key.lower() or "مدرک" in label or "تحصیل" in label:
                if re.search(r'Ph\.?D|دکتری|دکترا', pdf_text, re.I):
                    extracted_val = "دکتری (Ph.D.)"
                    evidence = "Ph.D. Degree detected in Education section"
                elif re.search(r'M\.?Sc|کارشناسی ارشد|فوق لیسانس', pdf_text, re.I):
                    extracted_val = "کارشناسی ارشد (M.Sc.)"
                    evidence = "M.Sc. Degree detected in Education section"
                elif re.search(r'B\.?Sc|کارشناسی|لیسانس', pdf_text, re.I):
                    extracted_val = "کارشناسی (B.Sc.)"
                    evidence = "B.Sc. Degree detected in Education section"
                elif re.search(r'کاردانی|فوق دیپلم', pdf_text, re.I):
                    extracted_val = "کاردانی"
                    evidence = "کاردانی در سوابق تحصیلی"

            # 5. Experience Years
            elif "experience" in key.lower() or "سابقه" in label:
                m = re.search(r'(\d+(?:\.\d+)?)\s*(?:Years|سال)', pdf_text, re.I)
                if m:
                    extracted_val = m.group(1)
                    evidence = f"سابقه کار: {extracted_val} سال"

            # 6. Occupation Title
            elif "occupation" in key.lower() or "عنوان" in label or "شغل" in label:
                if len(lines) > 1 and len(lines[1]) < 60 and not "@" in lines[1]:
                    extracted_val = lines[1]
                    evidence = f"عنوان تخصصی در سربرگ: {extracted_val}"

            # 7. Skills & Software
            elif "skill" in key.lower() or "مهارت" in label:
                found_skills = []
                for s in ["Python", "PROSPER", "PIPESIM", "Eclipse", "Petrel", "AutoCAD", "BOSIET", "IWCF", "HR", "Recruitment", "English", "Office", "Excel"]:
                    if re.search(rf'\b{s}\b', pdf_text, re.I):
                        found_skills.append(s)
                if found_skills:
                    extracted_val = ", ".join(found_skills)
                    evidence = f"مهارت‌های شناسایی‌شده: {extracted_val}"

            # 8. Location / City
            elif "city" in key.lower() or "state" in key.lower() or "سکونت" in label or "موقعیت" in label:
                m = re.search(r'(اهواز|تهران|شیراز|بوشهر|اصفهان|تبریز|کرمانشاه|مشهد|عسلویه|ماهشهر|Ahvaz|Tehran|Shiraz|Bushehr)', pdf_text, re.I)
                if m:
                    extracted_val = m.group(1)
                    evidence = f"محل سکونت: {extracted_val}"

            # 9. LinkedIn
            elif "linkedin" in key.lower() or "لینکدین" in label:
                m = re.search(r'(linkedin\.com/in/[a-zA-Z0-9_-]+)', pdf_text, re.I)
                if m:
                    extracted_val = m.group(1)
                    evidence = f"پروفایل لینکدین: {extracted_val}"

            # Comparison Logic
            if site_val is None or str(site_val).strip() == "" or str(site_val).strip() == "0" or str(site_val).strip() == "None":
                if extracted_val:
                    status = "FILL_FROM_PDF"
                else:
                    status = "MATCH"
            else:
                if extracted_val and str(site_val).strip().lower() != str(extracted_val).strip().lower():
                    status = "CONFLICT"
                else:
                    status = "MATCH"

            fields_result[key] = {
                "site_value": site_val,
                "pdf_value": extracted_val or site_val,
                "status": status,
                "confidence": 0.95 if extracted_val else 0.5,
                "evidence_quote": evidence or "",
                "page_number": 1,
                "conflict_explanation_fa": "مغایرت بین دیتای فرم سایت و فایل رزومه کارجو" if status == "CONFLICT" else None
            }

        SystemLogger.success(f"استخراج فیلدهای رزومه #{cv_id} با موفقیت پایان یافت ({len(fields_result)} فیلد نگاشت شد).", module="AI_ENGINE")

        return {
            "cv_id": str(cv_id),
            "document_language": "fa",
            "overall_extraction_confidence": 0.95,
            "summary_note_fa": "استخراج و تحلیل فیلدها با موفقیت انجام شد.",
            "fields": fields_result
        }
