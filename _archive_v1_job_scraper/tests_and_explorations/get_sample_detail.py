import requests
import json
import sys

sys.stdout.reconfigure(encoding='utf-8')

headers = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept': 'application/json, text/plain, */*',
    'Referer': 'https://iranoiljob.com/'
}

url = "https://api.iranoiljob.com/api/fa/JobVacancyAd/GetById?id=14051"
r = requests.get(url, headers=headers)
print("Status:", r.status_code)
data = r.json()
print("Data keys:", data.keys() if isinstance(data, dict) else type(data))
with open("job_14051_detail.json", "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)
print("Saved job_14051_detail.json")
