"""
Multi-Provider AI Client (Production 1 — v2.1).

Preserves healthy multi-provider architecture:
- `local`: LM Studio / Ollama (OpenAI-compatible local server, Vision-capable)
- `antigravity_cli`: Antigravity CLI (`agy`) executed via subprocess
- `openai_api`: Standard OpenAI-Compatible / OpenRouter API
- Default timeout: `AI_TIMEOUT_SECONDS = 600` (10 minutes).

Critical Production 1 Audit Fixes:
- ZERO fake 95% regex fallback: `_fallback_rule_based_extractor` is COMPLETELY REMOVED.
  When AI is unavailable, times out, or returns invalid JSON, this client returns an
  explicit failure structure (`ai_failed=True`, `overall_extraction_confidence=0.0`)
  so `rules_engine.py` routes safely to `40 / hitl_unreadable_pdf` or `40 / hitl_red_flag`.
- Multi-page Vision support: sends up to `AI_MAX_VISION_PAGES` (default 6) pages as
  `image_url` blocks for OpenAI-compatible Vision endpoints, and writes temporary PNG
  files for `antigravity_cli` when scanned PDFs require visual inspection.
- Unified Auth Headers: `_build_headers()` attaches `Authorization: Bearer <api_key>`
  consistently across `test_model_response`, `analyze_cv`, and `evaluate_profile_photo`.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from backend.ai.pdf_processor import PdfProcessor
from backend.ai.prompts import (
    PHOTO_MODERATION_SYSTEM_PROMPT,
    build_comparison_prompt,
    build_system_prompt,
    get_structured_response_format,
)
from backend.config import (
    AI_MAX_VISION_PAGES,
    AI_TIMEOUT_SECONDS,
    ANTIGRAVITY_CLI_CMD,
    CONFIDENCE_THRESHOLD,
    DEFAULT_LLM_PROVIDER,
    FALLBACK_AI_MODEL,
    LM_STUDIO_BASE_URL,
    OPENAI_API_BASE_URL,
    OPENAI_API_KEY,
    OPENAI_API_MODEL,
)
from backend.schemas.canonical import PolicyCardSchema
from backend.security.system_logger import SystemLogger


class LmStudioClient:
    """
    Multi-provider AI analysis & Vision client (local / antigravity_cli / openai_api).
    Strictly enforces real confidence reporting with zero fake regex fallback.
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
                    use_vision = str(vis_val).lower() == "true"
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

    def _build_headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _get_agy_model_id(self) -> Optional[str]:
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
            r = requests.get(f"{self.base_url}/models", headers=self._build_headers(), timeout=3)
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
                    has_vision = any(kw in m_lower for kw in ("gemini", "claude", "gpt-4", "vision", "pro", "flash"))
                    badges = [
                        {"key": "cli", "label": "Antigravity CLI", "icon": "🤖", "color": "indigo"},
                        {"key": "thinking", "label": "تفکر تحلیلی (Reasoning)", "icon": "🧠", "color": "purple"},
                    ]
                    if has_vision:
                        badges.append({"key": "vision", "label": "بینایی ماشین (Vision)", "icon": "👁️", "color": "emerald"})
                    if is_fast:
                        badges.append({"key": "fast", "label": "سرعت بالا", "icon": "⚡", "color": "amber"})

                    full_id = f"agy:{m_id}"
                    parsed_models.append({
                        "id": full_id,
                        "model_id": m_id,
                        "name": f"Antigravity CLI — {m_label}",
                        "provider": "antigravity_cli",
                        "has_vision": has_vision,
                        "has_thinking": True,
                        "is_fast": is_fast,
                        "badges": badges,
                        "is_current": (
                            self.provider == "antigravity_cli"
                            and (self.model_name == full_id or current_agy_id == m_id)
                        ),
                    })
        except Exception as exc:
            SystemLogger.warning(f"خطا در دریافت لیست مدل‌های Antigravity CLI: {exc}", module="ANTIGRAVITY_CLI")

        if not parsed_models:
            parsed_models.append({
                "id": "agy:default",
                "model_id": "default",
                "name": "Antigravity CLI (پیش‌فرض سیستم)",
                "provider": "antigravity_cli",
                "has_vision": True,
                "has_thinking": True,
                "is_fast": False,
                "badges": [
                    {"key": "cli", "label": "Antigravity CLI", "icon": "🤖", "color": "indigo"},
                    {"key": "vision", "label": "بینایی ماشین (Vision)", "icon": "👁️", "color": "emerald"},
                ],
                "is_current": (self.provider == "antigravity_cli" and current_agy_id is None),
            })

        return parsed_models

    def get_available_models(self) -> List[Dict[str, Any]]:
        models_list: List[Dict[str, Any]] = []
        lm_url = LM_STUDIO_BASE_URL.rstrip("/") if self.provider != "local" else self.base_url

        try:
            r = requests.get(f"{lm_url}/models", timeout=3)
            if r.status_code == 200:
                for item in r.json().get("data", []):
                    m_id = item.get("id", "")
                    m_lower = m_id.lower()
                    if "embedding" in m_lower or "embed" in m_lower:
                        continue
                    has_vision = any(
                        kw in m_lower
                        for kw in ("vision", "vl", "gemma-4", "gemma-3n", "llama-3.2-11b", "pixtral", "llava", "omni", "multimodal", "image")
                    )
                    has_thinking = any(
                        kw in m_lower
                        for kw in ("reasoning", "thinking", "r1", "deepseek-r1", "sonnet", "claude", "coder", "gemma-4")
                    )
                    is_fast = any(kw in m_lower for kw in ("0.6b", "1b", "1.2b", "4b", "8b", "fast", "mini"))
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
                        "is_current": (self.provider == "local" and m_id == self.model_name),
                    })
        except Exception as exc:
            SystemLogger.warning(f"خطا در دریافت لیست مدل‌های LM Studio: {exc}", module="LM_STUDIO")

        models_list.extend(self._get_antigravity_cli_models())
        return models_list

    def _test_antigravity_cli_response(self) -> Dict[str, Any]:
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
                    content = str(wrapper.get("response") or "")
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
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def test_model_response(self) -> Dict[str, Any]:
        if self.provider == "antigravity_cli":
            return self._test_antigravity_cli_response()

        start_time = time.time()
        test_prompt = 'Return a JSON object with: {"status": "ok", "model": "' + self.model_name + '"}'
        payload = {
            "model": self.model_name,
            "messages": [{"role": "user", "content": test_prompt}],
            "temperature": 0.1,
            "max_tokens": 400,
        }
        try:
            r = requests.post(
                f"{self.base_url}/chat/completions",
                json=payload,
                headers=self._build_headers(),
                timeout=20,
            )
            latency_ms = int((time.time() - start_time) * 1000)
            if r.status_code == 200:
                data = r.json()
                msg = data["choices"][0]["message"]
                return {
                    "success": True,
                    "model": self.model_name,
                    "latency_ms": latency_ms,
                    "content": msg.get("content") or "",
                    "reasoning": (msg.get("reasoning_content") or "")[:250] or None,
                }
            return {"success": False, "error": f"HTTP {r.status_code}: {r.text[:200]}"}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    @staticmethod
    def _build_failure_result(cv_id: str, error_reason_fa: str, provider: str, model_name: str) -> Dict[str, Any]:
        """
        Explicit structured AI failure output — ZERO fake 0.95 confidence, ZERO regex fabrication.
        Downstream rules_engine routes this safely to `40 / hitl_unreadable_pdf` or `40 / hitl_red_flag`.
        """
        return {
            "cv_id": str(cv_id),
            "ai_failed": True,
            "error_reason_fa": error_reason_fa,
            "document_language": "unknown",
            "overall_extraction_confidence": 0.0,
            "confidence_threshold": CONFIDENCE_THRESHOLD,
            "summary_note_fa": f"خطا در تحلیل هوش مصنوعی: {error_reason_fa}",
            "generated_biography_html": None,
            "fields": {},
            "extracted_experiences": [],
            "extracted_educations": [],
            "extracted_courses": [],
            "extracted_skills": [],
            "provider": provider,
            "model_name": model_name,
        }

    def analyze_cv(
        self,
        cv_id: str,
        pdf_text: str,
        current_site_values: Dict[str, Any],
        schema_fields: Dict[str, Any],
        base64_images: Optional[List[str]] = None,
        policy_cards: Optional[List[PolicyCardSchema]] = None,
        timeout: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Routes CV extraction and comparison to the active LLM provider (`local`, `antigravity_cli`, `openai_api`).
        Supports multi-page Vision up to `AI_MAX_VISION_PAGES` (default: 6).
        Never fabricates fallback data on failure.
        """
        req_timeout = timeout or self.default_timeout or AI_TIMEOUT_SECONDS
        system_prompt = build_system_prompt(policy_cards=policy_cards, sample_text=pdf_text or "")
        user_prompt_text = build_comparison_prompt(
            cv_id=cv_id,
            pdf_text=pdf_text,
            current_site_values=current_site_values,
            schema_fields=schema_fields,
            policy_cards=policy_cards,
        )

        capped_images = (base64_images or [])[: max(1, AI_MAX_VISION_PAGES)]

        if self.provider == "antigravity_cli":
            return self._analyze_via_antigravity_cli(
                cv_id=cv_id,
                system_prompt=system_prompt,
                user_prompt_text=user_prompt_text,
                base64_images=capped_images,
                timeout=req_timeout,
            )

        return self._analyze_via_openai_compatible(
            cv_id=cv_id,
            system_prompt=system_prompt,
            user_prompt_text=user_prompt_text,
            base64_images=capped_images,
            timeout=req_timeout,
        )

    def _analyze_via_antigravity_cli(
        self,
        cv_id: str,
        system_prompt: str,
        user_prompt_text: str,
        base64_images: List[str],
        timeout: int,
    ) -> Dict[str, Any]:
        if not self.is_available():
            msg = f"دستور Antigravity CLI ({self.cli_cmd}) در سیستم یافت نشد."
            SystemLogger.error(msg, module="ANTIGRAVITY_CLI")
            return self._build_failure_result(cv_id, msg, self.provider, self.model_name)

        temp_img_paths: List[Path] = []
        vision_attachment_hint = ""
        try:
            if self.use_vision and base64_images:
                temp_img_paths = PdfProcessor.save_base64_pages_to_temp_files(base64_images)
                paths_listing = "\n".join(f"- {p}" for p in temp_img_paths)
                vision_attachment_hint = (
                    f"\n\nتصاویر صفحات PDF رزومه ({len(temp_img_paths)} صفحه) برای بررسی بصری در مسیرهای زیر ذخیره شده‌اند. "
                    f"حتماً تمام صفحات تصویری (به‌ویژه صفحه دوم برای دوره‌ها و گواهینامه‌های اسکن‌شده) را با ابزار خواندن فایل/تصویر بررسی و استخراج کن:\n"
                    f"{paths_listing}\n"
                )

            full_prompt = f"{system_prompt}\n\n{user_prompt_text}{vision_attachment_hint}"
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
                f"ارسال درخواست تحلیل به Antigravity CLI ({self.cli_cmd}, مدل: {agy_model or 'پیش‌فرض'}, صفحات Vision: {len(temp_img_paths)}) برای رزومه #{cv_id} (تایم‌اوت: {timeout}s)...",
                module="ANTIGRAVITY_CLI",
            )

            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
            if proc.returncode != 0 or not (proc.stdout or "").strip():
                err = (proc.stderr or proc.stdout or f"Exit code {proc.returncode}").strip()[:300]
                SystemLogger.error(f"خطای Antigravity CLI برای #{cv_id}: {err}", module="ANTIGRAVITY_CLI")
                return self._build_failure_result(cv_id, f"خطا در اجرای Antigravity CLI: {err}", self.provider, self.model_name)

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
                validated["provider"] = self.provider
                validated["model_name"] = self.model_name
                validated["ai_failed"] = False
                SystemLogger.success(
                    f"پاسخ Structured JSON از Antigravity CLI برای رزومه #{cv_id} دریافت شد (اطمینان: {validated['overall_extraction_confidence']:.2f}).",
                    module="ANTIGRAVITY_CLI",
                )
                return validated

            msg = "خروجی Antigravity CLI مطابق JSON Schema نبود (بدون Fallback جعلی؛ ارجاع به اپراتور)."
            SystemLogger.warning(msg, module="ANTIGRAVITY_CLI")
            return self._build_failure_result(cv_id, msg, self.provider, self.model_name)

        except subprocess.TimeoutExpired:
            msg = f"مهلت پردازش Antigravity CLI ({timeout} ثانیه) به پایان رسید."
            SystemLogger.error(msg, module="ANTIGRAVITY_CLI")
            return self._build_failure_result(cv_id, msg, self.provider, self.model_name)
        except Exception as exc:
            msg = f"خطای غیرمنتظره در Antigravity CLI: {exc}"
            SystemLogger.error(msg, module="ANTIGRAVITY_CLI")
            return self._build_failure_result(cv_id, msg, self.provider, self.model_name)
        finally:
            if temp_img_paths:
                parent_dir = temp_img_paths[0].parent
                shutil.rmtree(parent_dir, ignore_errors=True)

    def _analyze_via_openai_compatible(
        self,
        cv_id: str,
        system_prompt: str,
        user_prompt_text: str,
        base64_images: List[str],
        timeout: int,
    ) -> Dict[str, Any]:
        provider_label = "API استاندارد" if self.provider == "openai_api" else "مدل لوکال"
        if not self.is_available():
            msg = f"سرویس {provider_label} در {self.base_url} در دسترس نیست."
            SystemLogger.error(msg, module="LM_STUDIO")
            return self._build_failure_result(cv_id, msg, self.provider, self.model_name)

        use_vision_for_request = bool(self.use_vision and base64_images)
        timeout_mins = max(1, round(timeout / 60))

        if use_vision_for_request:
            SystemLogger.info(
                f"ارسال درخواست Vision چندصفحه‌ای ({len(base64_images)} صفحه) به {provider_label} ({self.model_name}) برای رزومه #{cv_id} (مهلت: {timeout_mins} دقیقه)...",
                module="LM_STUDIO",
            )
            user_content: Any = [{"type": "text", "text": user_prompt_text}]
            for b64_img in base64_images:
                user_content.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{b64_img}"},
                    }
                )
        else:
            SystemLogger.info(
                f"ارسال درخواست تحلیل متنی به {provider_label} ({self.model_name}) برای رزومه #{cv_id} (مهلت: {timeout_mins} دقیقه)...",
                module="LM_STUDIO",
            )
            user_content = user_prompt_text

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]

        headers = self._build_headers()
        payload: Dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
            "temperature": 0.1,
            "max_tokens": 3000,
            "response_format": get_structured_response_format(),
        }

        try:
            r = requests.post(
                f"{self.base_url}/chat/completions",
                json=payload,
                headers=headers,
                timeout=timeout,
            )
            if r.status_code in (400, 422):
                payload["response_format"] = {"type": "json_object"}
                r = requests.post(
                    f"{self.base_url}/chat/completions",
                    json=payload,
                    headers=headers,
                    timeout=timeout,
                )
                if r.status_code in (400, 422):
                    payload.pop("response_format", None)
                    r = requests.post(
                        f"{self.base_url}/chat/completions",
                        json=payload,
                        headers=headers,
                        timeout=timeout,
                    )

            if r.status_code != 200:
                msg = f"کد خطای HTTP {r.status_code} از {provider_label}: {r.text[:200]}"
                SystemLogger.error(msg, module="LM_STUDIO")
                return self._build_failure_result(cv_id, msg, self.provider, self.model_name)

            data = r.json()
            msg_obj = data["choices"][0]["message"]
            raw_text = msg_obj.get("content") or ""
            reasoning_text = msg_obj.get("reasoning_content") or ""

            parsed = self._parse_json_response(raw_text, cv_id, reasoning_text)
            validated = self._validate_structured_output(parsed, cv_id)
            if validated:
                validated["provider"] = self.provider
                validated["model_name"] = self.model_name
                validated["ai_failed"] = False
                validated["token_usage"] = data.get("usage") or {}
                SystemLogger.success(
                    f"پاسخ Structured JSON مدل {self.model_name} برای #{cv_id} دریافت شد (اطمینان: {validated['overall_extraction_confidence']:.2f}, صفحات Vision: {len(base64_images) if use_vision_for_request else 0}).",
                    module="LM_STUDIO",
                )
                return validated

            msg = "پاسخ مدل ساختار JSON معتبر نداشت (بدون Fallback جعلی؛ ارجاع به اپراتور)."
            SystemLogger.warning(msg, module="LM_STUDIO")
            return self._build_failure_result(cv_id, msg, self.provider, self.model_name)

        except Exception as exc:
            msg = f"خطا یا اتمام مهلت مدل {self.model_name} ({timeout}s): {exc}"
            SystemLogger.error(msg, module="LM_STUDIO")
            return self._build_failure_result(cv_id, msg, self.provider, self.model_name)

    def evaluate_profile_photo(self, image_base64: str, prompt_text: str = "") -> Dict[str, Any]:
        """
        Vision evaluator callable compatible with `DecoupledPhotoModerator.moderate`.
        Returns `{"decision": "approve" | "remove", "reason": str, "confidence": float}`.
        """
        if not self.use_vision or not self.is_available():
            return {
                "decision": "approve",
                "reason": "سرویس بینایی ماشین در دسترس نبود؛ عکس جهت عدم مسدودسازی موقتاً تایید شد.",
                "confidence": 0.0,
            }

        user_prompt = prompt_text or "لطفاً این عکس پروفایل را برای پلتفرم استخدامی صنعت نفت بررسی کن و فقط JSON برگردان."

        if self.provider == "antigravity_cli":
            temp_paths = PdfProcessor.save_base64_pages_to_temp_files([image_base64], prefix="profile_photo_")
            try:
                full_prompt = (
                    f"{PHOTO_MODERATION_SYSTEM_PROMPT}\n\n{user_prompt}\n"
                    f"مسیر فایل تصویر: {temp_paths[0]}"
                )
                cmd = [self.cli_cmd, "-p", full_prompt, "--output-format", "json", "--disable-slash-commands"]
                agy_model = self._get_agy_model_id()
                if agy_model:
                    cmd.extend(["--model", agy_model])
                proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
                if proc.returncode == 0 and proc.stdout.strip():
                    raw_out = proc.stdout.strip()
                    try:
                        wrapper = json.loads(raw_out)
                        if isinstance(wrapper, dict) and "response" in wrapper:
                            raw_out = str(wrapper["response"])
                    except Exception:
                        pass
                    parsed = self._parse_json_response(raw_out, "photo")
                    if isinstance(parsed, dict) and parsed.get("decision") in ("approve", "remove"):
                        return parsed
            except Exception as exc:
                SystemLogger.warning(f"خطای بررسی عکس با Antigravity CLI: {exc}", module="PHOTO_MOD")
            finally:
                if temp_paths:
                    shutil.rmtree(temp_paths[0].parent, ignore_errors=True)
            return {"decision": "approve", "reason": "عدم دریافت پاسخ قطعی از بینایی ماشین.", "confidence": 0.0}

        # OpenAI-compatible / local Vision endpoint
        payload = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": PHOTO_MODERATION_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_prompt},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_base64}"}},
                    ],
                },
            ],
            "temperature": 0.0,
            "max_tokens": 300,
        }
        try:
            r = requests.post(
                f"{self.base_url}/chat/completions",
                json=payload,
                headers=self._build_headers(),
                timeout=60,
            )
            if r.status_code == 200:
                content = r.json()["choices"][0]["message"].get("content") or ""
                parsed = self._parse_json_response(content, "photo")
                if isinstance(parsed, dict) and parsed.get("decision") in ("approve", "remove"):
                    return parsed
        except Exception as exc:
            SystemLogger.warning(f"خطای بررسی عکس با Vision: {exc}", module="PHOTO_MOD")

        return {"decision": "approve", "reason": "عدم دریافت پاسخ قطعی از بینایی ماشین.", "confidence": 0.0}

    @staticmethod
    def _parse_json_response(
        raw_text: str,
        cv_id: str,
        reasoning_text: str = "",
    ) -> Optional[Dict[str, Any]]:
        candidates = [raw_text or ""]
        if reasoning_text:
            candidates.append(reasoning_text)

        for text in candidates:
            cleaned = text.strip()
            if not cleaned:
                continue
            # Remove markdown code fences if present
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
            cleaned = re.sub(r"\s*```$", "", cleaned)
            try:
                obj = json.loads(cleaned)
                if isinstance(obj, dict):
                    return obj
            except Exception:
                pass

            # Extract outermost JSON object
            start = cleaned.find("{")
            end = cleaned.rfind("}")
            if start != -1 and end > start:
                try:
                    obj = json.loads(cleaned[start : end + 1])
                    if isinstance(obj, dict):
                        return obj
                except Exception:
                    pass
        return None

    @staticmethod
    def _validate_structured_output(
        parsed: Optional[Dict[str, Any]],
        cv_id: str,
    ) -> Optional[Dict[str, Any]]:
        if not isinstance(parsed, dict) or not isinstance(parsed.get("fields"), dict):
            return None

        raw_conf = parsed.get("overall_extraction_confidence")
        try:
            overall_conf = max(0.0, min(1.0, float(raw_conf)))
        except (TypeError, ValueError):
            overall_conf = 0.0

        normalized_fields: Dict[str, Dict[str, Any]] = {}
        for f_key, f_val in parsed.get("fields", {}).items():
            if not isinstance(f_val, dict):
                continue
            status = str(f_val.get("status") or "MATCH").upper()
            if status not in ("MATCH", "FILL_FROM_PDF", "CONFLICT"):
                status = "MATCH"
            try:
                conf = max(0.0, min(1.0, float(f_val.get("confidence", 0.0))))
            except (TypeError, ValueError):
                conf = 0.0
            try:
                page_no = max(1, int(f_val.get("page_number", 1)))
            except (TypeError, ValueError):
                page_no = 1

            normalized_fields[f_key] = {
                "site_value": f_val.get("site_value"),
                "pdf_value": f_val.get("pdf_value"),
                "status": status,
                "confidence": conf,
                "evidence_quote": str(f_val.get("evidence_quote") or ""),
                "page_number": page_no,
                "conflict_explanation_fa": f_val.get("conflict_explanation_fa"),
            }

        return {
            "cv_id": str(parsed.get("cv_id") or cv_id),
            "document_language": str(parsed.get("document_language") or "unknown"),
            "overall_extraction_confidence": overall_conf,
            "summary_note_fa": str(parsed.get("summary_note_fa") or ""),
            "generated_biography_html": parsed.get("generated_biography_html"),
            "fields": normalized_fields,
            "extracted_experiences": parsed.get("extracted_experiences") or [],
            "extracted_educations": parsed.get("extracted_educations") or [],
            "extracted_courses": parsed.get("extracted_courses") or [],
            "extracted_skills": parsed.get("extracted_skills") or [],
        }
