import subprocess
import os

candidates = [
    ("speed_cand_store.mp4", 280, 312),
    ("speed_cand_boat.mp4", 585, 615),
    ("speed_cand_shotgun.mp4", 1180, 1210),
    ("speed_cand_truck.mp4", 1485, 1515),
    ("speed_cand_shipyard.mp4", 1780, 1810)
]

out_dir = r"c:\gta clip\output\candidates"
os.makedirs(out_dir, exist_ok=True)

for name, start, end in candidates:
    out_file = os.path.join(out_dir, name)
    if os.path.isfile(out_file) and os.path.getsize(out_file) > 1000000:
        print(f"Already downloaded: {name}")
        continue
    print(f"Downloading {name} ({start}s - {end}s)...")
    cmd = [
        "python", "-m", "yt_dlp", "--cookies", r"c:\gta clip\cookies.txt",
        "--download-sections", f"*{start}-{end}",
        "-f", "bestvideo[height<=1080]+bestaudio/b",
        "--merge-output-format", "mp4",
        "-o", out_file,
        "https://www.youtube.com/watch?v=kR8bhkVAgBY"
    ]
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if os.path.isfile(out_file):
        print(f"Downloaded: {name} ({os.path.getsize(out_file)/(1024*1024):.2f} MB)")
    else:
        print(f"Failed to download: {name}")

print("Candidate downloads complete!")
