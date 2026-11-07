import requests
import re

r = requests.get("https://iranoiljob.com/main.04776c78ec2e4b3f.js")
text = r.text

idx = text.find("career-opportunities")
while idx != -1:
    print("--- ROUTE SNIPPET ---")
    print(text[max(0, idx-100):min(len(text), idx+300)])
    idx = text.find("career-opportunities", idx+1)
