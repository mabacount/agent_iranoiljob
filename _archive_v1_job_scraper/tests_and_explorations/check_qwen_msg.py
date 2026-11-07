import requests
import json

url = "http://127.0.0.1:1234/v1/chat/completions"
payload = {
    "model": "qwen3.5-4b",
    "messages": [{"role": "user", "content": "پاسخ کوتاه بده: نام پایتخت ایران چیست؟"}],
    "max_tokens": 100
}

r = requests.get("http://127.0.0.1:1234/v1/models")
print("Models:", r.status_code)

r = requests.post(url, json=payload)
data = r.json()
with open("qwen_raw.json", "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)

msg = data['choices'][0]['message']
print("Keys in message:", list(msg.keys()))
if 'reasoning_content' in msg:
    print("Reasoning snippet:", repr(msg['reasoning_content'][:100]))
if 'content' in msg:
    print("Content snippet:", repr(msg['content'][:100]))
