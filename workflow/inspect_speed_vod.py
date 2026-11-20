import subprocess
import json

def inspect_speed():
    url = "https://www.youtube.com/watch?v=qSyo5d-dVzA"
    cmd = ["python", "-m", "yt_dlp", "--cookies", r"c:\gta clip\cookies.txt", "--dump-json", "--skip-download", url]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        print("Error:", res.stderr[:500])
        return

    data = json.loads(res.stdout)
    print("Title:", data.get("title"))
    print("Duration:", data.get("duration"), "seconds")
    heatmap = data.get("heatmap") or []
    chapters = data.get("chapters") or []
    print("Heatmap count:", len(heatmap))
    print("Chapters count:", len(chapters))

    if chapters:
        print("\nChapters:")
        for ch in chapters:
            print(f"  [{ch.get('start_time')}s -> {ch.get('end_time')}s] {ch.get('title')}")

    if heatmap:
        sorted_h = sorted(heatmap, key=lambda x: x.get("value", 0), reverse=True)
        print("\nTop 15 Heatmap Spikes:")
        for i, item in enumerate(sorted_h[:15]):
            st = item.get("start_time", 0)
            et = item.get("end_time", 0)
            mins = int(st // 60)
            hrs = int(mins // 60)
            rem_m = int(mins % 60)
            secs = int(st % 60)
            print(f"  #{i+1:02d}: {hrs}h {rem_m:02d}m {secs:02d}s ({st:.1f}s - {et:.1f}s) -> val={item.get('value'):.4f}")

if __name__ == "__main__":
    inspect_speed()
