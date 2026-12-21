"""
Canonical Resume Parser for IranOilJob CV Copilot v2.1 (Production 1).

Fixes Audit Bugs:
- #2: Hierarchical mobile/email extraction (root -> jobSeeker -> contactAccount[type=80/60])
      while preserving `mobile_contact_id` & `email_contact_id` for `PUT /contactAccount`.
- #8: Real `None` for empty fields in CanonicalResume (zero Persian placeholder strings).
- #18: Removes broken `__main__` referencing non-existent `vault/schema/samples/`.
- #19: Dynamic age calculation using `date.today()` (removes hardcoded `2026`).

Also preserves non-destructively:
- `secondOccupationId`, `secondOccupationTitle`, `secondJobPositionTypeRefId`.
- `requestedWage` (kept untouched outside AI gate).
- Server typo `educatinalLevelString` and `skillRefTitle` fallback when `title` is null.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Dict, List, Optional

from backend.schemas.canonical import (
    AttachmentItem,
    CanonicalResume,
    CareerSection,
    CONTACT_ACCOUNT_TYPE_EMAIL,
    CONTACT_ACCOUNT_TYPE_EMERGENCY,
    CONTACT_ACCOUNT_TYPE_MOBILE,
    ContactSection,
    CourseDocumentItem,
    DescriptionsSection,
    EDUCATION_LEVEL_LABELS_FA,
    EducationalRecordItem,
    IdentitySection,
    JOB_POSITION_TYPE_LABELS_FA,
    JobExperienceItem,
    LanguageSkillItem,
    MetaSection,
    SITE_STATUS_LABELS_FA,
    SkillItem,
    StatusLogItem,
)


def _clean_str(value: Any) -> Optional[str]:
    """Returns stripped string or real `None` (never empty string or placeholder)."""
    if value is None:
        return None
    s = str(value).strip()
    return s if s else None


def compute_age_from_iso(birthdate_iso: Optional[str], today: Optional[date] = None) -> Optional[int]:
    """Computes exact age dynamically using `date.today()` (Audit Bug #19 fix)."""
    if not birthdate_iso:
        return None
    try:
        date_part = str(birthdate_iso).split("T")[0]
        parts = date_part.split("-")
        if len(parts) != 3:
            return None
        b_date = date(int(parts[0]), int(parts[1]), int(parts[2]))
        ref = today or date.today()
        age = ref.year - b_date.year - ((ref.month, ref.day) < (b_date.month, b_date.day))
        return age if 10 <= age <= 100 else None
    except Exception:
        return None


def format_iso_date_short(dt_str: Optional[str]) -> Optional[str]:
    if not dt_str:
        return None
    try:
        return str(dt_str).split("T")[0]
    except Exception:
        return _clean_str(dt_str)


def _extract_bundle_parts(raw_or_bundle: Dict[str, Any]) -> Dict[str, Any]:
    """Accepts either a 6-endpoint bundle dict or a raw `GetById` dict."""
    if "resume_get_by_id" in raw_or_bundle and isinstance(raw_or_bundle["resume_get_by_id"], dict):
        return {
            "resume": raw_or_bundle.get("resume_get_by_id") or {},
            "educational_record": raw_or_bundle.get("educational_record") or [],
            "resume_status_log": raw_or_bundle.get("resume_status_log") or [],
            "contact_account": raw_or_bundle.get("contact_account") or [],
            "course_document": raw_or_bundle.get("course_document") or [],
            "job_seeker_skill": raw_or_bundle.get("job_seeker_skill") or [],
        }
    return {
        "resume": raw_or_bundle or {},
        "educational_record": [],
        "resume_status_log": [],
        "contact_account": [],
        "course_document": [],
        "job_seeker_skill": [],
    }


def build_canonical_resume(raw_or_bundle: Dict[str, Any]) -> CanonicalResume:
    """Builds a validated `CanonicalResume` from the 6-endpoint HAR bundle (or raw GetById)."""
    parts = _extract_bundle_parts(raw_or_bundle)
    root = parts["resume"]
    js = root.get("jobSeeker") or {}
    contacts = parts["contact_account"] or []

    resume_id = int(root.get("id") or 0)
    job_seeker_id = root.get("jobSeekerId") or js.get("id")
    site_status = root.get("status")
    site_status_label = SITE_STATUS_LABELS_FA.get(site_status) if site_status is not None else None

    # --- 1. Meta ---
    meta = MetaSection(
        resume_id=resume_id,
        job_seeker_id=int(job_seeker_id) if job_seeker_id is not None else None,
        user_id=_clean_str(js.get("userId")),
        site_status=int(site_status) if site_status is not None else None,
        site_status_label=site_status_label,
        date_created=_clean_str(root.get("dateCreated")),
        date_modified=_clean_str(root.get("dateModified")),
        is_admin_approved=root.get("isAdminApproved"),
        admin_approval_description=_clean_str(root.get("adminApprovalDescription")),
        reject_reason=_clean_str(root.get("rejectReason")),
        is_bookmarked=root.get("isBookmarked"),
        can_view_resume=root.get("canViewResume"),
        message_sent=root.get("messageSent"),
    )

    # --- 2. Identity (stateId/cityId strictly from root, never jobSeeker where they are 0) ---
    first_name = _clean_str(js.get("firstName"))
    last_name = _clean_str(js.get("lastName"))
    full_name = _clean_str(f"{first_name or ''} {last_name or ''}")
    birthdate = _clean_str(js.get("birthdate"))

    identity = IdentitySection(
        first_name=first_name,
        last_name=last_name,
        full_name=full_name,
        english_name=_clean_str(js.get("englishName")),
        birthdate=birthdate,
        computed_age=compute_age_from_iso(birthdate),
        gender=js.get("gender"),
        marital_status=js.get("maritalStatus"),
        marital_status_string=_clean_str(js.get("maritalStatusString")),
        military_service_status=js.get("militaryServiceStatus"),
        military_service_status_string=_clean_str(js.get("militaryServiceStatusString")),
        national_code=_clean_str(js.get("nationalCode")),
        country_id=root.get("countryId"),
        state_id=root.get("stateId") if root.get("stateId") else None,
        state_title=_clean_str(root.get("stateTitle")),
        city_id=root.get("cityId") if root.get("cityId") else None,
        city_title=_clean_str(root.get("cityTitle")),
        can_work_outside_home_town=root.get("canWorkOutsideHomeTown"),
        profile_image_url=_clean_str(root.get("profileImageUrl")),
        linkedin_address=_clean_str(js.get("linkedinAddress")),
        job_seeker_status=js.get("jobSeekerStatus"),
    )

    # --- 3. Hierarchical Contact Extraction (Audit Bug #2 fix) ---
    mobile_contact_id: Optional[int] = None
    email_contact_id: Optional[int] = None
    emergency_contact_id: Optional[int] = None
    ca_mobile: Optional[str] = None
    ca_email: Optional[str] = None
    ca_emergency: Optional[str] = None

    for ca in contacts:
        if not isinstance(ca, dict):
            continue
        ca_type = ca.get("type")
        if ca_type == CONTACT_ACCOUNT_TYPE_MOBILE:
            mobile_contact_id = ca.get("id")
            ca_mobile = _clean_str(ca.get("value"))
        elif ca_type == CONTACT_ACCOUNT_TYPE_EMAIL:
            email_contact_id = ca.get("id")
            ca_email = _clean_str(ca.get("value"))
        elif ca_type == CONTACT_ACCOUNT_TYPE_EMERGENCY:
            emergency_contact_id = ca.get("id")
            ca_emergency = _clean_str(ca.get("value"))

    mobile = _clean_str(root.get("mobile")) or _clean_str(js.get("mobile")) or ca_mobile
    email = _clean_str(root.get("email")) or _clean_str(js.get("email")) or ca_email

    contact = ContactSection(
        mobile=mobile,
        email=email,
        mobile_contact_id=mobile_contact_id,
        email_contact_id=email_contact_id,
        emergency_phone=ca_emergency,
        emergency_contact_id=emergency_contact_id,
    )

    # --- 4. Career (Preserves primary & secondary occupations + requestedWage untouched) ---
    pos_id = root.get("jobPositionTypeRefId")
    second_pos_id = root.get("secondJobPositionTypeRefId")

    career = CareerSection(
        title=_clean_str(root.get("title")),
        occupation_id=root.get("occupationId"),
        occupation_title=_clean_str(root.get("occupationTitle")),
        second_occupation_id=(
            root.get("secondOccupationId")
            or (root.get("secondOccupation") or {}).get("id")
            or js.get("secondOccupationId")
        ),
        second_occupation_title=(
            _clean_str(root.get("secondOccupationTitle"))
            or _clean_str((root.get("secondOccupation") or {}).get("title"))
            or _clean_str(js.get("secondOccupationTitle"))
        ),
        job_position_type_ref_id=pos_id,
        job_position_type_ref_title=JOB_POSITION_TYPE_LABELS_FA.get(pos_id) if pos_id is not None else None,
        second_job_position_type_ref_id=second_pos_id,
        second_job_position_type_ref_title=(
            JOB_POSITION_TYPE_LABELS_FA.get(second_pos_id) if second_pos_id is not None else None
        ),
        domain_activity=_clean_str(js.get("domainActivity")) or _clean_str(root.get("domainActivity")),
        is_oil_tag=bool(root.get("isOilTag", False)),
        is_intern=bool(root.get("isIntern", False)),
        last_wage=root.get("lastWage"),
        requested_wage=root.get("requestedWage"),
        job_experience_year=root.get("jobExperienceYear"),
        sum_of_experience_year=js.get("sumOfExperienceYear"),
    )

    # --- 5. Descriptions ---
    descriptions = DescriptionsSection(
        resume_description=_clean_str(root.get("description")),
        second_description=_clean_str(root.get("secondDescription")),
        job_seeker_description_html=_clean_str(js.get("description")),
        other_description=_clean_str(js.get("otherDescription")),
    )

    # --- 6. Educational Records (merge GetById + EducationalRecord endpoint) ---
    raw_edus = root.get("educationalRecords") or parts["educational_record"] or []
    edu_items: List[EducationalRecordItem] = []
    for ed in raw_edus:
        if not isinstance(ed, dict):
            continue
        edu_lvl = ed.get("educationLevel")
        # Preserve server typo `educatinalLevelString` with fallback to official enum label
        edu_lvl_str = _clean_str(ed.get("educatinalLevelString")) or (
            EDUCATION_LEVEL_LABELS_FA.get(edu_lvl) if edu_lvl is not None else None
        )
        uni_ref = ed.get("universityRef") or {}
        uni_title = _clean_str(ed.get("educationLocation")) or _clean_str(uni_ref.get("title"))
        edu_items.append(
            EducationalRecordItem(
                id=ed.get("id"),
                resume_id=ed.get("resumeId") or resume_id,
                university_ref_id=ed.get("universityRefId"),
                university_title=uni_title,
                education_location=_clean_str(ed.get("educationLocation")),
                grade=ed.get("grade"),
                start_date=_clean_str(ed.get("startDate")),
                end_date=_clean_str(ed.get("endDate")),
                education_level=edu_lvl,
                education_level_label=edu_lvl_str,
                university_level=ed.get("universityLevel"),
                university_level_label=_clean_str(ed.get("universityLevelString")),
                majorsref_id=ed.get("majorsrefId"),
                majorsref_title=_clean_str(ed.get("majorsrefTitle")),
                description=_clean_str(ed.get("description")),
                is_below_diploma=ed.get("isBelowDiploma"),
                total_year=ed.get("totalYear"),
            )
        )

    # --- 7. Job Experiences ---
    exp_items: List[JobExperienceItem] = []
    for ex in root.get("jobExperiences") or []:
        if not isinstance(ex, dict):
            continue
        ex_pos_id = ex.get("jobPositionTypeRefId")
        ex_pos_ref = ex.get("jobPositionTypeRef") or {}
        ex_pos_title = _clean_str(ex_pos_ref.get("title")) or (
            JOB_POSITION_TYPE_LABELS_FA.get(ex_pos_id) if ex_pos_id is not None else None
        )
        exp_items.append(
            JobExperienceItem(
                id=ex.get("id"),
                resume_id=ex.get("resumeId") or resume_id,
                title=_clean_str(ex.get("title")),
                job_position_type_ref_id=ex_pos_id,
                job_position_type_ref_title=ex_pos_title,
                start_date=_clean_str(ex.get("startDate")),
                end_date=_clean_str(ex.get("endDate")),
                field_of_activity=ex.get("fieldOfActivity"),
                manager=_clean_str(ex.get("manager")),
                description=_clean_str(ex.get("description")),
                reason_to_leave=_clean_str(ex.get("reasonToLeave")),
                location=_clean_str(ex.get("location")),
                is_working=ex.get("isWorking"),
                state_id=ex.get("stateId"),
                state_title=_clean_str(ex.get("stateTitle")),
                total_year=ex.get("totalYear"),
                last_wage=ex.get("lastWage"),
            )
        )

    # --- 8. Skills (prefer grouped GetByJobSeekerId with skillRefTitle, fallback to GetById.skills) ---
    skill_items: List[SkillItem] = []
    seen_skill_ids = set()
    grouped_skills = parts["job_seeker_skill"] or []
    for grp in grouped_skills:
        if not isinstance(grp, dict):
            continue
        cat_id = grp.get("categoryId")
        cat_title = _clean_str(grp.get("categoryTitle"))
        for sk in grp.get("skills") or []:
            if not isinstance(sk, dict):
                continue
            sk_title = _clean_str(sk.get("skillRefTitle")) or _clean_str(sk.get("title"))
            if not sk_title:
                continue
            sk_id = sk.get("id")
            if sk_id is not None:
                seen_skill_ids.add(sk_id)
            skill_items.append(
                SkillItem(
                    id=sk_id,
                    skill_ref_id=sk.get("skillRefId"),
                    title=sk_title,
                    category_id=cat_id,
                    category_title=cat_title,
                    description=_clean_str(sk.get("description")),
                    is_soft_skill=sk.get("isSoftSkill"),
                    proficiency_level=sk.get("proficiencyLevel"),
                    mastery_level=sk.get("masteryLevel"),
                )
            )
    for sk in root.get("skills") or []:
        if not isinstance(sk, dict):
            continue
        sk_id = sk.get("id")
        if sk_id is not None and sk_id in seen_skill_ids:
            continue
        sk_title = _clean_str(sk.get("title")) or _clean_str(sk.get("skillRefTitle"))
        if not sk_title:
            continue
        skill_items.append(
            SkillItem(
                id=sk_id,
                skill_ref_id=sk.get("skillRefId"),
                title=sk_title,
                category_title=_clean_str(sk.get("categoryTitle")),
                description=_clean_str(sk.get("description")),
                mastery_level=sk.get("masteryLevelNumber") or sk.get("masteryLevel"),
            )
        )

    # --- 9. Language Skills ---
    lang_items = [
        LanguageSkillItem(
            id=lg.get("id"),
            title=_clean_str(lg.get("title") or lg.get("languageTitle")),
            level=lg.get("level") or lg.get("masteryLevel"),
        )
        for lg in (js.get("languageSkills") or [])
        if isinstance(lg, dict)
    ]

    # --- 10. Course Documents ---
    raw_courses = parts["course_document"] or root.get("courseDocuments") or []
    course_items = [
        CourseDocumentItem(
            id=c.get("id"),
            job_seeker_id=c.get("jobSeekerId"),
            title=_clean_str(c.get("title")),
            issue_year=_clean_str(c.get("issueYear")),
            organization=_clean_str(c.get("organization")),
            description=_clean_str(c.get("description")),
            is_official=c.get("isOfficial"),
        )
        for c in raw_courses
        if isinstance(c, dict)
    ]

    # --- 11. Attachments ---
    attachment_items = [
        AttachmentItem(
            id=a.get("id"),
            resume_id=a.get("resumeId") or resume_id,
            original_file_name=_clean_str(a.get("originalFileName")),
            generated_file_name=_clean_str(a.get("generatedFileName")),
            size_in_byte=a.get("sizeInByte"),
            type=a.get("type"),
            date_created=_clean_str(a.get("dateCreated")),
        )
        for a in (root.get("attachments") or [])
        if isinstance(a, dict)
    ]

    # --- 12. Status Logs ---
    status_log_items = [
        StatusLogItem(
            resume_id=sl.get("resumeId") or resume_id,
            user_full_name=_clean_str(sl.get("userFullName")),
            user_id=_clean_str(sl.get("userId")),
            date_time=_clean_str(sl.get("dateTime")),
            old_status=sl.get("oldStatus"),
            new_status=sl.get("newStatus"),
        )
        for sl in (parts["resume_status_log"] or [])
        if isinstance(sl, dict)
    ]

    return CanonicalResume(
        meta=meta,
        identity=identity,
        contact=contact,
        career=career,
        descriptions=descriptions,
        educational_records=edu_items,
        job_experiences=exp_items,
        skills=skill_items,
        language_skills=lang_items,
        course_documents=course_items,
        certificates=[c for c in (root.get("certificates") or []) if isinstance(c, dict)],
        honors=[h for h in (root.get("honors") or []) if isinstance(h, dict)],
        attachments=attachment_items,
        status_logs=status_log_items,
    )


def parse_candidate_fields(raw_or_bundle: Dict[str, Any]) -> Dict[str, Any]:
    """
    Converts raw GetById or 6-endpoint bundle into UI field mappings backed by `CanonicalResume`.
    Preserves real `None` values (Audit Bug #8) so conflict detection is never fooled by placeholder text.
    """
    canonical = build_canonical_resume(raw_or_bundle)

    state_city: Optional[str] = None
    if canonical.identity.state_title or canonical.identity.city_title:
        parts_loc = [p for p in (canonical.identity.state_title, canonical.identity.city_title) if p]
        state_city = " - ".join(parts_loc)

    edu_lines = []
    for ed in canonical.educational_records:
        s_d = format_iso_date_short(ed.start_date) or "?"
        e_d = format_iso_date_short(ed.end_date) or "?"
        edu_lines.append(
            f"{ed.education_level_label or ''} {ed.majorsref_title or ''} - {ed.university_title or ''} ({s_d} تا {e_d})".strip()
        )
    edu_val: Optional[str] = "\n".join(edu_lines) if edu_lines else None

    exp_lines = []
    for ex in canonical.job_experiences:
        s_d = format_iso_date_short(ex.start_date) or "?"
        e_d = "اکنون" if ex.is_working else (format_iso_date_short(ex.end_date) or "?")
        exp_lines.append(f"{ex.title or ''} در {ex.location or ''} ({s_d} تا {e_d})".strip())
    exp_val: Optional[str] = "\n".join(exp_lines) if exp_lines else None

    skills_val: Optional[str] = (
        ", ".join(sk.title for sk in canonical.skills if sk.title) if canonical.skills else None
    )

    course_lines = [
        f"{c.title or ''} ({c.organization or ''} - {c.issue_year or ''})".strip(" -()")
        for c in canonical.course_documents
        if c.title
    ]
    courses_val: Optional[str] = "\n".join(course_lines) if course_lines else None

    has_personal_cv = len(canonical.attachments) > 0
    first_att = canonical.attachments[0] if has_personal_cv else None

    return {
        "id": canonical.meta.resume_id,
        "canonical": canonical.model_dump(),
        "has_personal_cv": has_personal_cv,
        "personal_file_name": first_att.original_file_name if first_att else None,
        "attachment_id": first_att.id if first_att else None,
        "fields": [
            {"key": "fullName", "label_fa": "نام و نام خانوادگی", "category": "اطلاعات فردی", "value": canonical.identity.full_name},
            {"key": "englishName", "label_fa": "نام انگلیسی", "category": "اطلاعات فردی", "value": canonical.identity.english_name},
            {"key": "nationalCode", "label_fa": "کد ملی", "category": "اطلاعات فردی", "value": canonical.identity.national_code},
            {"key": "age", "label_fa": "سن", "category": "اطلاعات فردی", "value": str(canonical.identity.computed_age) if canonical.identity.computed_age is not None else None},
            {"key": "mobile", "label_fa": "شماره همراه (موبایل)", "category": "اطلاعات تماس", "value": canonical.contact.mobile},
            {"key": "email", "label_fa": "پست الکترونیکی (ایمیل)", "category": "اطلاعات تماس", "value": canonical.contact.email},
            {"key": "stateCity", "label_fa": "محل سکونت (استان - شهر)", "category": "اطلاعات تماس", "value": state_city},
            {"key": "occupationTitle", "label_fa": "عنوان شغلی اصلی", "category": "شغل و انتظارات", "value": canonical.career.occupation_title},
            {
                "key": "secondOccupationTitle",
                "label_fa": "عنوان شغلی دوم (حفظ بدون تخریب)",
                "category": "شغل و انتظارات",
                "value": canonical.career.second_occupation_title,
                "read_only_passthrough": True,
            },
            {"key": "jobPositionType", "label_fa": "رده شغلی", "category": "شغل و انتظارات", "value": canonical.career.job_position_type_ref_title},
            {"key": "domainActivity", "label_fa": "حوزه فعالیت", "category": "شغل و انتظارات", "value": canonical.career.domain_activity},
            {"key": "experience_years", "label_fa": "سابقه کار کلی (سال)", "category": "شغل و انتظارات", "value": str(canonical.career.job_experience_year) if canonical.career.job_experience_year is not None else None},
            {"key": "requestedWage", "label_fa": "حقوق درخواستی (خارج از گیت AI)", "category": "شغل و انتظارات", "value": str(int(canonical.career.requested_wage)) if canonical.career.requested_wage else None},
            {"key": "education", "label_fa": "سوابق تحصیلی و دانشگاهی", "category": "تحصیلات", "value": edu_val},
            {"key": "jobExperience", "label_fa": "سوابق شغلی و تجربیات کاری", "category": "سوابق کاری", "value": exp_val},
            {"key": "skills", "label_fa": "مهارت‌های تخصصی", "category": "مهارت‌ها", "value": skills_val},
            {"key": "courses", "label_fa": "دوره‌ها و گواهینامه‌ها", "category": "دوره‌ها", "value": courses_val},
            {"key": "aboutMe", "label_fa": "درباره من (بیوگرافی)", "category": "خلاصه", "value": canonical.descriptions.job_seeker_description_html},
        ],
    }
