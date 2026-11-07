import requests

headers = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
}

for path in [
    'https://api.iranoiljob.com/',
    'https://api.iranoiljob.com/api',
    'https://api.iranoiljob.com/api/JobVacancyAd',
    'https://api.iranoiljob.com/api/jobvacancyad',
    'https://api.iranoiljob.com/api/Occupation',
    'https://api.iranoiljob.com/api/State/GetAll',
    'https://iranoiljob.com/api/JobVacancyAd',
]:
    try:
        r = requests.get(path, headers=headers, timeout=5)
        print(f"{r.status_code} : {path} -> {r.text[:100]}")
    except Exception as e:
        print(f"ERR : {path} -> {e}")
