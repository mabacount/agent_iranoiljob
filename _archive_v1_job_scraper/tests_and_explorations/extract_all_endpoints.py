import requests
import re

r = requests.get("https://iranoiljob.com/main.04776c78ec2e4b3f.js")
text = r.text

# Find what apiUrl is defined as:
m = re.findall(r'apiUrl:\s*["\']([^"\']+)["\']', text)
print("apiUrl definitions:", m)

# Find all endpoints:
endpoints = re.findall(r'this\.http\.(get|post|put|delete)\([`"\']\$\{[^}]+\}(/[^`"\']*)', text)
print(f"Found {len(endpoints)} endpoints:")
for method, ep in sorted(set(endpoints)):
    print(f"{method.upper():6} {ep}")
