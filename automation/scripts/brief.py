"""Every requirement of a campaign's full brief, checked before upload. campaign.json holds it:

"brief": {"read_utc": "...",                       # re-read the full brief when older than 24 h
          "platform_tags": {"instagram": ["@x"]},  # on top of required_tags
          "length_s": {"youtube": [30, 60]},       # where a platform differs from length_s
          "min_fps": 60,
          "clip": {"banner": "promo banner on screen"},        # plan entry "confirmed": ["banner"]
          "page": {"bio_link": "Steam link in the bio"},        # accounts.json "confirmed": ["<slug>:bio_link"]
          "dedicated": ["music"],                          # brief demands a page of one of these genres; "general" does not count
          "unresolved": ["two sources disagree on X"],            # any entry blocks the campaign
          "after": ["submit analytics at 1,500 views"]}         # cannot be checked before posting

A rule nobody has confirmed fails the clip.
"""
import datetime as dt


def problems(slug, cfg, entry, acct, duration, fps, now) -> "list[str]":
    brief = cfg.get("brief")
    if not brief:
        return ["campaign.json has no brief rules: read the full brief and list them under \"brief\""]
    errs = []
    age = dt.datetime.fromisoformat(now.rstrip("Z")) - dt.datetime.fromisoformat(brief["read_utc"].rstrip("Z"))
    if age > dt.timedelta(hours=24):
        errs.append("the full brief was last read over 24 hours ago: read it again, briefs change")
    errs += [f"unresolved rule, do not post until settled: {u}" for u in brief.get("unresolved", [])]
    needs = brief.get("dedicated")
    if needs and not set(needs) & set((acct or {}).get("fits", [])):
        errs.append(f"brief needs a dedicated {' or '.join(needs)} page: skip and tell Dorian")
    platform = (acct or {}).get("platform")
    low = f"{entry.get('title', '')}\n{entry.get('caption', '')}".lower()
    errs += [f"missing {platform} tag {t}" for t in brief.get("platform_tags", {}).get(platform, []) if t.lower() not in low]
    lo, hi = brief.get("length_s", {}).get(platform, [0, 1e9])
    if not lo <= duration <= hi:
        errs.append(f"length {duration:.1f}s outside {lo}-{hi}s for {platform}")
    if fps < brief.get("min_fps", 0) - 0.5:
        errs.append(f"{fps:.0f} fps, brief needs {brief['min_fps']}")
    errs += [f"not confirmed on this clip: {text} [{k}]" for k, text in brief.get("clip", {}).items()
             if k not in entry.get("confirmed", [])]
    errs += [f"not confirmed on this page: {text} [{slug}:{k}]" for k, text in brief.get("page", {}).items()
             if f"{slug}:{k}" not in (acct or {}).get("confirmed", [])]
    return errs
