"""Paths, campaign/account loading and the post ledger shared by the automation scripts."""
import csv
import datetime as dt
import hashlib
import json
from pathlib import Path

AUTO = Path(__file__).resolve().parent.parent
ROOT = AUTO.parent
LEDGER = AUTO / "ledger.csv"
FIELDS = ["posted_at_utc", "campaign", "file", "sha256", "account", "url", "submitted_at_utc", "views", "notes",
          "budget_left", "budget_checked_utc", "proof_sent_at_utc"]


def now_utc() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def accounts() -> dict:
    return {k: v for k, v in load_json(AUTO / "accounts.json").items() if not k.startswith("_")}


def campaign(slug: str) -> "tuple[dict, list, Path]":
    """Return (campaign.json, plan.json, out_dir) for automation/campaigns/<slug>/."""
    folder = AUTO / "campaigns" / slug
    cfg = load_json(folder / "campaign.json")
    plan = load_json(folder / "plan.json") if (folder / "plan.json").exists() else []
    out = (ROOT / cfg["out_dir"]) if cfg.get("out_dir") else folder / "out"
    return cfg, plan, out


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def ledger_rows() -> "list[dict]":
    with open(LEDGER, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def ledger_append(row: dict) -> None:
    with open(LEDGER, "a", newline="", encoding="utf-8") as fh:
        csv.DictWriter(fh, FIELDS).writerow({k: row.get(k, "") for k in FIELDS})


def ledger_update(url: str, **changes) -> bool:
    rows = ledger_rows()
    hit = False
    for row in rows:
        if row["url"] == url:
            row.update(changes)
            hit = True
    if hit:
        with open(LEDGER, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, FIELDS)
            w.writeheader()
            w.writerows(rows)
    return hit
