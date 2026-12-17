"""Cut vertical clips from a landscape source: center crop (or "layout": "blurfit") to 1080x1920, hook text, loudness-normalized audio, cover.

Usage (from the repo root): python automation/scripts/render_simple.py <campaign slug>
Reads automation/campaigns/<slug>/clips.json:
    [{"src": "src/x.mp4", "start": 37.5, "end": 59.0, "hook": "Top text", "out": "clip_01.mp4"}]
`src` is relative to the campaign folder. Writes to the campaign's out_dir, plus <stem>_cover.jpg.
Audio: kept and normalized to -14 LUFS when campaign.json says "original", dropped (-an) for "silent".

shortcut: plain center crop, so off-center action can be cut off; use the clipsai face/motion
crop (clipsai.resize) when a source needs it.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from common import AUTO, ROOT, campaign

FONT = "clipsai/fonts/Anton-Regular.ttf"  # relative: ffmpeg filter paths choke on "C:"


def render(slug: str) -> None:
    cfg, _, out = campaign(slug)
    folder = AUTO / "campaigns" / slug
    out.mkdir(parents=True, exist_ok=True)
    for clip in json.loads((folder / "clips.json").read_text(encoding="utf-8")):
        dst = out / clip["out"]
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as fh:
            fh.write(clip["hook"])
            hook = Path(fh.name).as_posix().replace(":", r"\:")
        text = f"drawtext=fontfile={FONT}:textfile='{hook}':fontsize=84:fontcolor=white:borderw=6:bordercolor=black:x=(w-text_w)/2:"
        if cfg.get("layout") == "blurfit":
            # whole 16:9 frame over a blurred fill, so title cards and lower thirds stay readable
            vf = ("split[a][b];[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=24:2,"
                  "eq=brightness=-0.12[bg];[b]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1," + text + "y=h*0.20")
        else:
            vf = "crop=ih*9/16:ih,scale=1080:1920,setsar=1," + text + "y=h*0.16:enable='lt(t,3.5)'"
        audio = ["-an"] if cfg.get("audio") == "silent" else ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", str(clip["start"]), "-to", str(clip["end"]), "-i", str(folder / clip["src"]),
             "-filter_complex" if cfg.get("layout") == "blurfit" else "-vf", vf, "-r", "30", "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
             *audio, "-movflags", "+faststart", str(dst)],
            check=True, cwd=ROOT,
        )
        mid = (clip["end"] - clip["start"]) / 2
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(mid), "-i", str(dst), "-frames:v", "1", "-q:v", "2",
                        str(dst.with_name(dst.stem + "_cover.jpg"))], check=True)
        print("wrote", dst)


if __name__ == "__main__":
    render(sys.argv[1])
