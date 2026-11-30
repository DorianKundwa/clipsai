"""
Shot-list montage: several moments of one source cut into a single clip.

Some campaign cuts are not one continuous take. A 40-second montage of three
beats (setup, proof, payoff) is what the Andre campaign actually shipped, and it
was assembled by hand. This module takes a shot list and produces that cut with
short crossfades, ready for the master stage.

Shot lists are plain and editable::

    # start,end,label
    0.0,3.2,hook
    12.4,18.0,photo panel
    31.0,38.5,payoff

or JSON ``[{"start": 0.0, "end": 3.2, "label": "hook"}, ...]``.

Example
-------
>>> from clipsai.montage import parse_shots
>>> len(parse_shots("0,2,open\\n5,8,payoff"))
2
"""

# standard library imports
from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass

SUCCESS = 0
MAX_SHOTS = 40
MIN_SHOT_SECONDS = 0.2


class MontageError(Exception):
    """A shot list or montage render failed."""


@dataclass(frozen=True)
class Shot:
    start: float
    end: float
    label: str = ""

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)


def parse_shots(value) -> "list[Shot]":
    """Parse a shot list from a path, JSON text, list or ``start,end`` lines."""
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        entries = list(value)
    elif isinstance(value, str) and os.path.isfile(value):
        try:
            with open(value, encoding="utf-8-sig") as handle:
                raw = handle.read()
        except OSError as exc:
            raise MontageError("Could not read shot list '{}': {}".format(value, exc))
        stripped = raw.strip()
        if stripped.startswith("["):
            try:
                entries = json.loads(stripped)
            except ValueError as exc:
                raise MontageError("Shot list '{}' is not valid JSON.".format(value)) from exc
        else:
            entries = []
            for line in raw.splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    entries.append(line)
    else:
        entries = [
            line.strip()
            for line in str(value).splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]

    shots = []
    for entry in entries:
        if isinstance(entry, Shot):
            if entry.duration < MIN_SHOT_SECONDS:
                raise MontageError(
                    "Shot {:.2f}-{:.2f}s is shorter than {:.1f}s.".format(
                        entry.start, entry.end, MIN_SHOT_SECONDS
                    )
                )
            shots.append(entry)
            continue
        if isinstance(entry, dict):
            start, end = entry.get("start"), entry.get("end")
            label = str(entry.get("label") or "")
        else:
            parts = [part.strip() for part in str(entry).split(",")]
            if len(parts) < 2:
                raise MontageError(
                    "Each shot needs 'start,end' (got {!r}).".format(entry)
                )
            start, end = parts[0], parts[1]
            label = parts[2] if len(parts) > 2 else ""
        try:
            shot = Shot(float(start), float(end), label)
        except (TypeError, ValueError) as exc:
            raise MontageError("Shot times must be numbers (got {!r}).".format(entry)) from exc
        if shot.duration < MIN_SHOT_SECONDS:
            raise MontageError(
                "Shot {:.2f}-{:.2f}s is shorter than {:.1f}s.".format(
                    shot.start, shot.end, MIN_SHOT_SECONDS
                )
            )
        shots.append(shot)
    if len(shots) > MAX_SHOTS:
        raise MontageError("A montage is limited to {} shots.".format(MAX_SHOTS))
    return shots


def _probe(path: str) -> dict:
    command = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type,width,height:format=duration",
        "-of",
        "json",
        path,
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != SUCCESS:
        raise MontageError(
            "Could not probe '{}': {}".format(path, (result.stderr or "").strip()[:300])
        )
    try:
        payload = json.loads(result.stdout)
    except ValueError as exc:
        raise MontageError("Unexpected ffprobe output for '{}'.".format(path)) from exc
    streams = payload.get("streams") or []
    return {
        "duration": float(payload.get("format", {}).get("duration") or 0.0),
        "has_audio": any(stream.get("codec_type") == "audio" for stream in streams),
    }


def build_montage_filter(
    shots: "list[Shot]",
    *,
    fps: float = 30.0,
    width: int = 1080,
    height: int = 1920,
    crossfade: float = 0.3,
    has_audio: bool = True,
) -> "tuple[str, float]":
    """Return ``(filter_complex, total_seconds)`` for the shot list."""
    if not shots:
        raise MontageError("A montage needs at least one shot.")
    crossfade = max(0.0, float(crossfade))
    if len(shots) == 1:
        crossfade = 0.0
    shortest = min(shot.duration for shot in shots)
    if crossfade >= shortest:
        crossfade = max(0.0, shortest * 0.5)

    segments = []
    for index, shot in enumerate(shots):
        segments.append(
            "[0:v]trim=start={:.3f}:end={:.3f},setpts=PTS-STARTPTS,"
            "fps={:g},scale={}:{}:force_original_aspect_ratio=increase,"
            "crop={}:{},setsar=1,format=yuv420p[v{}]".format(
                shot.start,
                shot.end,
                float(fps),
                int(width),
                int(height),
                int(width),
                int(height),
                index,
            )
        )
        if has_audio:
            segments.append(
                "[0:a]atrim=start={:.3f}:end={:.3f},asetpts=PTS-STARTPTS,"
                "aresample=48000[a{}]".format(shot.start, shot.end, index)
            )

    total = sum(shot.duration for shot in shots)
    video_label = "v0"
    audio_label = "a0" if has_audio else ""

    if crossfade and len(shots) > 1:
        offset = shots[0].duration - crossfade
        for index in range(1, len(shots)):
            next_video = "x{}".format(index)
            segments.append(
                "[{}][v{}]xfade=transition=fade:duration={:.3f}:offset={:.3f}[{}]".format(
                    video_label, index, crossfade, max(0.0, offset), next_video
                )
            )
            video_label = next_video
            if has_audio:
                next_audio = "ax{}".format(index)
                segments.append(
                    "[{}][a{}]acrossfade=d={:.3f}:c1=tri:c2=tri[{}]".format(
                        audio_label, index, crossfade, next_audio
                    )
                )
                audio_label = next_audio
            offset += shots[index].duration - crossfade
        total -= crossfade * (len(shots) - 1)
    elif len(shots) > 1:
        joined = "".join("[v{}]".format(index) for index in range(len(shots)))
        segments.append("{}{}concat=n={}:v=1:a=0[v]".format(joined, "", len(shots)))
        video_label = "v"
        if has_audio:
            joined_audio = "".join("[a{}]".format(index) for index in range(len(shots)))
            segments.append(
                "{}concat=n={}:v=0:a=1[a]".format(joined_audio, len(shots))
            )
            audio_label = "a"
    segments.append("[{}]null[vout]".format(video_label))
    if has_audio:
        segments.append("[{}]anull[aout]".format(audio_label))
    graph = ";".join(segments)
    return graph, max(0.1, total)


def build_montage(
    source_path: str,
    shots,
    output_path: str,
    *,
    fps: float = 30.0,
    width: int = 1080,
    height: int = 1920,
    crossfade: float = 0.3,
    crf: int = 18,
    preset: str = "medium",
) -> dict:
    """Render the shot list into ``output_path``; returns a small report."""
    if not os.path.isfile(source_path):
        raise MontageError("Source '{}' does not exist.".format(source_path))
    parsed = parse_shots(shots)
    if not parsed:
        raise MontageError("The shot list is empty.")
    info = _probe(source_path)
    duration = info["duration"]
    if duration:
        for shot in parsed:
            if shot.end > duration + 0.05:
                raise MontageError(
                    "Shot {:.2f}-{:.2f}s is past the end of the source ({:.2f}s).".format(
                        shot.start, shot.end, duration
                    )
                )
    graph, total = build_montage_filter(
        parsed,
        fps=fps,
        width=width,
        height=height,
        crossfade=crossfade,
        has_audio=info["has_audio"],
    )

    command = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-i",
        source_path,
        "-filter_complex",
        graph,
        "-map",
        "[vout]",
    ]
    if info["has_audio"]:
        command += ["-map", "[aout]", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    command += [
        "-c:v",
        "libx264",
        "-crf",
        str(int(crf)),
        "-preset",
        preset,
        "-t",
        "{:.3f}".format(total),
        "-movflags",
        "+faststart",
        output_path,
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != SUCCESS or not os.path.isfile(output_path):
        raise MontageError(
            "Rendering the montage failed. ffmpeg said:\n{}".format(
                (result.stderr or "").strip()[-1500:]
            )
        )
    return {
        "video": output_path,
        "shots": len(parsed),
        "duration": round(total, 2),
        "crossfade": crossfade,
    }
