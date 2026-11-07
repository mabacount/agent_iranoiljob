import json
import sys

sys.stdout.reconfigure(encoding='utf-8')

with open("captured_api.json", "r", encoding="utf-8") as f:
    items = json.load(f)

for it in items:
    if "JobVacancyAd" in it["url"]:
        result = it["data"]["data"]["result"]
        print(json.dumps(result[0], ensure_ascii=False, indent=2))
