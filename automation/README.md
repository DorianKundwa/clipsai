# Clipping automation

This is the loop for Content Rewards campaigns: find a campaign, render clips with the
`clipsai` package, post them on YouTube, Instagram and TikTok, and submit each link on
Content Rewards within 30 minutes of posting.

## Folder

```
automation/
  accounts.json         posting targets: platform, upload route, channel id, linked on CR
  ledger.csv            one row per post; the hash column blocks posting one file twice
  campaigns/
    _template/          copy this folder to start a campaign
    <slug>/
      campaign.json     CR id, pay, length range, audio rule, tags, #ad, banned words, out_dir
      plan.json         one entry per post: file, cover, account, title, caption
      brief.md          the brief in our own words (optional)
      out/              renders (git-ignored if large)
  scripts/
    check.py            pre-post QA for one clip
    post.py             check, upload, log; --submitted <url> marks the CR submit
    yt_upload.py        YouTube upload through RepostFlow's OAuth tokens
    common.py           shared paths, campaign loading, ledger
```

## The loop

1. **Find a campaign.** Read the Content Rewards list in the Claude app browser pane. Prefer
   campaigns whose payout starts at 1,000 views or less, that allow YouTube, Instagram and
   TikTok, and whose niche fits our accounts (see `fits` in `accounts.json`). Join it.
2. **Set it up.** Copy `campaigns/_template` to `campaigns/<slug>` and fill in `campaign.json`
   from the brief: length range, `audio` (`original` or `silent`), `required_tags`,
   `needs_ad`, `banned_words`.
3. **Render.** Cut 1080x1920 clips with the `clipsai` package into `out_dir`, with a cover
   for each. Render one distinct file per post: the ledger refuses a file that was
   already posted anywhere, so a clip going to three platforms needs three renders
   (different hook, crop or cut point).
4. **Plan.** Fill `plan.json` with one entry per post. Spread posts over the schedule below.
5. **Post and submit, one clip at a time.**
   ```
   python automation/scripts/post.py <slug> <file>
   ```
   It runs `check.py`, uploads, logs the post in the ledger and prints the URL. Submit that
   URL on the campaign page right away (Clip link, tick the requirements box, Submit clip),
   then run `python automation/scripts/post.py --submitted <url>`.
6. **Track.** Fill the `views` column after 24 hours and after 7 days. Drop campaigns and
   accounts that do not pay off.

## Standing rules

- Never post the same file to more than one account. The ledger hash check enforces this.
- Follow each brief's audio, tag and #ad rules exactly. `check.py` enforces the ones in
  `campaign.json`.
- Post only from accounts linked in Content Rewards Settings > Accounts.
- Organic posting only: no bots, paid boosts, bought views or engagement swaps.
- Keep posts public for the campaign's retention window.
- Dorian has pre-approved posting and joining campaigns (2026-12-17).

## Posting schedule

Content Rewards needs the link within 30 minutes of posting, so a clip is uploaded at its
slot time, not scheduled ahead. Times below are local time, UTC+2 (CAT); Eastern time (ET)
is CAT minus 7 hours.

| Slot | CAT | ET / UK | Why |
|------|-----|---------|-----|
| A | 21:00-23:00 | 2-4 PM ET / 7-9 PM UK | US afternoon default for Shorts (vidIQ) plus UK evening |
| B | 01:00-03:00 | 6-8 PM ET | US weekday evening, the most common Shorts and Reels peak |
| C | Fri night into Sat, 23:00-02:00 | Fri 4-7 PM ET | strongest single Shorts window in SocialPilot's 301k-video study |

- Up to 2 posts per account per day, at least 3 hours apart, in different slots.
- TikTok does best on Saturday and Monday and worst on Wednesday (Buffer 2026).
- Instagram does best on weekdays around 6 PM local and on Thursday mornings (Buffer 2026).
- These are starting points. After a week, check each account's own analytics and move
  the slots to when that audience is online.

Sources: [Buffer](https://buffer.com/best-time-to-post),
[SocialPilot](https://www.socialpilot.co/insights/best-time-to-post-on-youtube),
[vidIQ](https://vidiq.com/tr/blog/post/best-time-publish-video-youtube/).

## Audience targeting

Most campaigns want a mostly US or Tier-1 audience. To get one:
- Write titles, captions and on-screen text in US English. Use US slang and spelling.
- Use the slots above. A post that goes live at night in the US gets its first push from other regions.
- Match each campaign to the account whose audience already fits (`fits` in `accounts.json`).
- Use 3-5 hashtags: the artist or brand, the song or product, and the genre. Skip broad tags like #fyp.
- Check the country split in YouTube Studio and TikTok analytics every week. If an account's US
  share stays low, stop using it for campaigns that require US viewers.

## Channel niches

Each channel keeps one niche so its audience stays consistent. Pick campaigns by what is open,
not only music.

| Niche | Accounts | Campaign types |
|-------|----------|----------------|
| Gaming | GameCutz Daily (YouTube), gamecutz.daily (TikTok, Instagram) | game launch, trailer and gameplay campaigns |
| Podcast and entertainment | podbites.daily4 (TikTok, Instagram) | podcast, interview, film and TV campaigns |
| Streamer | streamhighlights.hq4 (TikTok) | streamer and live-moment campaigns |
| Music | Mellow Muse, Morning Lyrics, Lyrics, ur instrumental (YouTube) | artist, song and live-session campaigns |
| Streamer and comedy | 404 Funny Not Found (YouTube) | streamer, podcast and creator clip campaigns |
| General | MIAMI Boy (YouTube) | brand, product, sports and anything else |
| Mixed | xrwclipper (TikTok), xcl_ipper (Instagram) | campaigns that fit none of the niche pages |

Tell Dorian when a new channel is needed. That happens when:
- an open campaign has no account in its niche, or
- every account in a niche already has 2 posts that day, or
- a campaign requires a platform or audience none of our accounts has (for example, a US-heavy TikTok).

Each new account must be linked in Content Rewards Settings > Accounts before its first post.

### Warm-up for new pages

A new page gets 3 to 5 posts that belong to no campaign before its first campaign post. `warmups_needed` in
`accounts.json` sets the number, and `check.py` refuses campaign posts until the ledger has that many `warmup`
rows for the account. Clips and source rules are in `campaigns/warmup/brief.md`. Warm-ups count toward the
daily cap.

## Daily run and cap

To keep token use down, the loop runs once a day, not continuously.

- **When:** one run in slot A (21:00-23:00 UTC+2).
- **Cap per run:** at most 2 campaigns and 6 posts. At most 1 post per account per run.
- **Order:** post and submit the clips rendered in the previous run first. Then, if there is room under
  the cap, render the next run's batch.
- **New campaigns:** check the shortlist at most once a week, or when a campaign's budget runs out.
- **Skip** any campaign that needs Dorian to post by hand, such as ones that require the official sound
  attached in the TikTok or Instagram app.
- **Post links:** `post.py` returns the exact YouTube and TikTok links. For TikTok it reads the public profile with
  `automation/.ytdlp` (a Python 3.10+ venv with a current yt-dlp, git-ignored; to rebuild it:
  `py -3.12 -m venv automation/.ytdlp`, then `automation/.ytdlp/Scripts/python -m pip install yt-dlp`). IndiePost
  returns only Instagram's internal media id, so take the Reel link from the public profile page or the
  Content Rewards submit dialog. No sign-in to the posting account is needed. Do the Instagram post first in a run, so there
  is time to get the link before the 30-minute window closes.

Next run: first `spyro_02_firstlook.mp4` (YouTube, 404 Funny Not Found) and `spyro_03_back.mp4` (TikTok,
xrwclipper), from `campaigns/spyro/plan.json`. Then warm-ups. Done on 2026-12-18: one each for yt_gamecutz,
tt_gamecutz, tt_podbites and tt_streamhighlights. Still owed: two more each for those, three each for
ig_gamecutz and ig_podbites.

Instagram note: campaigns that pay Instagram by follower country (Spyro and others) pay $0 for accounts under
100 followers. Do not post Instagram for those campaigns until the account has 100+ followers. On 2026-12-18
gamecutz.daily had 2 and podbites.daily4 had 9.
