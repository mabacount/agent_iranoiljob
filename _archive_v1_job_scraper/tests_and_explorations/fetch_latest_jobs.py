import requests
import json
import sys

sys.stdout.reconfigure(encoding='utf-8')

headers = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept': 'application/json, text/plain, */*',
    'Referer': 'https://iranoiljob.com/'
}

url = "https://api.iranoiljob.com/api/fa/JobVacancyAd?page=1&pageSize=30&Status=10&SortDirection=desc"
r = requests.get(url, headers=headers)
data = r.json()

jobs = data.get("data", {}).get("result", [])
print(f"Retrieved {len(jobs)} latest jobs:")

for i, job in enumerate(jobs[:20]):
    print(f"[{i+1}] ID: {job.get('id')} | Date: {job.get('createdDate')} | Title: {job.get('title')} | Company: {job.get('company', {}).get('title')} | Location: {job.get('stateTitle')} - {job.get('cityTitle')}")

with open("latest_30_jobs.json", "w", encoding="utf-8") as f:
    json.dump(jobs, f, ensure_ascii=False, indent=2)
