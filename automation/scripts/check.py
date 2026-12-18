"""Pre-post QA for one clip. Exit code 1 and a list of problems when the clip breaks a rule.

Usage: python automation/scripts/check.py <campaign slug> <clip file name>
Checks the plan entry for that file against campaign.json: length range, audio rule
(original = audio stream present, silent = none), required tags and #ad in title or
caption, banned words, the account allowed for the platform, warm-up posts still owed by a new account, and the ledger, which
refuses any file whose hash was already posted anywhere.
"""
import json
import subprocess
import sys

from common import accounts, campaign, ledger_rows, sha256


def probe(path) -> "tuple[float, bool]":
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout
    info = json.loads(out)
    has_audio = any(s.get("codec_type") == "audio" for s in info.get("streams", []))
    return float(info["format"]["duration"]), has_audio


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

    duration, has_audio = probe(path)
    lo, hi = cfg.get("length_s", [0, 1e9])
    if not lo <= duration <= hi:
        errs.append(f"length {duration:.1f}s outside {lo}-{hi}s")
    if cfg.get("audio") == "original" and not has_audio:
        errs.append("brief needs original audio but the file has no audio stream")
    if cfg.get("audio") == "silent" and has_audio:
        errs.append("brief needs a silent render (-an) but the file has audio")

    text = f"{entry.get('title', '')}\n{entry.get('caption', '')}"
    low = text.lower()
    errs += [f"missing required tag {t}" for t in cfg.get("required_tags", []) if t.lower() not in low]
    if cfg.get("needs_ad") and "#ad" not in low.split():
        errs.append("missing #ad")
    errs += [f"banned word '{w}'" for w in cfg.get("banned_words", []) if w.lower() in low]
    if acct and acct["platform"] == "youtube" and len(entry.get("title", "")) > 100:
        errs.append("YouTube title over 100 characters")

    digest = sha256(path)
    rows = ledger_rows()
    if acct and slug != "warmup":
        done = sum(r["campaign"] == "warmup" and r["account"] == entry["account"] for r in rows)
        if done < acct.get("warmups_needed", 0):
            errs.append(f"{entry['account']} has {done} of {acct['warmups_needed']} warm-up posts")
    for row in rows:
        if row["sha256"] == digest:
            errs.append(f"this exact file was already posted to {row['account']} ({row['url'] or row['posted_at_utc']})")
    return errs


if __name__ == "__main__":
    found = problems(sys.argv[1], sys.argv[2])
    for e in found:
        print("FAIL:", e)
    print("OK" if not found else f"{len(found)} problem(s)")
    sys.exit(1 if found else 0)
