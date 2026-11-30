"""
Music beds with ducking.

A music bed is what makes a clip feel finished, but a flat mix buries the voice.
This module builds an ffmpeg audio chain that loops the track under the clip,
pulls it down whenever the speaker is talking (sidechain compression) and then
normalises the mix to the delivery target.

The chain is also used by :func:`clipsai.render.finish_clip`, so a bed can be
added in the same single pass as the picture layers.

Example
-------
>>> from clipsai.audio_bed import music_chain
>>> graph, label = music_chain(1, 12.0, gain_db=-20, has_voice=True)
>>> label
'aout'
"""

# standard library imports
from __future__ import annotations

import os
import subprocess

SUCCESS = 0


class MusicError(Exception):
    """A music bed could not be mixed."""


def music_chain(
    music_index: int,
    duration: float,
    *,
    gain_db: float = -20.0,
    duck: bool = True,
    has_voice: bool = True,
    loudness: "float | None" = None,
    true_peak: float = -1.5,
) -> "tuple[str, str]":
    """Filter fragment mixing input ``music_index`` under the voice.

    Returns ``(graph, label)``. The graph assumes the voice is ``[0:a]`` and
    always ends at ``[aout]``; ``loudness`` adds the final normalisation.
    """
    duration = max(0.1, float(duration))
    gain = float(gain_db)
    fade = min(1.5, max(0.2, duration * 0.1))
    parts = [
        "[{idx}:a]volume={gain:g}dB,atrim=0:{dur:.3f},"
        "afade=t=in:st=0:d={fade:.2f},"
        "afade=t=out:st={out:.3f}:d={fade:.2f}[music]".format(
            idx=int(music_index),
            gain=gain,
            dur=duration,
            fade=fade,
            out=max(0.0, duration - fade),
        )
    ]

    if has_voice:
        if duck:
            parts.append("[0:a]asplit=2[voice][side]")
            parts.append(
                "[music][side]sidechaincompress="
                "threshold=0.02:ratio=6:attack=15:release=350:makeup=1[ducked]"
            )
            parts.append(
                "[voice][ducked]amix=inputs=2:duration=first:"
                "dropout_transition=0:normalize=0[mixed]"
            )
        else:
            parts.append(
                "[0:a][music]amix=inputs=2:duration=first:"
                "dropout_transition=0:normalize=0[mixed]"
            )
        label = "mixed"
    else:
        parts.append("[music]anull[mixed]")
        label = "mixed"

    if loudness is not None:
        parts.append(
            "[{}]loudnorm=I={:g}:TP={:g}:LRA=11[aout]".format(
                label, float(loudness), float(true_peak)
            )
        )
        label = "aout"
    return ";".join(parts), label


def add_music_bed(
    video_file_path: str,
    music_file_path: str,
    output_file_path: str,
    *,
    gain_db: float = -20.0,
    duck: bool = True,
    loudness: "float | None" = -14.0,
    audio_bitrate: str = "192k",
) -> str:
    """Mix a music bed under an existing clip (video is stream-copied)."""
    if not os.path.isfile(video_file_path):
        raise MusicError("Video '{}' does not exist.".format(video_file_path))
    if not os.path.isfile(music_file_path):
        raise MusicError("Music '{}' does not exist.".format(music_file_path))

    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type:format=duration",
            "-of",
            "json",
            video_file_path,
        ],
        capture_output=True,
        text=True,
    )
    import json

    try:
        payload = json.loads(probe.stdout or "{}")
    except ValueError as exc:
        raise MusicError("Could not probe '{}'.".format(video_file_path)) from exc
    duration = float(payload.get("format", {}).get("duration") or 0.0)
    has_voice = any(
        stream.get("codec_type") == "audio" for stream in payload.get("streams") or []
    )

    graph, label = music_chain(
        1, duration or 60.0, gain_db=gain_db, duck=duck, has_voice=has_voice,
        loudness=loudness,
    )
    command = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-i",
        video_file_path,
        "-stream_loop",
        "-1",
        "-i",
        music_file_path,
        "-filter_complex",
        graph,
        "-map",
        "0:v",
        "-map",
        "[{}]".format(label),
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-b:a",
        audio_bitrate,
        "-ar",
        "48000",
        "-shortest",
        "-movflags",
        "+faststart",
        output_file_path,
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != SUCCESS or not os.path.isfile(output_file_path):
        raise MusicError(
            "Mixing the music bed failed. ffmpeg said:\n{}".format(
                (result.stderr or "").strip()[-1200:]
            )
        )
    return output_file_path
