import requests

r = requests.get("https://iranoiljob.com/main.04776c78ec2e4b3f.js")
text = r.text

idx = text.find("contactAccountFilter(i){return this.contactAccounts")
if idx != -1:
    print(text[max(0, idx-1500):idx])
