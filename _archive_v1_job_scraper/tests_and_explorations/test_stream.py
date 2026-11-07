import requests
import json
import time
import sys

sys.stdout.reconfigure(encoding='utf-8')

url = "http://127.0.0.1:1234/v1/chat/completions"

prompt = "سلام. لطفاً یک خلاصه دو خطی از کاربرد هوش مصنوعی بنویس."
payload = {
    "model": "qwen3.5-4b",
    "messages": [
        {"role": "system", "content": "مستقیم و بدون تفکر طولانی، به فارسی پاسخ بده."},
        {"role": "user", "content": prompt}
    ],
    "temperature": 0.2,
    "max_tokens": 300,
    "stream": True
}

t0 = time.time()
print("Streaming test...")
r = requests.post(url, json=payload, stream=True, timeout=30)
print("Connected in", time.time() - t0, "s")

chunks = 0
content = []
for line in r.iter_lines():
    if line:
        decoded = line.decode('utf-8')
        if decoded.startswith("data: "):
            chunk_data = decoded[6:]
            if chunk_data.strip() == "[DONE]":
                break
            try:
                j = json.loads(chunk_data)
                delta = j['choices'][0]['delta']
                text = delta.get('content') or delta.get('reasoning_content') or ''
                if text:
                    content.append(text)
                    print(text, end="", flush=True)
                chunks += 1
            except Exception:
                pass

print(f"\nFinished in {time.time() - t0:.2f} seconds. Total chunks: {chunks}")
