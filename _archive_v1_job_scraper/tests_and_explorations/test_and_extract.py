import sys
import os
import json
import time
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

sys.stdout.reconfigure(encoding='utf-8')

# 1. First, fetch list of latest jobs from the API to know IDs and dates
headers = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept': 'application/json, text/plain, */*',
    'Referer': 'https://iranoiljob.com/'
}

print("Fetching latest jobs list from IranOilJob API...")
list_url = "https://api.iranoiljob.com/api/fa/JobVacancyAd?page=1&pageSize=10&Status=10&SortDirection=desc"
r = requests.get(list_url, headers=headers)
jobs_list = r.json().get("data", {}).get("result", [])

print(f"Retrieved {len(jobs_list)} latest opportunities from site.")

# 2. Extract full details for each of these top opportunities
detailed_jobs = []

for idx, job in enumerate(jobs_list[:8]):
    job_id = job.get("id")
    title = job.get("title")
    print(f"Fetching details for [{idx+1}] ID: {job_id} - {title} ...")
    detail_url = f"https://api.iranoiljob.com/api/fa/JobVacancyAd/GetById?id={job_id}"
    skills_url = f"https://api.iranoiljob.com/api/fa/JobVacancyAdSkill?jobVacancyAdId={job_id}"
    
    try:
        det_r = requests.get(detail_url, headers=headers)
        det = det_r.json()
        
        try:
            sk_r = requests.get(skills_url, headers=headers)
            skills = sk_r.json()
        except Exception:
            skills = []
            
        det["skills_list"] = skills
        detailed_jobs.append(det)
    except Exception as e:
        print(f"Error fetching detail for {job_id}: {e}")

# Save raw extracted details
with open("extracted_jobs_detail.json", "w", encoding="utf-8") as f:
    json.dump(detailed_jobs, f, ensure_ascii=False, indent=2)

print(f"Extracted {len(detailed_jobs)} full job records.")

# 3. Now perform visual browser test via Playwright (headless=False)
screenshots_dir = "screenshots"
os.makedirs(screenshots_dir, exist_ok=True)

print("Starting visible browser automation (Edge) for live user testing...")
with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=False, slow_mo=700)
    context = browser.new_context(viewport={"width": 1400, "height": 900})
    page = context.new_page()

    print("Navigating to IranOilJob home page...")
    page.goto("https://iranoiljob.com/", wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(3000)
    page.screenshot(path=os.path.join(screenshots_dir, "01_homepage.png"))

    print("Navigating to Career Opportunities page (/career-opportunities)...")
    page.goto("https://iranoiljob.com/career-opportunities", wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(4000)
    page.screenshot(path=os.path.join(screenshots_dir, "02_career_opportunities.png"))

    # Test clicking into the top 3 jobs directly in the browser
    for i, job in enumerate(detailed_jobs[:3]):
        job_id = job.get("id")
        job_title = job.get("title")
        job_url = f"https://iranoiljob.com/career-opportunities/{job_id}/{job_title}"
        print(f"Browser testing job {i+1}: {job_url} ...")
        page.goto(job_url, wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(3500)
        page.screenshot(path=os.path.join(screenshots_dir, f"03_job_{job_id}.png"))

    print("Closing browser test session...")
    page.wait_for_timeout(2000)
    browser.close()

print("Browser testing and data collection complete!")
