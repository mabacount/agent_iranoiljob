import requests
import re

r = requests.get("https://iranoiljob.com/main.04776c78ec2e4b3f.js")
text = r.text

matches = [m.start() for m in re.finditer(r'JobVacancyAd', text)]
print(f"Found {len(matches)} occurrences")

for idx in matches[:10]:
    start = max(0, idx - 150)
    end = min(len(text), idx + 250)
    print("--- SNIPPET ---")
    print(text[start:end])
