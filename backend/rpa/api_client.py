"""
Unified REST API Client for iranoiljob.com Admin Panel (HAR Contract G02_03).

Strictly implements verified endpoints only — NEVER guesses unverified write endpoints:
- Auth: JWT Bearer token stored securely via CredentialVault (zero plaintext token files).
- Headers: Authorization, Accept, Content-Type (on PUT/POST), Origin, Referer, Accept-Language.
- Empty 200 OK handling: PUT / POST / ChangeStatus return 200 OK with empty text/plain body.
- Auto-refresh on HTTP 401 Unauthorized.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple
import requests

from backend.config import API_BASE_URL, BASE_URL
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
    # Authentication & Mandatory HAR Headers
    # ------------------------------------------------------------------
    def get_auth_token(self, force_refresh: bool = False) -> str:
        if not force_refresh:
            cached = CredentialVault.get_secret("jwt_token")
            if cached:
                return cached

        username, password = CredentialVault.get_credentials()
        if not username or not password:
            raise IranOilJobApiError(
                "اطلاعات احراز هویت ادمین در CredentialVault یافت نشد.", status_code=401
            )

        res = self._session.post(
            f"{self.base_url}/account/login",
            json={"username": username, "password": password},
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
                f"ورود به پنل ادمین ناموفق بود: HTTP {res.status_code}",
                status_code=res.status_code,
                body=res.text[:500],
            )

        data = res.json()
        token = (data.get("token") or {}).get("accessToken") or data.get("accessToken")
        if not token:
            raise IranOilJobApiError("توکن JWT در پاسخ لاگین سرور یافت نشد.", status_code=401)

        CredentialVault.save_secret("jwt_token", token)
        return token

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

        # Single automatic token refresh retry on 401
        if res.status_code == 401:
            SystemLogger.warning("توکن JWT منقضی شده است؛ در حال نوسازی خودکار نشست...", module="API_CLIENT")
            token = self.get_auth_token(force_refresh=True)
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
