import sys
import json
import time
from playwright.sync_api import sync_playwright

sys.stdout.reconfigure(encoding='utf-8')

captured_api_data = []

def handle_response(response):
    url = response.url
    if "api" in url or "job" in url.lower() or "vacancy" in url.lower():
        try:
            content_type = response.headers.get("content-type", "")
            if "application/json" in content_type:
                data = response.json()
                print(f"[API RESPONSE] {response.status} {url}")
                captured_api_data.append({"url": url, "data": data})
        except Exception:
            pass

with sync_playwright() as p:
    print("Launching visible browser (Edge)...")
    browser = p.chromium.launch(channel="msedge", headless=False, slow_mo=500)
    context = browser.new_context(viewport={"width": 1366, "height": 768})
    page = context.new_page()
    page.on("response", handle_response)

    print("Navigating to https://iranoiljob.com/ ...")
    page.goto("https://iranoiljob.com/", wait_until="domcontentloaded", timeout=45000)
    print("Page loaded. Waiting for network idle...")
    page.wait_for_timeout(4000)

    # Take screenshot of home page
    page.screenshot(path="homepage.png")
    print("Saved homepage.png")

    # Inspect all visible links and buttons
    elements = page.query_selector_all("a, button, nav")
    print(f"Total interactive elements: {len(elements)}")
    
    links_info = []
    for el in page.query_selector_all("a"):
        href = el.get_attribute("href") or ""
        txt = el.inner_text().strip()
        if txt or href:
            links_info.append({"text": txt, "href": href})
            if any(k in txt for k in ["فرصت", "شغل", "استخدام", "آگهی"]) or any(k in href.lower() for k in ["job", "vacancy"]):
                print(f"Found Job Link: '{txt}' -> {href}")

    # Save captured API data so far
    with open("captured_api.json", "w", encoding="utf-8") as f:
        json.dump(captured_api_data, f, ensure_ascii=False, indent=2)

    # Let's keep browser open for a few seconds
    page.wait_for_timeout(3000)
    browser.close()
    print("Done initial exploration.")
