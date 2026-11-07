import requests
import re

r = requests.get("https://iranoiljob.com/main.04776c78ec2e4b3f.js")
text = r.text

idx = text.find("app-career-opportunities-job-detail")
if idx != -1:
    print(text[max(0, idx-1000):min(len(text), idx+500)])
