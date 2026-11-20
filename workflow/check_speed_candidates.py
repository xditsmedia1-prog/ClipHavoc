import subprocess
import json

def check_video(vid, label):
    url = f"https://www.youtube.com/watch?v={vid}"
    cmd = ["python", "-m", "yt_dlp", "--cookies", r"c:\gta clip\cookies.txt", "--dump-json", "--skip-download", url]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        print(f"[{label}] Error:", res.stderr[:300])
        return

    data = json.loads(res.stdout)
    title = data.get("title")
    dur = data.get("duration")
    views = data.get("view_count")
    heatmap = data.get("heatmap") or []
    print(f"\n=== [{label}] ===")
    print(f"Title: {title}")
    print(f"Duration: {dur}s ({dur//60} mins)")
    print(f"Views: {views}")
    print(f"Heatmap items: {len(heatmap)}")
    if heatmap:
        sorted_h = sorted(heatmap, key=lambda x: x.get("value", 0), reverse=True)
        for i, item in enumerate(sorted_h[:10]):
            st = item.get("start_time", 0)
            et = item.get("end_time", 0)
            mins = int(st // 60)
            secs = int(st % 60)
            val = item.get("value", 0)
            print(f"  #{i+1:02d}: {mins:02d}m {secs:02d}s ({st:.1f}s - {et:.1f}s) -> val={val:.4f}")

if __name__ == "__main__":
    check_video("qSyo5d-dVzA", "Speed Official 24h Stream")
    check_video("kR8bhkVAgBY", "Speed Best GTA 6 35m Highlights")
