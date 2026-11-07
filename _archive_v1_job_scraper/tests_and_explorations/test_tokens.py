import requests
import json
import time

url = "http://127.0.0.1:1234/v1/chat/completions"

# Test prompt asking for concise bullet points
prompt = "فقط در ۴ خط خیلی خلاصه وضعیت این شغل را تحلیل کن: کارشناس ارشد بهره‌برداری پتروسینا آریا اهواز."

payload = {
    "model": "qwen3.5-4b",
    "messages": [
        {"role": "system", "content": "مستقیماً بدون هیچ تگ فکر یا بدون فرآیند تفکر، فقط و فقط پاسخ نهایی فارسی را بنویس."},
        {"role": "user", "content": prompt}
    ],
    "temperature": 0.2,
    "max_tokens": 1000
}

r = requests.post(url, json=payload, timeout=30)
data = r.json()
choice = data['choices'][0]
print("Finish reason:", choice.get('finish_reason'))
print("Reasoning tokens count (approx):", len(choice['message'].get('reasoning_content') or ''))
print("Content tokens count (approx):", len(choice['message'].get('content') or ''))
print("Content:\n", choice['message'].get('content'))
