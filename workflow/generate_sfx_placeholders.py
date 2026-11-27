"""
Generate clean starter audio synthesis SFX files using FFmpeg.
Creates:
- assets/sfx/sub_boom.wav: Deeper, punchier 80Hz -> 38Hz sine sweep with soft saturation (tanh) and volume boost.
- assets/sfx/whoosh.wav: Filtered noise sweep for quick transitions.
- assets/sfx/riser.wav: 1.5s pitch riser for building tension.
"""

import os
import shutil
import subprocess
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from workflow.media_utils import FFMPEG_BIN

def generate_sfx(output_dir: str = "") -> None:
    if not output_dir:
        output_dir = os.path.join(_REPO_ROOT, "assets", "sfx")
    os.makedirs(output_dir, exist_ok=True)
    os.makedirs(os.path.join(output_dir, "impacts"), exist_ok=True)
    os.makedirs(os.path.join(output_dir, "whooshes"), exist_ok=True)
    os.makedirs(os.path.join(output_dir, "risers"), exist_ok=True)
    os.makedirs(os.path.join(output_dir, "comedy"), exist_ok=True)
    os.makedirs(os.path.join(output_dir, "transitions"), exist_ok=True)

    # 1. sub_boom.wav: deeper, punchier 80Hz -> 38Hz sine sweep + soft saturation (tanh)
    sub_boom_path = os.path.join(output_dir, "impacts", "sub_boom.wav")
    cmd_sub_boom = [
        FFMPEG_BIN, "-y",
        "-f", "lavfi",
        "-i", "aevalsrc=exprs='tanh(2.6 * sin(2*PI*(38 + 42*exp(-4.5*t))*t) * exp(-2.8*t))':s=48000:d=1.0",
        "-af", "afade=t=in:ss=0:d=0.005,afade=t=out:st=0.45:d=0.55,volume=4dB",
        "-c:a", "pcm_s16le",
        sub_boom_path
    ]
    subprocess.run(cmd_sub_boom, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shutil.copy2(sub_boom_path, os.path.join(output_dir, "sub_boom.wav"))
    print(f"[sfx] Generated punchy sub_boom.wav -> {sub_boom_path}")

    # 2. whoosh.wav: filtered noise sweep
    whoosh_path = os.path.join(output_dir, "whooshes", "whoosh.wav")
    cmd_whoosh = [
        FFMPEG_BIN, "-y",
        "-f", "lavfi",
        "-i", "anoisesrc=d=0.6:c=white:r=48000",
        "-af", "bandpass=f=900:width_type=h:w=700,afade=t=in:ss=0:d=0.25,afade=t=out:st=0.25:d=0.35,volume=2dB",
        "-c:a", "pcm_s16le",
        whoosh_path
    ]
    subprocess.run(cmd_whoosh, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shutil.copy2(whoosh_path, os.path.join(output_dir, "whoosh.wav"))
    print(f"[sfx] Generated whoosh.wav -> {whoosh_path}")

    # 3. riser.wav: 1.5s pitch riser
    riser_path = os.path.join(output_dir, "risers", "riser.wav")
    cmd_riser = [
        FFMPEG_BIN, "-y",
        "-f", "lavfi",
        "-i", "aevalsrc=exprs='0.7*sin(2*PI*(140 + 760*(t/1.5)*(t/1.5))*t)':s=48000:d=1.5",
        "-af", "afade=t=in:ss=0:d=0.08,afade=t=out:st=1.42:d=0.08",
        "-c:a", "pcm_s16le",
        riser_path
    ]
    subprocess.run(cmd_riser, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shutil.copy2(riser_path, os.path.join(output_dir, "riser.wav"))
    print(f"[sfx] Generated riser.wav -> {riser_path}")

if __name__ == "__main__":
    generate_sfx()
