import requests
import re

r = requests.get("https://iranoiljob.com/main.04776c78ec2e4b3f.js")
text = r.text

# Let's find environment object definition
matches = re.findall(r'apiUrl:[^,}]+', text)
print("apiUrl matches:", matches)

# Let's search for environment config or baseUrl
configs = re.findall(r'\{[^{}]*apiUrl[^{}]*\}', text)
for c in configs[:10]:
    print("Config:", c)
