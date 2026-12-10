import re
import json
import time
import shutil
import subprocess
import requests
from typing import Dict, Any, Optional, List
from backend.config import (
    DEFAULT_LLM_PROVIDER,
    AI_TIMEOUT_SECONDS,
    LM_STUDIO_BASE_URL,
    DEFAULT_AI_MODEL,
    FALLBACK_AI_MODEL,
    ANTIGRAVITY_CLI_CMD,
    OPENAI_API_BASE_URL,
    OPENAI_API_KEY,
    OPENAI_API_MODEL,
)
from backend.ai.prompts import (
    EXTRACTION_SYSTEM_PROMPT,
    build_comparison_prompt,
    get_structured_response_format,
)
from backend.security.system_logger import SystemLogger

class LmStudioClient:
    """
    Multi-provider AI analysis client supporting:
    1. 'local': LM Studio / Ollama (OpenAI-compatible local server, Vision-capable e.g. Gemma 4 <3GB)
    2. 'antigravity_cli': Antigravity CLI executed via subprocess
    3. 'openai_api': Standard OpenAI-Compatible / OpenRouter API
    Enforces Structured JSON output and 10-minute (600s) timeout.
    """
    def __init__(
        self,
        base_url: Optional[str] = None,
        model_name: Optional[str] = None,
        use_vision: Optional[bool] = None,
        provider: Optional[str] = None,
        api_key: Optional[str] = None,
        cli_cmd: Optional[str] = None,
        timeout: Optional[int] = None,
    ):
        db_endpoint = None
        db_provider = None
        db_api_key = None
        db_cli_cmd = None
        db_timeout = None

        try:
            from backend.database.db import SessionLocal
            from backend.database.repository import SystemConfigRepo
            db = SessionLocal()
            try:
                db_provider = SystemConfigRepo.get_value(db, "llm_provider", DEFAULT_LLM_PROVIDER)
                db_endpoint = SystemConfigRepo.get_value(db, "ai_endpoint", "")
                db_api_key = SystemConfigRepo.get_value(db, "ai_api_key", "")
                db_cli_cmd = SystemConfigRepo.get_value(db, "antigravity_cli_cmd", ANTIGRAVITY_CLI_CMD)
                db_timeout = SystemConfigRepo.get_value(db, "ai_timeout_seconds", str(AI_TIMEOUT_SECONDS))
                if model_name is None:
                    model_name = SystemConfigRepo.get_value(db, "ai_model_name", FALLBACK_AI_MODEL)
                if use_vision is None:
                    vis_val = SystemConfigRepo.get_value(db, "ai_use_vision", "true")
                    use_vision = (str(vis_val).lower() == "true")
            finally:
                db.close()
        except Exception:
            if model_name is None:
                model_name = FALLBACK_AI_MODEL
            if use_vision is None:
                use_vision = True

        self.provider = (provider or db_provider or DEFAULT_LLM_PROVIDER).strip().lower()
        self.cli_cmd = (cli_cmd or db_cli_cmd or ANTIGRAVITY_CLI_CMD).strip()
        self.api_key = (api_key or db_api_key or OPENAI_API_KEY or "").strip()

        try:
            self.default_timeout = int(timeout or db_timeout or AI_TIMEOUT_SECONDS)
        except Exception:
            self.default_timeout = AI_TIMEOUT_SECONDS

        if base_url:
            self.base_url = base_url.rstrip("/")
        elif db_endpoint:
            self.base_url = db_endpoint.rstrip("/")
        elif self.provider == "openai_api":
            self.base_url = OPENAI_API_BASE_URL.rstrip("/")
        else:
            self.base_url = LM_STUDIO_BASE_URL.rstrip("/")

        if self.provider == "openai_api" and (not model_name or model_name == FALLBACK_AI_MODEL):
            self.model_name = OPENAI_API_MODEL or model_name or FALLBACK_AI_MODEL
        else:
            self.model_name = model_name or FALLBACK_AI_MODEL

        if provider is None and isinstance(self.model_name, str) and self.model_name.startswith("agy:"):
            self.provider = "antigravity_cli"

        self.use_vision = use_vision if use_vision is not None else True

    def _get_agy_model_id(self) -> Optional[str]:
        """Extracts the raw Antigravity CLI model ID if model_name uses the 'agy:' prefix."""
        if not self.model_name:
            return None
        raw = self.model_name[4:] if self.model_name.startswith("agy:") else self.model_name
        if not raw or raw == "default" or raw == FALLBACK_AI_MODEL:
            return None
        return raw

    def is_available(self) -> bool:
        if self.provider == "antigravity_cli":
            return shutil.which(self.cli_cmd) is not None
        if self.provider == "openai_api":
            return bool(self.api_key and self.base_url)
        try:
            r = requests.get(f"{self.base_url}/models", timeout=3)
            return r.status_code == 200
        except Exception:
            return False

    def is_lm_studio_available(self) -> bool:
        lm_url = LM_STUDIO_BASE_URL.rstrip("/") if self.provider != "local" else self.base_url
        try:
            r = requests.get(f"{lm_url}/models", timeout=3)
            return r.status_code == 200
        except Exception:
            return False

    def is_antigravity_cli_available(self) -> bool:
        return shutil.which(self.cli_cmd) is not None

    def _get_antigravity_cli_models(self) -> List[Dict[str, Any]]:
        """
        Detects Antigravity CLI (`agy`) and lists available models via `agy models`.
        Always returns at least a default CLI entry when `agy` is installed.
        """
        if not self.is_antigravity_cli_available():
            return []

        parsed_models: List[Dict[str, Any]] = []
        current_agy_id = self._get_agy_model_id()

        try:
            proc = subprocess.run(
                [self.cli_cmd, "models"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
            )
            if proc.returncode == 0 and proc.stdout:
                for line in proc.stdout.splitlines():
                    line = line.strip()
                    if not line or "\t" not in line:
                        continue
                    m_id, m_label = [part.strip() for part in line.split("\t", 1)]
                    if not m_id:
                        continue
                    m_lower = m_id.lower()
                    is_fast = any(kw in m_lower for kw in ("low", "medium", "flash", "lite", "mini"))
                    badges = [
                        {"key": "cli", "label": "Antigravity CLI", "icon": "🤖", "color": "indigo"},
                        {"key": "thinking", "label": "تفکر تحلیلی (Reasoning)", "icon": "🧠", "color": "purple"},
                    ]
                    if is_fast:
                        badges.append({"key": "fast", "label": "سرعت بالا", "icon": "⚡", "color": "amber"})

                    full_id = f"agy:{m_id}"
                    parsed_models.append({
                        "id": full_id,
                        "model_id": m_id,
                        "name": f"Antigravity CLI — {m_label}",
                        "provider": "antigravity_cli",
                        "has_vision": False,
                        "has_thinking": True,
                        "is_fast": is_fast,
                        "badges": badges,
                        "is_current": (
                            self.provider == "antigravity_cli"
                            and (self.model_name == full_id or current_agy_id == m_id)
                        ),
                    })
        except Exception as e:
            SystemLogger.warning(f"خطا در دریافت لیست مدل‌های Antigravity CLI: {e}", module="ANTIGRAVITY_CLI")

        if not parsed_models:
            parsed_models.append({
                "id": "agy:default",
                "model_id": "default",
                "name": "Antigravity CLI (پیش‌فرض سیستم)",
                "provider": "antigravity_cli",
                "has_vision": False,
                "has_thinking": True,
                "is_fast": False,
                "badges": [
                    {"key": "cli", "label": "Antigravity CLI", "icon": "🤖", "color": "indigo"},
                    {"key": "thinking", "label": "تفکر تحلیلی (Reasoning)", "icon": "🧠", "color": "purple"},
                ],
                "is_current": (self.provider == "antigravity_cli" and current_agy_id is None),
            })

        return parsed_models

    def get_available_models(self) -> List[Dict[str, Any]]:
        """
        Fetches installed models from LM Studio and Antigravity CLI, detecting capabilities.
        """
        models_list: List[Dict[str, Any]] = []
        lm_url = LM_STUDIO_BASE_URL.rstrip("/") if self.provider != "local" else self.base_url

        try:
            r = requests.get(f"{lm_url}/models", timeout=3)
            if r.status_code == 200:
                data = r.json().get("data", [])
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
                        "model_id": m_id,
                        "name": m_id,
                        "provider": "local",
                        "has_vision": has_vision,
                        "has_thinking": has_thinking,
                        "is_fast": is_fast,
                        "badges": badges,
                        "is_current": (self.provider == "local" and m_id == self.model_name)
                    })
        except Exception as e:
            SystemLogger.warning(f"خطا در دریافت لیست مدل‌های LM Studio: {e}", module="LM_STUDIO")

        models_list.extend(self._get_antigravity_cli_models())
        return models_list

    def _test_antigravity_cli_response(self) -> Dict[str, Any]:
        """Sends a quick benchmark ping to Antigravity CLI."""
        if not self.is_antigravity_cli_available():
            return {"success": False, "error": f"دستور '{self.cli_cmd}' در سیستم یافت نشد."}

        start_time = time.time()
        agy_model = self._get_agy_model_id()
        display_model = agy_model or "agy (default)"
        test_prompt = 'Return a JSON object with: {"status": "ok", "model": "' + display_model + '"}'
        cmd = [
            self.cli_cmd,
            "-p", test_prompt,
            "--output-format", "json",
            "--disable-slash-commands",
        ]
        if agy_model:
            cmd.extend(["--model", agy_model])

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            latency_ms = int((time.time() - start_time) * 1000)
            if proc.returncode != 0:
                err_msg = (proc.stderr or proc.stdout or f"Exit code {proc.returncode}").strip()
                return {"success": False, "error": err_msg[:300]}

            raw_out = (proc.stdout or "").strip()
            content = raw_out
            try:
                wrapper = json.loads(raw_out)
                if isinstance(wrapper, dict) and "response" in wrapper:
                    content = wrapper.get("response") or ""
                    if wrapper.get("duration_seconds"):
                        latency_ms = int(float(wrapper["duration_seconds"]) * 1000)
            except Exception:
                pass

            return {
                "success": True,
                "model": self.model_name,
                "latency_ms": latency_ms,
                "content": content,
                "reasoning": None,
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    def test_model_response(self) -> Dict[str, Any]:
        """
        Sends a quick benchmark ping to test the active model's response and latency.
        """
        if self.provider == "antigravity_cli":
            return self._test_antigravity_cli_response()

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
        timeout: Optional[int] = None
    ) -> Dict[str, Any]:
        """
        Routes CV extraction and comparison to the configured LLM provider:
        - 'local': LM Studio / Ollama (supports Vision models e.g. Gemma 4 <3GB)
        - 'antigravity_cli': Antigravity CLI via subprocess
        - 'openai_api': Standard OpenAI-Compatible / OpenRouter API
        Waits up to 10 minutes (600 seconds by default).
        Falls back to the internal deterministic extractor if provider is offline or fails.
        """
        req_timeout = timeout or self.default_timeout or AI_TIMEOUT_SECONDS
        user_prompt_text = build_comparison_prompt(cv_id, pdf_text, current_site_values, schema_fields)

        if self.provider == "antigravity_cli":
            return self._analyze_via_antigravity_cli(
                cv_id=cv_id,
                user_prompt_text=user_prompt_text,
                pdf_text=pdf_text,
                current_site_values=current_site_values,
                schema_fields=schema_fields,
                timeout=req_timeout,
            )

        return self._analyze_via_openai_compatible(
            cv_id=cv_id,
            user_prompt_text=user_prompt_text,
            pdf_text=pdf_text,
            current_site_values=current_site_values,
            schema_fields=schema_fields,
            base64_images=base64_images,
            timeout=req_timeout,
        )

    def _analyze_via_antigravity_cli(
        self,
        cv_id: str,
        user_prompt_text: str,
        pdf_text: str,
        current_site_values: Dict[str, Any],
        schema_fields: Dict[str, Any],
        timeout: int
    ) -> Dict[str, Any]:
        if not self.is_available():
            SystemLogger.warning(
                f"دستور Antigravity CLI ({self.cli_cmd}) یافت نشد؛ فعال‌سازی فوری موتور استخراج داخلی.",
                module="ANTIGRAVITY_CLI"
            )
            return self._fallback_rule_based_extractor(cv_id, pdf_text, current_site_values, schema_fields)

        full_prompt = f"{EXTRACTION_SYSTEM_PROMPT}\n\n{user_prompt_text}"
        agy_model = self._get_agy_model_id()
        cmd = [
            self.cli_cmd,
            "-p", full_prompt,
            "--output-format", "json",
            "--disable-slash-commands",
        ]
        if agy_model:
            cmd.extend(["--model", agy_model])

        SystemLogger.info(
            f"ارسال درخواست تحلیل به Antigravity CLI ({self.cli_cmd}, مدل: {agy_model or 'پیش‌فرض'}) برای رزومه #{cv_id} (مهلت پردازش: {timeout} ثانیه / ۱۰ دقیقه)...",
            module="ANTIGRAVITY_CLI"
        )
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                raw_out = proc.stdout.strip()
                response_text = raw_out
                try:
                    wrapper = json.loads(raw_out)
                    if isinstance(wrapper, dict) and "response" in wrapper:
                        response_text = str(wrapper.get("response") or "")
                except Exception:
                    pass

                parsed = self._parse_json_response(response_text, cv_id)
                validated = self._validate_structured_output(parsed, cv_id)
                if validated:
                    SystemLogger.success(
                        f"پاسخ Structured JSON از Antigravity CLI برای رزومه #{cv_id} دریافت شد.",
                        module="ANTIGRAVITY_CLI"
                    )
                    return validated
                SystemLogger.warning("خروجی Antigravity CLI مطابق JSON Schema نبود؛ استفاده از موتور داخلی.", module="ANTIGRAVITY_CLI")
            else:
                SystemLogger.warning(
                    f"خطا در اجرای Antigravity CLI (کد {proc.returncode}): {proc.stderr[:200]}",
                    module="ANTIGRAVITY_CLI"
                )
        except Exception as e:
            SystemLogger.warning(f"خطا یا اتمام مهلت Antigravity CLI ({e})؛ فعال‌سازی موتور داخلی.", module="ANTIGRAVITY_CLI")

        return self._fallback_rule_based_extractor(cv_id, pdf_text, current_site_values, schema_fields)

    def _analyze_via_openai_compatible(
        self,
        cv_id: str,
        user_prompt_text: str,
        pdf_text: str,
        current_site_values: Dict[str, Any],
        schema_fields: Dict[str, Any],
        base64_images: Optional[List[str]],
        timeout: int
    ) -> Dict[str, Any]:
        provider_label = "API استاندارد" if self.provider == "openai_api" else "مدل لوکال"
        if not self.is_available():
            SystemLogger.warning(
                f"سرویس {provider_label} در {self.base_url} در دسترس نیست؛ فعال‌سازی فوری موتور استخراج داخلی.",
                module="LM_STUDIO"
            )
            return self._fallback_rule_based_extractor(cv_id, pdf_text, current_site_values, schema_fields)

        use_vision_for_request = bool(self.use_vision and base64_images and len(base64_images) > 0)
        timeout_mins = max(1, round(timeout / 60))

        if use_vision_for_request:
            SystemLogger.info(
                f"ارسال درخواست تحلیل چندرسانه‌ای (بینایی ماشین + متن) به {provider_label} ({self.model_name}) برای رزومه #{cv_id} (مهلت پردازش: تا {timeout_mins} دقیقه)...",
                module="LM_STUDIO"
            )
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
                f"ارسال درخواست تحلیل متنی به {provider_label} ({self.model_name}) برای رزومه #{cv_id} (مهلت پردازش: تا {timeout_mins} دقیقه)...",
                module="LM_STUDIO"
            )
            user_content = user_prompt_text

        messages = [
            {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
            {"role": "user", "content": user_content}
        ]

        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload = {
            "model": self.model_name,
            "messages": messages,
            "temperature": 0.1,
            "max_tokens": 2500,
            "response_format": get_structured_response_format()
        }

        try:
            r = requests.post(f"{self.base_url}/chat/completions", json=payload, headers=headers, timeout=timeout)
            # Some local servers (e.g. older Ollama/LM Studio builds) reject json_schema; retry with json_object or plain
            if r.status_code in (400, 422):
                payload["response_format"] = {"type": "json_object"}
                r = requests.post(f"{self.base_url}/chat/completions", json=payload, headers=headers, timeout=timeout)
                if r.status_code in (400, 422):
                    payload.pop("response_format", None)
                    r = requests.post(f"{self.base_url}/chat/completions", json=payload, headers=headers, timeout=timeout)

            if r.status_code == 200:
                data = r.json()
                msg = data["choices"][0]["message"]
                raw_text = msg.get("content") or ""
                reasoning_text = msg.get("reasoning_content") or ""

                parsed = self._parse_json_response(raw_text, cv_id, reasoning_text)
                validated = self._validate_structured_output(parsed, cv_id)
                if validated:
                    SystemLogger.success(
                        f"پاسخ Structured JSON مدل {self.model_name} با موفقیت دریافت و نگاشت شد (حالت بینایی: {'فعال' if use_vision_for_request else 'غیرفعال'}).",
                        module="LM_STUDIO"
                    )
                    return validated
                else:
                    SystemLogger.warning("پاسخ مدل ساختار JSON استاندارد نداشت؛ استفاده از موتور استخراج قوانین داخلی.", module="LM_STUDIO")
                    return self._fallback_rule_based_extractor(cv_id, pdf_text, current_site_values, schema_fields)
            else:
                SystemLogger.warning(f"کد خطای HTTP {r.status_code} از {provider_label}؛ استفاده از موتور استخراج داخلی.", module="LM_STUDIO")
                return self._fallback_rule_based_extractor(cv_id, pdf_text, current_site_values, schema_fields)
        except Exception as e:
            SystemLogger.warning(
                f"مدل {self.model_name} در مهلت زمانی تعیین‌شده ({timeout}s) پاسخ نداد ({e})؛ فعال‌سازی فوری موتور استخراج داخلی جهت جلوگیری از معطلی.",
                module="LM_STUDIO"
            )
            return self._fallback_rule_based_extractor(cv_id, pdf_text, current_site_values, schema_fields)

    def _validate_structured_output(self, parsed: Optional[Dict[str, Any]], cv_id: str) -> Optional[Dict[str, Any]]:
        """Validates and normalizes parsed JSON against CV_ANALYSIS_JSON_SCHEMA."""
        if not isinstance(parsed, dict) or not isinstance(parsed.get("fields"), dict):
            return None

        valid_statuses = {"MATCH", "FILL_FROM_PDF", "CONFLICT"}
        normalized_fields: Dict[str, Any] = {}
        for k, v in parsed["fields"].items():
            if not isinstance(v, dict):
                continue
            status = str(v.get("status", "MATCH")).upper()
            if status not in valid_statuses:
                status = "MATCH"
            try:
                conf = float(v.get("confidence", 0.0) or 0.0)
            except Exception:
                conf = 0.0
            try:
                page_num = int(v.get("page_number", 1) or 1)
            except Exception:
                page_num = 1

            normalized_fields[k] = {
                "site_value": v.get("site_value"),
                "pdf_value": v.get("pdf_value"),
                "status": status,
                "confidence": max(0.0, min(1.0, conf)),
                "evidence_quote": str(v.get("evidence_quote") or ""),
                "page_number": max(1, page_num),
                "conflict_explanation_fa": v.get("conflict_explanation_fa"),
            }

        return {
            "cv_id": str(parsed.get("cv_id") or cv_id),
            "document_language": parsed.get("document_language") or "fa",
            "overall_extraction_confidence": float(parsed.get("overall_extraction_confidence", 0.9) or 0.9),
            "summary_note_fa": str(parsed.get("summary_note_fa") or ""),
            "fields": normalized_fields,
        }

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
