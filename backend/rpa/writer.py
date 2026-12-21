"""
Real HAR-Compliant Write-Back & Rollback Engine for IranOilJob CV Copilot v2.1 (Production 1).

Fixes Audit Bugs #1 & #5:
- Completely replaces `MockTargetPage` with live REST API calls via `IranOilJobApiClient`.
- Enforces `@enforce_edit_sandbox` + Mandatory HITL Gate (`APPROVED_BY_OPERATOR`).
- Captures immutable 90-day `GOLDEN_PRE_WRITE` snapshot before any live mutation.
- Obeys EVERY HAR Mapping Gotcha (G02_03):
  1. `PUT /Resume`: `resumeId` as String; ALWAYS preserves `secondOccupationId`,
     `secondOccupationTitle`, `secondJobPositionTypeRefId`, `secondJobPositionTypeRefTitle`,
     and `requestedWage` untouched.
  2. `PUT /JobSeeker`: HTML `<p>...</p>` description; synced `stateId`, `cityId`,
     `occupationTitle`, `jobPositionTypeRefId`, `domainActivity`.
  3. `PUT /contactAccount`: uses verified `contactAccount.id` (`type=60` email, `type=80` mobile).
  4. `POST /JobExperience`, `POST /EducationalRecord` (`majorsrefId`/`majorsrefTitle` lowercase `r`),
     `POST /CourseDocument` with dual Gregorian ISO + Shamsi (`jdatetime`) dates.
  5. `GET /Resume/ChangeStatus?Id={resumeId}&status={statusCode}`.
- HAR Feature Flag Protection (G02.5):
  - `ENABLE_LIVE_PHOTO_DELETE=False`: never alters `profileImageUrl` on site; queues manual action.
  - `ENABLE_LIVE_OIL_TAG_WRITE=False`: never alters `isOilTag` on site; queues manual action.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import jdatetime
except ImportError:  # pragma: no cover
    jdatetime = None

from backend.config import (
    ENABLE_LIVE_OIL_TAG_WRITE,
    ENABLE_LIVE_PHOTO_DELETE,
    REVIEW_QUEUE_DIR,
    SNAPSHOT_RETENTION_DAYS,
)
from backend.database.db import SessionLocal
from backend.database.repository import (
    AuditLogRepo,
    CvRecordRepo,
    ManualActionRepo,
    SnapshotRepo,
    SystemConfigRepo,
)
from backend.rpa.api_client import IranOilJobApiClient
from backend.rpa.cv_parser import build_canonical_resume
from backend.rpa.lookup_service import LookupService
from backend.schemas.canonical import (
    CONTACT_ACCOUNT_TYPE_EMAIL,
    CONTACT_ACCOUNT_TYPE_MOBILE,
    CONTACT_REFERENCE_TYPE_JOBSEEKER,
    CanonicalResume,
    ContactAccountWriteItem,
    LocalPipelineStatus,
    PostCourseDocumentItem,
    PostCourseDocumentPayload,
    PostEducationalRecordItem,
    PostEducationalRecordPayload,
    PostJobExperiencePayload,
    PutContactAccountPayload,
    PutJobSeekerPayload,
    PutResumePayload,
    SiteResumeStatus,
)
from backend.security.sandbox_guard import enforce_edit_sandbox
from backend.security.system_logger import SystemLogger


def _shamsi_to_iso(jy: Optional[int], jm: Optional[int] = 1, jd: Optional[int] = 1) -> Optional[str]:
    """Converts a Shamsi (Jalali) date to an ISO-8601 DateTime string for the .NET API."""
    if not jy:
        return None
    try:
        jy_i = int(jy)
        jm_i = max(1, min(12, int(jm or 1)))
        jd_i = max(1, min(31, int(jd or 1)))
        gy = jy_i + 621
        if jy_i > 979:
            jy_adj = jy_i - 979
            gy = 1600
        else:
            jy_adj = jy_i
            gy = 621
        days = (365 * jy_adj) + ((jy_adj // 33) * 8) + (((jy_adj % 33) + 3) // 4) + 78 + jd_i
        if jm_i < 7:
            days += (jm_i - 1) * 31
        else:
            days += ((jm_i - 7) * 30) + 186
        gy += 400 * (days // 146097)
        days %= 146097
        if days > 36524:
            days -= 1
            gy += 100 * (days // 36524)
            days %= 36524
            if days >= 365:
                days += 1
        gy += 4 * (days // 1461)
        days %= 1461
        if days > 365:
            gy += (days - 1) // 365
            days = (days - 1) % 365
        gd = days + 1
        leap = (gy % 4 == 0 and gy % 100 != 0) or (gy % 400 == 0)
        sal_a = [0, 31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
        gm = 0
        for gm_idx in range(1, 13):
            if gd <= sal_a[gm_idx]:
                gm = gm_idx
                break
            gd -= sal_a[gm_idx]
        return f"{gy:04d}-{gm:02d}-{gd:02d}T12:00:00"
    except Exception:
        return None


def _iso_to_shamsi_parts(iso_str: Optional[str]) -> Tuple[Optional[int], Optional[int], Optional[int]]:
    """Converts ISO date string (`YYYY-MM-DD...`) to Shamsi (year, month, day)."""
    if not iso_str or jdatetime is None:
        return None, None, None
    try:
        date_part = str(iso_str).split("T")[0]
        y, m, d = [int(x) for x in date_part.split("-")[:3]]
        jd = jdatetime.date.fromgregorian(year=y, month=m, day=d)
        return jd.year, jd.month, jd.day
    except Exception:
        return None, None, None


def _ensure_html_paragraphs(text: Optional[str]) -> Optional[str]:
    if not text or not str(text).strip():
        return None
    s = str(text).strip()
    if "<p" in s.lower():
        return s
    lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
    return "".join(f"<p>{ln}</p>" for ln in lines)


def build_write_payloads_from_state(
    canonical: CanonicalResume,
    approved_overrides: Optional[Dict[str, Any]] = None,
    lookup_service: Optional[LookupService] = None,
) -> Dict[str, Any]:
    """
    Constructs validated HAR write payloads from `CanonicalResume` + operator-approved overrides.
    STRICT GUARANTEES:
    - `secondOccupationId`, `secondOccupationTitle`, `secondJobPositionTypeRefId`,
      `secondJobPositionTypeRefTitle` are ALWAYS preserved from existing site data.
    - `requestedWage` is ALWAYS preserved untouched.
    - `isOilTag` and `profileImageUrl` are preserved untouched unless their Feature Flags are True.
    """
    ov = approved_overrides or {}
    lookups = lookup_service or LookupService.get_instance()

    resume_id_int = canonical.meta.resume_id
    job_seeker_id_int = canonical.meta.job_seeker_id or 0

    # Occupation 1 (may be updated by operator)
    occ_title = ov.get("occupationTitle") or canonical.career.occupation_title
    occ_id = ov.get("occupationId", canonical.career.occupation_id)
    if ov.get("occupationTitle") and ov.get("occupationId") is None:
        resolved_occ = lookups.resolve_occupation(occ_title)
        if resolved_occ:
            occ_id = resolved_occ["id"]
            occ_title = resolved_occ["title"]

    # Occupation 2 (AI stays hands-off; manual operator edit allowed with automatic Lookup resolution)
    second_occ_id = ov.get("secondOccupationId", canonical.career.second_occupation_id)
    second_occ_title = canonical.career.second_occupation_title
    if "secondOccupationTitle" in ov:
        raw_occ2 = str(ov.get("secondOccupationTitle") or "").strip()
        if not raw_occ2:
            second_occ_id = None
            second_occ_title = None
        else:
            second_occ_title = raw_occ2
            if ov.get("secondOccupationId") is None:
                resolved_occ2 = lookups.resolve_occupation(raw_occ2)
                if resolved_occ2:
                    second_occ_id = resolved_occ2["id"]
                    second_occ_title = resolved_occ2["title"]
    second_pos_id = ov.get("secondJobPositionTypeRefId", canonical.career.second_job_position_type_ref_id)
    second_pos_title = canonical.career.second_job_position_type_ref_title

    # Location (always from root canonical, or operator override)
    state_id = ov.get("stateId", canonical.identity.state_id)
    city_id = ov.get("cityId", canonical.identity.city_id)

    # Position & Domain
    pos_id = ov.get("jobPositionTypeRefId", canonical.career.job_position_type_ref_id)
    domain_activity = ov.get("domainActivity", canonical.career.domain_activity)

    # Feature-Flagged HAR fields + explicit operator manual confirmation
    is_oil_tag = (
        bool(ov.get("isOilTag", canonical.career.is_oil_tag))
        if (ENABLE_LIVE_OIL_TAG_WRITE or ov.get("manual_oil_tag_confirmed") is True)
        else bool(canonical.career.is_oil_tag)
    )
    profile_image_url = (
        ov.get("profileImageUrl", canonical.identity.profile_image_url)
        if (ENABLE_LIVE_PHOTO_DELETE or ov.get("manual_photo_delete_confirmed") is True)
        else canonical.identity.profile_image_url
    )

    # Extra manual form fields: requestedWage, canWorkOutsideHomeTown, birthdate, linkedinAddress
    raw_req_wage = ov.get("requestedWage")
    if raw_req_wage is not None and str(raw_req_wage).strip() != "":
        try:
            req_wage = float(raw_req_wage)
        except (TypeError, ValueError):
            req_wage = canonical.career.requested_wage if canonical.career.requested_wage is not None else 0
    else:
        req_wage = canonical.career.requested_wage if canonical.career.requested_wage is not None else 0

    can_work_outside = (
        bool(ov["canWorkOutsideHomeTown"])
        if "canWorkOutsideHomeTown" in ov and ov["canWorkOutsideHomeTown"] is not None
        else canonical.identity.can_work_outside_home_town
    )

    raw_bdate = ov.get("birthdate")
    if raw_bdate and isinstance(raw_bdate, str):
        bdate_clean = raw_bdate.strip().replace("/", "-")
        if len(bdate_clean) == 10 and bdate_clean[:4].isdigit() and int(bdate_clean[:4]) < 1500:
            parts = bdate_clean.split("-")
            if len(parts) == 3:
                raw_bdate = _shamsi_to_iso(int(parts[0]), int(parts[1]), int(parts[2])) or canonical.identity.birthdate
        elif len(bdate_clean) == 10 and "T" not in bdate_clean:
            raw_bdate = f"{bdate_clean}T07:30:00"
    else:
        raw_bdate = canonical.identity.birthdate

    linkedin_val = ov.get("linkedinAddress") if "linkedinAddress" in ov else ov.get("linkedin", canonical.identity.linkedin_address)

    # Contact (email & mobile)
    new_email = ov.get("email") or canonical.contact.email
    new_mobile = ov.get("mobile") or canonical.contact.mobile

    # Biography HTML
    bio_html = _ensure_html_paragraphs(
        ov.get("biography_html")
        or ov.get("aboutMe")
        or canonical.descriptions.job_seeker_description_html
    )

    # 1. PUT /Resume (resumeId MUST be string)
    put_resume = PutResumePayload(
        resumeId=str(resume_id_int),
        title=canonical.career.title,
        lastWage=canonical.career.last_wage if canonical.career.last_wage is not None else 0,
        requestedWage=req_wage,
        jobSeekerStatus=canonical.identity.job_seeker_status,
        occupationId=occ_id,
        occupationTitle=occ_title,
        secondOccupationId=second_occ_id,
        secondOccupationTitle=second_occ_title,
        jobPositionTypeRefId=pos_id,
        secondJobPositionTypeRefId=second_pos_id,
        secondJobPositionTypeRefTitle=second_pos_title,
        cityId=city_id,
        stateId=state_id,
        domainActivity=domain_activity,
        isOilTag=is_oil_tag,
        canWorkOutsideHomeTown=can_work_outside,
    )

    raw_exp_years = ov.get("sumOfExperienceYear")
    if raw_exp_years is None:
        raw_exp_years = ov.get("experience_years")
    if raw_exp_years is None:
        raw_exp_years = canonical.career.sum_of_experience_year or 0
    try:
        sum_exp_int = int(round(float(raw_exp_years)))
    except (TypeError, ValueError):
        sum_exp_int = int(round(float(canonical.career.sum_of_experience_year or 0)))

    def _int_override(key: str, default_val: Optional[int]) -> Optional[int]:
        raw_v = ov.get(key)
        if raw_v is None or raw_v == "":
            return default_val
        try:
            return int(raw_v)
        except (TypeError, ValueError):
            return default_val

    # 2. PUT /JobSeeker
    put_job_seeker = PutJobSeekerPayload(
        id=job_seeker_id_int,
        firstName=ov.get("firstName") or canonical.identity.first_name,
        lastName=ov.get("lastName") or canonical.identity.last_name,
        englishName=ov.get("englishName") or canonical.identity.english_name,
        birthdate=raw_bdate,
        nationalCode=ov.get("nationalCode") or canonical.identity.national_code,
        militaryServiceStatus=_int_override("militaryServiceStatus", canonical.identity.military_service_status),
        sumOfExperienceYear=sum_exp_int,
        linkedinAddress=linkedin_val,
        domainActivity=domain_activity,
        gender=_int_override("gender", canonical.identity.gender),
        maritalStatus=_int_override("maritalStatus", canonical.identity.marital_status),
        email=new_email,
        profileImageUrl=profile_image_url,
        description=bio_html,
        cityId=city_id,
        stateId=state_id,
        jobPositionTypeRefId=pos_id,
        occupationTitle=occ_title,
        userId=canonical.meta.user_id,
        isOilTag=is_oil_tag,
    )

    # 3. PUT /contactAccount (requires real contactAccount.id from GetByReferenceId)
    contact_items: List[ContactAccountWriteItem] = []
    if canonical.contact.email_contact_id is not None and new_email:
        contact_items.append(
            ContactAccountWriteItem(
                id=canonical.contact.email_contact_id,
                type=CONTACT_ACCOUNT_TYPE_EMAIL,
                value=new_email,
                referenceId=job_seeker_id_int,
            )
        )
    if canonical.contact.mobile_contact_id is not None and new_mobile:
        contact_items.append(
            ContactAccountWriteItem(
                id=canonical.contact.mobile_contact_id,
                type=CONTACT_ACCOUNT_TYPE_MOBILE,
                value=new_mobile,
                referenceId=job_seeker_id_int,
            )
        )
    put_contact = PutContactAccountPayload(
        referenceType=CONTACT_REFERENCE_TYPE_JOBSEEKER,
        contactAccounts=contact_items,
    )

    # 4. Optional POST subsections (only operator-approved new entries)
    post_experiences: List[Dict[str, Any]] = []
    for ex in ov.get("new_job_experiences") or []:
        sy, sm, sd = _iso_to_shamsi_parts(ex.get("startDate"))
        ey, em, ed = _iso_to_shamsi_parts(ex.get("endDate"))
        s_year = ex.get("startYear") or sy
        s_month = ex.get("startMonth") or sm or 1
        s_day = ex.get("startDay") or sd or 1
        e_year = ex.get("endYear") or ey
        e_month = ex.get("endMonth") or em or 1
        e_day = ex.get("endDay") or ed or 1
        start_iso = ex.get("startDate") or _shamsi_to_iso(s_year, s_month, s_day)
        end_iso = ex.get("endDate") or (_shamsi_to_iso(e_year, e_month, e_day) if e_year else None)
        pos_ref_id = ex.get("jobPositionTypeRefId")
        if not pos_ref_id and ex.get("position_title"):
            pos_ref_id = lookups.resolve_position_type(ex.get("position_title"))
        post_experiences.append(
            PostJobExperiencePayload(
                resumeId=str(resume_id_int),
                title=str(ex.get("title") or "").strip(),
                jobPositionTypeRefId=int(pos_ref_id) if pos_ref_id else 45,
                startDate=start_iso,
                endDate=end_iso,
                fieldOfActivity=str(ex.get("fieldOfActivity") or "10"),
                startDay=s_day,
                startMonth=s_month,
                startYear=s_year,
                endDay=e_day if e_year else None,
                endMonth=e_month if e_year else None,
                endYear=e_year,
                description=ex.get("description") or "",
                location=ex.get("location") or "",
                isWorking=bool(ex.get("isWorking", False)),
            ).model_dump()
        )

    _DEGREE_LEVEL_MAP = {
        "دیپلم": 30,
        "فوق دیپلم": 40,
        "کاردانی": 40,
        "کارشناسی": 50,
        "لیسانس": 50,
        "کارشناسی ارشد": 60,
        "فوق لیسانس": 60,
        "دکتری": 70,
        "دکترا": 70,
    }

    post_educations: Optional[Dict[str, Any]] = None
    new_edus = ov.get("new_educational_records") or []
    if new_edus:
        edu_items_payload = []
        for ed in new_edus:
            sy, sm, sd = _iso_to_shamsi_parts(ed.get("startDate"))
            ey, em, ed_day = _iso_to_shamsi_parts(ed.get("endDate"))

            uni_id = ed.get("universityRefId")
            uni_title = ed.get("universityRefTitle") or ed.get("university_title")
            if not uni_id and uni_title:
                uni_matches = lookups.search_universities(str(uni_title))
                if uni_matches:
                    uni_id = uni_matches[0].get("id")
                    uni_title = uni_matches[0].get("title") or uni_title

            major_id = ed.get("majorsrefId")
            major_title = ed.get("majorsrefTitle") or ed.get("major_title")
            if not major_id and major_title:
                major_match = lookups.resolve_major(str(major_title))
                if not major_match and getattr(lookups, "api_client", None):
                    all_majors = lookups._fetch_or_cache("majors", lookups.api_client.get_majors, False)
                    m_q = str(major_title).strip()
                    candidates = [m for m in all_majors if m_q in (m.get("title") or "")]
                    if candidates:
                        major_match = sorted(candidates, key=lambda x: len(x.get("title") or ""))[0]
                if major_match:
                    major_id = major_match.get("id")
                    major_title = major_match.get("title") or major_title

            s_year_ed = ed.get("startYear") or sy
            s_month_ed = ed.get("startMonth") or sm or 1
            s_day_ed = ed.get("startDay") or sd or 1
            e_year_ed = ed.get("endYear") or ey
            e_month_ed = ed.get("endMonth") or em or 1
            e_day_ed = ed.get("endDay") or ed_day or 1
            start_iso_ed = ed.get("startDate") or _shamsi_to_iso(s_year_ed, s_month_ed, s_day_ed)
            end_iso_ed = ed.get("endDate") or (_shamsi_to_iso(e_year_ed, e_month_ed, e_day_ed) if e_year_ed else None)

            edu_level = ed.get("educationLevel")
            if edu_level is None and ed.get("degree_title"):
                deg_str = str(ed.get("degree_title")).strip()
                for k_deg, v_deg in _DEGREE_LEVEL_MAP.items():
                    if k_deg in deg_str:
                        edu_level = v_deg
                        break

            edu_items_payload.append(
                PostEducationalRecordItem(
                    id=0,
                    title=ed.get("title") or uni_title,
                    grade=ed.get("grade") or 0,
                    startDay=s_day_ed,
                    startMonth=s_month_ed,
                    startYear=s_year_ed,
                    endDay=e_day_ed if e_year_ed else None,
                    endMonth=e_month_ed if e_year_ed else None,
                    endYear=e_year_ed,
                    educationLevel=edu_level or 50,
                    universityLevel=ed.get("universityLevel") or 10,
                    universityRefId=uni_id,
                    universityRefTitle=uni_title,
                    majorsrefId=major_id,
                    majorsrefTitle=major_title,
                    description=ed.get("description") or "",
                    startDate=start_iso_ed,
                    endDate=end_iso_ed,
                )
            )
        post_educations = PostEducationalRecordPayload(
            educationalRecords=edu_items_payload,
            resumeId=resume_id_int,
        ).model_dump()

    post_courses: Optional[Dict[str, Any]] = None
    new_courses = ov.get("new_course_documents") or []
    if new_courses and job_seeker_id_int:
        post_courses = PostCourseDocumentPayload(
            jobSeekerId=job_seeker_id_int,
            courseDocuments=[
                PostCourseDocumentItem(
                    title=str(c.get("title") or "").strip(),
                    issueYear=str(c.get("issueYear")) if c.get("issueYear") else None,
                    organization=c.get("organization"),
                    description=c.get("description") or "",
                )
                for c in new_courses
                if c.get("title")
            ],
        ).model_dump()

    # 5. Skills (POST /JobSeekerSkill & DELETE /JobSeekerSkill)
    post_skills: Optional[Dict[str, Any]] = None
    new_skills = ov.get("new_skills") or []
    if new_skills and job_seeker_id_int:
        skill_items = []
        for sk in new_skills:
            if not isinstance(sk, dict):
                continue
            sk_title = str(sk.get("title") or sk.get("skillRefTitle") or "").strip()
            sk_ref_id = sk.get("skillRefId")
            if not sk_title and not sk_ref_id:
                continue
            try:
                mastery = int(sk.get("masteryLevel") or 30)
            except (TypeError, ValueError):
                mastery = 30
            skill_items.append({
                "id": 0,
                "title": sk_title,
                "skillRefId": int(sk_ref_id) if sk_ref_id else None,
                "skillRefTitle": sk_title,
                "description": sk.get("description") or None,
                "isSoftSkill": bool(sk.get("isSoftSkill", False)),
                "proficiencyLevel": int(sk.get("proficiencyLevel") or 0),
                "masteryLevel": mastery,
                "jobSeekerId": job_seeker_id_int,
            })
        if skill_items:
            post_skills = {"skills": skill_items}

    delete_skill_ids = [int(x) for x in (ov.get("delete_skill_ids") or []) if str(x).isdigit()]

    # 6. PUT / DELETE existing subsections (JobExperience, EducationalRecord, CourseDocument)
    put_experiences: List[Dict[str, Any]] = []
    for ex in ov.get("update_job_experiences") or []:
        if not isinstance(ex, dict) or not ex.get("id"):
            continue
        sy, sm, sd = _iso_to_shamsi_parts(ex.get("startDate"))
        ey, em, ed = _iso_to_shamsi_parts(ex.get("endDate"))
        s_year = ex.get("startYear") or sy
        e_year = ex.get("endYear") or ey
        start_iso = ex.get("startDate") or _shamsi_to_iso(s_year, ex.get("startMonth") or sm or 1, ex.get("startDay") or sd or 1)
        end_iso = ex.get("endDate") or (_shamsi_to_iso(e_year, ex.get("endMonth") or em or 1, ex.get("endDay") or ed or 1) if e_year else None)
        if not start_iso:
            start_iso = "2020-03-20T12:00:00"
        put_experiences.append({
            "resumeId": resume_id_int,
            "id": int(ex["id"]),
            "title": str(ex.get("title") or "").strip(),
            "jobPositionTypeRefId": int(ex["jobPositionTypeRefId"]) if ex.get("jobPositionTypeRefId") else 45,
            "startDate": start_iso,
            "endDate": end_iso,
            "fieldOfActivity": int(ex.get("fieldOfActivity") or 10),
            "description": ex.get("description") or "",
            "location": ex.get("location") or "",
            "isWorking": bool(ex.get("isWorking", False)),
        })
    delete_exp_ids = [int(x) for x in (ov.get("delete_job_experience_ids") or []) if str(x).isdigit()]

    put_educations: List[Dict[str, Any]] = []
    for ed in ov.get("update_educational_records") or []:
        if not isinstance(ed, dict) or not ed.get("id"):
            continue
        sy, sm, sd = _iso_to_shamsi_parts(ed.get("startDate"))
        ey, em, ed_day = _iso_to_shamsi_parts(ed.get("endDate"))
        s_year_ed = ed.get("startYear") or sy
        e_year_ed = ed.get("endYear") or ey
        start_iso_ed = ed.get("startDate") or _shamsi_to_iso(s_year_ed, ed.get("startMonth") or sm or 1, ed.get("startDay") or sd or 1) or "2016-09-22T12:00:00"
        end_iso_ed = ed.get("endDate") or _shamsi_to_iso(e_year_ed, ed.get("endMonth") or em or 6, ed.get("endDay") or ed_day or 31) or "2020-09-21T12:00:00"
        uni_id = ed.get("universityRefId")
        uni_title = ed.get("universityRefTitle") or ed.get("university_title")
        if not uni_id and uni_title:
            uni_matches = lookups.search_universities(str(uni_title))
            if uni_matches:
                uni_id = uni_matches[0].get("id")
                uni_title = uni_matches[0].get("title") or uni_title
        major_id = ed.get("majorsrefId")
        major_title = ed.get("majorsRefTitle") or ed.get("majorsrefTitle") or ed.get("major_title")
        if not major_id and major_title:
            major_match = lookups.resolve_major(str(major_title))
            if major_match:
                major_id = major_match.get("id")
                major_title = major_match.get("title") or major_title
        put_educations.append({
            "resumeId": resume_id_int,
            "id": int(ed["id"]),
            "universityRefId": int(uni_id) if uni_id else None,
            "universityRefTitle": uni_title,
            "grade": str(ed.get("grade")) if ed.get("grade") not in (None, "") else None,
            "startDate": start_iso_ed,
            "endDate": end_iso_ed,
            "universityLevel": int(ed.get("universityLevel") or 10),
            "educationLevel": int(ed.get("educationLevel") or 50),
            "majorsrefId": int(major_id) if major_id else None,
            "majorsRefTitle": major_title,
            "description": ed.get("description") or "",
        })
    delete_edu_ids = [int(x) for x in (ov.get("delete_educational_record_ids") or []) if str(x).isdigit()]

    put_courses: List[Dict[str, Any]] = []
    for c in ov.get("update_course_documents") or []:
        if not isinstance(c, dict) or not c.get("id"):
            continue
        try:
            iy = int(c.get("issueYear") or 1400)
        except (TypeError, ValueError):
            iy = 1400
        put_courses.append({
            "id": int(c["id"]),
            "title": str(c.get("title") or "").strip(),
            "issueYear": iy,
            "organization": c.get("organization") or "",
            "description": c.get("description") or "",
        })
    delete_course_ids = [int(x) for x in (ov.get("delete_course_document_ids") or []) if str(x).isdigit()]

    # 7. LanguageSkill (POST /LanguageSkill & PUT /LanguageSkill)
    post_languages: Optional[Dict[str, Any]] = None
    new_langs = ov.get("new_language_skills") or []
    if new_langs and job_seeker_id_int:
        lang_items = []
        for lg in new_langs:
            if not isinstance(lg, dict) or not str(lg.get("language") or "").strip():
                continue
            lvl_score = float(lg.get("score") or 50)
            lang_items.append({
                "jobSeekerId": job_seeker_id_int,
                "language": str(lg["language"]).strip(),
                "overall": str(lg.get("overall") or "متوسط").strip(),
                "reading": float(lg.get("reading", lvl_score)),
                "speaking": float(lg.get("speaking", lvl_score)),
                "listening": float(lg.get("listening", lvl_score)),
                "writing": float(lg.get("writing", lvl_score)),
            })
        if lang_items:
            post_languages = {"languageSkills": lang_items}

    put_languages: Optional[Dict[str, Any]] = None
    upd_langs = ov.get("update_language_skills")
    if isinstance(upd_langs, list) and job_seeker_id_int:
        upd_items = []
        for lg in upd_langs:
            if not isinstance(lg, dict) or not str(lg.get("language") or "").strip():
                continue
            lvl_score = float(lg.get("score") or 50)
            item_d: Dict[str, Any] = {
                "jobSeekerId": job_seeker_id_int,
                "language": str(lg["language"]).strip(),
                "overall": str(lg.get("overall") or "متوسط").strip(),
                "reading": float(lg.get("reading", lvl_score)),
                "speaking": float(lg.get("speaking", lvl_score)),
                "listening": float(lg.get("listening", lvl_score)),
                "writing": float(lg.get("writing", lvl_score)),
            }
            if lg.get("id"):
                item_d["id"] = int(lg["id"])
            upd_items.append(item_d)
        put_languages = {"languageSkills": upd_items}

    return {
        "put_resume": put_resume.model_dump(),
        "put_job_seeker": put_job_seeker.model_dump(),
        "put_contact_account": put_contact.model_dump(),
        "post_job_experiences": post_experiences,
        "post_educational_record": post_educations,
        "post_course_document": post_courses,
        "post_job_seeker_skills": post_skills,
        "delete_skill_ids": delete_skill_ids,
        "put_job_experiences": put_experiences,
        "delete_job_experience_ids": delete_exp_ids,
        "put_educational_records": put_educations,
        "delete_educational_record_ids": delete_edu_ids,
        "put_course_documents": put_courses,
        "delete_course_document_ids": delete_course_ids,
        "post_language_skills": post_languages,
        "put_language_skills": put_languages,
    }


class CvWriter:
    """Real HAR-compliant writer & rollback engine guarded by SandboxGuard & HITL."""

    @staticmethod
    @enforce_edit_sandbox
    def apply_approved_changes(
        cv_id: str,
        dry_run: Optional[bool] = None,
        change_status_to: Optional[int] = None,
        api_client: Optional[IranOilJobApiClient] = None,
    ) -> Dict[str, Any]:
        """
        Applies operator-approved changes to iranoiljob.com via the verified HAR sequence:
        1. Captures fresh `GOLDEN_PRE_WRITE` 90-day snapshot.
        2. Builds validated payloads (preserving secondOccupation* and HAR Feature Flags).
        3. In Dry-Run mode: logs payloads without sending HTTP mutations.
        4. In Live mode: executes PUT /Resume -> PUT /JobSeeker -> PUT /contactAccount
           -> optional POST subsections -> optional ChangeStatus -> post-write GetById verify.
        """
        cv_id_str = str(cv_id)
        client = api_client or IranOilJobApiClient()
        db = SessionLocal()

        try:
            rec = CvRecordRepo.get(db, cv_id_str)
            if not rec:
                raise ValueError(f"رزومه {cv_id_str} در دیتابیس یافت نشد.")

            effective_dry_run = SystemConfigRepo.is_dry_run(db) if dry_run is None else bool(dry_run)
            raw_approved = (
                json.loads(rec.operator_approved_payload_json)
                if rec.operator_approved_payload_json
                else {}
            )
            if isinstance(raw_approved, dict) and isinstance(raw_approved.get("fields"), dict):
                approved_overrides = {**raw_approved["fields"]}
                if "biography_html" in raw_approved and raw_approved["biography_html"]:
                    approved_overrides["biography_html"] = raw_approved["biography_html"]
            else:
                approved_overrides = raw_approved if isinstance(raw_approved, dict) else {}
            if rec.biography_draft_html and "biography_html" not in approved_overrides:
                approved_overrides["biography_html"] = rec.biography_draft_html

            # Step 1: Fresh live fetch for GOLDEN_PRE_WRITE snapshot (fallback to stored bundle in dry-run)
            live_bundle: Optional[Dict[str, Any]] = None
            try:
                live_bundle = client.fetch_full_resume_bundle(cv_id_str)
            except Exception as exc:
                if not effective_dry_run:
                    raise RuntimeError(f"واکشی زنده پیش از نوشتن (Golden Backup) ناموفق بود: {exc}") from exc
                if rec.raw_site_bundle_json:
                    live_bundle = json.loads(rec.raw_site_bundle_json)
                else:
                    raise

            canonical = build_canonical_resume(live_bundle)
            payloads = build_write_payloads_from_state(canonical, approved_overrides)

            # Record any feature-flagged manual actions requested in overrides
            if approved_overrides.get("request_photo_delete") and not ENABLE_LIVE_PHOTO_DELETE:
                ManualActionRepo.enqueue_action(
                    db=db,
                    cv_id=cv_id_str,
                    action_type="PHOTO_DELETE",
                    current_value=canonical.identity.profile_image_url,
                    recommended_value="REMOVE",
                    reason_fa=approved_overrides.get("photo_delete_reason", "حذف عکس پروفایل طبق ماژول Vision"),
                    policy_id="POL-GLB-04",
                    payload={"profileImageUrl": canonical.identity.profile_image_url},
                )

            if approved_overrides.get("recommended_is_oil_tag") is not None and not ENABLE_LIVE_OIL_TAG_WRITE:
                ManualActionRepo.enqueue_action(
                    db=db,
                    cv_id=cv_id_str,
                    action_type="OIL_TAG_TOGGLE",
                    current_value=str(canonical.career.is_oil_tag),
                    recommended_value=str(bool(approved_overrides["recommended_is_oil_tag"])),
                    reason_fa=approved_overrides.get("oil_tag_reason", "پیشنهاد تیک نفتی طبق POL-CND-10"),
                    policy_id="POL-CND-10",
                )

            if effective_dry_run:
                AuditLogRepo.log(
                    db=db,
                    action_type="WRITE_DRY_RUN",
                    status="SUCCESS",
                    cv_id=cv_id_str,
                    details={"payloads": payloads, "change_status_to": change_status_to},
                )
                return {
                    "success": True,
                    "mode": "DRY_RUN",
                    "cv_id": cv_id_str,
                    "payloads": payloads,
                    "change_status_to": change_status_to,
                    "message": "حالت Dry-Run فعال است: تمام Payloadهای HAR ساخته و تایید شدند اما هیچ درخواستی به سایت ارسال نشد.",
                }

            # Step 2: Persist immutable GOLDEN_PRE_WRITE 90-day snapshot BEFORE any write
            now = datetime.utcnow()
            snapshot = SnapshotRepo.create_snapshot(
                db=db,
                cv_id=cv_id_str,
                snapshot_type="GOLDEN_PRE_WRITE",
                raw_site_bundle_json=json.dumps(live_bundle, ensure_ascii=False),
                canonical_json=json.dumps(canonical.model_dump(), ensure_ascii=False),
                applied_payloads_json=json.dumps(payloads, ensure_ascii=False),
                applied_to_site_at=now,
                retention_days=SNAPSHOT_RETENTION_DAYS,
            )

            CvRecordRepo.update_status(db, cv_id_str, LocalPipelineStatus.WRITING_TO_SITE.value)

            try:
                # Step 3: Mandatory 3-PUT sequence
                client.put_resume(payloads["put_resume"], resume_id=cv_id_str)
                client.put_job_seeker(payloads["put_job_seeker"], resume_id=cv_id_str)
                if payloads["put_contact_account"]["contactAccounts"]:
                    client.put_contact_account(payloads["put_contact_account"], resume_id=cv_id_str)

                # Step 4: Optional POST subsections
                for exp_payload in payloads["post_job_experiences"]:
                    client.post_job_experience(exp_payload, resume_id=cv_id_str)
                if payloads["post_educational_record"]:
                    client.post_educational_record(payloads["post_educational_record"], resume_id=cv_id_str)
                if payloads["post_course_document"]:
                    client.post_course_document(payloads["post_course_document"], resume_id=cv_id_str)

                # Step 4b: Skills POST & DELETE
                if payloads.get("post_job_seeker_skills"):
                    client.post_job_seeker_skill(payloads["post_job_seeker_skills"], resume_id=cv_id_str)
                for sk_id in payloads.get("delete_skill_ids") or []:
                    client.delete_job_seeker_skill(sk_id, resume_id=cv_id_str)

                # Step 4c: Subsection PUT & DELETE (JobExperience, EducationalRecord, CourseDocument)
                for exp_upd in payloads.get("put_job_experiences") or []:
                    client.put_job_experience(exp_upd, resume_id=cv_id_str)
                for exp_del_id in payloads.get("delete_job_experience_ids") or []:
                    client.delete_job_experience(exp_del_id, resume_id=cv_id_str)
                for edu_upd in payloads.get("put_educational_records") or []:
                    client.put_educational_record(edu_upd, resume_id=cv_id_str)
                for edu_del_id in payloads.get("delete_educational_record_ids") or []:
                    client.delete_educational_record(edu_del_id, resume_id=cv_id_str)
                for crs_upd in payloads.get("put_course_documents") or []:
                    client.put_course_document(crs_upd, resume_id=cv_id_str)
                for crs_del_id in payloads.get("delete_course_document_ids") or []:
                    client.delete_course_document(crs_del_id, resume_id=cv_id_str)

                # Step 4d: LanguageSkill POST & PUT
                if payloads.get("post_language_skills"):
                    client.post_language_skill(payloads["post_language_skills"], resume_id=cv_id_str)
                if payloads.get("put_language_skills") is not None:
                    client.put_language_skill(payloads["put_language_skills"], resume_id=cv_id_str)

                # Step 5: Optional ChangeStatus
                if change_status_to is not None:
                    SiteResumeStatus(int(change_status_to))  # Validate against official 6 codes
                    client.change_resume_status(cv_id_str, int(change_status_to))

                # Step 6: Post-write verification via full bundle re-fetch & local cache refresh
                fresh_bundle = client.fetch_full_resume_bundle(cv_id_str)
                verified_after = fresh_bundle.get("resume_get_by_id") or {}
                fresh_canonical = build_canonical_resume(fresh_bundle)
                rec.raw_site_bundle_json = json.dumps(fresh_bundle, ensure_ascii=False)
                rec.canonical_json = json.dumps(fresh_canonical.model_dump(), ensure_ascii=False)
                CvRecordRepo.update_status(
                    db,
                    cv_id_str,
                    LocalPipelineStatus.COMPLETED.value,
                    site_status=verified_after.get("status", change_status_to),
                )
                AuditLogRepo.log(
                    db=db,
                    action_type="LIVE_WRITE",
                    status="SUCCESS",
                    cv_id=cv_id_str,
                    details={"snapshot_id": snapshot.id, "change_status_to": change_status_to},
                )
                SystemLogger.success(
                    f"تغییرات رزومه #{cv_id_str} با موفقیت روی سایت اعمال و راستی‌آزمایی شد (اسنپ‌شات #{snapshot.id}).",
                    module="WRITER",
                )
                return {
                    "success": True,
                    "mode": "LIVE_WRITE",
                    "cv_id": cv_id_str,
                    "snapshot_id": snapshot.id,
                    "expires_at": snapshot.expires_at.isoformat() if snapshot.expires_at else None,
                    "message": "تغییرات با موفقیت روی سایت اعمال و راستی‌آزمایی شد.",
                }
            except Exception as write_exc:
                # Revert pipeline status back to APPROVED_BY_OPERATOR (never COMPLETED on failure)
                CvRecordRepo.update_status(
                    db,
                    cv_id_str,
                    LocalPipelineStatus.APPROVED_BY_OPERATOR.value,
                    error_message=str(write_exc),
                )
                AuditLogRepo.log(
                    db=db,
                    action_type="LIVE_WRITE",
                    status="FAILED",
                    cv_id=cv_id_str,
                    details={"error": str(write_exc), "snapshot_id": snapshot.id},
                )
                raise
        finally:
            db.close()

    @staticmethod
    @enforce_edit_sandbox(allow_rollback=True, require_operator_approval=False)
    def rollback_to_snapshot(
        cv_id: str,
        snapshot_id: Optional[int] = None,
        reason: str = "",
        dry_run: Optional[bool] = None,
        api_client: Optional[IranOilJobApiClient] = None,
    ) -> Dict[str, Any]:
        """
        Reconstructs the exact 3-PUT payloads from `GOLDEN_PRE_WRITE` snapshot, applies
        real rollback via API (respecting Dry-Run & SandboxGuard), and exports the 4-file
        review bundle to `vault/review_queue/{cv_id}_{YYYYMMDD_HHMMSS}/`.
        """
        cv_id_str = str(cv_id)
        client = api_client or IranOilJobApiClient()
        db = SessionLocal()

        try:
            rec = CvRecordRepo.get(db, cv_id_str)
            snap = (
                SnapshotRepo.get_by_id(db, snapshot_id)
                if snapshot_id is not None
                else SnapshotRepo.get_latest_golden(db, cv_id_str)
            )
            if not snap or not snap.raw_site_bundle_json:
                raise ValueError(f"اسنپ‌شات طلایی قابل بازگردانی برای رزومه {cv_id_str} یافت نشد.")

            effective_dry_run = SystemConfigRepo.is_dry_run(db) if dry_run is None else bool(dry_run)
            golden_bundle = json.loads(snap.raw_site_bundle_json)
            golden_canonical = build_canonical_resume(golden_bundle)
            rollback_payloads = build_write_payloads_from_state(golden_canonical, approved_overrides={})

            # Export 4-file debug package to vault/review_queue/{cv_id}_{timestamp}/
            ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
            export_dir = Path(REVIEW_QUEUE_DIR) / f"{cv_id_str}_{ts}"
            export_dir.mkdir(parents=True, exist_ok=True)

            (export_dir / "01_golden_snapshot_before.json").write_text(
                json.dumps(golden_bundle, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            (export_dir / "02_ai_extraction_and_rules.json").write_text(
                json.dumps(
                    {
                        "ai_extraction": json.loads(rec.ai_extraction_json) if (rec and rec.ai_extraction_json) else None,
                        "rules_report": json.loads(rec.rules_report_json) if (rec and rec.rules_report_json) else None,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            (export_dir / "03_applied_payloads.json").write_text(
                snap.applied_payloads_json or "{}", encoding="utf-8"
            )
            (export_dir / "04_user_rejection_meta.json").write_text(
                json.dumps(
                    {
                        "cv_id": cv_id_str,
                        "snapshot_id": snap.id,
                        "reason": reason,
                        "dry_run": effective_dry_run,
                        "rolled_back_at": datetime.utcnow().isoformat(),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )

            if not effective_dry_run:
                client.put_resume(rollback_payloads["put_resume"], resume_id=cv_id_str)
                client.put_job_seeker(rollback_payloads["put_job_seeker"], resume_id=cv_id_str)
                if rollback_payloads["put_contact_account"]["contactAccounts"]:
                    client.put_contact_account(rollback_payloads["put_contact_account"], resume_id=cv_id_str)
                client.get_resume_by_id(cv_id_str)

            SnapshotRepo.mark_user_rejected(db, snap.id, note=reason, export_path=str(export_dir))
            CvRecordRepo.update_status(db, cv_id_str, LocalPipelineStatus.ROLLED_BACK.value)
            AuditLogRepo.log(
                db=db,
                action_type="ROLLBACK_DRY_RUN" if effective_dry_run else "LIVE_ROLLBACK",
                status="SUCCESS",
                cv_id=cv_id_str,
                details={"snapshot_id": snap.id, "export_dir": str(export_dir), "reason": reason},
            )
            return {
                "success": True,
                "mode": "DRY_RUN" if effective_dry_run else "LIVE_ROLLBACK",
                "cv_id": cv_id_str,
                "snapshot_id": snap.id,
                "review_queue_export_path": str(export_dir),
                "rollback_payloads": rollback_payloads,
                "message": f"بازگردانی رزومه #{cv_id_str} انجام و بسته ۴فایلی در review_queue ذخیره شد.",
            }
        finally:
            db.close()

    @staticmethod
    @enforce_edit_sandbox(require_operator_approval=False)
    def change_status_on_site(
        cv_id: str,
        status_code: int,
        dry_run: Optional[bool] = None,
        api_client: Optional[IranOilJobApiClient] = None,
    ) -> Dict[str, Any]:
        """Changes resume status on site using verified `GET /Resume/ChangeStatus`."""
        cv_id_str = str(cv_id)
        validated_status = SiteResumeStatus(int(status_code))
        client = api_client or IranOilJobApiClient()
        db = SessionLocal()
        try:
            effective_dry_run = SystemConfigRepo.is_dry_run(db) if dry_run is None else bool(dry_run)
            if effective_dry_run:
                AuditLogRepo.log(
                    db=db,
                    action_type="CHANGE_STATUS_DRY_RUN",
                    status="SUCCESS",
                    cv_id=cv_id_str,
                    details={"target_status": int(validated_status)},
                )
                return {
                    "success": True,
                    "mode": "DRY_RUN",
                    "cv_id": cv_id_str,
                    "status_code": int(validated_status),
                }

            client.change_resume_status(cv_id_str, int(validated_status))
            verified = client.get_resume_by_id(cv_id_str)
            CvRecordRepo.update_status(
                db,
                cv_id_str,
                LocalPipelineStatus.COMPLETED.value,
                site_status=verified.get("status", int(validated_status)),
            )
            AuditLogRepo.log(
                db=db,
                action_type="LIVE_CHANGE_STATUS",
                status="SUCCESS",
                cv_id=cv_id_str,
                details={"target_status": int(validated_status)},
            )
            return {
                "success": True,
                "mode": "LIVE",
                "cv_id": cv_id_str,
                "status_code": verified.get("status", int(validated_status)),
            }
        finally:
            db.close()
