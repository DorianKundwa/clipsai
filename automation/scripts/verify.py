"""Read a posted clip's live caption back and compare it with the brief, before submitting.

Usage: python automation/scripts/verify.py <campaign slug> <clip file> <post url>
Exit 0 all tags live, 1 something missing, 2 the caption cannot be read here (read it in the browser).
"""
import html
import json
import re
import subprocess
import sys
import urllib.request

from check import generic_tag_problem
from common import accounts, campaign
from post import YTDLP


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en", "Cookie": "SOCS=CAI"})
    return urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "ignore")


def live_caption(url: str) -> "str | None":
    try:
        if "youtube.com" in url:
            page = fetch("https://www.youtube.com/watch?v=" + url.rstrip("/").split("/")[-1].split("v=")[-1])
            desc = re.search(r'"shortDescription":("(?:[^"\\]|\\.)*")', page)
            title = re.search(r"<title>(.*?)</title>", page, re.S)
            return f"{html.unescape(title.group(1))}\n{json.loads(desc.group(1))}" if desc and title else None
        if "tiktok.com" in url:
            res = subprocess.run([str(YTDLP), "--print", "description", url], capture_output=True, text=True,
                                 encoding="utf-8", errors="ignore", timeout=60) if YTDLP.exists() else None
            return res.stdout if res and res.returncode == 0 else None
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        return None
    return None  # Instagram shows nothing useful without a sign-in


def wanted(cfg: dict, platform: str) -> "list[str]":
    tags = cfg.get("required_tags", []) + cfg.get("brief", {}).get("platform_tags", {}).get(platform, [])
    return tags + (["#ad"] if cfg.get("needs_ad") else [])


if __name__ == "__main__":
    slug, file_name, url = sys.argv[1:4]
    cfg, plan, _ = campaign(slug)
    entry = next(p for p in plan if p["file"] == file_name)
    text = live_caption(url)
    if text is None:
        print("UNREADABLE: open the post and check:", ", ".join(wanted(cfg, accounts()[entry["account"]]["platform"])))
        sys.exit(2)
    missing = [t for t in wanted(cfg, accounts()[entry["account"]]["platform"]) if t.lower() not in text.lower()]
    generic = generic_tag_problem(cfg, accounts()[entry["account"]]["platform"], text)
    for e in generic:
        print("LIVE " + e)
    print("MISSING from the live caption: " + ", ".join(missing) if missing else "CAPTION OK" if not generic else "CAPTION NOT OK")
    sys.exit(1 if missing or generic else 0)
