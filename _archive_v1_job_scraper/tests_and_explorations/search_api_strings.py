import requests
import re

r = requests.get("https://iranoiljob.com/main.04776c78ec2e4b3f.js")
text = r.text

# Let's search for "api" in string literals
matches = re.findall(r'["\'][^"\']*api\.iranoiljob\.com[^"\']*["\']', text)
print("api.iranoiljob.com matches:", set(matches))

# Also search for environment configuration
env_matches = re.findall(r'environment\s*=\s*\{[^}]+\}', text)
print("env matches:", env_matches)

# Let's search for other js files referenced in runtime or main
other_js = re.findall(r'["\']([a-zA-Z0-9_\-\.]+\.js)["\']', text)
print("other js:", set(other_js))
