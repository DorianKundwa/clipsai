"""Status report, run before every run: what needs doing, then how each campaign is going.

python automation/scripts/report.py            refresh public views (YouTube, TikTok), then report
python automation/scripts/report.py --cached   report from the views already in ledger.csv

Instagram views and approve/reject statuses are not public: read them on Content Rewards.
"""
import subprocess
import sys

import submissions
from common import AUTO, accounts, campaign, ledger_rows, ledger_update

YTDLP = AUTO / ".ytdlp" / "Scripts" / "yt-dlp.exe"


def refresh() -> None:
    urls = [r["url"] for r in ledger_rows() if r["campaign"] != "warmup" and r["url"].startswith("http")
            and "instagram" not in r["url"]]
    failed = 0
    for url in urls:
        out = subprocess.run([str(YTDLP), "--no-warnings", "--skip-download", "--print", "%(view_count)s", url],
                             capture_output=True, text=True).stdout.strip()
        if out.isdigit():
            ledger_update(url, views=out)
        else:
            failed += 1
    submissions.build()
    print(f"Views refreshed: {len(urls) - failed} of {len(urls)} links ({failed} could not be read).")


def report(rows: list) -> str:
    """rows are submissions.log_row dicts."""
    due = [r for r in rows if r["Proof status"].startswith("DUE")]
    save = [r for r in rows if r["Proof status"] == "save the clip's analytics"]
    missing = [r for r in rows if r["Submitted (UTC+2)"] == "NOT SUBMITTED"]
    lines = ["NEEDS ACTION", f"Analytics to send: {len(due)}"]
    for r in due:
        lines.append(f"  {r['Campaign']} | {r['Page']} | {r['Views so far']} views | {r['Post link']}"
                     f" | {r['Proof details']}")
    lines.append(f"Over the payout view count, keep a copy of the analytics: {len(save)}")
    lines += [f"  {r['Campaign']} | {r['Page']} | {r['Views so far']} views | {r['Post link']}" for r in save]
    lines.append(f"Posted but never submitted: {len(missing)}")
    lines += ["", "CAMPAIGNS (clips | total views | best | over threshold | views unknown | budget left)"]
    for name in dict.fromkeys(r["Campaign"] for r in rows):  # rows are newest first
        group = [r for r in rows if r["Campaign"] == name]
        views = [int(r["Views so far"]) for r in group if r["Views so far"]]
        over = sum(int(r["Views so far"]) >= r["Views to get paid"] for r in group if r["Views so far"])
        lines.append(f"  {name} | {len(group)} | {sum(views)} | {max(views, default=0)} | {over}"
                     f" | {len(group) - len(views)} | {group[0]['Budget left when checked']}")
    return "\n".join(lines)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if "--cached" not in sys.argv:
        refresh()
    accts = accounts()
    print(report([submissions.log_row(r, campaign(r["campaign"])[0], accts[r["account"]])
                  for r in reversed(ledger_rows()) if r["campaign"] != "warmup"]))
