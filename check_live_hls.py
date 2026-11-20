import subprocess
import json

# Let's inspect the live m3u8 url from yt-dlp
res = subprocess.run([
    'python', '-m', 'yt_dlp',
    '--get-url',
    '-f', '234',
    'https://www.youtube.com/live/qSyo5d-dVzA?si=mi32HMof-fDAyhRT'
], capture_output=True, text=True)

url = res.stdout.strip()
print("Audio URL length:", len(url))
print("Audio URL prefix:", url[:150])

# Also check video URL
res_v = subprocess.run([
    'python', '-m', 'yt_dlp',
    '--get-url',
    '-f', '311',
    'https://www.youtube.com/live/qSyo5d-dVzA?si=mi32HMof-fDAyhRT'
], capture_output=True, text=True)
url_v = res_v.stdout.strip()
print("Video URL length:", len(url_v))
print("Video URL prefix:", url_v[:150])
