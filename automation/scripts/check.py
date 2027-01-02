"""Pre-post QA for one clip. Exit code 1 and a list of problems when the clip breaks a rule.

Usage: python automation/scripts/check.py <campaign slug> <clip file name>
Checks the plan entry for that file against campaign.json: length range, audio rule
(original = audio stream present, silent = none), required tags and #ad in title or
caption, banned words, the account allowed for the platform, and the ledger, which
refuses any file whose hash was already posted anywhere.
"""
import datetime as dt
import json
import subprocess
import re
import sys

import brief
from common import accounts, campaign, ledger_rows, now_utc, sha256

START_MIN_VIEWS = 1000  # Dorian, 2026-12-19: start here, step up only when nothing fits the page


def probe(path) -> "tuple[float, bool, float]":
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,r_frame_rate", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout
    info = json.loads(out)
    has_audio = any(s.get("codec_type") == "audio" for s in info.get("streams", []))
    rate = next((s["r_frame_rate"] for s in info.get("streams", []) if s.get("codec_type") == "video"), "0/1")
    num, den = rate.split("/")
    return float(info["format"]["duration"]), has_audio, int(num) / max(int(den), 1)


def genre_problem(cfg: dict, acct: "dict | None") -> "list[str]":
    """Dorian, 2026-12-20: a page only gets clips of its own genre. "general" pages are mixed by design."""
    genre = cfg.get("genre")
    if not genre:
        return ["campaign.json has no genre list"]
    if acct and not set(genre) & set(acct["fits"]):
        return [f"genre {genre} does not match {acct['name']} {acct['fits']}"]
    return []


def budget_problem(budget: "dict | None", now: str) -> "list[str]":
    """Dorian, 2026-12-20: no clips for campaigns whose budget is almost used up. "left" is null for a shared prize pool."""
    if not budget:
        return ["no budget saved: read the campaign page, then run submissions.py budget <slug> <left> <total>"]
    age = dt.datetime.fromisoformat(now.rstrip("Z")) - dt.datetime.fromisoformat(budget["checked_utc"].rstrip("Z"))
    if age > dt.timedelta(hours=6):
        return ["the saved budget is over 6 hours old: read the campaign page again"]
    left = budget["left"]
    if left is not None and (left < 500 or left < budget["total"] * 0.25):
        return [f"budget almost used up: ${left:,.0f} of ${budget['total']:,.0f} left"]
    return []


def cap_problem(cfg: dict, acct: "dict | None") -> "list[str]":
    """Dorian, 2026-12-27: no page takes a campaign whose minimum payout needs more than 1,000 views. No override."""
    platform = (acct or {}).get("platform")
    need = cfg.get("min_views_by_platform", {}).get(platform, cfg["min_views"])
    return [f"campaign pays from {need} views on {platform}, over {START_MIN_VIEWS}: skip it"] if need > START_MIN_VIEWS else []


# Dorian, 2026-12-27: reach-bait tags say nothing about the video.
GENERIC_TAGS = {"#shorts", "#short", "#youtubeshorts", "#ytshorts", "#reels", "#fyp", "#foryou", "#foryoupage",
                "#viral", "#trending", "#explore", "#explorepage", "#xyzbca", "#video"}


def generic_tag_problem(cfg: dict, platform: "str | None", text: str) -> "list[str]":
    """A generic tag is allowed only where the campaign itself requires it."""
    need = cfg.get("required_tags", []) + cfg.get("brief", {}).get("platform_tags", {}).get(platform, [])
    bad = set(re.findall(r"#\w+", text.lower())) & GENERIC_TAGS - {t.lower() for t in need}
    return [f"generic hashtag {t}: use a targeted one" for t in sorted(bad)]


def closed_problem(cfg: dict) -> "list[str]":
    """A campaign can stay active and stop taking new clips (submissionsClosedAt in the campaign API)."""
    at = cfg.get("submissions_closed")
    return [f"campaign closed to new clips at {at}"] if at else []


def page_problem(key: str, acct: "dict | None", rows: "list[dict]", now: str) -> "list[str]":
    """Dorian: paused pages get no clips. From 2026-12-24: 3 runs, so 3 clips per page per day (UTC+2)."""
    def day(t: str) -> str:
        return (dt.datetime.fromisoformat(t.rstrip("Z")) + dt.timedelta(hours=2)).date().isoformat()
    errs = []
    until = (acct or {}).get("paused_until")
    if until and day(now) < until:
        errs.append(f"{key} is paused until {until}")
    if sum(r["account"] == key and bool(r["posted_at_utc"]) and day(r["posted_at_utc"]) == day(now) for r in rows) >= 3:
        errs.append(f"{key} already has 3 clips today")
    return errs


def problems(slug: str, file_name: str) -> "list[str]":
    cfg, plan, out = campaign(slug)
    entry = next((p for p in plan if p["file"] == file_name), None)
    if entry is None:
        return [f"{file_name} is not in campaigns/{slug}/plan.json"]
    path = out / file_name
    if not path.exists():
        return [f"missing file {path}"]
    errs = []
    acct = accounts().get(entry["account"])
    if acct is None:
        errs.append(f"unknown account {entry['account']}")
    elif acct["platform"] not in cfg.get("platforms", []):
        errs.append(f"{acct['platform']} is not allowed by this campaign")
    elif acct.get("cr_linked") is not True:
        errs.append(f"{entry['account']} is not confirmed linked on Content Rewards")

    errs += genre_problem(cfg, acct)
    errs += cap_problem(cfg, acct)
    errs += budget_problem(cfg.get("budget"), now_utc())
    errs += closed_problem(cfg)
    if not cfg.get("joined"):
        errs.append("campaign.json does not say we joined the campaign on Content Rewards (joined): a link cannot be submitted without it")
    errs += page_problem(entry["account"], acct, ledger_rows(), now_utc())
    if not cfg.get("proof_required"):
        errs.append("campaign.json does not say whether the campaign wants proof (proof_required)")

    duration, has_audio, fps = probe(path)
    errs += brief.problems(slug, cfg, entry, acct, duration, fps, now_utc())
    lo, hi = cfg.get("length_s", [0, 1e9])
    if not lo <= duration <= hi:
        errs.append(f"length {duration:.1f}s outside {lo}-{hi}s")
    if cfg.get("audio") == "original" and not has_audio:
        errs.append("brief needs original audio but the file has no audio stream")
    if cfg.get("audio") == "silent" and has_audio:
        errs.append("brief needs a silent render (-an) but the file has audio")

    text = f"{entry.get('title', '')}\n{entry.get('caption', '')}"
    low = text.lower()
    errs += generic_tag_problem(cfg, (acct or {}).get("platform"), text)
    errs += [f"missing required tag {t}" for t in cfg.get("required_tags", []) if t.lower() not in low]
    if cfg.get("needs_ad") and "#ad" not in low.split():
        errs.append("missing #ad")
    errs += [f"banned word '{w}'" for w in cfg.get("banned_words", []) if w.lower() in low]
    if acct and acct["platform"] == "youtube" and len(entry.get("title", "")) > 100:
        errs.append("YouTube title over 100 characters")

    digest = sha256(path)
    for row in ledger_rows():
        if row["sha256"] == digest:
            errs.append(f"this exact file was already posted to {row['account']} ({row['url'] or row['posted_at_utc']})")
    return errs


if __name__ == "__main__":
    found = problems(sys.argv[1], sys.argv[2])
    for e in found:
        print("FAIL:", e)
    print("OK" if not found else f"{len(found)} problem(s)")
    sys.exit(1 if found else 0)
