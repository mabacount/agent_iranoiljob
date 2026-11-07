import requests
import json

headers = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept': 'application/json, text/plain, */*',
    'Referer': 'https://iranoiljob.com/'
}

url = "https://api.iranoiljob.com/api/JobVacancyAd?page=1&pageSize=20"
try:
    r = requests.get(url, headers=headers, timeout=15)
    print("Status:", r.status_code)
    data = r.json()
    print("Keys:", data.keys() if isinstance(data, dict) else len(data))
    with open("jobs_sample.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print("Saved jobs_sample.json successfully!")
except Exception as e:
    print("Error:", e)
