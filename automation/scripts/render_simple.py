"""Cut vertical clips from a landscape source: center crop (or "layout": "blurfit") to 1080x1920, hook text, loudness-normalized audio, cover.

Usage (from the repo root): python automation/scripts/render_simple.py <campaign slug> [clip.mp4 ...]
Name clips to render only those; a posted clip should not be rendered again.
Reads automation/campaigns/<slug>/clips.json:
    [{"src": "src/x.mp4", "start": 37.5, "end": 59.0, "hook": "Top text", "out": "clip_01.mp4"}]
A clip can override "layout" and add "captions": [[start, end, "text"], ...] in source seconds.
A blurfit clip can add "crop": "w:h:x:y" to trim the source frame first, and "hook_y" (default 0.20) to keep the hook off a face.
"logo" in campaign.json (blurfit only) puts that image under the frame, for briefs that ask for a watermark;
"logo_w" and "logo_xy" (ffmpeg overlay x:y) change its width and place, such as a corner.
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


def text_file(text: str) -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return Path(fh.name).as_posix().replace(":", r"\:")


def render(slug: str, only: list[str]) -> None:
    cfg, _, out = campaign(slug)
    folder = AUTO / "campaigns" / slug
    out.mkdir(parents=True, exist_ok=True)
    for clip in json.loads((folder / "clips.json").read_text(encoding="utf-8")):
        if only and clip["out"] not in only:
            continue
        dst = out / clip["out"]
        blurfit = clip.get("layout", cfg.get("layout")) == "blurfit"
        text = f"drawtext=fontfile={FONT}:textfile='{text_file(clip['hook'])}':fontsize=84:fontcolor=white:borderw=6:bordercolor=black:x=(w-text_w)/2:"
        if blurfit:
            # whole 16:9 frame over a blurred fill, so title cards and lower thirds stay readable
            crop = f"crop={clip['crop']}," if clip.get("crop") else ""
            vf = (crop + "split[a][b];[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=24:2,"
                  "eq=brightness=-0.12[bg];[b]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1," + text + f"y=h*{clip.get('hook_y', 0.20)}")
        else:
            vf = "crop=ih*9/16:ih,scale=1080:1920,setsar=1," + text + "y=h*0.16:enable='lt(t,3.5)'"
        for a, b, line in clip.get("captions", []):
            vf += (f",drawtext=fontfile={FONT}:textfile='{text_file(line)}':fontsize=76:fontcolor=yellow:borderw=6:bordercolor=black:"
                   f"x=(w-text_w)/2:y=h*0.70:enable='between(t,{a - clip['start']:.2f},{b - clip['start'] - 0.01:.2f})'")
        if blurfit and cfg.get("logo"):
            vf = f"movie={(folder / cfg['logo']).relative_to(ROOT).as_posix()},scale={cfg.get('logo_w', 460)}:-1[logo];{vf}[clip];[clip][logo]overlay={cfg.get('logo_xy', '(W-w)/2:H*0.74')}"
        audio = ["-an"] if cfg.get("audio") == "silent" else ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", str(clip["start"]), "-to", str(clip["end"]), "-i", str(folder / clip["src"]),
             "-filter_complex" if blurfit else "-vf", vf, "-r", "30", "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
             *audio, "-movflags", "+faststart", str(dst)],
            check=True, cwd=ROOT,
        )
        mid = (clip["end"] - clip["start"]) / 2
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(mid), "-i", str(dst), "-frames:v", "1", "-q:v", "2",
                        str(dst.with_name(dst.stem + "_cover.jpg"))], check=True)
        print("wrote", dst)


if __name__ == "__main__":
    render(sys.argv[1], sys.argv[2:])
