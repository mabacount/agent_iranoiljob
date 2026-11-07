import requests
import re

js_url = "https://iranoiljob.com/main.04776c78ec2e4b3f.js"
headers = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
}

print("Fetching main JS bundle...")
r = requests.get(js_url, headers=headers, timeout=30)
print(f"Downloaded {len(r.text)} bytes")

# Search for API URLs or base URLs
# look for http/https or /api or environment
urls = set(re.findall(r'https?://[a-zA-Z0-9_\-\./:]+', r.text))
print("Found URLs:")
for u in sorted(urls):
    if any(k in u for k in ['api', 'iranoil', 'backend', 'service', 'job']):
        print(" ", u)

# Also look for path patterns like /api/... or job/...
api_paths = set(re.findall(r'["\'](/api/[^"\']+)["\']', r.text))
print("\nFound /api/ paths:")
for p in sorted(api_paths)[:30]:
    print(" ", p)

# Also search for "job" related endpoints
job_endpoints = set(re.findall(r'["\']([^"\']*(?:job|vacancy|advertisement|post)[^"\']*)["\']', r.text, re.I))
relevant_endpoints = [p for p in job_endpoints if len(p) < 80 and ('/' in p or 'api' in p.lower())]
print(f"\nFound {len(relevant_endpoints)} job endpoints:")
for ep in sorted(relevant_endpoints)[:30]:
    print(" ", ep)
