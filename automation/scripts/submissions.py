"""Submission log: one readable row per posted clip in automation/SUBMISSIONS.csv.

It joins ledger.csv with each campaign.json and is rebuilt by post.py, so never edit the CSV by hand.

python automation/scripts/submissions.py                               rebuild it
python automation/scripts/submissions.py budget <slug> <left> <total>  save the budget read on the campaign page
python automation/scripts/submissions.py views <url> <count>           save a view count
python automation/scripts/submissions.py proof <url>                   mark the proof as sent
"""
import csv
import datetime as dt
import json
import sys

from common import AUTO, accounts, campaign, ledger_rows, ledger_update, now_utc

OUT = AUTO / "SUBMISSIONS.csv"
CAT = dt.timezone(dt.timedelta(hours=2))


def local(stamp: str) -> str:
    """UTC ledger time as Dorian's local time; early rows only have a date."""
    if "T" not in stamp:
        return stamp
    utc = dt.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    return utc.astimezone(CAT).strftime("%Y-%m-%d %H:%M")


def threshold(cfg: dict, platform: str) -> int:
    return cfg.get("min_views_by_platform", {}).get(platform, cfg["min_views"])


def proof_status(required: str, views: str, needed: int, sent: str) -> str:
    if sent:
        return f"sent {local(sent)}"
    if not views:
        return "views not checked yet"
    if int(views) < needed:
        return "not yet, under the view threshold"
    return "DUE: send analytics" if required == "yes" else "save the clip's analytics"


def log_row(row: dict, cfg: dict, acct: dict) -> dict:
    needed = threshold(cfg, acct["platform"])
    required = cfg.get("proof_required", "not checked")
    left = row.get("budget_left", "")
    return {
        "Campaign": cfg["name"], "Page": acct["name"], "Platform": acct["platform"], "Clip": row["file"],
        "Post link": row["url"], "Posted (UTC+2)": local(row["posted_at_utc"]),
        "Submitted (UTC+2)": local(row["submitted_at_utc"]) or "NOT SUBMITTED",
        "Proof required": required, "Proof details": cfg.get("proof_details", ""),
        "Proof status": proof_status(required, row["views"], needed, row.get("proof_sent_at_utc", "")),
        "Views to get paid": needed, "Views so far": row["views"],
        "Budget left when checked": left or "not recorded",
        "Budget checked (UTC+2)": local(row.get("budget_checked_utc", "")),
        "Why this campaign or other notes": "; ".join(t for t in (cfg.get("step_up_reason"), row["notes"]) if t),
        "Campaign page": cfg.get("cr_url", ""),
    }


def build() -> int:
    accts = accounts()
    rows = [log_row(r, campaign(r["campaign"])[0], accts[r["account"]])
            for r in reversed(ledger_rows()) if r["campaign"] != "warmup"]
    with open(OUT, "w", newline="", encoding="utf-8-sig") as fh:  # BOM so Excel shows emoji and accents
        w = csv.DictWriter(fh, rows[0])
        w.writeheader()
        w.writerows(rows)
    return len(rows)


def save_budget(slug: str, left: str, total: str) -> None:
    path = AUTO / "campaigns" / slug / "campaign.json"
    cfg = json.loads(path.read_text(encoding="utf-8"))
    cfg["budget"] = {"left": float(left), "total": float(total), "checked_utc": now_utc()}
    path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "budget":
        save_budget(*args[1:])
    elif args and args[0] in ("views", "proof"):
        change = {"views": str(int(args[2]))} if args[0] == "views" else {"proof_sent_at_utc": now_utc()}
        if not ledger_update(args[1], **change):
            sys.exit("url not in ledger")
    print(f"{build()} clips in {OUT}")
