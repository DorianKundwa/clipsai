"""
Source analysis used to make the edit decisions automatic.

Two measurements the pipeline needs but ffmpeg will not hand over directly:

``detect_crop_window``
    Finds the picture inside a letterboxed or pillarboxed source (a 4:5 master
    with baked-in padding, a screen recording with a dead band, a reel with the
    app's own caption strip). ``cropdetect`` reports the non-black rectangle;
    the fractions are what :class:`clipsai.render.CropWindow` expects.

``audio_envelope`` / ``energy_peaks``
    Decodes a mono envelope once and reads it in Python. Punch-ins land on the
    loudest beat of a sentence instead of on a fixed 2.5s metronome, and clip
    candidates can be ranked by how much actually happens in them.

Example
-------
>>> from clipsai.analysis import energy_peaks
>>> peaks = energy_peaks("clip.mp4", count=4)  # doctest: +SKIP
"""

# standard library imports
from __future__ import annotations

import json
import re
import subprocess
from array import array

# local package imports
from clipsai.render import CropWindow

SUCCESS = 0

#: cropdetect can report negative offsets (odd widths) — accept a sign.
_CROP_RE = re.compile(r"crop=(-?\d+):(-?\d+):(-?\d+):(-?\d+)")
_EDGE_TOLERANCE = 0.004


def _probe_size(video_file_path: str) -> "tuple[int, int]":
    command = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height",
        "-of",
        "json",
        video_file_path,
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != SUCCESS:
        raise ValueError(
            "Could not probe '{}': {}".format(
                video_file_path, (result.stderr or "").strip()[:300]
            )
        )
    try:
        stream = json.loads(result.stdout)["streams"][0]
        return int(stream["width"]), int(stream["height"])
    except (ValueError, KeyError, IndexError) as exc:
        raise ValueError("Unexpected ffprobe output for '{}'.".format(video_file_path)) from exc


def detect_crop_window(
    video_file_path: str,
    *,
    sample_seconds: float = 12.0,
    limit: int = 24,
    min_picture_ratio: float = 0.35,
) -> "CropWindow | None":
    """The crop that removes letterbox/pillarbox bands, or ``None``.

    ``limit`` is the luma threshold cropdetect uses; the default of 24 keeps
    dark-but-real picture while still treating true black as a band.

    cropdetect reports one rectangle per analysed frame. This keeps the
    *largest* one: a scene that fills the frame, or a dark shot that reads as a
    band, must never make the tool cut real picture out of the clip. Only a
    rectangle that is both smaller than the frame and still most of the frame
    (``min_picture_ratio``) is treated as a band.
    """
    width, height = _probe_size(video_file_path)
    command = [
        "ffmpeg",
        "-hide_banner",
        "-nostats",
        "-t",
        "{:.2f}".format(max(1.0, float(sample_seconds))),
        "-i",
        video_file_path,
        "-vf",
        "cropdetect=limit={}:round=2:reset=0".format(int(limit)),
        "-f",
        "null",
        "-",
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    matches = _CROP_RE.findall((result.stderr or "") + (result.stdout or ""))
    if result.returncode != SUCCESS or not matches:
        return None

    best = None
    for raw_w, raw_h, raw_x, raw_y in matches:
        crop_w, crop_h, crop_x, crop_y = (
            int(raw_w),
            int(raw_h),
            int(raw_x),
            int(raw_y),
        )
        if crop_w <= 0 or crop_h <= 0:
            continue
        # cropdetect occasionally overshoots by a pixel on odd dimensions
        crop_x = max(0, min(crop_x, width - 2))
        crop_y = max(0, min(crop_y, height - 2))
        crop_w = min(crop_w, width - crop_x)
        crop_h = min(crop_h, height - crop_y)
        if crop_w < 16 or crop_h < 16:
            continue
        if best is None or crop_w * crop_h > best[0] * best[1]:
            best = (crop_w, crop_h, crop_x, crop_y)
    if best is None:
        return None

    crop_w, crop_h, crop_x, crop_y = best
    if crop_w * crop_h < float(min_picture_ratio) * width * height:
        return None
    if crop_w >= width - 2 and crop_h >= height - 2:
        return None

    top = crop_y / float(height)
    left = crop_x / float(width)
    bottom = (height - crop_y - crop_h) / float(height)
    right = (width - crop_x - crop_w) / float(width)
    window = CropWindow(
        top=0.0 if top < _EDGE_TOLERANCE else round(top, 4),
        bottom=0.0 if bottom < _EDGE_TOLERANCE else round(bottom, 4),
        left=0.0 if left < _EDGE_TOLERANCE else round(left, 4),
        right=0.0 if right < _EDGE_TOLERANCE else round(right, 4),
    )
    if not any((window.top, window.bottom, window.left, window.right)):
        return None
    try:
        return window.validate()
    except Exception:  # noqa: BLE001 - an unusable window means "no bands"
        return None


def audio_envelope(
    video_file_path: str,
    *,
    rate: int = 8000,
    window: float = 0.05,
    start: "float | None" = None,
    duration: "float | None" = None,
) -> "tuple[list[float], float]":
    """Decode mono PCM and return ``(rms_per_window, seconds_per_window)``.

    RMS is normalised to 0..1 so callers do not have to care about bit depth.
    """
    window = max(0.01, float(window))
    samples_per_window = max(1, int(round(rate * window)))
    command = ["ffmpeg", "-v", "error"]
    if start is not None:
        command += ["-ss", "{:.3f}".format(max(0.0, float(start)))]
    command += ["-i", video_file_path]
    if duration is not None:
        command += ["-t", "{:.3f}".format(max(0.01, float(duration)))]
    command += ["-vn", "-f", "s16le", "-ac", "1", "-ar", str(int(rate)), "-"]

    result = subprocess.run(command, capture_output=True)
    if result.returncode != SUCCESS:
        raise ValueError(
            "Could not decode audio from '{}': {}".format(
                video_file_path, (result.stderr or b"").decode("utf-8", "ignore")[:300]
            )
        )
    raw = result.stdout or b""
    if len(raw) % 2:
        raw = raw[:-1]
    if not raw:
        return [], window

    samples = array("h")
    samples.frombytes(raw)
    peak = 32768.0
    envelope = []
    for offset in range(0, len(samples), samples_per_window):
        chunk = samples[offset : offset + samples_per_window]
        if not chunk:
            continue
        total = 0
        for value in chunk:
            total += value * value
        envelope.append(min(1.0, (total / float(len(chunk))) ** 0.5 / peak))
    return envelope, window


def mean_energy(
    video_file_path: str,
    *,
    start: "float | None" = None,
    duration: "float | None" = None,
) -> float:
    """Average RMS (0..1) over a window of a file; 0.0 when there is no audio."""
    try:
        envelope, _window = audio_envelope(
            video_file_path, start=start, duration=duration
        )
    except ValueError:
        return 0.0
    if not envelope:
        return 0.0
    return sum(envelope) / float(len(envelope))


def energy_peaks(
    video_file_path: str,
    *,
    count: int = 6,
    min_gap: float = 1.5,
    start_after: float = 0.6,
    min_seconds_before_end: float = 0.8,
    relative: float = 1.2,
    start: "float | None" = None,
    duration: "float | None" = None,
) -> "list[float]":
    """Times (seconds, clip-relative) of the loudest moments in a clip.

    A peak has to beat ``relative`` times the mean energy and the previous peak
    has to be at least ``min_gap`` away, which keeps a single sustained word from
    firing five punch-ins.
    """
    if count <= 0:
        return []
    try:
        envelope, window = audio_envelope(
            video_file_path, start=start, duration=duration
        )
    except ValueError:
        return []
    if len(envelope) < 3:
        return []

    total_seconds = len(envelope) * window
    mean = sum(envelope) / float(len(envelope))
    floor = max(mean * float(relative), 0.02)

    candidates = []
    for index in range(1, len(envelope) - 1):
        value = envelope[index]
        if value < floor:
            continue
        if value < envelope[index - 1] or value < envelope[index + 1]:
            continue
        moment = index * window
        if moment < start_after:
            continue
        if total_seconds - moment < min_seconds_before_end:
            continue
        candidates.append((value, moment))

    candidates.sort(key=lambda item: item[0], reverse=True)
    chosen: "list[float]" = []
    for _value, moment in candidates:
        if any(abs(moment - kept) < min_gap for kept in chosen):
            continue
        chosen.append(moment)
        if len(chosen) >= int(count):
            break
    chosen.sort()
    return [round(moment, 2) for moment in chosen]


def rank_by_energy(source_path: str, clips, *, pad: float = 0.0) -> "list[tuple]":
    """Order ``clips`` by mean loudness in their range, loudest first.

    Decodes the source once and slices the envelope per clip, so ranking twenty
    candidates does not mean twenty ffmpeg runs. Ties keep their original order.
    """
    if not clips:
        return []
    try:
        envelope, window = audio_envelope(source_path, window=0.1)
    except ValueError:
        return [(index, clip) for index, clip in enumerate(clips)]

    scored = []
    for index, clip in enumerate(clips):
        start = max(0.0, float(getattr(clip, "start_time", 0.0)))
        end = max(start, float(getattr(clip, "end_time", 0.0)))
        first = int(start / window)
        last = max(first + 1, int(end / window))
        slice_ = envelope[first:last]
        energy = (sum(slice_) / float(len(slice_))) if slice_ else 0.0
        scored.append((index, clip, energy))
    scored.sort(key=lambda item: item[2], reverse=True)
    return [(item[0], item[1], round(item[2], 4)) for item in scored]


def waveform(
    video_file_path: str,
    *,
    bins: int = 600,
    rate: int = 4000,
    window: float = 0.05,
) -> dict:
    """Peaks for drawing a waveform: ``{"peaks", "duration", "step"}``.

    Every bin carries the loudest RMS inside it, normalised so the loudest bin
    is 1.0. A clip without audio returns empty peaks instead of raising, which is
    what a preview canvas needs.
    """
    bins = max(16, min(4000, int(bins or 600)))
    try:
        envelope, window = audio_envelope(video_file_path, rate=rate, window=window)
    except ValueError:
        return {"peaks": [], "duration": 0.0, "step": 0.0}
    if not envelope:
        return {"peaks": [], "duration": 0.0, "step": 0.0}

    chunk = max(1, len(envelope) // bins)
    peaks = []
    for offset in range(0, len(envelope), chunk):
        block = envelope[offset : offset + chunk]
        if block:
            peaks.append(max(block))
    loudest = max(peaks) or 1.0
    return {
        "peaks": [round(min(1.0, value / loudest), 4) for value in peaks],
        "duration": round(len(envelope) * window, 3),
        "step": round(window * chunk, 3),
    }
