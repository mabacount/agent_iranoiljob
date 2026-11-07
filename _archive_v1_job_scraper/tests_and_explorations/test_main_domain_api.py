import requests

headers = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept': 'application/json, text/plain, */*'
}

r = requests.get('https://iranoiljob.com/api/JobVacancyAd', headers=headers)
print("Status:", r.status_code)
print("Content-Type:", r.headers.get("content-type"))
print("First 300 chars:", repr(r.text[:300]))
