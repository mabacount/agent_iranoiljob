"""
Faraz SMS / IranPayamak REST API v1 Client (Production 1 — v2.1).

Strictly adheres to `G02_03_API_Data_State_Contract.md`:
- Base URL: `https://api.iranpayamak.com/ws/v1`
- Auth Header: `Api-Key: <FARAZ_SMS_API_KEY>`
- Endpoints:
    * `POST /sms/pattern`
    * `POST /sms/simple`
    * `GET  /send_request/{id}`
    * `GET  /account/balance`
- Mobile Normalization: strict Iranian `09XXXXXXXXX` format (11 digits).
- Safe Default: `SMS_DRY_RUN=true` by default — logs payload without hitting live SMS gateway.
- Flexible Response Parser: NEVER hardcodes undocumented success keys before the first live test;
  captures full raw JSON body (`raw_response_json`), HTTP status code, and best-effort `request_id`.
- 3-Part Offshore Defect SMS Builder (`build_offshore_defect_sms_text`):
    1. Reminder to upload complete PDF resume
    2. Exact missing section(s) from the user's profile
    3. Support phone number read dynamically from `.env` (`SUPPORT_PHONE`)
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import requests

from backend.config import (
    FARAZ_SMS_API_KEY,
    FARAZ_SMS_BASE_URL,
    FARAZ_SMS_LINE_NUMBER,
    FARAZ_SMS_PATTERN_AWAITING_ANSWER,
    SMS_DRY_RUN,
    SUPPORT_PHONE,
)
from backend.security.system_logger import SystemLogger


def normalize_iranian_mobile(raw_mobile: Optional[str]) -> Optional[str]:
    """
    Normalizes Iranian mobile numbers to `09XXXXXXXXX` (11 ASCII digits).
    Handles Persian/Arabic digits, `+98`, `0098`, `98`, or missing leading `0`.
    Returns `None` if invalid.
    """
    if not raw_mobile:
        return None

    trans_table = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    digits = re.sub(r"\D+", "", str(raw_mobile).translate(trans_table))

    if digits.startswith("0098"):
        digits = "0" + digits[4:]
    elif digits.startswith("98") and len(digits) == 12:
        digits = "0" + digits[2:]
    elif digits.startswith("9") and len(digits) == 10:
        digits = "0" + digits

    if len(digits) == 11 and digits.startswith("09"):
        return digits
    return None


def build_offshore_defect_sms_text(
    candidate_name: Optional[str],
    missing_sections: List[str],
    nudge_day: int = 0,
    support_phone: Optional[str] = None,
) -> str:
    """
    Builds the exact 3-part offshore-friendly defect SMS required by v2.1:
    1. Reminder to upload PDF resume
    2. Exact missing section(s)
    3. Support phone number from `.env` (`SUPPORT_PHONE`)
    """
    name_part = f"{candidate_name.strip()} گرامی" if (candidate_name and candidate_name.strip()) else "کارجوی گرامی"
    missing_str = "، ".join(missing_sections) if missing_sections else "اطلاعات پایه رزومه"
    phone = (support_phone if support_phone is not None else SUPPORT_PHONE).strip()
    support_line = f"پشتیبانی ایران اویل جاب: {phone}" if phone else "پشتیبانی سامانه ایران اویل جاب"

    day_prefix = ""
    if nudge_day == 38:
        day_prefix = "یادآوری نهایی (۷ روز تا انقضای خودکار ۴۵ روزه): "
    elif nudge_day > 0:
        day_prefix = f"یادآوری روز {nudge_day}: "

    return (
        f"{name_part}، {day_prefix}"
        f"برای تایید رزومه در ایران اویل جاب، لطفاً بخش‌های ناقص ({missing_str}) را تکمیل کرده "
        f"یا فایل PDF رزومه کامل خود را در پنل کاربری بارگذاری نمایید. "
        f"{support_line}"
    )


@dataclass
class SmsDispatchResult:
    success: bool
    dry_run: bool
    recipient: Optional[str]
    endpoint: str
    http_status: Optional[int] = None
    request_id: Optional[str] = None
    raw_response_json: Dict[str, Any] = field(default_factory=dict)
    raw_response_text: str = ""
    error_message: Optional[str] = None


class FarazSmsClient:
    """Faraz SMS / IranPayamak REST API v1 client with Dry-Run guard and flexible response parser."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        line_number: Optional[str] = None,
        dry_run: Optional[bool] = None,
        timeout: int = 20,
    ):
        self.base_url = (base_url or FARAZ_SMS_BASE_URL or "https://api.iranpayamak.com/ws/v1").rstrip("/")
        self.api_key = (api_key if api_key is not None else FARAZ_SMS_API_KEY).strip()
        self.line_number = (line_number if line_number is not None else FARAZ_SMS_LINE_NUMBER).strip()
        self.dry_run = SMS_DRY_RUN if dry_run is None else bool(dry_run)
        self.timeout = int(timeout)

    def _headers(self) -> Dict[str, str]:
        return {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Api-Key": self.api_key,
        }

    @staticmethod
    def _parse_flexible_response(resp: requests.Response, recipient: Optional[str], endpoint: str) -> SmsDispatchResult:
        """
        Flexible parser: avoids hardcoding undocumented Faraz v1 success keys until first live test.
        Logs full raw JSON body and extracts `request_id` via best-effort key discovery.
        """
        raw_text = resp.text or ""
        raw_json: Dict[str, Any] = {}
        try:
            parsed = resp.json()
            raw_json = parsed if isinstance(parsed, dict) else {"data": parsed}
        except Exception:
            raw_json = {"raw_text": raw_text[:1000]}

        # Best-effort request_id extraction across possible v1 shapes
        req_id = None
        for key in ("id", "request_id", "send_request_id", "message_id", "bulk_id"):
            if key in raw_json and raw_json[key] is not None:
                req_id = str(raw_json[key])
                break
        if req_id is None and isinstance(raw_json.get("data"), dict):
            for key in ("id", "request_id", "send_request_id", "message_id"):
                if key in raw_json["data"] and raw_json["data"][key] is not None:
                    req_id = str(raw_json["data"][key])
                    break

        # Determine success conservatively from HTTP 2xx and absence of explicit error flag
        explicit_error = raw_json.get("error") or (raw_json.get("status") in ("error", "failed", False))
        is_ok = (200 <= resp.status_code < 300) and not explicit_error

        SystemLogger.info(
            f"پاسخ خام فراز اس‌ام‌اس ({endpoint} | HTTP {resp.status_code}): {json.dumps(raw_json, ensure_ascii=False)[:600]}",
            module="FARAZ_SMS",
        )

        return SmsDispatchResult(
            success=is_ok,
            dry_run=False,
            recipient=recipient,
            endpoint=endpoint,
            http_status=resp.status_code,
            request_id=req_id,
            raw_response_json=raw_json,
            raw_response_text=raw_text[:2000],
            error_message=None if is_ok else f"HTTP {resp.status_code}: {raw_text[:300]}",
        )

    def send_pattern_sms(
        self,
        recipient_mobile: str,
        pattern_code: Optional[str] = None,
        values: Optional[Dict[str, str]] = None,
    ) -> SmsDispatchResult:
        """Calls `POST /sms/pattern` (respects `SMS_DRY_RUN=true`)."""
        mobile = normalize_iranian_mobile(recipient_mobile)
        endpoint = f"{self.base_url}/sms/pattern"
        if not mobile:
            return SmsDispatchResult(
                success=False,
                dry_run=self.dry_run,
                recipient=recipient_mobile,
                endpoint=endpoint,
                error_message="شماره موبایل نامعتبر است (فرمت مورد انتظار: 09XXXXXXXXX).",
            )

        code = (pattern_code or FARAZ_SMS_PATTERN_AWAITING_ANSWER or "").strip()
        payload = {
            "code": code,
            "attributes": values or {},
            "recipient": mobile,
            "line_number": self.line_number,
            "number_format": "english",
        }

        if self.dry_run:
            SystemLogger.info(
                f"[SMS DRY-RUN] POST /sms/pattern -> {mobile} | payload={json.dumps(payload, ensure_ascii=False)}",
                module="FARAZ_SMS",
            )
            return SmsDispatchResult(
                success=True,
                dry_run=True,
                recipient=mobile,
                endpoint=endpoint,
                http_status=200,
                request_id="dry_run_pattern",
                raw_response_json={"dry_run": True, "payload": payload},
            )

        if not self.api_key:
            return SmsDispatchResult(
                success=False,
                dry_run=False,
                recipient=mobile,
                endpoint=endpoint,
                error_message="کلید FARAZ_SMS_API_KEY در فایل .env تنظیم نشده است.",
            )

        try:
            resp = requests.post(endpoint, json=payload, headers=self._headers(), timeout=self.timeout)
            return self._parse_flexible_response(resp, mobile, endpoint)
        except Exception as exc:
            SystemLogger.error(f"خطا در ارسال پیامک پترن به {mobile}: {exc}", module="FARAZ_SMS")
            return SmsDispatchResult(
                success=False,
                dry_run=False,
                recipient=mobile,
                endpoint=endpoint,
                error_message=str(exc),
            )

    def send_simple_sms(self, recipient_mobile: str, message_text: str) -> SmsDispatchResult:
        """Calls `POST /sms/simple` (respects `SMS_DRY_RUN=true`)."""
        mobile = normalize_iranian_mobile(recipient_mobile)
        endpoint = f"{self.base_url}/sms/simple"
        if not mobile:
            return SmsDispatchResult(
                success=False,
                dry_run=self.dry_run,
                recipient=recipient_mobile,
                endpoint=endpoint,
                error_message="شماره موبایل نامعتبر است (فرمت مورد انتظار: 09XXXXXXXXX).",
            )

        payload = {
            "line_number": self.line_number,
            "recipient": mobile,
            "message": message_text,
        }

        if self.dry_run:
            SystemLogger.info(
                f"[SMS DRY-RUN] POST /sms/simple -> {mobile} | text='{message_text}'",
                module="FARAZ_SMS",
            )
            return SmsDispatchResult(
                success=True,
                dry_run=True,
                recipient=mobile,
                endpoint=endpoint,
                http_status=200,
                request_id="dry_run_simple",
                raw_response_json={"dry_run": True, "payload": payload},
            )

        if not self.api_key:
            return SmsDispatchResult(
                success=False,
                dry_run=False,
                recipient=mobile,
                endpoint=endpoint,
                error_message="کلید FARAZ_SMS_API_KEY در فایل .env تنظیم نشده است.",
            )

        try:
            resp = requests.post(endpoint, json=payload, headers=self._headers(), timeout=self.timeout)
            return self._parse_flexible_response(resp, mobile, endpoint)
        except Exception as exc:
            SystemLogger.error(f"خطا در ارسال پیامک ساده به {mobile}: {exc}", module="FARAZ_SMS")
            return SmsDispatchResult(
                success=False,
                dry_run=False,
                recipient=mobile,
                endpoint=endpoint,
                error_message=str(exc),
            )

    def send_offshore_defect_nudge(
        self,
        recipient_mobile: str,
        candidate_name: Optional[str],
        missing_sections: List[str],
        nudge_day: int = 0,
        pattern_code: Optional[str] = None,
    ) -> SmsDispatchResult:
        """
        Dispatches the 3-part offshore defect SMS (PDF upload reminder + exact missing sections + SUPPORT_PHONE).
        Uses `POST /sms/pattern` when a pattern code is configured, otherwise `POST /sms/simple`.
        """
        message_text = build_offshore_defect_sms_text(
            candidate_name=candidate_name,
            missing_sections=missing_sections,
            nudge_day=nudge_day,
        )
        code = (pattern_code or FARAZ_SMS_PATTERN_AWAITING_ANSWER or "").strip()
        if code:
            return self.send_pattern_sms(
                recipient_mobile=recipient_mobile,
                pattern_code=code,
                values={
                    "name": (candidate_name or "کارجو").strip(),
                    "missing": "، ".join(missing_sections) if missing_sections else "اطلاعات پایه رزومه",
                    "support_phone": SUPPORT_PHONE or "پشتیبانی سایت",
                    "day": str(nudge_day),
                },
            )
        return self.send_simple_sms(recipient_mobile=recipient_mobile, message_text=message_text)

    def get_send_request_status(self, request_id: str) -> SmsDispatchResult:
        """Calls `GET /send_request/{id}` to check delivery status."""
        endpoint = f"{self.base_url}/send_request/{request_id}"
        if self.dry_run:
            return SmsDispatchResult(
                success=True,
                dry_run=True,
                recipient=None,
                endpoint=endpoint,
                http_status=200,
                request_id=request_id,
                raw_response_json={"dry_run": True, "request_id": request_id},
            )
        try:
            resp = requests.get(endpoint, headers=self._headers(), timeout=self.timeout)
            return self._parse_flexible_response(resp, None, endpoint)
        except Exception as exc:
            return SmsDispatchResult(
                success=False,
                dry_run=False,
                recipient=None,
                endpoint=endpoint,
                request_id=request_id,
                error_message=str(exc),
            )

    def get_account_balance(self) -> SmsDispatchResult:
        """Calls `GET /account/balance` to inspect SMS credit balance."""
        endpoint = f"{self.base_url}/account/balance"
        if self.dry_run:
            return SmsDispatchResult(
                success=True,
                dry_run=True,
                recipient=None,
                endpoint=endpoint,
                http_status=200,
                raw_response_json={"dry_run": True, "balance": "DRY_RUN"},
            )
        try:
            resp = requests.get(endpoint, headers=self._headers(), timeout=self.timeout)
            return self._parse_flexible_response(resp, None, endpoint)
        except Exception as exc:
            return SmsDispatchResult(
                success=False,
                dry_run=False,
                recipient=None,
                endpoint=endpoint,
                error_message=str(exc),
            )
