import json

with open("captured_api.json", "r", encoding="utf-8") as f:
    items = json.load(f)

for it in items:
    if "JobVacancyAd" in it["url"]:
        d = it["data"]["data"]
        print("Type of data:", type(d))
        if isinstance(d, dict):
            print("Keys of data:", list(d.keys()))
            for k, v in d.items():
                print(f"Key: {k}, Type: {type(v)}")
                if isinstance(v, list):
                    print(f"  Length: {len(v)}")
                    if len(v) > 0:
                        print("  Sample item:", v[0])
