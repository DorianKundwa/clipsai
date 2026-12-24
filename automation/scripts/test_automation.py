"""Run: python automation/scripts/test_automation.py"""
from check import budget_problem, closed_problem, genre_problem, page_problem
from post import tiktok_url, workspace_for
from submissions import local, proof_status

LISTING = {"workspaces": [
    {"id": "w1", "accounts": [{"platform": "tiktok", "username": "xrwclipper", "connected": True}]},
    {"id": "w2", "accounts": [{"platform": "tiktok", "username": "gamecutz.daily", "connected": True},
                              {"platform": "instagram", "username": "gamecutz.daily", "connected": False}]},
]}
assert workspace_for(LISTING, "tiktok", "gamecutz.daily") == "w2"
for platform, name in [("instagram", "gamecutz.daily"), ("tiktok", "missing")]:
    try:
        workspace_for(LISTING, platform, name)
    except SystemExit:
        continue
    raise AssertionError(f"{platform} {name} should be refused")

assert tiktok_url("a", "7720537542914870000", ["7270194969430805766", "7720537542914870580"]).endswith("/7720537542914870580")
assert tiktok_url("a", "7720537542914870000", []).endswith("/7720537542914870000")
MUSIC_PAGE = {"name": "Mellow Muse", "fits": ["music"]}
assert genre_problem({"genre": ["music"]}, MUSIC_PAGE) == []
assert genre_problem({"genre": ["gaming"]}, MUSIC_PAGE)
assert genre_problem({}, MUSIC_PAGE)
NOW = "2026-12-20T18:00:00Z"
POSTED = [{"account": "p", "posted_at_utc": "2026-12-19T23:00:00Z"}] * 3
assert not page_problem("p", {}, POSTED[:2], NOW)
assert page_problem("p", {}, POSTED, NOW) and not page_problem("q", {}, POSTED, NOW)  # 01:00 UTC+2 counts as the 20th
assert not page_problem("p", {}, POSTED, "2026-12-20T23:00:00Z")
assert page_problem("q", {"paused_until": "2026-12-31"}, [], NOW)
assert not page_problem("q", {"paused_until": "2026-12-31"}, [], "2026-12-30T23:00:00Z")
assert closed_problem({}) == [] and closed_problem({"submissions_closed": "2026-12-22T22:00Z"})
assert budget_problem({"left": 909, "total": 1000, "checked_utc": NOW}, NOW) == []
assert budget_problem({"left": None, "total": 1000, "checked_utc": NOW}, NOW) == []
for bad in (None, {"left": 248, "total": 1000, "checked_utc": NOW}, {"left": 600, "total": 6000, "checked_utc": NOW},
            {"left": 909, "total": 1000, "checked_utc": "2026-12-20T09:00:00Z"}):
    assert budget_problem(bad, NOW)
assert local("2026-12-20T23:30:00Z") == "2026-12-21 01:30" and local("2026-12-16") == "2026-12-16"
assert proof_status("yes", "1500", 1500, "").startswith("DUE")
assert proof_status("yes", "1499", 1500, "").startswith("not yet")
assert proof_status("yes", "", 1500, "") == "views not checked yet"
from report import report
ROW = {"Campaign": "c", "Page": "p", "Post link": "u", "Proof details": "d", "Submitted (UTC+2)": "x",
       "Views so far": "1600", "Views to get paid": 1500, "Proof status": "DUE: send analytics",
       "Budget left when checked": "$1 of $2"}
out = report([ROW, {**ROW, "Views so far": "", "Proof status": "views not checked yet"}])
assert "Analytics to send: 1" in out and "c | 2 | 1600 | 1600 | 1 | 1 | $1 of $2" in out
print("ok")
