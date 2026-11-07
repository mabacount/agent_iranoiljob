import re

with open("find_api.py", "r") as f:
    pass

with open("main_js.txt", "w", encoding="utf-8") as f:
    pass

import requests
r = requests.get("https://iranoiljob.com/main.04776c78ec2e4b3f.js")
text = r.text

# Find occurrences of apiUrl
matches = re.findall(r'apiUrl[^\}]{0,100}', text)
for m in matches[:20]:
    print("APIURL:", m)

# Find http calls like this.http.get(`${...}/...`) or this.http.post(...)
http_calls = re.findall(r'this\.http\.(?:get|post)\([^\)]+\)', text)
print(f"Total http calls: {len(http_calls)}")
for h in http_calls[:30]:
    print("HTTP:", h)
