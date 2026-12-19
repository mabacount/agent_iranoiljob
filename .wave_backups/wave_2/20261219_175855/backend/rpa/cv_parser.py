import json
from datetime import datetime

def format_iranian_date(dt_str):
    if not dt_str:
        return ""
    try:
        # e.g. 2024-09-26T08:30:00 -> 2024/09
        return dt_str.split("T")[0]
    except Exception:
        return dt_str

def parse_candidate_fields(raw_json):
    js = raw_json.get("jobSeeker") or {}
    
    # 1. Personal & Contact
    first_name = js.get("firstName") or ""
    last_name = js.get("lastName") or ""
    full_name = f"{first_name} {last_name}".strip() or f"کارجو #{raw_json.get('id')}"
    english_name = js.get("englishName") or ""
    national_code = js.get("nationalCode") or ""
    mobile = raw_json.get("mobile") or js.get("mobile") or ""
    email = raw_json.get("email") or js.get("email") or ""
    
    # Age calculation
    birthdate = js.get("birthdate")
    age_str = ""
    if birthdate:
        try:
            b_year = int(birthdate.split("-")[0])
            age_str = f"{2026 - b_year} سال"
        except Exception:
            age_str = ""

    gender_str = "مرد" if js.get("gender") == 10 else ("زن" if js.get("gender") == 20 else "")
    marital_str = js.get("maritalStatusString") or ("متاهل" if js.get("maritalStatus") == 10 else "مجرد")
    military_str = js.get("militaryServiceStatusString") or ""
    state_city = f"{raw_json.get('stateTitle', '')} - {raw_json.get('cityTitle', '')}".strip(" -")
    about_me = js.get("description") or ""

    # 2. Position & Expectations
    occ_title = raw_json.get("occupationTitle") or ""
    second_occ = raw_json.get("secondOccupationTitle") or ""
    exp_years = raw_json.get("jobExperienceYear")
    exp_str = f"{exp_years} سال" if (exp_years is not None and float(exp_years) > 0) else "بدون سابقه کار"
    
    wage_val = raw_json.get("requestedWage") or raw_json.get("lastWage")
    wage_str = f"{int(wage_val):,} ریال" if (wage_val and wage_val > 0) else "توافقی"
    outside_town = "بله" if raw_json.get("canWorkOutsideHomeTown") else "خیر"

    # 3. Educations
    edus = raw_json.get("educationalRecords") or []
    edu_list = []
    for ed in edus:
        lvl = ed.get("educatinalLevelString") or ""
        major = ed.get("majorsrefTitle") or ""
        uni = ed.get("educationLocation") or (ed.get("universityRef") or {}).get("title") or ""
        desc = ed.get("description") or ""
        s_date = format_iranian_date(ed.get("startDate"))
        e_date = format_iranian_date(ed.get("endDate"))
        edu_list.append(f"{lvl} {major} - {uni} ({s_date} تا {e_date}) {desc}".strip())
    edu_str = "\n".join(edu_list) if edu_list else "بدون سابقه تحصیلی ثبت‌شده"

    # 4. Job Experiences
    exps = raw_json.get("jobExperiences") or []
    exp_list = []
    for ex in exps:
        title = ex.get("title") or ""
        loc = ex.get("location") or ""
        s_date = format_iranian_date(ex.get("startDate"))
        e_date = format_iranian_date(ex.get("endDate")) or "اکنون"
        is_working = " (در حال اشتغال)" if ex.get("isWorking") else ""
        exp_list.append(f"{title} در {loc} ({s_date} تا {e_date}){is_working}".strip())
    job_exp_str = "\n".join(exp_list) if exp_list else "بدون سابقه کاری ثبت‌شده"

    # 5. Skills
    skills = raw_json.get("skills") or []
    skill_list = []
    for sk in skills:
        title = sk.get("title") or ""
        lvl = sk.get("masteryLevelNumber")
        lvl_str = f" (سطح {lvl//10}/5)" if lvl else ""
        skill_list.append(f"{title}{lvl_str}")
    skills_str = ", ".join(skill_list) if skill_list else "مهارتی ثبت نشده است"

    # 6. Courses
    courses = raw_json.get("courseDocuments") or []
    course_list = []
    for c in courses:
        title = c.get("title") or ""
        org = c.get("organization") or ""
        yr = c.get("issueYear") or ""
        course_list.append(f"{title} (برگزارکننده: {org} - سال {yr})".strip(" -"))
    courses_str = "\n".join(course_list) if course_list else "دوره‌ای ثبت نشده است"

    # Check Personal CV
    attachments = raw_json.get("attachments") or []
    has_personal_cv = (len(attachments) > 0)
    personal_file_name = attachments[0].get("originalFileName") if has_personal_cv else None
    attachment_id = attachments[0].get("id") if has_personal_cv else None

    return {
        "id": raw_json.get("id"),
        "has_personal_cv": has_personal_cv,
        "personal_file_name": personal_file_name,
        "attachment_id": attachment_id,
        "fields": [
            {"key": "fullName", "label_fa": "نام و نام خانوادگی", "category": "اطلاعات فردی", "value": full_name},
            {"key": "englishName", "label_fa": "نام انگلیسی", "category": "اطلاعات فردی", "value": english_name},
            {"key": "nationalCode", "label_fa": "کد ملی", "category": "اطلاعات فردی", "value": national_code},
            {"key": "age", "label_fa": "سن", "category": "اطلاعات فردی", "value": age_str},
            {"key": "gender", "label_fa": "جنسیت", "category": "اطلاعات فردی", "value": gender_str},
            {"key": "maritalStatus", "label_fa": "وضعیت تاهل", "category": "اطلاعات فردی", "value": marital_str},
            {"key": "militaryService", "label_fa": "وضعیت نظام وظیفه", "category": "اطلاعات فردی", "value": military_str},
            {"key": "mobile", "label_fa": "شماره همراه (موبایل)", "category": "اطلاعات تماس", "value": mobile},
            {"key": "email", "label_fa": "پست الکترونیکی (ایمیل)", "category": "اطلاعات تماس", "value": email},
            {"key": "stateCity", "label_fa": "محل سکونت (استان - شهر)", "category": "اطلاعات تماس", "value": state_city},
            {"key": "occupationTitle", "label_fa": "عنوان شغلی اصلی", "category": "شغل و انتظارات", "value": occ_title},
            {"key": "secondOccupationTitle", "label_fa": "عنوان شغلی دوم", "category": "شغل و انتظارات", "value": second_occ},
            {"key": "experience_years", "label_fa": "سابقه کار کلی", "category": "شغل و انتظارات", "value": exp_str},
            {"key": "requestedWage", "label_fa": "حقوق درخواستی", "category": "شغل و انتظارات", "value": wage_str},
            {"key": "canWorkOutsideHomeTown", "label_fa": "امکان کار خارج از شهر", "category": "شغل و انتظارات", "value": outside_town},
            {"key": "education", "label_fa": "سوابق تحصیلی و دانشگاهی", "category": "تحصیلات", "value": edu_str},
            {"key": "jobExperience", "label_fa": "سوابق شغلی و تجربیات کاری", "category": "سوابق کاری", "value": job_exp_str},
            {"key": "skills", "label_fa": "مهارت‌های تخصصی و نرم‌افزارها", "category": "مهارت‌ها", "value": skills_str},
            {"key": "courses", "label_fa": "دوره‌های آموزشی و مدارک تخصصی", "category": "دوره‌ها و گواهینامه‌ها", "value": courses_str},
            {"key": "aboutMe", "label_fa": "درباره من (بیوگرافی)", "category": "خلاصه", "value": about_me}
        ]
    }

if __name__ == "__main__":
    for cid in ["127125", "127124", "127088"]:
        with open(f"vault/schema/samples/{cid}.json", "r", encoding="utf-8") as f:
            d = json.load(f)
        parsed = parse_candidate_fields(d)
        print(f"=== Candidate #{cid} ===")
        print(f"Has Personal CV: {parsed['has_personal_cv']} (file: {parsed['personal_file_name']})")
        print(f"Total Fields Extracted: {len(parsed['fields'])}")
        for f in parsed["fields"][:6]:
            print(f"  [{f['category']}] {f['label_fa']} ({f['key']}): {f['value']}")
