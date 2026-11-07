import requests
from bs4 import BeautifulSoup
import json
import sys

headers = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
}

response = requests.get('https://iranoiljob.com/', headers=headers, timeout=15)
response.encoding = 'utf-8'

soup = BeautifulSoup(response.text, 'html.parser')
print(f"Title: {soup.title.string if soup.title else 'No title'}")

# Look for links, job listings, menu items, etc.
links = soup.find_all('a', href=True)
print(f"Total links: {len(links)}")

job_links = []
for a in links:
    href = a['href']
    text = a.get_text(strip=True)
    if 'job' in href.lower() or 'estekhdam' in href.lower() or 'jobs' in href.lower() or 'opportunity' in href.lower() or 'آگهی' in text or 'فرصت' in text:
        job_links.append((text, href))

print(f"Candidate links: {len(job_links)}")
for text, href in job_links[:25]:
    print(f"- {text} -> {href}")

# Check sections or containers
print("\nSample headings:")
for h in soup.find_all(['h1', 'h2', 'h3'])[:15]:
    print(f"{h.name}: {h.get_text(strip=True)}")
