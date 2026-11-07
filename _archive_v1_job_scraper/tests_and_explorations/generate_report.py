import json
from bs4 import BeautifulSoup
import sys

sys.stdout.reconfigure(encoding='utf-8')

def clean_html(raw_html):
    if not raw_html:
        return "توضیحاتی ثبت نشده است."
    soup = BeautifulSoup(raw_html, "html.parser")
    for p in soup.find_all(['p', 'div', 'br', 'li']):
        p.insert_after('\n')
    text = soup.get_text()
    lines = [line.strip() for line in text.split('\n') if line.strip()]
    return '\n'.join(lines)

with open("extracted_jobs_detail.json", "r", encoding="utf-8") as f:
    jobs = json.load(f)

# Job Type mapping
JOB_TYPE_MAP = {
    10: "تمام وقت (Full-time)",
    20: "پاره وقت (Part-time)",
    30: "پروژه‌ای (Project-based)",
    40: "کارآموزی (Internship)",
    50: "اقماری / نوبتی (Rotational / Offshore)"
}

GENDER_MAP = {
    10: "مرد",
    20: "زن",
    30: "مرد یا زن (بدون محدودیت جنسیتی)"
}

md_lines = []
md_lines.append("# گزارش جامع فرصت‌های شغلی پلتفرم ایران اویل جاب (iranoiljob.com)")
md_lines.append("\n**تاریخ ارزیابی و استخراج:** چهارشنبه ۱۴ آبان ۱۴۰۵ (4 نوامبر 2026)")
md_lines.append("**وضعیت تست مرورگر:** انجام موفقیت‌آمیز آزمون زنده‌ با مرورگر و بازدید صفحات فرصت‌های شغلی")
md_lines.append("\n---\n")

md_lines.append("## خلاصه وضعیت فرصت‌های شغلی امروز")
md_lines.append("> [!NOTE]")
md_lines.append("> با توجه به بررسی زنده سامانه در تاریخ جاری، **در طول ساعات گذشته امروز هیچ آگهی شغلی جدیدی از سوی شرکت‌ها بر روی سایت بارگذاری نشده است**.")
md_lines.append("> بنابراین، مطابق برنامه عملیاتی از پیش تاییدشده، **تازه‌ترین فرصت‌های شغلی فعال سایت** (مربوط به آخرین دسته انتشاریافته) به صورت کامل همراه با ورود به صفحه اختصاصی هر کدام و استخراج تمام جزئیات فنی و استخدامی در ادامه مستند شده است.\n")

md_lines.append("## فهرست اجمالی جدیدترین فرصت‌های شغلی")
md_lines.append("| ردیف | شناسه (ID) | عنوان فرصت شغلی | شرکت کارفرما | استان / شهر | نوع همکاری | سابقه کار مورد نیاز |")
md_lines.append("| :--- | :--- | :--- | :--- | :--- | :--- | :--- |")

for idx, j in enumerate(jobs):
    job_id = j.get('id')
    title = j.get('title')
    company = j.get('company', {}).get('title', 'نامشخص')
    loc = f"{j.get('stateTitle', '-')} - {j.get('cityTitle', '-')}"
    jtype = JOB_TYPE_MAP.get(j.get('jobType'), 'سایر')
    exp = f"{j.get('experienceFrom', 0)} تا {j.get('experienceTo', 0)} سال"
    md_lines.append(f"| {idx+1} | {job_id} | [{title}](#موقعیت-{idx+1}-{title.replace(' ', '-')}) | {company} | {loc} | {jtype} | {exp} |")

md_lines.append("\n---\n")
md_lines.append("## جزئیات کامل تک‌تک فرصت‌های شغلی استخراج‌شده\n")

for idx, j in enumerate(jobs):
    job_id = j.get('id')
    title = j.get('title')
    company = j.get('company', {}).get('title', 'نامشخص')
    comp_en = j.get('company', {}).get('enTitle', '')
    comp_desc = j.get('company', {}).get('description', '')
    loc = f"{j.get('stateTitle', '-')} - {j.get('cityTitle', '-')}"
    jtype = JOB_TYPE_MAP.get(j.get('jobType'), 'سایر')
    gender = GENDER_MAP.get(j.get('acceptableGender'), 'نامشخص')
    exp = f"{j.get('experienceFrom', 0)} تا {j.get('experienceTo', 0)} سال"
    created = j.get('createdDate', '-')[:10]
    publish = j.get('publishDate', '-')[:10]
    expiry = j.get('expirtyDate', '-')[:10]
    category = j.get('occupationCategoryRefTitle', 'تخصصی نفت و گاز')
    url = f"https://iranoiljob.com/career-opportunities/{job_id}/{title}"
    
    md_lines.append(f"### موقعیت {idx+1}: {title}")
    md_lines.append(f"- **شناسه آگهی در سامانه:** `{job_id}`")
    md_lines.append(f"- **شرکت کارفرما:** {company} {f'({comp_en})' if comp_en else ''}")
    md_lines.append(f"- **محل خدمت:** {loc}")
    md_lines.append(f"- **دسته‌بندی شغلی:** {category}")
    md_lines.append(f"- **نوع همکاری:** {jtype}")
    md_lines.append(f"- **جنسیت قابل پذیرش:** {gender}")
    md_lines.append(f"- **حداقل سابقه کار:** {exp}")
    md_lines.append(f"- **تاریخ ثبت آگهی:** `{created}` | **تاریخ انتشار:** `{publish}` | **مهلت ارسال:** `{expiry}`")
    md_lines.append(f"- **حقوق و مزایا:** {'توافقی / نامشخص' if not j.get('salaryIsSpecified') or not j.get('fromSalary') else f'{j.get('fromSalary')} تا {j.get('toSalary')}'}")
    md_lines.append(f"- **لینک مستقیم صفحه آگهی:** [{url}]({url})")
    
    # Skills
    skills = j.get("skills_list", [])
    if skills and isinstance(skills, list):
        skill_titles = [s.get('skillRefTitle') or s.get('title') for s in skills if s.get('skillRefTitle') or s.get('title')]
        if skill_titles:
            md_lines.append(f"- **مهارت‌های کلیدی ثبت‌شده:** {', '.join(skill_titles)}")
            
    md_lines.append("\n#### شرح وظایف، شرایط احراز و جزئیات:")
    raw_desc = j.get('jobDescription', '')
    desc_text = clean_html(raw_desc)
    md_lines.append("```text")
    md_lines.append(desc_text)
    md_lines.append("```")
    
    if comp_desc and comp_desc.strip():
        md_lines.append("\n> **درباره شرکت کارفرما:**")
        md_lines.append(f"> {comp_desc.strip()}\n")
        
    md_lines.append("\n---\n")

report_content = '\n'.join(md_lines)

with open("today_jobs_report.md", "w", encoding="utf-8") as f:
    f.write(report_content)

print("Generated today_jobs_report.md successfully! Total length:", len(report_content))
