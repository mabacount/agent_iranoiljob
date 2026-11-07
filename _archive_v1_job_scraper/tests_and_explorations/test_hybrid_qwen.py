import requests
import json
import time
import sys

sys.stdout.reconfigure(encoding='utf-8')

url = "http://127.0.0.1:1234/v1/chat/completions"

prompt = """تو یک مشاور ارشد استخدامی در صنعت نفت هستی. ۶ فرصت شغلی جدید در ایران اویل جاب استخراج شده است:
۱. کارشناس ارشد بهره‌برداری نفت و گاز (پتروسینا آریا - اهواز)
۲. کارشناس مالی و حسابداری (پتروجم دکاموند - تهران)
۳. کارشناس ارشد سیالات حفاری / گل شناس شبکار (سروک کیش - اهواز)
۴. چیف برق دکل دریایی (پترو گوهر فرا ساحل کیش)
۵. کارشناس ارشد سیال حفاری / گل شناس روزکار (سروک کیش - اهواز)
۶. تکنسین برق ET دکل دریایی (پترو گوهر فرا ساحل کیش)

لطفاً در ۳ بخش کوتاه و پرمحتوا موارد زیر را بنویس:
۱. ارزیابی وضعیت آگهی‌های امروز (توضیح بده که امروز آگهی جدیدی ثبت نشده و این ۶ مورد آخرین فرصت‌های فعال هستند)
۲. تحلیل گرایش‌های استخدامی و تخصص‌های دارای بیشترین تقاضا در این دوره (به خصوص در حوزه حفاری دریایی و بهره‌برداری)
۳. توصیه‌های کلیدی به کارجویان و کارفرمایان
"""

payload = {
    "model": "qwen3.5-4b",
    "messages": [
        {"role": "system", "content": "مستقیماً گزارش تحلیلی فارسی را به صورت مارک‌داون بنویس."},
        {"role": "user", "content": prompt}
    ],
    "temperature": 0.2,
    "max_tokens": 1500,
    "stream": True
}

t0 = time.time()
r = requests.post(url, json=payload, stream=True, timeout=30)
content = []
print("Receiving from Qwen: ", end="", flush=True)
for line in r.iter_lines():
    if line:
        decoded = line.decode('utf-8')
        if decoded.startswith("data: "):
            d = decoded[6:].strip()
            if d == "[DONE]":
                break
            try:
                j = json.loads(d)
                c = j['choices'][0]['delta'].get('content')
                if c:
                    content.append(c)
                    print(".", end="", flush=True)
            except Exception:
                pass

full_res = "".join(content)
print(f"\nDone in {time.time()-t0:.1f}s. Length: {len(full_res)}")
print("\n" + full_res)
