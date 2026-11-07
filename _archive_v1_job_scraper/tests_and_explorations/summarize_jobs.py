import json
import re
from bs4 import BeautifulSoup
import sys

sys.stdout.reconfigure(encoding='utf-8')

def clean_html(raw_html):
    if not raw_html:
        return "توضیحاتی ثبت نشده است."
    soup = BeautifulSoup(raw_html, "html.parser")
    # Replace paragraphs with newlines
    for p in soup.find_all(['p', 'div', 'br', 'li']):
        p.insert_after('\n')
    text = soup.get_text()
    lines = [line.strip() for line in text.split('\n') if line.strip()]
    return '\n'.join(lines)

with open("extracted_jobs_detail.json", "r", encoding="utf-8") as f:
    jobs = json.load(f)

for idx, j in enumerate(jobs):
    print(f"=== JOB {idx+1}: {j.get('title')} (ID: {j.get('id')}) ===")
    print("Company:", j.get('company', {}).get('title'))
    print("City/State:", j.get('cityTitle'), j.get('stateTitle'))
    print("Publish Date:", j.get('publishDate'))
    print("Expiry Date:", j.get('expirtyDate'))
    print("Gender:", j.get('acceptableGender'))
    print("Travel:", j.get('travelDemand'))
    print("JobType:", j.get('jobType'))
    print("WorkHours:", j.get('workHours'))
    print("Salary:", f"{j.get('fromSalary')} to {j.get('toSalary')}" if j.get('salaryIsSpecified') else "توافقی")
    print("Description snippet:")
    cleaned_desc = clean_html(j.get('jobDescription'))
    for line in cleaned_desc.split('\n')[:8]:
        print(" ", line)
    print("\n")
