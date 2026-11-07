import os
import re
import json
import requests
from pathlib import Path
from typing import List, Dict, Any, Optional
import fitz  # PyMuPDF
from playwright.sync_api import Page
from backend.config import PDFS_DIR, ADMIN_CV_URL_PATTERN, API_BASE_URL, AUTH_TOKEN_PATH
from backend.database.db import SessionLocal
from backend.database.repository import CvRecordRepo, CvBackupRepo, CvFieldMappingRepo, AuditLogRepo
from backend.security.credential_vault import CredentialVault
from backend.security.system_logger import SystemLogger
from backend.rpa.cv_parser import parse_candidate_fields

class CvCrawler:
    """
    Crawls CV lists, captures CV URLs/IDs, downloads PDF files securely,
    and validates PDF integrity with PyMuPDF.
    """
    @staticmethod
    def get_auth_token() -> str:
        """
        Retrieves valid access token from cache or executes API login.
        """
        # Try cache
        if AUTH_TOKEN_PATH.exists():
            try:
                with open(AUTH_TOKEN_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if "token" in data and data["token"]:
                        return data["token"]
            except Exception:
                pass

        # Perform login via CredentialVault
        username, password = CredentialVault.get_credentials()
        if not username or not password:
            raise ValueError("اطلاعات احراز هویت ادمین در سیستم یافت نشد.")

        login_res = requests.post(
            f"{API_BASE_URL}/account/login",
            json={"username": username, "password": password},
            timeout=20
        )
        if login_res.status_code != 200:
            raise PermissionError(f"ورود به پنل ناموفق بود: HTTP {login_res.status_code}")

        token_data = login_res.json()
        token = token_data.get("token", {}).get("accessToken")
        if not token:
            raise PermissionError("توکن احراز هویت در پاسخ سرور یافت نشد.")

        AUTH_TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(AUTH_TOKEN_PATH, "w", encoding="utf-8") as f:
            json.dump({"token": token}, f)

        return token

    @staticmethod
    def get_portal_statistics() -> Dict[str, Any]:
        """
        Retrieves real-time status statistics from the IranOilJob live API.
        """
        token = CvCrawler.get_auth_token()
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        url = f"{API_BASE_URL}/Resume?Page=1&PageSize=1"
        try:
            res = requests.get(url, headers=headers, timeout=20)
            if res.status_code == 401:
                if AUTH_TOKEN_PATH.exists():
                    AUTH_TOKEN_PATH.unlink()
                token = CvCrawler.get_auth_token()
                headers["Authorization"] = f"Bearer {token}"
                res = requests.get(url, headers=headers, timeout=20)

            if res.status_code == 200:
                data = res.json()
                return data.get("statusStatistics") or {}
        except Exception as e:
            SystemLogger.warning(f"عدم موفقیت در دریافت آمار زنده پرتال: {e}", module="CRAWLER")
        return {}

    @staticmethod
    def sync_unreviewed_resumes(limit: int = 50, status_filter: str = "AUTO") -> Dict[str, Any]:
        """
        Connects to IranOilJob REST API, fetches candidate resumes based on status_filter:
        - "AUTO": Prefers unreviewed (Status=60); if empty (0 items), automatically falls back
                  to latest registered resumes overall so the user/operator is never left empty-handed.
        - "60": Unreviewed (بررسی‌نشده)
        - "20": Awaiting final confirmation (در انتظار تایید نهایی)
        - "30": Awaiting user answer (در انتظار پاسخ کاربر)
        - "40": Admin approved (تایید شده)
        - "ALL": Latest resumes regardless of status.
        Downloads PDF files, verifies them with PyMuPDF, and stores canonical fields in SQLite.
        """
        token = CvCrawler.get_auth_token()
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

        actual_status = status_filter
        items = []
        total_on_site = 0

        # Helper to safely fetch from API with 401 token retry
        def fetch_api(target_url: str):
            nonlocal token, headers
            r = requests.get(target_url, headers=headers, timeout=25)
            if r.status_code == 401:
                if AUTH_TOKEN_PATH.exists():
                    AUTH_TOKEN_PATH.unlink()
                token = CvCrawler.get_auth_token()
                headers["Authorization"] = f"Bearer {token}"
                r = requests.get(target_url, headers=headers, timeout=25)
            return r

        if status_filter == "AUTO":
            # 1. Try Status=60 first
            url_60 = f"{API_BASE_URL}/Resume?Page=1&PageSize={limit}&Status=60&SortDirection=desc&SortColumn=Id"
            res_60 = fetch_api(url_60)
            data_60 = res_60.json() if res_60.status_code == 200 else {}
            items_60 = data_60.get("data", {}).get("result", [])
            total_60 = data_60.get("data", {}).get("totalCount", 0)

            if len(items_60) > 0:
                items = items_60
                total_on_site = total_60
                actual_status = "60"
            else:
                # Status 60 is empty -> Fallback to latest overall
                SystemLogger.info(
                    "در حال حاضر هیچ رزومه‌ای در وضعیت «بررسی‌نشده (کد ۶۰)» روی سایت وجود ندارد (همگی توسط مدیر بررسی شده‌اند). سوییچ خودکار به دریافت جدیدترین رزومه‌های ثبت‌شده پرتال...",
                    module="CRAWLER"
                )
                url_latest = f"{API_BASE_URL}/Resume?Page=1&PageSize={limit}&SortDirection=desc&SortColumn=Id"
                res_latest = fetch_api(url_latest)
                data_latest = res_latest.json() if res_latest.status_code == 200 else {}
                items = data_latest.get("data", {}).get("result", [])
                total_on_site = data_latest.get("data", {}).get("totalCount", 0)
                actual_status = "LATEST_ALL"

        elif status_filter == "ALL":
            url_all = f"{API_BASE_URL}/Resume?Page=1&PageSize={limit}&SortDirection=desc&SortColumn=Id"
            res_all = fetch_api(url_all)
            data_all = res_all.json() if res_all.status_code == 200 else {}
            items = data_all.get("data", {}).get("result", [])
            total_on_site = data_all.get("data", {}).get("totalCount", 0)
            actual_status = "ALL"

        else:
            url_s = f"{API_BASE_URL}/Resume?Page=1&PageSize={limit}&Status={status_filter}&SortDirection=desc&SortColumn=Id"
            res_s = fetch_api(url_s)
            data_s = res_s.json() if res_s.status_code == 200 else {}
            items = data_s.get("data", {}).get("result", [])
            total_on_site = data_s.get("data", {}).get("totalCount", 0)
            actual_status = str(status_filter)

        if not items and status_filter == "60":
            return {
                "success": True,
                "indexed_count": 0,
                "new_count": 0,
                "total_on_site": 0,
                "status_used": "60",
                "message": "در حال حاضر کلیه رزومه‌های پرتال ایران اویل‌جاب بررسی شده‌اند و رزومه جدید بررسی‌نشده (کد ۶۰) وجود ندارد. پیشنهاد می‌شود گزینه «جدیدترین رزومه‌های سایت» یا «در انتظار تایید نهایی (کد ۲۰)» را انتخاب کنید."
            }

        os.makedirs(PDFS_DIR, exist_ok=True)
        db = SessionLocal()
        indexed_count = 0
        new_count = 0

        try:
            for item in items:
                cv_id = str(item["id"])
                js = item.get("jobSeeker") or {}
                fname = js.get("firstName") or ""
                lname = js.get("lastName") or ""
                name = f"{fname} {lname}".strip() or f"کارجو #{cv_id}"
                occ = item.get("occupationTitle")
                if occ:
                    name += f" ({occ})"

                existing = CvRecordRepo.get(db, cv_id)
                if not existing:
                    new_count += 1

                # Fetch detailed CV data
                det_res = requests.get(f"{API_BASE_URL}/Resume/GetById?Id={cv_id}", headers=headers, timeout=20)
                detail_data = det_res.json() if det_res.status_code == 200 else item

                # 1. Distinguish between Personal Uploaded CV and OilJob System Report
                attachments = detail_data.get("attachments") or []
                has_personal_cv = (len(attachments) > 0)
                personal_pdf_path = None
                personal_filename = None
                oiljob_pdf_path = None

                # Download Personal Resume (if uploaded by candidate)
                if has_personal_cv:
                    personal_att = attachments[0]
                    personal_filename = personal_att.get("originalFileName", "personal_cv.pdf")
                    att_id = personal_att["id"]
                    p_path = PDFS_DIR / f"{cv_id}_personal.pdf"
                    r_att = requests.get(f"{API_BASE_URL}/resume/download/{att_id}", headers=headers, timeout=25)
                    if r_att.status_code == 200 and len(r_att.content) > 500:
                        with open(p_path, "wb") as f:
                            f.write(r_att.content)
                        personal_pdf_path = str(p_path)

                # Download IranOilJob System Generated Report (for viewer reference)
                o_path = PDFS_DIR / f"{cv_id}_oiljob.pdf"
                r_rep = requests.get(f"{API_BASE_URL}/resume/GetReport/{cv_id}", headers=headers, timeout=25)
                if r_rep.status_code == 200 and len(r_rep.content) > 500:
                    with open(o_path, "wb") as f:
                        f.write(r_rep.content)
                    oiljob_pdf_path = str(o_path)

                # Set primary AI reference path:
                # IMPORTANT: If personal CV exists, use personal CV as ground truth!
                # If no personal CV, use oiljob_pdf_path for viewing only (AI comparison not run).
                primary_pdf_path = personal_pdf_path if (has_personal_cv and personal_pdf_path) else oiljob_pdf_path

                # Validate PDF with PyMuPDF
                is_valid_pdf = False
                if primary_pdf_path and os.path.exists(primary_pdf_path):
                    try:
                        doc = fitz.open(primary_pdf_path)
                        is_valid_pdf = (len(doc) > 0)
                        doc.close()
                    except Exception:
                        is_valid_pdf = False

                # Pipeline status:
                # If personal CV exists -> wait in AI queue to extract & check discrepancies
                # If NO personal CV exists -> directly ready for review (pure site data)
                pipeline_status = "DOWNLOADED_WAITING_AI" if (has_personal_cv and is_valid_pdf) else "READY_FOR_REVIEW"

                # Save / Upsert CvRecord
                rec = CvRecordRepo.upsert(
                    db=db,
                    cv_id=cv_id,
                    source_url=f"https://iranoiljob.com/admin/job-management/cv/{cv_id}",
                    applicant_name=name,
                    is_test_sandbox=False,
                    file_path=primary_pdf_path,
                    personal_pdf_path=personal_pdf_path,
                    oiljob_pdf_path=oiljob_pdf_path,
                    has_personal_cv=has_personal_cv,
                    personal_filename=personal_filename,
                    file_extension=".pdf",
                    is_valid_pdf=is_valid_pdf,
                    pipeline_status=pipeline_status
                )

                # Pre-action Golden Snapshot
                if not CvBackupRepo.has_verified_backup(db, cv_id):
                    CvBackupRepo.create(
                        db=db,
                        cv_id=cv_id,
                        dom_path=str(primary_pdf_path or ""),
                        screenshot_path="",
                        form_state=detail_data,
                        state_hash=f"golden_snapshot_{cv_id}"
                    )

                # 2. IMMEDIATELY Parse and populate all canonical site fields into DB
                # Operator sees ALL candidate fields immediately without waiting for AI!
                parsed_candidate = parse_candidate_fields(detail_data)
                initial_mappings = []
                for fld in parsed_candidate["fields"]:
                    cmp_state = "WAITING_AI" if has_personal_cv else "KEEP_SITE"
                    initial_mappings.append({
                        "field_key": fld["key"],
                        "field_label_fa": fld["label_fa"],
                        "category": fld["category"],
                        "dom_selector": f"input[name='{fld['key']}']",
                        "field_type": "text",
                        "site_original_value": fld["value"] or "",
                        "pdf_extracted_value": None if has_personal_cv else fld["value"],
                        "pdf_confidence": 1.0 if not has_personal_cv else 0.0,
                        "pdf_evidence_quote": "ثبت مستقیم در فرم پرتال (فاقد رزومه شخصی)" if not has_personal_cv else "",
                        "comparison_state": cmp_state,
                        "final_approved_value": fld["value"] if not has_personal_cv else None
                    })
                CvFieldMappingRepo.save_mappings(db, cv_id, initial_mappings)

                indexed_count += 1
                if has_personal_cv:
                    SystemLogger.info(f"رزومه #{cv_id} ({name}) دارای فایل شخصی ({personal_filename}) دریافت و در صف هوش مصنوعی قرار گرفت.", module="CRAWLER")
                else:
                    SystemLogger.info(f"رزومه #{cv_id} ({name}) فاقد فایل شخصی است؛ کلیه فیلدهای فرم سایت استخراج و آماده ممیزی شد.", module="CRAWLER")

            AuditLogRepo.log(
                db=db,
                action_type="LIVE_UNREVIEWED_SYNC",
                status="SUCCESS",
                details={"indexed_count": indexed_count, "newly_discovered": new_count, "total_on_site": total_on_site, "status_filter": actual_status}
            )

            status_label_fa = {
                "AUTO": "خودکار هوشمند",
                "LATEST_ALL": "جدیدترین رزومه‌های ثبت‌شده پرتال",
                "ALL": "جدیدترین رزومه‌های پرتال",
                "60": "بررسی‌نشده",
                "20": "در انتظار تایید نهایی",
                "30": "در انتظار پاسخ کاربر",
                "40": "تایید شده ادمین"
            }.get(actual_status, f"کد {actual_status}")

            SystemLogger.success(
                f"مرحله ۱ پایان یافت: تعداد {indexed_count} رزومه از بخش «{status_label_fa}» دریافت و در صف هوش مصنوعی صف‌بندی شد.",
                module="CRAWLER"
            )

            return {
                "success": True,
                "indexed_count": indexed_count,
                "new_count": new_count,
                "total_on_site": total_on_site,
                "status_used": actual_status,
                "message": f"مرحله ۱ تکمیل شد: تعداد {indexed_count} رزومه از بخش «{status_label_fa}» با موفقیت دریافت و فایل‌های PDF دانلود شدند."
            }
        finally:
            db.close()
    @staticmethod
    def extract_cv_links_from_page(page: Page) -> List[Dict[str, str]]:
        """
        Scans current page for all links matching the CV detail pattern:
        r'/admin/job-management/cv/(\\d+)'
        """
        links_data = page.evaluate("""
        () => {
            const results = [];
            const regex = /\\/admin\\/job-management\\/cv\\/(\\d+)/;
            document.querySelectorAll('a[href]').forEach(a => {
                const href = a.getAttribute('href');
                const match = regex.exec(href);
                if (match) {
                    const row = a.closest('tr') || a.closest('.row') || a.closest('li');
                    let name = '';
                    if (row) {
                        const nameEl = row.querySelector('.applicant-name, .title, td:nth-child(2)');
                        if (nameEl) name = nameEl.innerText.trim();
                    }
                    results.push({
                        cv_id: match[1],
                        url: a.href,
                        applicant_name: name || a.innerText.trim()
                    });
                }
            });
            return results;
        }
        """)

        # Deduplicate by cv_id
        unique_links = {}
        for item in links_data:
            unique_links[item["cv_id"]] = item
        return list(unique_links.values())

    @staticmethod
    def register_discovered_cvs(cv_list: List[Dict[str, str]]) -> int:
        db = SessionLocal()
        new_count = 0
        try:
            for item in cv_list:
                cv_id = item["cv_id"]
                existing = CvRecordRepo.get(db, cv_id)
                if not existing:
                    CvRecordRepo.upsert(
                        db=db,
                        cv_id=cv_id,
                        source_url=item["url"],
                        applicant_name=item.get("applicant_name"),
                        pipeline_status="DISCOVERED"
                    )
                    new_count += 1
            if new_count > 0:
                AuditLogRepo.log(
                    db=db,
                    action_type="CRAWLER_DISCOVERY",
                    status="SUCCESS",
                    details={"newly_discovered": new_count}
                )
        finally:
            db.close()
        return new_count

    @staticmethod
    def download_and_validate_cv_file(page: Page, cv_id: str, download_url: Optional[str] = None) -> Dict[str, Any]:
        """
        Downloads the CV file from the CV page, validates PDF header with fitz,
        and updates DB status to DOWNLOADED_WAITING_AI or FORMAT_ERROR.
        """
        os.makedirs(PDFS_DIR, exist_ok=True)
        cv_id_str = str(cv_id)
        target_path = PDFS_DIR / f"{cv_id_str}.pdf"

        db = SessionLocal()
        try:
            # If download_url not given, search download/resume button on page
            if not download_url:
                download_url = page.evaluate("""
                () => {
                    const dlBtn = document.querySelector('a[download], a[href*="download"], a[href*="resume"], a[href*=".pdf"]');
                    return dlBtn ? dlBtn.href : null;
                }
                """)

            if download_url:
                # Use browser request context to fetch with active cookies
                response = page.context.request.get(download_url)
                if response.status == 200:
                    with open(target_path, "wb") as f:
                        f.write(response.body())
                else:
                    CvRecordRepo.update_status(db, cv_id_str, "FORMAT_ERROR", error_message=f"HTTP {response.status}")
                    return {"success": False, "status": "FORMAT_ERROR", "error": f"HTTP {response.status}"}
            else:
                # If no download URL detected, mark for review
                CvRecordRepo.update_status(db, cv_id_str, "FORMAT_ERROR", error_message="No download link found on page")
                return {"success": False, "status": "FORMAT_ERROR", "error": "No download link found"}

            # Validate with PyMuPDF
            is_valid = False
            page_count = 0
            try:
                doc = fitz.open(str(target_path))
                page_count = len(doc)
                is_valid = page_count > 0
                doc.close()
            except Exception as e:
                is_valid = False

            if is_valid:
                CvRecordRepo.upsert(
                    db=db,
                    cv_id=cv_id_str,
                    source_url=page.url,
                    file_path=str(target_path),
                    file_extension=".pdf",
                    is_valid_pdf=True,
                    pipeline_status="DOWNLOADED_WAITING_AI"
                )
                return {"success": True, "status": "DOWNLOADED_WAITING_AI", "pages": page_count, "path": str(target_path)}
            else:
                CvRecordRepo.update_status(db, cv_id_str, "FORMAT_ERROR", error_message="Corrupted or invalid PDF header")
                return {"success": False, "status": "FORMAT_ERROR", "error": "Invalid PDF header"}
        finally:
            db.close()
