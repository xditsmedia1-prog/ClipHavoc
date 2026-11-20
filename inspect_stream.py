import json

try:
    with open('stream3_meta.json', 'r', encoding='utf-16') as f:
        data = json.load(f)
except Exception:
    with open('stream3_meta.json', 'r', encoding='utf-8', errors='ignore') as f:
        data = json.load(f)

title = data.get('title', '').encode('ascii', 'replace').decode('ascii')
print(f"Title: {title}")
print(f"Is Live: {data.get('is_live')}")
print(f"Live Status: {data.get('live_status')}")
print(f"Duration: {data.get('duration')} seconds")
print(f"Uploader: {data.get('uploader')}")
print(f"Channel: {data.get('channel')}")

formats = data.get('formats', [])
print(f"Total formats: {len(formats)}")
# check available video heights / protocols
available = []
for fmt in formats[-15:]:
    available.append({
        'format_id': fmt.get('format_id'),
        'ext': fmt.get('ext'),
        'resolution': fmt.get('resolution'),
        'fps': fmt.get('fps'),
        'vcodec': fmt.get('vcodec'),
        'acodec': fmt.get('acodec'),
        'protocol': fmt.get('protocol')
    })
print("Sample formats:", json.dumps(available, indent=2))
