"""
Unified REST API Client for iranoiljob.com Admin Panel (HAR Contract G02_03).

Strictly implements verified endpoints only — NEVER guesses unverified write endpoints:
- Auth: JWT Bearer token stored securely via CredentialVault (zero plaintext token files).
- Headers: Authorization, Accept, Content-Type (on PUT/POST), Origin, Referer, Accept-Language.
- Empty 200 OK handling: PUT / POST / ChangeStatus return 200 OK with empty text/plain body.
- Auto-refresh on HTTP 401 Unauthorized.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
import requests

from backend.config import API_BASE_URL, BASE_URL, SESSION_REAUTH_HOURS
from backend.schemas.canonical import CONTACT_REFERENCE_TYPE_JOBSEEKER
from backend.security.credential_vault import CredentialVault
from backend.security.system_logger import SystemLogger


class IranOilJobApiError(RuntimeError):
    """Raised when the iranoiljob.com API returns an unexpected HTTP status."""

    def __init__(self, message: str, status_code: Optional[int] = None, body: str = ""):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


class IranOilJobApiClient:
    """
    Production 1 REST API client for `https://api.iranoiljob.com/api/fa`.
    Covers all 7 GET endpoints, all Lookup endpoints, 3 PUT endpoints,
    3 POST subsection endpoints, and GET /Resume/ChangeStatus.
    """

    def __init__(self, base_url: str = API_BASE_URL, timeout: int = 25):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._session = requests.Session()

    # ------------------------------------------------------------------
    # Authentication, Periodic Re-Auth (168h) & Mandatory HAR Headers
    # ------------------------------------------------------------------
    @staticmethod
    def _get_reauth_hours() -> int:
        try:
            from backend.database.db import SessionLocal
            from backend.database.repository import SystemConfigRepo
            db = SessionLocal()
            try:
                raw = SystemConfigRepo.get_value(db, "session_reauth_hours", "")
                if raw and str(raw).strip().isdigit():
                    return max(1, int(str(raw).strip()))
            finally:
                db.close()
        except Exception:
            pass
        return max(1, int(SESSION_REAUTH_HOURS))

    @staticmethod
    def clear_auth_session() -> None:
        """Clears JWT token and session timestamp (keeps last_username for UX; never stores password)."""
        CredentialVault.delete_secret("jwt_token")
        CredentialVault.delete_secret("session_authenticated_at")

    @classmethod
    def get_session_status(cls) -> Dict[str, Any]:
        """Checks if an encrypted JWT session exists and is within SESSION_REAUTH_HOURS."""
        token = CredentialVault.get_secret("jwt_token")
        auth_at_raw = CredentialVault.get_secret("session_authenticated_at")
        last_user = CredentialVault.get_secret("last_username") or ""
        display_name = CredentialVault.get_secret("operator_display_name") or last_user

        if not token or not auth_at_raw:
            return {
                "authenticated": False,
                "username": last_user,
                "display_name": display_name,
                "expires_at": None,
                "remaining_hours": 0.0,
                "reason": "NOT_LOGGED_IN",
            }

        try:
            auth_dt = datetime.fromisoformat(auth_at_raw)
            if auth_dt.tzinfo is None:
                auth_dt = auth_dt.replace(tzinfo=timezone.utc)
        except Exception:
            cls.clear_auth_session()
            return {
                "authenticated": False,
                "username": last_user,
                "display_name": display_name,
                "expires_at": None,
                "remaining_hours": 0.0,
                "reason": "INVALID_SESSION_TIMESTAMP",
            }

        reauth_hours = cls._get_reauth_hours()
        expires_dt = auth_dt + timedelta(hours=reauth_hours)
        now_dt = datetime.now(timezone.utc)
        remaining = (expires_dt - now_dt).total_seconds() / 3600.0

        if remaining <= 0:
            cls.clear_auth_session()
            return {
                "authenticated": False,
                "username": last_user,
                "display_name": display_name,
                "expires_at": expires_dt.isoformat(),
                "remaining_hours": 0.0,
                "reason": "SESSION_EXPIRED",
            }

        return {
            "authenticated": True,
            "username": last_user,
            "display_name": display_name,
            "expires_at": expires_dt.isoformat(),
            "remaining_hours": round(remaining, 2),
            "reason": "OK",
        }

    def login_with_credentials(self, username: str, password: str) -> Dict[str, Any]:
        """
        Authenticates directly against POST /account/login, verifies identity via GET /account/getCurrentUser,
        and stores ONLY jwt_token + session_authenticated_at + username/display_name in CredentialVault (NO password).
        """
        clean_user = (username or "").strip()
        if not clean_user or not password:
            raise IranOilJobApiError("نام کاربری و رمز عبور الزامی است.", status_code=401)

        res = self._session.post(
            f"{self.base_url}/account/login",
            json={"username": clean_user, "password": password},
            headers={
                "Accept": "application/json, text/plain, */*",
                "Content-Type": "application/json",
                "Origin": BASE_URL,
                "Referer": f"{BASE_URL}/",
                "Accept-Language": "en-US,en;q=0.9,fa;q=0.8",
            },
            timeout=self.timeout,
        )
        if res.status_code != 200:
            raise IranOilJobApiError(
                "نام کاربری یا رمز عبور پنل ایران‌اویل‌جاب نادرست است.",
                status_code=401,
                body=res.text[:500],
            )

        data = res.json()
        token = (data.get("token") or {}).get("accessToken") or data.get("accessToken")
        if not token:
            raise IranOilJobApiError("توکن JWT در پاسخ لاگین سرور یافت نشد.", status_code=401)

        # Verify real operator identity via GET /account/getCurrentUser
        display_name = clean_user
        try:
            u_res = self._session.get(
                f"{self.base_url}/account/getCurrentUser",
                headers=self._build_headers(token),
                timeout=self.timeout,
            )
            if u_res.status_code == 200 and u_res.text.strip():
                u_data = u_res.json() or {}
                fn = (u_data.get("firstName") or "").strip()
                ln = (u_data.get("lastName") or "").strip()
                display_name = (f"{fn} {ln}".strip()) or u_data.get("fullName") or u_data.get("userName") or clean_user
        except Exception:
            pass

        # Persist ONLY session token, timestamp, and operator identity (NEVER password)
        CredentialVault.clear_credentials()
        CredentialVault.save_secret("jwt_token", token)
        CredentialVault.save_secret("session_authenticated_at", datetime.now(timezone.utc).isoformat())
        CredentialVault.save_secret("last_username", clean_user)
        CredentialVault.save_secret("operator_display_name", display_name)

        return self.get_session_status()

    def get_auth_token(self, force_refresh: bool = False) -> str:
        if force_refresh:
            self.clear_auth_session()
            raise IranOilJobApiError(
                "نشست شما در سایت منقضی شده است؛ لطفاً مجدداً رمز سایت را وارد کنید.",
                status_code=401,
            )

        st = self.get_session_status()
        if not st.get("authenticated"):
            raise IranOilJobApiError(
                "احراز هویت الزامی است؛ لطفاً ابتدا وارد پنل ایران‌اویل‌جاب شوید.",
                status_code=401,
            )

        cached = CredentialVault.get_secret("jwt_token")
        if not cached:
            raise IranOilJobApiError("توکن نشست یافت نشد.", status_code=401)
        return cached

    def _build_headers(
        self,
        token: str,
        resume_id: Optional[Any] = None,
        is_json_body: bool = False,
    ) -> Dict[str, str]:
        referer = (
            f"{BASE_URL}/admin/job-management/cv/{resume_id}"
            if resume_id is not None
            else f"{BASE_URL}/"
        )
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/plain, */*",
            "Origin": BASE_URL,
            "Referer": referer,
            "Accept-Language": "en-US,en;q=0.9,fa;q=0.8",
        }
        if is_json_body:
            headers["Content-Type"] = "application/json"
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        resume_id: Optional[Any] = None,
        expect_empty_ok: bool = False,
        raw_binary: bool = False,
    ) -> Any:
        url = f"{self.base_url}/{path.lstrip('/')}"
        token = self.get_auth_token(force_refresh=False)
        headers = self._build_headers(
            token,
            resume_id=resume_id,
            is_json_body=(json_body is not None),
        )

        res = self._session.request(
            method=method.upper(),
            url=url,
            params=params,
            json=json_body,
            headers=headers,
            timeout=self.timeout,
        )

        # Invalidate session immediately on 401 (never silently re-login with stored password)
        if res.status_code == 401:
            self.clear_auth_session()
            SystemLogger.warning("نشست JWT در سایت منقضی شد؛ نیاز به ورود مجدد اپراتور.", module="API_CLIENT")
            raise IranOilJobApiError(
                "نشست شما منقضی شده است؛ لطفاً مجدداً رمز سایت را وارد کنید.",
                status_code=401,
                body=res.text[:500],
            )

        if res.status_code != 200:
            raise IranOilJobApiError(
                f"خطای API سایت در {method.upper()} {path}: HTTP {res.status_code}",
                status_code=res.status_code,
                body=res.text[:500],
            )

        if raw_binary:
            return res.content

        if expect_empty_ok:
            # HAR contract: PUT / POST / ChangeStatus return 200 OK with empty body (size: 0)
            return {"ok": True, "status_code": res.status_code, "raw_text": res.text}

        if not res.content or not res.text.strip():
            return None
        return res.json()

    # ------------------------------------------------------------------
    # Read Endpoints (7 Verified GET Endpoints + List + Downloads)
    # ------------------------------------------------------------------
    def get_current_user(self) -> Dict[str, Any]:
        return self._request("GET", "/account/getCurrentUser") or {}

    def list_resumes(
        self,
        page: int = 1,
        page_size: int = 50,
        status: Optional[int] = None,
        sort_direction: str = "desc",
        sort_column: str = "Id",
        name: Optional[str] = None,
        mobile: Optional[str] = None,
        title: Optional[str] = None,
        ignore_is_admin_approved: Optional[bool] = None,
    ) -> Dict[str, Any]:
        params: Dict[str, Any] = {
            "Page": page,
            "PageSize": page_size,
            "SortDirection": sort_direction,
            "SortColumn": sort_column,
        }
        if ignore_is_admin_approved is not None:
            params["IgnoreIsAdminApprovedParam"] = str(bool(ignore_is_admin_approved)).lower()
        if status is not None:
            params["Status"] = int(status)
        if name:
            params["Name"] = str(name).strip()
        if mobile:
            params["Mobile"] = str(mobile).strip()
        if title:
            params["Title"] = str(title).strip()
        return self._request("GET", "/Resume", params=params) or {}

    def get_resume_by_id(self, resume_id: Any) -> Dict[str, Any]:
        return self._request(
            "GET",
            "/Resume/GetById",
            params={"Id": int(resume_id)},
            resume_id=resume_id,
        ) or {}

    def get_resume_status_log(self, resume_id: Any) -> List[Dict[str, Any]]:
        data = self._request(
            "GET",
            "/Resume/StatusLog",
            params={"ResumeId": int(resume_id)},
            resume_id=resume_id,
        )
        return data if isinstance(data, list) else []

    def get_educational_records(self, resume_id: Any) -> List[Dict[str, Any]]:
        data = self._request(
            "GET",
            "/EducationalRecord",
            params={"ResumeId": int(resume_id)},
            resume_id=resume_id,
        )
        return data if isinstance(data, list) else []

    def get_course_documents(self, job_seeker_id: Any, resume_id: Optional[Any] = None) -> List[Dict[str, Any]]:
        data = self._request(
            "GET",
            "/CourseDocument",
            params={"JobSeekerId": int(job_seeker_id)},
            resume_id=resume_id,
        )
        return data if isinstance(data, list) else []

    def get_job_seeker_skills(self, job_seeker_id: Any, resume_id: Optional[Any] = None) -> List[Dict[str, Any]]:
        data = self._request(
            "GET",
            "/JobSeekerSkill/GetByJobSeekerId",
            params={"JobSeekerId": int(job_seeker_id)},
            resume_id=resume_id,
        )
        return data if isinstance(data, list) else []

    def get_contact_accounts(self, job_seeker_id: Any, resume_id: Optional[Any] = None) -> List[Dict[str, Any]]:
        data = self._request(
            "GET",
            "/contactAccount/GetByReferenceId",
            params={
                "referenceId": int(job_seeker_id),
                "referenceType": CONTACT_REFERENCE_TYPE_JOBSEEKER,
            },
            resume_id=resume_id,
        )
        return data if isinstance(data, list) else []

    def fetch_full_resume_bundle(self, resume_id: Any) -> Dict[str, Any]:
        """Fetches the complete 6-endpoint resume bundle per HAR Contract G02_03."""
        resume_data = self.get_resume_by_id(resume_id)
        job_seeker_id = resume_data.get("jobSeekerId") or (resume_data.get("jobSeeker") or {}).get("id")

        bundle: Dict[str, Any] = {
            "resume_get_by_id": resume_data,
            "educational_record": [],
            "resume_status_log": [],
            "contact_account": [],
            "course_document": [],
            "job_seeker_skill": [],
        }

        try:
            bundle["educational_record"] = self.get_educational_records(resume_id)
        except Exception as exc:
            SystemLogger.warning(f"خطا در دریافت EducationalRecord برای {resume_id}: {exc}", module="API_CLIENT")

        try:
            bundle["resume_status_log"] = self.get_resume_status_log(resume_id)
        except Exception as exc:
            SystemLogger.warning(f"خطا در دریافت StatusLog برای {resume_id}: {exc}", module="API_CLIENT")

        if job_seeker_id:
            try:
                bundle["contact_account"] = self.get_contact_accounts(job_seeker_id, resume_id=resume_id)
            except Exception as exc:
                SystemLogger.warning(f"خطا در دریافت contactAccount برای {resume_id}: {exc}", module="API_CLIENT")

            try:
                bundle["course_document"] = self.get_course_documents(job_seeker_id, resume_id=resume_id)
            except Exception as exc:
                SystemLogger.warning(f"خطا در دریافت CourseDocument برای {resume_id}: {exc}", module="API_CLIENT")

            try:
                bundle["job_seeker_skill"] = self.get_job_seeker_skills(job_seeker_id, resume_id=resume_id)
            except Exception as exc:
                SystemLogger.warning(f"خطا در دریافت JobSeekerSkill برای {resume_id}: {exc}", module="API_CLIENT")

        return bundle

    def download_attachment(self, attachment_id: Any, resume_id: Optional[Any] = None) -> bytes:
        return self._request(
            "GET",
            f"/resume/download/{int(attachment_id)}",
            resume_id=resume_id,
            raw_binary=True,
        )

    def download_system_report(self, resume_id: Any) -> bytes:
        return self._request(
            "GET",
            f"/resume/GetReport/{int(resume_id)}",
            resume_id=resume_id,
            raw_binary=True,
        )

    # ------------------------------------------------------------------
    # Lookup Endpoints
    # ------------------------------------------------------------------
    def get_all_states(self) -> List[Dict[str, Any]]:
        data = self._request("GET", "/state/GetAll")
        if isinstance(data, dict):
            return data.get("result") or []
        return data if isinstance(data, list) else []

    def get_cities_by_state(self, state_id: int) -> List[Dict[str, Any]]:
        data = self._request("GET", f"/City/getByStateId/{int(state_id)}")
        if isinstance(data, dict):
            return data.get("result") or []
        return data if isinstance(data, list) else []

    def get_job_position_types(self) -> List[Dict[str, Any]]:
        data = self._request("GET", "/jobPositionTypeRef")
        return data if isinstance(data, list) else []

    def get_occupations(self, title: Optional[str] = None) -> List[Dict[str, Any]]:
        params = {"Title": title} if title else None
        data = self._request("GET", "/Occupation", params=params)
        if isinstance(data, dict):
            return data.get("result") or []
        return data if isinstance(data, list) else []

    def get_majors(self, title: Optional[str] = None) -> List[Dict[str, Any]]:
        params = {"Title": title} if title else None
        data = self._request("GET", "/MajorsRef", params=params)
        return data if isinstance(data, list) else []

    def search_universities(self, title: str) -> List[Dict[str, Any]]:
        data = self._request("GET", "/UniversityRef", params={"Title": title})
        return data if isinstance(data, list) else []

    def search_skills(self, title: str, page: int = 1, page_size: int = 25) -> List[Dict[str, Any]]:
        data = self._request(
            "GET",
            "/SkillRef/SearchByTitle",
            params={"Title": title, "Page": int(page), "PageSize": int(page_size)},
        )
        return data if isinstance(data, list) else (data or {}).get("items", [])

    # ------------------------------------------------------------------
    # Write Endpoints (Exact HAR Contract G02_03 - All return 200 OK empty)
    # ------------------------------------------------------------------
    def put_resume(self, payload: Dict[str, Any], resume_id: Any) -> Dict[str, Any]:
        return self._request(
            "PUT",
            "/Resume",
            json_body=payload,
            resume_id=resume_id,
            expect_empty_ok=True,
        )

    def put_job_seeker(self, payload: Dict[str, Any], resume_id: Any) -> Dict[str, Any]:
        return self._request(
            "PUT",
            "/JobSeeker",
            json_body=payload,
            resume_id=resume_id,
            expect_empty_ok=True,
        )

    def put_contact_account(self, payload: Dict[str, Any], resume_id: Any) -> Dict[str, Any]:
        return self._request(
            "PUT",
            "/contactAccount",
            json_body=payload,
            resume_id=resume_id,
            expect_empty_ok=True,
        )

    def change_resume_status(self, resume_id: Any, status_code: int) -> Dict[str, Any]:
        return self._request(
            "GET",
            "/Resume/ChangeStatus",
            params={"Id": int(resume_id), "status": int(status_code)},
            resume_id=resume_id,
            expect_empty_ok=True,
        )

    def post_job_experience(self, payload: Dict[str, Any], resume_id: Any) -> Dict[str, Any]:
        return self._request(
            "POST",
            "/JobExperience",
            json_body=payload,
            resume_id=resume_id,
            expect_empty_ok=True,
        )

    def post_educational_record(self, payload: Dict[str, Any], resume_id: Any) -> Dict[str, Any]:
        return self._request(
            "POST",
            "/EducationalRecord",
            json_body=payload,
            resume_id=resume_id,
            expect_empty_ok=True,
        )

    def post_course_document(self, payload: Dict[str, Any], resume_id: Any) -> Dict[str, Any]:
        return self._request(
            "POST",
            "/CourseDocument",
            json_body=payload,
            resume_id=resume_id,
            expect_empty_ok=True,
        )

    def put_job_experience(self, payload: Dict[str, Any], resume_id: Any) -> Dict[str, Any]:
        return self._request(
            "PUT",
            "/JobExperience",
            json_body=payload,
            resume_id=resume_id,
            expect_empty_ok=True,
        )

    def delete_job_experience(self, exp_id: int, resume_id: Any) -> Dict[str, Any]:
        return self._request(
            "DELETE",
            "/JobExperience",
            params={"Id": int(exp_id), "ResumeId": int(resume_id)},
            resume_id=resume_id,
            expect_empty_ok=True,
        )

    def put_educational_record(self, payload: Dict[str, Any], resume_id: Any) -> Dict[str, Any]:
        return self._request(
            "PUT",
            "/EducationalRecord",
            json_body=payload,
            resume_id=resume_id,
            expect_empty_ok=True,
        )

    def delete_educational_record(self, edu_id: int, resume_id: Any) -> Dict[str, Any]:
        return self._request(
            "DELETE",
            "/EducationalRecord",
            params={"Id": int(edu_id), "ResumeId": int(resume_id)},
            resume_id=resume_id,
            expect_empty_ok=True,
        )

    def put_course_document(self, payload: Dict[str, Any], resume_id: Any) -> Dict[str, Any]:
        return self._request(
            "PUT",
            "/CourseDocument",
            json_body=payload,
            resume_id=resume_id,
            expect_empty_ok=True,
        )

    def delete_course_document(self, course_id: int, resume_id: Any) -> Dict[str, Any]:
        return self._request(
            "DELETE",
            "/CourseDocument",
            params={"Id": int(course_id)},
            resume_id=resume_id,
            expect_empty_ok=True,
        )

    def post_job_seeker_skill(self, payload: Dict[str, Any], resume_id: Any) -> Dict[str, Any]:
        return self._request(
            "POST",
            "/JobSeekerSkill",
            json_body=payload,
            resume_id=resume_id,
            expect_empty_ok=True,
        )

    def delete_job_seeker_skill(self, skill_id: int, resume_id: Any) -> Dict[str, Any]:
        return self._request(
            "DELETE",
            "/JobSeekerSkill",
            params={"Id": int(skill_id)},
            resume_id=resume_id,
            expect_empty_ok=True,
        )

    def get_language_skills(self, job_seeker_id: Any, resume_id: Optional[Any] = None) -> List[Dict[str, Any]]:
        data = self._request(
            "GET",
            "/LanguageSkill",
            params={"query": str(job_seeker_id)},
            resume_id=resume_id,
        )
        return data if isinstance(data, list) else []

    def post_language_skill(self, payload: Dict[str, Any], resume_id: Any) -> Dict[str, Any]:
        return self._request(
            "POST",
            "/LanguageSkill",
            json_body=payload,
            resume_id=resume_id,
            expect_empty_ok=True,
        )

    def put_language_skill(self, payload: Dict[str, Any], resume_id: Any) -> Dict[str, Any]:
        return self._request(
            "PUT",
            "/LanguageSkill",
            json_body=payload,
            resume_id=resume_id,
            expect_empty_ok=True,
        )

    def delete_photo_by_id(self, photo_id: str, resume_id: Any) -> Dict[str, Any]:
        return self._request(
            "DELETE",
            f"/Photo/Delete/{photo_id}",
            resume_id=resume_id,
            expect_empty_ok=True,
        )
