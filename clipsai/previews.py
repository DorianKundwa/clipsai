"""
Instant looks: one frame, several treatments, before rendering anything.

A master render costs minutes; a frame costs about a second. ``look_previews``
renders the same moment at several grades/pads/caption styles so a campaign can
pick a look without a full pass, and ``hook_variants`` writes the hook card in
several wordings for an A/B choice.

Nothing here is a mock: the frames go through the same
:func:`clipsai.render.finish_frame` graph that the master uses, so what you
approve is what gets delivered.

Example
-------
>>> from clipsai.previews import hook_variants
>>> variants = hook_variants("Coolest white boy since Mac Miller")
>>> variants[0].startswith("Coolest")
True
"""

# standard library imports
from __future__ import annotations

import os

# local package imports
from clipsai.ai.hooks import HOOK_STYLES, DEFAULT_HOOK_FONT, render_hook_png

#: Named starting points the Studio offers as one-click looks.
LOOKS = {
    "campaign": {"grade": "warm", "pad": "blur", "caption_preset": "kinetic"},
    "punch": {"grade": "punchy", "pad": "crop", "caption_preset": "shorts"},
    "cinema": {"grade": "film", "pad": "blur", "caption_preset": "editorial"},
    "mono": {"grade": "mono", "pad": "black", "caption_preset": "impact"},
    "clean": {"grade": "none", "pad": "blur", "caption_preset": "clean"},
}

LOOK_NAMES = tuple(LOOKS)


def look_previews(
    video_file_path: str,
    output_dir: str,
    *,
    at: float = 1.5,
    looks=None,
    profile: str = "shorts",
    cues=None,
    caption_font: "str | None" = None,
    caption_position: "str | None" = None,
    caption_pop: "bool | None" = None,
    hook_png: "str | None" = None,
    hook_seconds: float = 4.0,
    crop=None,
    safe_zones: bool = False,
) -> "list[dict]":
    """Render one frame per look and return their paths with the look name."""
    from clipsai.render import EXPORT_PROFILES, finish_frame

    os.makedirs(output_dir, exist_ok=True)
    selected = []
    if looks is None:
        selected = [dict(LOOKS[name], name=name) for name in LOOK_NAMES]
    else:
        for entry in looks:
            if isinstance(entry, str):
                key = entry.strip().lower()
                if key in LOOKS:
                    selected.append(dict(LOOKS[key], name=key))
                continue
            if isinstance(entry, dict):
                selected.append(dict(entry))
    if not selected:
        selected = [dict(LOOKS["campaign"], name="campaign")]

    results = []
    for look in selected:
        name = str(look.get("name") or "look_{}".format(len(results) + 1))
        safe_name = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name)
        out_path = os.path.join(output_dir, "{}.jpg".format(safe_name))
        profile_key = look.get("profile") or profile
        margin_v = None
        target = EXPORT_PROFILES.get(str(profile_key))
        if safe_zones and target is not None:
            from clipsai.safezones import (
                caption_margin,
                platform_for_profile,
                safe_insets,
            )

            insets = safe_insets(
                platform_for_profile(profile_key), target.width, target.height
            )
            margin_v = caption_margin(
                caption_position or "bottom", insets, target.height, 0
            )
        finish_frame(
            video_file_path,
            out_path,
            at,
            profile=profile_key,
            pad=look.get("pad") or "blur",
            grade=look.get("grade") or "none",
            crop=crop,
            cues=cues,
            caption_preset=look.get("caption_preset") or "kinetic",
            caption_font=caption_font,
            caption_position=caption_position,
            caption_pop=caption_pop,
            caption_margin_v=margin_v,
            hook_png=hook_png,
            hook_seconds=hook_seconds,
        )
        results.append({"name": name, "path": out_path, "look": look})
    return results


def hook_variants(text: str, *, count: int = 3, client=None) -> "list[str]":
    """Several wordings of the same hook, for an A/B choice.

    With a DeepSeek client the variants are written; without one they are
    structural (the full line, its lead clause, its payoff clause) so nothing is
    invented that the clip cannot pay off.
    """
    text = " ".join(str(text or "").split())
    if not text:
        return []
    count = max(1, min(6, int(count)))

    if client is not None:
        prompt = (
            "Rewrite this short-video hook {count} different ways. Same claim, "
            "same language, at most 10 words each, no quotation marks, no emoji. "
            "Each variant must be true to the source line.\n\n"
            "Hook: {text}\n\n"
            "Return JSON only: {{\"variants\": [\"...\", \"...\"]}}"
        ).format(count=count, text=text)
        try:
            payload = client.complete_json(prompt, temperature=0.9, max_tokens=400)
        except Exception:  # noqa: BLE001 - fall back to structural variants
            payload = {}
        raw = payload.get("variants") if isinstance(payload, dict) else None
        cleaned = []
        for item in raw or ():
            variant = " ".join(str(item or "").split())
            if variant and variant.lower() not in {v.lower() for v in cleaned}:
                cleaned.append(" ".join(variant.split()[:10]))
        if cleaned:
            return cleaned[:count]

    variants = [text]
    clauses = [
        part.strip(" ,.;:!?-—")
        for part in text.replace(" — ", ", ").replace(" – ", ", ").split(",")
        if part.strip(" ,.;:!?-—")
    ]
    if len(clauses) > 1:
        variants.append(clauses[0])
        variants.append(clauses[-1])
    for clause in clauses:
        words = clause.split()
        if 3 <= len(words) <= 8:
            variants.append(clause)
    seen = []
    for variant in variants:
        if variant.lower() not in {item.lower() for item in seen}:
            seen.append(variant)
        if len(seen) >= count:
            break
    return seen[:count]


def render_hook_variants(
    variants,
    output_dir: str,
    *,
    width: int = 1080,
    style: str = "card",
    font: "str | None" = DEFAULT_HOOK_FONT,
    kicker: str = "",
) -> dict:
    """Render each variant to a PNG and stack them into one review sheet."""
    from PIL import Image

    if style not in HOOK_STYLES:
        raise ValueError(
            "Unknown hook style '{}'. Choose one of: {}.".format(
                style, ", ".join(HOOK_STYLES)
            )
        )
    os.makedirs(output_dir, exist_ok=True)
    images = []
    records = []
    for index, text in enumerate(variants or ()):
        image = render_hook_png(text, width=width, style=style, font=font, kicker=kicker)
        path = os.path.join(output_dir, "hook_variant_{}.png".format(index + 1))
        image.save(path)
        images.append(image)
        records.append({"text": text, "path": path, "size": list(image.size)})
    if not images:
        return {"variants": [], "sheet": ""}

    gap = 24
    sheet_width = max(image.width for image in images) + gap * 2
    sheet_height = sum(image.height for image in images) + gap * (len(images) + 1)
    sheet = Image.new("RGBA", (sheet_width, sheet_height), (18, 18, 22, 255))
    y = gap
    for image in images:
        sheet.alpha_composite(image, (int((sheet_width - image.width) / 2), y))
        y += image.height + gap
    sheet_path = os.path.join(output_dir, "hook_variants.jpg")
    sheet.convert("RGB").save(sheet_path, quality=92)
    return {"variants": records, "sheet": sheet_path}


def render_poster(
    video_file_path: str,
    output_dir: str,
    *,
    at: float = 0.8,
    profiles=("shorts", "square"),
    grade: str = "none",
    pad: str = "blur",
    crop=None,
    cues=None,
    caption_font: "str | None" = None,
    caption_position: "str | None" = None,
    caption_pop: "bool | None" = None,
    caption_margin_v: "int | None" = None,
    hook_png: "str | None" = None,
    hook_seconds: float = 0.0,
    safe_zones: bool = False,
) -> "list[dict]":
    """Cover images for the master, one per aspect.

    Uses the same layer graph as :func:`clipsai.render.finish_clip`, so the
    cover carries the grade, caption styling and safe-zone margins of the clip
    it belongs to.
    """
    from clipsai.render import EXPORT_PROFILES, finish_frame

    os.makedirs(output_dir, exist_ok=True)
    posters = []
    for profile_key in profiles or ():
        target = EXPORT_PROFILES.get(str(profile_key))
        if target is None:
            raise ValueError(
                "Unknown export profile '{}'. Choose one of: {}.".format(
                    profile_key, ", ".join(EXPORT_PROFILES)
                )
            )
        margin = caption_margin_v
        if margin is None and safe_zones:
            from clipsai.safezones import (
                caption_margin,
                platform_for_profile,
                safe_insets,
            )

            margin = caption_margin(
                caption_position or "bottom",
                safe_insets(platform_for_profile(profile_key), target.width, target.height),
                target.height,
                0,
            )
        out_path = os.path.join(output_dir, "poster_{}.jpg".format(profile_key))
        finish_frame(
            video_file_path,
            out_path,
            at,
            profile_key,
            pad=pad,
            grade=grade,
            crop=crop,
            cues=cues,
            caption_font=caption_font,
            caption_position=caption_position,
            caption_pop=caption_pop,
            caption_margin_v=margin,
            hook_png=hook_png,
            hook_seconds=hook_seconds,
        )
        posters.append(
            {
                "profile": profile_key,
                "path": out_path,
                "width": target.width,
                "height": target.height,
            }
        )
    return posters


def prune_previews(directory: str, *, max_age_seconds: float = 24 * 3600) -> int:
    """Delete preview frames an earlier session left behind; returns the count."""
    import time

    removed = 0
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return 0
    now = time.time()
    for entry in entries:
        try:
            if not entry.is_file():
                continue
            if not entry.name.lower().endswith((".jpg", ".jpeg", ".png")):
                continue
            if now - entry.stat().st_mtime < float(max_age_seconds):
                continue
            os.unlink(entry.path)
            removed += 1
        except OSError:
            continue
    return removed
