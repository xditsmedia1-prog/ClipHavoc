import subprocess
import os

timestamps = [60, 300, 600, 900, 1200, 1500, 1800]
out_dir = r"c:\gta clip\output\candidates"

for t in timestamps:
    slice_file = os.path.join(out_dir, f"speed_probe_{t}.mp4")
    frame_file = os.path.join(out_dir, f"speed_probe_{t}.jpg")
    cmd_dl = [
        "python", "-m", "yt_dlp", "--cookies", r"c:\gta clip\cookies.txt",
        "--download-sections", f"*{t}-{t+4}",
        "-f", "bestvideo[height<=1080]+bestaudio/b",
        "--merge-output-format", "mp4",
        "-o", slice_file,
        "https://www.youtube.com/watch?v=kR8bhkVAgBY"
    ]
    subprocess.run(cmd_dl, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if os.path.isfile(slice_file):
        cmd_f = [
            "ffmpeg", "-y", "-ss", "1", "-i", slice_file,
            "-vframes", "1", "-q:v", "2", frame_file
        ]
        subprocess.run(cmd_f, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(f"Extracted frame at {t}s -> {frame_file}")

print("Probing complete!")
