import requests
import re

r = requests.get("https://iranoiljob.com/main.04776c78ec2e4b3f.js")
text = r.text

# Search for route paths
routes = re.findall(r'path:\s*["\']([^"\']+)["\']', text)
print("Routes found:")
for r in sorted(set(routes)):
    if any(k in r.lower() for k in ["job", "career", "opportun", "detail", "vacan"]):
        print(" ", r)
