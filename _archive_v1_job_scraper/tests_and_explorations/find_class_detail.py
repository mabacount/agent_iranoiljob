import requests

r = requests.get("https://iranoiljob.com/main.04776c78ec2e4b3f.js")
text = r.text

idx = text.find("app-career-opportunities-job-detail")
start = text.rfind("class", 0, idx)
print(text[start:idx])
