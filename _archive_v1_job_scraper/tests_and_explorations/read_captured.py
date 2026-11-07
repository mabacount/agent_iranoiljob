import json

with open("captured_api.json", "r", encoding="utf-8") as f:
    data = json.load(f)

for item in data:
    url = item["url"]
    d = item["data"]
    print("URL:", url)
    if isinstance(d, dict):
        print("Keys:", list(d.keys()))
        if "items" in d:
            print(f"Total items: {len(d['items'])}")
            for job in d["items"][:5]:
                print(f"  - ID: {job.get('id')} | Title: {job.get('title')} | Date: {job.get('createDate')} | Company: {job.get('companyName') or job.get('companyTitle')}")
    elif isinstance(d, list):
        print(f"List length: {len(d)}")
        if len(d) > 0 and isinstance(d[0], dict):
            print("Sample item keys:", list(d[0].keys()))
