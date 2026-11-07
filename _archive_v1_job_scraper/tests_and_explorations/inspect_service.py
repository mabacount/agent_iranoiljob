import requests

r = requests.get("https://iranoiljob.com/main.04776c78ec2e4b3f.js")
text = r.text

idx = text.find("updateVacancyAd")
if idx != -1:
    print(text[idx-500:idx+1500])
