"""Run: python automation/scripts/test_automation.py"""
from check import genre_problem
from post import tiktok_url, workspace_for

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
print("ok")
