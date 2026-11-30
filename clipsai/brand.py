"""
Brand kits: one JSON file that locks the look and the compliance rules.

A campaign brief usually says more than "use the yellow card": approved fonts,
a caption style, a handle watermark, required hashtags, banned claims and a
maximum clip length. Repeating that in the UI for every job is how a campaign
drifts off-brand.

``BrandKit.load`` reads a JSON file, ``apply`` fills unset pipeline settings
from it, ``append_hashtags`` completes a caption and ``compliance_report``
returns pass/fail checks the publish stage can enforce.

Example
-------
>>> kit = BrandKit.from_dict({"name": "8lanco", "font": "archivo-black",
...                            "hashtags": ["#8lanco"], "max_seconds": 60})
>>> kit.caption_preset  # doctest: +SKIP
'kinetic'
"""

# standard library imports
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field, replace

HASHTAG_LIMIT = 2200


class BrandError(Exception):
    """A brand kit is missing or malformed."""


def _as_tuple(value) -> "tuple[str, ...]":
    if value is None:
        return ()
    if isinstance(value, str):
        parts = re.split(r"[,\n]+", value)
    else:
        parts = list(value)
    cleaned = []
    seen = set()
    for part in parts:
        text = str(part).strip()
        if not text or text.lower() in seen:
            continue
        seen.add(text.lower())
        cleaned.append(text)
    return tuple(cleaned)


def _hashtags(value) -> "tuple[str, ...]":
    """Normalise hashtags so ``8lanco`` and ``#8lanco`` are the same tag."""
    tags = []
    for tag in _as_tuple(value):
        tag = tag if tag.startswith("#") else "#" + tag.lstrip("#")
        tags.append(tag)
    return _as_tuple(tags)


@dataclass(frozen=True)
class BrandKit:
    """Campaign look and rules."""

    name: str = ""
    handle: str = ""
    font: str = ""
    hook_font: str = ""
    caption_preset: str = ""
    caption_position: str = ""
    hook_style: str = ""
    hook_kicker: str = ""
    grade: str = ""
    watermark: str = ""
    hashtags: "tuple[str, ...]" = field(default_factory=tuple)
    banned_words: "tuple[str, ...]" = field(default_factory=tuple)
    required_phrases: "tuple[str, ...]" = field(default_factory=tuple)
    max_seconds: float = 0.0
    loudness: float = 0.0
    captions_required: bool = False
    safe_zones: bool = True
    brand_lock: bool = False

    @classmethod
    def from_dict(cls, data: dict) -> "BrandKit":
        if not isinstance(data, dict):
            raise BrandError("A brand kit must be a JSON object.")
        return cls(
            name=str(data.get("name") or "").strip(),
            handle=str(data.get("handle") or "").strip(),
            font=str(data.get("font") or "").strip(),
            hook_font=str(data.get("hook_font") or "").strip(),
            caption_preset=str(data.get("caption_preset") or "").strip(),
            caption_position=str(data.get("caption_position") or "").strip(),
            hook_style=str(data.get("hook_style") or "").strip(),
            hook_kicker=str(data.get("hook_kicker") or "").strip(),
            grade=str(data.get("grade") or "").strip(),
            watermark=str(data.get("watermark") or "").strip(),
            hashtags=_hashtags(data.get("hashtags")),
            banned_words=_as_tuple(data.get("banned_words")),
            required_phrases=_as_tuple(data.get("required_phrases")),
            max_seconds=float(data.get("max_seconds") or 0.0),
            loudness=float(data.get("loudness") or 0.0),
            captions_required=bool(data.get("captions_required")),
            safe_zones=bool(data.get("safe_zones", True)),
            brand_lock=bool(data.get("brand_lock")),
        )

    @classmethod
    def load(cls, path: "str | os.PathLike") -> "BrandKit":
        path = str(path or "")
        if not path:
            return cls()
        if not os.path.isfile(path):
            raise BrandError("Brand kit '{}' does not exist.".format(path))
        try:
            with open(path, encoding="utf-8-sig") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as exc:
            raise BrandError("Could not read brand kit '{}': {}".format(path, exc))
        kit = cls.from_dict(data).validate()
        if kit.watermark and not os.path.isfile(kit.watermark):
            # A relative watermark path is relative to the kit's own folder.
            candidate = os.path.join(os.path.dirname(os.path.abspath(path)), kit.watermark)
            if os.path.isfile(candidate):
                kit = replace(kit, watermark=candidate)
            else:
                raise BrandError(
                    "Brand kit watermark '{}' does not exist.".format(kit.watermark)
                )
        return kit

    def validate(self) -> "BrandKit":
        """Reject look values that the renderer cannot honour.

        A kit is written by hand, so a misspelled preset or grade would
        otherwise only fail halfway through a render.
        """
        from clipsai.ai.hooks import HOOK_STYLES
        from clipsai.captions.captions import CAPTION_POSITIONS, CAPTION_PRESETS
        from clipsai.render import GRADE_NAMES

        errors = []
        if self.caption_preset and self.caption_preset not in CAPTION_PRESETS:
            errors.append(
                "caption_preset '{}' is not one of: {}.".format(
                    self.caption_preset, ", ".join(CAPTION_PRESETS)
                )
            )
        if self.caption_position and self.caption_position not in CAPTION_POSITIONS:
            errors.append(
                "caption_position '{}' is not one of: {}.".format(
                    self.caption_position, ", ".join(CAPTION_POSITIONS)
                )
            )
        if self.hook_style and self.hook_style not in HOOK_STYLES:
            errors.append(
                "hook_style '{}' is not one of: {}.".format(
                    self.hook_style, ", ".join(HOOK_STYLES)
                )
            )
        if self.grade and self.grade not in GRADE_NAMES:
            errors.append(
                "grade '{}' is not one of: {}.".format(
                    self.grade, ", ".join(GRADE_NAMES)
                )
            )
        if self.max_seconds and not 1 <= self.max_seconds <= 1800:
            errors.append("max_seconds must be between 1 and 1800.")
        if self.loudness and not -24 <= self.loudness <= -6:
            errors.append("loudness must be between -24 and -6 LUFS.")
        for tag in self.hashtags:
            if len(tag) < 2 or any(ch.isspace() for ch in tag):
                errors.append("hashtag {!r} is not a valid tag.".format(tag))
        if errors:
            raise BrandError(" ".join(errors))
        return self

    def as_dict(self) -> dict:
        return asdict(self)

    def apply(self, config):
        """Fill pipeline settings from the kit.

        Only settings the kit actually names are changed; a job that overrides a
        font or a grade keeps its override.
        """
        changes = {}
        if self.font:
            changes["font"] = self.font
        if self.caption_preset:
            changes["caption_preset"] = self.caption_preset
        if self.caption_position:
            changes["caption_position"] = self.caption_position
        if self.hook_font:
            changes["hook_font"] = self.hook_font
        if self.hook_style:
            changes["hook_style"] = self.hook_style
        if self.hook_kicker and not getattr(config, "hook_kicker", ""):
            changes["hook_kicker"] = self.hook_kicker
        if self.grade:
            changes["grade"] = self.grade
        if self.loudness:
            changes["loudness"] = float(self.loudness)
        if self.safe_zones:
            changes["safe_zones"] = True
        if self.brand_lock:
            changes["brand_lock"] = True
        return replace(config, **changes) if changes else config

    def append_hashtags(self, caption: str) -> str:
        """Add the kit's hashtags that the caption is missing."""
        text = str(caption or "").strip()
        present = {tag.lower() for tag in re.findall(r"#[\w\d_]+", text)}
        missing = [tag for tag in self.hashtags if tag.lower() not in present]
        if not missing:
            return text
        return (text + ("\n\n" if text else "") + " ".join(missing)).strip()


def load_brand_kit(path: "str | os.PathLike | None") -> "BrandKit | None":
    """Load a kit, returning ``None`` when no path was given."""
    if not path or str(path).strip() in ("", "off", "none"):
        return None
    return BrandKit.load(path)


def compliance_report(
    kit: "BrandKit | None",
    *,
    caption: str = "",
    hooks=(),
    duration: "float | None" = None,
    has_captions: "bool | None" = None,
) -> dict:
    """Check a planned post against the kit's rules.

    Returns ``{"ok": bool, "checks": [...], "issues": [...]}``; every check
    records what was expected and what was found, so the Studio can show why a
    post was held back.
    """
    checks = []

    def check(name, ok, detail):
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    if kit is None:
        return {"ok": True, "checks": [], "issues": [], "kit": ""}

    text = " ".join([str(caption or "")] + [str(hook or "") for hook in hooks or ()])
    lowered = text.lower()

    hits = [word for word in kit.banned_words if word.lower() in lowered]
    check("banned words", not hits, "none" if not hits else ", ".join(hits))

    present = {tag.lower() for tag in re.findall(r"#[\w\d_]+", str(caption or ""))}
    missing = [tag for tag in kit.hashtags if tag.lower() not in present]
    check("required hashtags", not missing, "all present" if not missing else ", ".join(missing))

    missing_phrases = [
        phrase for phrase in kit.required_phrases if phrase.lower() not in lowered
    ]
    check(
        "required phrases",
        not missing_phrases,
        "all present" if not missing_phrases else ", ".join(missing_phrases),
    )

    if kit.max_seconds and duration is not None:
        check(
            "max duration",
            float(duration) <= kit.max_seconds,
            "{:.1f}s / {:.0f}s".format(float(duration), kit.max_seconds),
        )

    if kit.captions_required and has_captions is not None:
        check(
            "captions",
            bool(has_captions),
            "burned in" if has_captions else "missing",
        )

    length = len(str(caption or ""))
    check(
        "caption length",
        length <= HASHTAG_LIMIT,
        "{} / {} chars".format(length, HASHTAG_LIMIT),
    )

    issues = [
        "{}: {}".format(item["name"], item["detail"])
        for item in checks
        if not item["ok"]
    ]
    return {
        "ok": not issues,
        "checks": checks,
        "issues": issues,
        "kit": kit.name,
    }
