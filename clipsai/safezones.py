"""
Platform-safe layout for burned text.

Each app covers part of the frame with its own chrome: TikTok's right rail and
bottom caption block, Reels' profile/follow column and its caption card,
YouTube Shorts' subscribe button and progress bar. Text placed inside those
rectangles is invisible on the feed even though it is perfect in the file.

The insets below are fractions of the frame, measured on 1080x1920, so the same
layout works for every vertical profile. :func:`caption_margin` and
:func:`hook_y` turn them into the pixel values the ASS writer and the hook
overlay need.

Example
-------
>>> from clipsai.safezones import safe_insets, caption_margin
>>> insets = safe_insets("tiktok", 1080, 1920)
>>> caption_margin("bottom", insets, 1920, 110) >= insets["bottom"]
True
"""

# standard library imports
from __future__ import annotations

#: Fraction of each edge covered by the app's UI, per platform.
SAFE_ZONES = {
    "tiktok": {"top": 0.09, "bottom": 0.16, "left": 0.04, "right": 0.14},
    "reels": {"top": 0.10, "bottom": 0.17, "left": 0.04, "right": 0.12},
    "instagram": {"top": 0.10, "bottom": 0.17, "left": 0.04, "right": 0.12},
    "shorts": {"top": 0.07, "bottom": 0.11, "left": 0.04, "right": 0.09},
    "youtube": {"top": 0.07, "bottom": 0.11, "left": 0.04, "right": 0.09},
    "facebook": {"top": 0.10, "bottom": 0.17, "left": 0.04, "right": 0.08},
    "square": {"top": 0.06, "bottom": 0.12, "left": 0.05, "right": 0.10},
    "default": {"top": 0.08, "bottom": 0.12, "left": 0.05, "right": 0.10},
}

SAFE_ZONE_PLATFORMS = tuple(key for key in SAFE_ZONES if key != "default")

#: Export profile -> the feed it is most often posted to.
PROFILE_PLATFORMS = {
    "shorts": "shorts",
    "reels": "reels",
    "tiktok": "tiktok",
    "youtube": "youtube",
    "square": "square",
}


def platform_for_profile(profile: str) -> str:
    """The safe-zone set that belongs to an export profile."""
    return PROFILE_PLATFORMS.get(str(profile or "").strip().lower(), "default")


def safe_insets(platform: str, width: int, height: int) -> "dict[str, int]":
    """Pixel insets for ``platform`` on a ``width``x``height`` frame."""
    key = str(platform or "").strip().lower()
    fractions = SAFE_ZONES.get(key) or SAFE_ZONES["default"]
    return {
        "top": int(round(fractions["top"] * height)),
        "bottom": int(round(fractions["bottom"] * height)),
        "left": int(round(fractions["left"] * width)),
        "right": int(round(fractions["right"] * width)),
        "platform": key or "default",
    }


def caption_margin(
    position: str, insets: "dict[str, int]", height: int, base_margin: int = 0
) -> int:
    """Distance from the frame edge that clears the platform chrome.

    The largest of the preset margin and the platform inset wins, so a preset
    that already sits high is never pulled back down into the UI.
    """
    key = str(position or "bottom").strip().lower()
    if key == "center":
        return int(base_margin or 0)
    if key == "top":
        inset = int(insets.get("top") or 0) + int(0.02 * height)
    else:
        inset = int(insets.get("bottom") or 0) + int(0.02 * height)
    return max(int(base_margin or 0), inset)


def hook_y(
    anchor: float,
    image_height: int,
    height: int,
    insets: "dict[str, int]",
) -> int:
    """Top edge for a hook card, kept inside the safe band.

    ``anchor`` is the centre as a fraction of the frame (``HOOK_POSITIONS``).
    """
    desired = int(anchor * height - image_height / 2)
    lowest = height - int(insets.get("bottom") or 0) - image_height
    highest = int(insets.get("top") or 0)
    return int(max(0, min(max(highest, lowest), max(highest, desired))))


def describe(platform: str) -> dict:
    """Human-readable insets for the Studio options endpoint."""
    key = str(platform or "").strip().lower()
    fractions = SAFE_ZONES.get(key) or SAFE_ZONES["default"]
    return {"platform": key or "default", **{k: round(v, 3) for k, v in fractions.items()}}
