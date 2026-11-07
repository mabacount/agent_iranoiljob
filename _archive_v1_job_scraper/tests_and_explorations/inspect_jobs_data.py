import json

with open("captured_api.json", "r", encoding="utf-8") as f:
    items = json.load(f)

for it in items:
    if "JobVacancyAd" in it["url"]:
        d = it["data"]["data"]
        print(f"Total jobs: {len(d)}")
        for job in d:
            print("---")
            print(f"ID: {job.get('id')}")
            print(f"Title: {job.get('title')}")
            print(f"Company: {job.get('companyName')}")
            print(f"City: {job.get('cityName')}, State: {job.get('stateName')}")
            print(f"Creation Date: {job.get('createdDate')} / {job.get('createDate') or job.get('creationDate')}")
            print(f"Full dates dict: {[k for k in job.keys() if 'date' in k.lower() or 'time' in k.lower()]}")
            for k in job.keys():
                if 'date' in k.lower() or 'time' in k.lower():
                    print(f"  {k}: {job[k]}")
