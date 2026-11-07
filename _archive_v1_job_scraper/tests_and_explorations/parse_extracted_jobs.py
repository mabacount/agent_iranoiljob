import json
import sys

sys.stdout.reconfigure(encoding='utf-8')

with open("extracted_jobs_detail.json", "r", encoding="utf-8") as f:
    jobs = json.load(f)

print(f"Loaded {len(jobs)} detailed jobs:")
for j in jobs:
    print("--------------------------------------------------")
    print(f"شناسه (ID): {j.get('id')}")
    print(f"عنوان: {j.get('title')}")
    print(f"شرکت: {j.get('company', {}).get('title')}")
    print(f"محل خدمت: {j.get('stateTitle')} - {j.get('cityTitle')}")
    print(f"دسته‌بندی: {j.get('occupationCategoryRefTitle')}")
    print(f"تاریخ ایجاد: {j.get('createdDate')}")
    print(f"تاریخ انتشار: {j.get('publishDate')}")
    print(f"سابقه کار: از {j.get('experienceFrom')} تا {j.get('experienceTo')} سال")
    skills = j.get("skills_list", [])
    if isinstance(skills, list):
        print(f"تعداد مهارت‌ها: {len(skills)}")
        for s in skills[:3]:
            print(f"  - مهارت: {s.get('skillRefTitle') or s.get('title')}")
