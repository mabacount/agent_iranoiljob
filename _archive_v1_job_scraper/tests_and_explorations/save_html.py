import requests

headers = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
}

response = requests.get('https://iranoiljob.com/', headers=headers, timeout=15)
with open('page.html', 'w', encoding='utf-8') as f:
    f.write(response.text)

print(f"Saved {len(response.text)} chars to page.html")
