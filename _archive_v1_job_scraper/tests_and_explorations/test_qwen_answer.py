import requests
import json
import sys

sys.stdout.reconfigure(encoding='utf-8')

url = "http://127.0.0.1:1234/v1/chat/completions"
payload = {
    "model": "qwen3.5-4b",
    "messages": [
        {"role": "system", "content": "پاسخ را بسیار سریع و مستقیم بدون مقدمه‌چینی بنویس."},
        {"role": "user", "content": "پایتخت ایران چیست؟ فقط نام شهر را بنویس."}
    ],
    "max_tokens": 1000,
    "temperature": 0.1
}

r = requests.post(url, json=payload, timeout=30)
data = r.json()
msg = data['choices'][0]['message']
print("Reasoning length:", len(msg.get('reasoning_content') or ''))
print("Content:", msg.get('content'))
