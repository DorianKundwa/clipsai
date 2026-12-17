"""Post one planned clip, then log it. Run check.py first; this script runs it again and stops on any problem.

Usage: python automation/scripts/post.py <campaign slug> <clip file name>
YouTube goes through RepostFlow (its own venv), Instagram and TikTok through IndiePost.
Prints the public URL. Submit it on Content Rewards within 30 minutes, then run
    python automation/scripts/post.py --submitted <url>
"""
import subprocess
import sys
import time

from check import problems
from common import AUTO, ROOT, accounts, campaign, ledger_append, ledger_update, now_utc, sha256

REPOSTFLOW = ROOT.parent / "RepostFlow"


def post_youtube(acct, path, entry, cover) -> str:
    cmd = [str(REPOSTFLOW / "venv" / "Scripts" / "python.exe"), str(AUTO / "scripts" / "yt_upload.py"),
           acct["channel_id"], str(path), entry["title"], entry.get("caption", ""), str(cover or "")]
    res = subprocess.run(cmd, cwd=REPOSTFLOW, capture_output=True, text=True)
    if res.returncode != 0:
        sys.exit(f"YouTube upload failed: {res.stderr[-1500:] or res.stdout[-1500:]}")
    return res.stdout.strip().splitlines()[-1]


def post_indiepost(acct, path, entry) -> str:
    sys.path.insert(0, str(ROOT))
    from clipsai.config import load_env
    from clipsai.publish.indiepost import IndiePostClient, extract_external_ids
    from clipsai.publish.models import PlatformOptions

    load_env()
    client = IndiePostClient()
    opts = PlatformOptions(instagram_format="reel" if acct["platform"] == "instagram" else None)
    res = client.publish_media(str(path), [acct["platform"]], caption=entry.get("caption", ""), options=opts)
    post = res.get("post") or {}
    post = post.get("data", post) if isinstance(post.get("data"), dict) else post
    post_id = post.get("id") or post.get("_id") or post.get("postGroupId")
    # IG/TT publish asynchronously; wait up to 10 minutes for the platform post id.
    # IndiePost returns externalPostId, not a URL, and TikTok ids can come back rounded,
    # so the Content Rewards submit dialog (which lists recent posts) is the reliable link source.
    for _ in range(40):
        got = client.get_post(post_id) if post_id else res
        posts = [p for g in [got] for p in (g.get("posts") or [])] if isinstance(got, dict) else []
        failed = [p.get("lastError") for p in posts if p.get("status") == "failed"]
        if failed:
            sys.exit(f"IndiePost post {post_id} failed: {failed}")
        ids = [p.get("externalPostId") for p in posts if p.get("externalPostId")]
        if ids:
            if acct["platform"] == "tiktok":
                return f"https://www.tiktok.com/@{acct['name']}/video/{ids[0]}"
            return next((u for u in extract_external_ids(got) if u.startswith("http")), f"instagram:{ids[0]}")
        time.sleep(15)
    return f"indiepost:{post_id}"


def main(slug: str, file_name: str) -> None:
    errs = problems(slug, file_name)
    if errs:
        sys.exit("check failed:\n  " + "\n  ".join(errs))
    _, plan, out = campaign(slug)
    entry = next(p for p in plan if p["file"] == file_name)
    acct = accounts()[entry["account"]]
    path = out / file_name
    cover = out / entry["cover"] if entry.get("cover") else None
    url = post_youtube(acct, path, entry, cover) if acct["via"] == "repostflow" else post_indiepost(acct, path, entry)
    # Logged even when only an IndiePost id is known, so the hash check still blocks a re-post.
    ledger_append({"posted_at_utc": now_utc(), "campaign": slug, "file": file_name,
                   "sha256": sha256(path), "account": entry["account"], "url": url})
    print(url)


if __name__ == "__main__":
    if sys.argv[1] == "--submitted":
        print("logged" if ledger_update(sys.argv[2], submitted_at_utc=now_utc()) else "url not in ledger")
    else:
        main(sys.argv[1], sys.argv[2])
