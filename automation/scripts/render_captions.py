"""Vertical clips that fill the screen, with word-by-word captions (the style Dorian saw on 2026-12-26).

Usage (repo root, .venv python): automation/scripts/render_captions.py <campaign slug> <clip.mp4> ...
Reads campaigns/<slug>/clips.json entries:
    {"src": "src/x.mp4", "start": 37.5, "end": 59.0, "hook": "Line one\nLine two", "out": "clip.mp4"}
Optional: "boxes": [[w, h, x, y, out_h], ...] stacks fixed source crops (facecam over gameplay) instead of face
tracking; "fallback": 0.5 horizontal centre when no face is found; "fix": {"heard": "correct"};
"lyrics": [[from, to, "line"], ...] in source seconds instead of transcription; "captions": false;
"wm": "src/logo.png", "wm_w", "wm_y"; "cap_y", "hook_y".

shortcut: faces come from a Haar cascade, so profiles are missed; check the _sheet.jpg before posting.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from common import AUTO, ROOT, campaign

FONTS = ROOT / "clipsai" / "fonts"


def run(cwd, *args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True, cwd=cwd)


def scan(src, a, b):
    """Shot cuts and face centres (0..1 of width) between a and b seconds."""
    import cv2
    import numpy as np
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    video = cv2.VideoCapture(str(src))
    fps = video.get(cv2.CAP_PROP_FPS)
    i = int(a * fps)
    video.set(cv2.CAP_PROP_POS_FRAMES, i)
    cuts, faces, prev = [a], [], None
    while i < b * fps:
        ok, frame = video.read()
        if not ok:
            break
        gray = cv2.cvtColor(cv2.resize(frame, (640, 360)), cv2.COLOR_BGR2GRAY)
        t = i / fps
        if prev is not None and np.mean(cv2.absdiff(gray, prev)) > 22 and t - cuts[-1] > 0.5:
            cuts.append(t)
        if i % 8 == 0:
            faces.append((t, [(x + w / 2) / 640 for x, y, w, h in cascade.detectMultiScale(gray, 1.1, 5, minSize=(28, 28))]))
        prev, i = gray, i + 1
    return cuts + [b], faces


def segments(cuts, faces, fallback, step=3.2):
    """(start, end, x centre, zoom): long shots are split so the framing changes every few seconds."""
    out, n = [], 0
    for start, end in zip(cuts, cuts[1:]):
        xs = sorted(x for t, found in faces if start <= t < end for x in found)
        x = xs[len(xs) // 2] if xs else fallback
        parts = max(1, round((end - start) / step))
        size = (end - start) / parts
        for k in range(parts):
            out.append((start + k * size, start + (k + 1) * size, x, 1.0 if n % 2 == 0 else 0.86))
            n += 1
    return out


def groups(words):
    """Up to 3 words or 16 letters per caption, broken on pauses and sentence ends."""
    out, group = [], []
    for word in words:
        if group and (len(group) == 3 or word[0] - group[-1][1] > 0.35 or group[-1][2][-1] in ".?!"
                      or sum(len(w[2]) for w in group) + len(word[2]) > 16):
            out.append(group)
            group = []
        group.append(word)
    return out + [group] if group else out


def stamp(t):
    return f"0:{int(t // 60):02d}:{t % 60:05.2f}"


def subtitles(words, hook, cap_y, hook_y=230):
    head = ("[Script Info]\nPlayResX: 1080\nPlayResY: 1920\n[V4+ Styles]\n"
            "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,"
            "StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n"
            "Style: C,Anton,104,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,8,2,5,60,60,0,1\n"
            "Style: H,Anton,92,&H00000000,&H00000000,&H00FFFFFF,&H00FFFFFF,0,0,0,0,100,100,0,0,3,18,0,5,60,60,0,1\n"
            "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n")
    hook_text = hook.replace("\n", "\\N")
    events = [f"Dialogue: 1,{stamp(0)},{stamp(3.5)},H,,0,0,0,,{{\\pos(540,{hook_y})}}{hook_text}"]
    grouped = groups(words)
    for i, group in enumerate(grouped):
        nxt = grouped[i + 1][0][0] if i + 1 < len(grouped) else group[-1][1] + 0.4
        for k, word in enumerate(group):
            start = max(word[0], 0)
            end = group[k + 1][0] if k + 1 < len(group) else min(nxt, group[-1][1] + 0.6)
            if end > start:
                text = " ".join("{\\c&H00E5FF&\\fscx112\\fscy112}" + w[2].upper() + "{\\r}" if j == k else w[2].upper()
                                for j, w in enumerate(group))
                events.append(f"Dialogue: 0,{stamp(start)},{stamp(end)},C,,0,0,0,,{{\\pos(540,{cap_y})}}{text}")
    return head + "\n".join(events) + "\n"


def lyric_words(lines, a, b):
    """Spread each given line's words evenly over its time, in clip seconds."""
    out = []
    for start, end, line in lines:
        words = line.split()
        size = (end - start) / max(len(words), 1)
        out += [[start + i * size - a, start + (i + 1) * size - a, w] for i, w in enumerate(words) if a <= start + i * size < b]
    return out


def heard_words(src, a, b, fix, work):
    from faster_whisper import WhisperModel
    run(work, "-ss", a, "-t", b - a, "-i", src, "-vn", "-ac", "1", "-ar", "16000", "a.wav")
    out = []
    for seg in WhisperModel("small", compute_type="int8").transcribe(str(work / "a.wav"), word_timestamps=True)[0]:
        for w in seg.words:
            text = w.word.strip()
            if out and text[:1] in (",", "."):
                out[-1][2] += text
                continue
            for heard, right in fix.items():
                text = text.replace(heard, right)
            if text:
                out.append([w.start, w.end, text])
    return out


def render(slug, clip):
    cfg, _, out = campaign(slug)
    folder = AUTO / "campaigns" / slug
    src = folder / clip["src"]
    a, b = clip["start"], clip["end"]
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "Anton-Regular.ttf").write_bytes((FONTS / "Anton-Regular.ttf").read_bytes())
        x264 = ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
        if clip.get("boxes"):
            boxes = clip["boxes"]
            chains = [f"[s{i}]crop={w}:{h}:{x}:{y},scale=1080:{oh}:force_original_aspect_ratio=increase,crop=1080:{oh}[t{i}]"
                      for i, (w, h, x, y, oh) in enumerate(boxes)]
            graph = (f"[0:v]split={len(boxes)}" + "".join(f"[s{i}]" for i in range(len(boxes))) + ";" + ";".join(chains) + ";"
                     + "".join(f"[t{i}]" for i in range(len(boxes))) + (f"vstack={len(boxes)}," if len(boxes) > 1 else "null,")
                     + "setsar=1,fps=30")
            run(work, "-ss", a, "-t", b - a, "-i", src, "-an", "-filter_complex", graph, *x264, "-crf", "18", "joined.mp4")
            cap_y = boxes[0][4]
        else:
            cuts, faces = scan(src, a, b)
            parts = []
            for n, (start, end, x, zoom) in enumerate(segments(cuts, faces, clip.get("fallback", 0.5))):
                vf = (f"crop='min(iw,ih*{zoom}*9/16)':ih*{zoom}:'max(0,min(iw-ow,iw*{x:.3f}-ow/2))':(ih-oh)*0.3,"
                      "scale=1080:1920,setsar=1,fps=30")
                run(work, "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", src, "-an", "-vf", vf,
                    *x264, "-crf", "18", "-preset", "veryfast", f"p{n:02d}.mp4")
                parts.append(f"p{n:02d}.mp4")
            (work / "list.txt").write_text("".join(f"file '{p}'\n" for p in parts))
            run(work, "-f", "concat", "-safe", "0", "-i", "list.txt", "-c", "copy", "joined.mp4")
            cap_y = 1260
        if clip.get("captions") is False:
            words = []
        elif clip.get("lyrics"):
            words = lyric_words(clip["lyrics"], a, b)
        else:
            words = heard_words(src, a, b, clip.get("fix", {}), work)
        (work / "cap.ass").write_text(
            subtitles(words, clip["hook"], clip.get("cap_y", cap_y), clip.get("hook_y", 230)), encoding="utf-8")
        inputs = ["-i", "joined.mp4", "-ss", a, "-t", b - a, "-i", src]
        graph = "[0:v]null[v0]"
        if clip.get("wm"):
            inputs += ["-i", folder / clip["wm"]]
            graph = f"[2:v]scale={clip.get('wm_w', 620)}:-1[w];[0:v][w]overlay=(W-w)/2:{clip.get('wm_y', 1500)}[v0]"
        audio = (["-an"] if cfg.get("audio") == "silent" else
                 ["-map", "1:a", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"])
        dst = out / clip["out"]
        run(work, *inputs, "-filter_complex", graph + ";[v0]subtitles=cap.ass:fontsdir=.[v]", "-map", "[v]", *audio,
            *x264, "-crf", "20", "-t", b - a, "-movflags", "+faststart", dst)
        run(work, "-ss", "0.5", "-i", dst, "-frames:v", "1", "-q:v", "2", dst.with_name(dst.stem + "_cover.jpg"))
        run(work, "-i", dst, "-vf", f"fps=8/{b - a},scale=216:384,tile=8x1:padding=4:color=white", "-frames:v", "1",
            dst.with_name(dst.stem + "_sheet.jpg"))
    print("wrote", dst)
    print(" ".join(w[2] for w in words))


if __name__ == "__main__":
    entries = json.loads((AUTO / "campaigns" / sys.argv[1] / "clips.json").read_text(encoding="utf-8"))
    for name in sys.argv[2:]:
        render(sys.argv[1], next(c for c in entries if c["out"] == name))
