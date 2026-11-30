"""
Transcript review: glossary, filler removal and a lyrics guard.

Captions are only as good as the transcript they come from. Three cheap fixes
catch most of what goes wrong on a real campaign:

* **Glossary** — names, brands and slang the model spells phonetically. A
  ``wrong => right`` list (or JSON) rewrites them before the ASS is written.
* **Fillers** — ``um``/``uh``/``erm`` are noise on screen; dropping them pulls
  the remaining words together.
* **Lyrics guard** — if a cue contains words that are not in the transcript for
  that time range, it was invented (a misheard lyric, a hallucinated line).
  Flagging those cues stops the campaign's worst failure mode: on-screen text
  that was never said.

Example
-------
>>> from clipsai.captions.review import parse_glossary
>>> parse_glossary("8lanco => Blanco\\nAdrock => Ad-Rock")
{'8lanco': 'Blanco', 'adrock': 'Ad-Rock'}
"""

# standard library imports
from __future__ import annotations

import json
import os
import re

FILLER_WORDS = ("um", "uh", "erm", "hmm", "mmm", "ah", "eh")

_WORD_RE = re.compile(r"[a-z0-9']+")
_SEPARATORS = ("=>", "->", "=")


class ReviewError(Exception):
    """A glossary could not be read."""


def parse_glossary(value) -> "dict[str, str]":
    """Parse ``wrong => right`` lines or a JSON object into a lookup."""
    if not value:
        return {}
    if isinstance(value, dict):
        return {
            str(key).strip().lower(): str(replacement).strip()
            for key, replacement in value.items()
            if str(key).strip() and str(replacement).strip()
        }
    mapping = {}
    for raw_line in str(value).splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        for separator in _SEPARATORS:
            if separator in line:
                wrong, _, right = line.partition(separator)
                if wrong.strip() and right.strip():
                    mapping[wrong.strip().lower()] = right.strip()
                break
    return mapping


def load_glossary(path: "str | os.PathLike | None") -> "dict[str, str]":
    """Read a glossary from a JSON or ``wrong => right`` text file."""
    if not path or str(path).strip() in ("", "off", "none"):
        return {}
    path = str(path)
    if not os.path.isfile(path):
        raise ReviewError("Glossary '{}' does not exist.".format(path))
    try:
        with open(path, encoding="utf-8-sig") as handle:
            raw = handle.read()
    except OSError as exc:
        raise ReviewError("Could not read glossary '{}': {}".format(path, exc))

    if path.lower().endswith(".json"):
        try:
            return parse_glossary(json.loads(raw or "{}"))
        except ValueError as exc:
            raise ReviewError("Glossary '{}' is not valid JSON.".format(path)) from exc
    return parse_glossary(raw)


def _normalise(word: str) -> str:
    return " ".join(_WORD_RE.findall(str(word).lower()))


def apply_glossary(cues, mapping: "dict[str, str]") -> int:
    """Rewrite cue words in place; returns the number of words changed.

    Multi-word entries are matched across consecutive words, so a phrase like
    ``"mac miller" => "Mac Miller"`` keeps its capitalisation even when the
    transcript split it.
    """
    if not mapping:
        return 0
    phrases = sorted(
        (key.split(), value) for key, value in mapping.items() if " " in key
    )
    single = {key: value for key, value in mapping.items() if " " not in key}
    changed = 0

    for cue in cues:
        words = list(getattr(cue, "words", []) or [])
        if not words:
            continue
        index = 0
        while index < len(words):
            matched = False
            for tokens, replacement in phrases:
                span = len(tokens)
                if index + span > len(words):
                    continue
                window = [_normalise(word.text) for word in words[index : index + span]]
                if window == tokens:
                    words[index].text = replacement
                    for offset in range(1, span):
                        words[index + offset].text = ""
                    changed += span
                    index += span
                    matched = True
                    break
            if matched:
                continue
            key = _normalise(words[index].text)
            if key in single:
                words[index].text = single[key]
                changed += 1
            index += 1
        cue.words = [word for word in words if str(word.text or "").strip()]
    return changed


def drop_fillers(cues, fillers=FILLER_WORDS) -> int:
    """Remove filler words from cues; returns how many were dropped."""
    drop = {str(word).lower() for word in fillers or ()}
    if not drop:
        return 0
    removed = 0
    for cue in cues:
        kept = []
        for word in getattr(cue, "words", []) or []:
            if _normalise(word.text) in drop:
                removed += 1
                continue
            kept.append(word)
        cue.words = kept
    return removed


def _grounded_tokens(transcription, start_time: float, end_time: float) -> "set[str]":
    try:
        infos = transcription.get_word_info(start_time, end_time)
    except Exception:  # noqa: BLE001 - a missing transcript means "cannot check"
        return set()
    return {
        _normalise(info.get("word", ""))
        for info in infos or ()
        if _normalise(info.get("word", ""))
    }


def find_ungrounded_cues(
    cues,
    transcription,
    start_time: float,
    end_time: float,
    *,
    threshold: float = 0.6,
) -> "list[dict]":
    """Cues whose words are mostly absent from the transcript window.

    Ignored when the transcript window is empty (a translated or hand-written
    caption set legitimately differs from the source words).
    """
    grounded = _grounded_tokens(transcription, start_time, end_time)
    if not grounded:
        return []
    flagged = []
    for index, cue in enumerate(cues):
        words = [_normalise(word.text) for word in getattr(cue, "words", []) or []]
        words = [word for word in words if word]
        if not words:
            continue
        hits = sum(1 for word in words if word in grounded)
        if hits / float(len(words)) >= float(threshold):
            continue
        flagged.append(
            {
                "index": index,
                "start": round(cue.start, 2),
                "end": round(cue.end, 2),
                "text": cue.text,
                "matched": hits,
                "words": len(words),
            }
        )
    return flagged


def review_report(
    cues,
    transcription=None,
    start_time: float = 0.0,
    end_time: "float | None" = None,
    *,
    glossary_entries: int = 0,
    fillers_dropped: int = 0,
) -> dict:
    """A small review summary written next to every caption render."""
    cues = list(cues or ())
    flagged = []
    if transcription is not None and end_time is not None:
        flagged = find_ungrounded_cues(cues, transcription, start_time, end_time)
    words = sum(len(getattr(cue, "words", []) or []) for cue in cues)
    return {
        "cues": len(cues),
        "words": words,
        "flagged": flagged,
        "glossary_entries": int(glossary_entries),
        "fillers_dropped": int(fillers_dropped),
        "ok": not flagged,
    }
