import requests
import json
import time

url = "http://127.0.0.1:1234/v1/chat/completions"

prompt = """
تو یک دستیار هوشمند کاریابی هستی. اطلاعات آگهی استخدامی زیر را بررسی کن و یک گزارش خیلی تمیز به زبان فارسی در قالب Markdown بنویس شامل:
- عنوان و شرکت
- موقعیت مکانی و نوع همکاری
- خلاصه شرح وظایف (حداکثر ۳ مورد اصلی)
- شرایط احراز و مهارت‌های کلیدی

اطلاعات آگهی:
عنوان: کارشناس ارشد بهره برداری نفت و گاز
شرکت: شرکت نفت و گاز پتروسینا آریا
محل: خوزستان - اهواز
نوع همکاری: تمام وقت
تاریخ انتشار: 2026-10-31
شرح: تجربه اجرایی در عملیات اسیدکاری، جریان‌دهی چاه، تست چاه و ورک‌اور. تسلط بر Prosper و Pipesim. سابقه کار تا ۱۰ سال.
"""

payload = {
    "model": "qwen3.5-4b",
    "messages": [
        {"role": "user", "content": prompt}
    ],
    "temperature": 0.2,
    "max_tokens": 500
}

t0 = time.time()
print("Sending test request to qwen3.5-4b...")
r = requests.post(url, json=payload, timeout=60)
elapsed = time.time() - t0

print(f"Status: {r.status_code} in {elapsed:.2f} seconds")
res_json = r.json()
content = res_json['choices'][0]['message'].get('content', '')
print("Content length:", len(content))

with open("test_qwen_output.txt", "w", encoding="utf-8") as f:
    f.write(content)
print("Saved response to test_qwen_output.txt")
