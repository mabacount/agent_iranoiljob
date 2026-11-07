import json
import sys

sys.stdout.reconfigure(encoding='utf-8')

with open("captured_api.json", "r", encoding="utf-8") as f:
    items = json.load(f)

for it in items:
    if "JobVacancyAd" in it["url"]:
        result = it["data"]["data"]["result"]
        total = it["data"]["data"]["totalCount"]
        print(f"Total count on site: {total}")
        for idx, job in enumerate(result):
            print(f"[{idx+1}] ID: {job.get('id')}")
            print(f"    Title: {job.get('title')}")
            print(f"    Company: {job.get('company', {}).get('name') or job.get('companyName')}")
            print(f"    Created: {job.get('creationDate')} | Expire: {job.get('expirationDate')}")
            print(f"    Persian Created: {job.get('persianCreationDate')} | Days ago: {job.get('daysAgo') or job.get('passedDays')}")
            print(f"    Keys: {list(job.keys())[:15]}")
