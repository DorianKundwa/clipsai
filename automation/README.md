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

1. **Find a campaign.** Read the Content Rewards list in the Claude app browser pane. Start with
   campaigns that pay at 1,000 views or fewer (see the rule below), that allow our platforms,
   and whose niche fits our accounts (see `fits` in `accounts.json`). Join it.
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

- **From 2026-12-24 (dorian):** 3 runs a day, so 3 clips per page per day (UTC+2). This ends the one-clip test. GameCutz Daily YouTube and TJRClips are paused
  until 2026-12-31 (`paused_until` in `accounts.json`), so they are exempt from the every-page rule. Human EXE, 404 Funny
  and MIAMI Boy get the gameplay and reaction campaigns. Each music channel gets a different artist, opening on the
  strongest vocal moment. `check.py` enforces the daily limit and the pause. Compare views on 2026-12-31.
- Pick campaigns by CPM (dorian, 2026-12-23): list open campaigns highest pay per 1K first and give each page the best-paying one it qualifies for (genre, followers, audience country, approval, budget, payout views at or near 1K).
- **Captions and hashtags (dorian, 2026-12-24):** where the brief does not specify them, use search words that match the video type and audience, to reach a general audience. What the brief specifies, including required tags and `#ad`, stays as written.
  No generic tags such as `#shorts`, `#fyp` or `#viral` unless the brief requires them (Dorian, 2026-12-27); `check.py` refuses them.
- **Every active page gets at least one clip in every run** (Dorian, 2026-12-19). Only campaigns whose minimum payout is
  reached at 1,000 views or fewer (Dorian, 2026-12-27). No step-up: if none fits a page, skip that page and say so.
  Work it out per platform: minimum payout divided by the rate per view ($2.25 at $1.50/1K is 1,500 views). Put the
  highest result in `min_views`, and per-platform differences in `min_views_by_platform`. `check.py` refuses the rest.
- **Skip campaigns whose budget is almost used up** (Dorian, 2026-12-20), so clips do not go unpaid. Read the Budget box on
  the campaign page before cutting and again right before posting. Working limit: at least $500 and at least 25% of the
  budget left. This also applies to replacements.
- **A page only gets clips of its own genre** (Dorian, 2026-12-20), so it does not attract the wrong audience. Fill `genre` in
  `campaign.json`; `check.py` refuses a clip whose genre is not in the page's `fits` list in `accounts.json`. Stepping up in
  views never excuses a genre mismatch.
- **Look at newly posted campaigns in every run** (Dorian, 2026-12-20): https://contentrewards.com/c/discover?section=new&sort=newest
- **When a campaign has a problem, look for a replacement** that fits the rule above, instead of only skipping it.
  **When a campaign's clips get few views, switch to another one** (Dorian, 2026-12-19). Compare views per campaign in
  `ledger.csv` before cutting new clips.
- Never post the same file to more than one account. The ledger hash check enforces this.
- Follow each brief's audio, tag and #ad rules exactly. `check.py` enforces the ones in
  `campaign.json`.
- Post only from accounts linked in Content Rewards Settings > Accounts.
- Organic posting only: no bots, paid boosts, bought views or engagement swaps.
- Keep posts public for the campaign's retention window.
- Dorian has pre-approved posting and joining campaigns (2026-12-17).

## Submission log

`automation/SUBMISSIONS.csv` has one row per posted clip: campaign, page, link, post and submit times, proof needed and its
status, view threshold, views, budget when checked, and notes. `post.py` rebuilds it, so do not edit it by hand.

- Fill `proof_required` (`yes`, `no` or `on request`) and `proof_details` in `campaign.json` when setting up a campaign.
- Save the budget with `python automation/scripts/submissions.py budget <slug> <left> <total>`. `check.py` refuses a clip when
  the saved budget is over 6 hours old or almost used up. Set `left` to null by hand for a shared prize pool.
- Use `submissions.py views <url> <count>` and `submissions.py proof <url>` for view counts and sent proof.
- Put the reason for a replacement in the `note` field of the clip's `plan.json` entry.

## Posting schedule

Content Rewards needs the link within 30 minutes of posting, so a clip is uploaded at its
slot time, not scheduled ahead. Times below are local time, UTC+2 (CAT); Eastern time (ET)
is CAT minus 7 hours.

| Slot | CAT | ET / UK | Why |
|------|-----|---------|-----|
| A | 21:00-23:00 | 2-4 PM ET / 7-9 PM UK | US afternoon default for Shorts (vidIQ) plus UK evening |
| B | 01:00-03:00 | 6-8 PM ET | US weekday evening, the most common Shorts and Reels peak |
| C | Fri night into Sat, 23:00-02:00 | Fri 4-7 PM ET | strongest single Shorts window in SocialPilot's 301k-video study |

- 3 posts per account per day (dorian, 2026-12-24), at least 3 hours apart. Daily runs (UTC+2): 01:00, 14:00, 19:00.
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
| Podcast and entertainment | podbites.daily4 (TikTok, Instagram), TJRClips, Human EXE (YouTube) | podcast, interview, film and TV campaigns |
| Streamer | streamhighlights.hq4 (TikTok) | streamer and live-moment campaigns |
| Music | Mellow Muse, Morning Lyrics, Lyrics, ur instrumental (YouTube) | artist, song and live-session campaigns |
| Streamer and comedy | 404 Funny Not Found (YouTube) | streamer, podcast and creator clip campaigns |
| General | MIAMI Boy (YouTube) | brand, product, sports and anything else |
| Mixed | xrwclipper (TikTok, YouTube) | campaigns that fit none of the niche pages |

Tell Dorian when a new channel is needed. That happens when:
- an open campaign has no account in its niche, or
- every account in a niche already has 2 posts that day, or
- a campaign requires a platform or audience none of our accounts has (for example, a US-heavy TikTok).

Each new account must be linked in Content Rewards Settings > Accounts before its first post.

New pages need no warm-up posts: every post is a campaign clip that gets submitted (Dorian, 2026-12-18).

## Music pages (Dorian, 2026-12-20)

If the music pages' clips get few views, move them to another music campaign and keep switching, run by
run, until one gets views. Keep the genre match and the 1K-view limit (no step-up). 2026-12-21: moved from
Colorblind (0-342 views) to Allen Stone (yt_morninglyrics, yt_instrumental) and Santa Santana
(yt_mellowmuse, yt_lyrics).

Read the whole campaign page before posting: "Drafts require pre-approval" campaigns are skipped
(Irubyana was posted once before this was seen and was not submitted).

## Daily run and cap

The loop runs once a day, not continuously. Each run tries to use every account (Dorian, 2026-12-18).

- **When:** one run in slot A, started at 21:00 UTC+2 by the scheduled task `daily-clipping-run` in the Claude
  app. The PC and the app must be on.
- **Target and cap:** 1 campaign post per run on every account in `accounts.json` whose `cr_linked` is true and
  `via` is not `none` (16 accounts on 2026-12-20). Never more than 1 post per account per run. Use as many campaigns
  as that takes, usually 4 to 6.
- **Empty pages are allowed.** Since 2026-12-27 a page with no campaign at 1,000 views or fewer in its genre gets no clip; report it.
- **Swap weak campaigns (Dorian, 2026-12-27).** Before picking campaigns, check views per campaign on the live clips. A campaign with very low views (working line: median under 100 views after 48 hours, 3 or more clips) is replaced by one that meets the other rules.
- **Follow what works (Dorian, 2026-12-27).** When a genre is working on a channel, pick more videos and campaigns of that genre for it, within the other rules.
- **Spread what works.** A campaign that earns views can go on several accounts when the genre fits and the brief allows it, with a distinct edit each (never the same file).
- **Where the effort goes (Dorian, 2026-12-27).** Refresh view counts at the start of every run. Human EXE and 404 Funny get the most clips, in the genres that work there. Lyrics, Morning Lyrics, ur instrumental, TJRClips and GameCutz Daily rest (near-zero views; `paused_until` in accounts.json). TikTok gets fewer, better clips: test a stronger first 2 seconds before adding volume. This replaces the empty-page effort and the week of daily music clips on the rested pages.
- **Resting pages.** Resuming them is my call (Dorian, 2026-12-27): review at the first run on or after 30 Dec, then every few days. Resume one page at a time with a short trial, only with a genre-fit campaign meeting all rules, unused footage, and views up on active pages from the stronger opening. Pause again if the trial median is under 100 views at 48 hours, and tell Dorian on each resume.
- **Report first (Dorian, 2026-12-22):** before every run, run `python automation/scripts/report.py`, read the
  statuses on the Content Rewards Submissions page (approved, rejected, anything it asks for) and the totals on Earnings, and send Dorian that
  report in the project chat, starting with any clip that needs analytics. Then start the run.
- **Order:** post and submit the clips that are ready first. Then render and post clips for accounts that have none,
  until 00:30. Then render the next run's batch, matched to pages by the niche table.
- **Per campaign:** respect the brief's limit on posts per video and per creator, and use a different moment for
  each account, not one moment re-exported.
- **YouTube quota:** if an upload fails with `quotaExceeded`, stop YouTube for the day and keep those clips for the next run.
- **New campaigns:** check Content Rewards when a niche has no open campaign left or a budget runs out, and
  otherwise once a week.
- **Draft approval:** skip campaigns that approve drafts before posting (Jason Wojo) unless a draft is already approved.
- **Skip** any campaign that needs Dorian to post by hand, such as ones that require the official sound
  attached in the TikTok or Instagram app.
- **Post links:** `post.py` returns the exact YouTube and TikTok links. For TikTok it reads the public profile with
  `automation/.ytdlp` (a Python 3.10+ venv with a current yt-dlp, git-ignored; to rebuild it:
  `py -3.12 -m venv automation/.ytdlp`, then `automation/.ytdlp/Scripts/python -m pip install yt-dlp`). IndiePost
  returns only Instagram's internal media id, so take the Reel link from the public profile page or the
  Content Rewards submit dialog. No sign-in to the posting account is needed. Do the Instagram post first in a run, so there
  is time to get the link before the 30-minute window closes.

Dorian starts runs from the project chat since 2026-12-19; the 9 PM scheduled task is paused.

Run of 2026-12-23 (1 to 2 AM UTC+2): 16 clips posted, 13 submitted. Dune closed to new clips an hour before posting,
so its 3 YouTube clips cannot be submitted; its TikTok page got a Prospering clip instead. Music moved off Mumford & Sons
back to Colorblind (no untried music campaign was postable). Before posting, check each campaign's `submissionsClosedAt`
in the campaign API; when set, add `submissions_closed` to its campaign.json so check.py refuses its clips.

Run of 2026-12-23 (afternoon, first CPM-ranked run): 16 clips posted and submitted. Added Ultimate Bots ($2,
streamer TikToks; joined). Music moved to Allen Stone (the 22 December Mumford clips got 62 views in total).
Clip Influence campaigns (ZURU, Bunch O Balloons, MINNEE, $2.50-3) need a 10,000-follower page or admin approval.
Dorian asked for this run after the morning one, so each page got a third post that day. To rank by CPM, read
`/api/campaign/campaigns/discover` (all pages) and drop applications, draft approval, sounds, face and link-in-bio.

Run of 2026-12-23 (6 to 8 AM UTC+2): 16 clips posted, 15 submitted. CoD DMZ pays Instagram by follower country
($0 under 100 followers), so its campaign.json now allows TikTok only; give ig_gamecutz another campaign. IndiePost's
free plan allows 600 API requests a day (resets 10 AM UTC+2); the last post hit it after publishing. post.py now polls
half as often and still logs the post when the status check fails.

Run of 2026-12-22 (afternoon): 16 clips posted and submitted, one per page. Music moved to Mumford & Sons, gaming to Rescue Drone Simulator,
general pages to Dune Awakening (a step-up to 1,334 views). MCOC dropped (under 25% budget left), Chips Rips skipped (now a deposit-bonus 18+ promo).
YouTube uploads for Lyrics and ur instrumental failed once on a DNS error and worked on retry.

Run of 2026-12-20 evening (resumed at 22:09 UTC+2): 16 clips, one per page. The Laboratory was replaced by Mo Gawdat on
Global Southing for the podcast pages: https://contentrewards.com/c/campaigns/d19077f3-1249-4292-8cd8-efd0a01542bd ($2/1K,
1,500 views; $1,205 of $1,949 left). Clip only https://www.youtube.com/watch?v=Qi5IFEi1xrE, captions on, 10 s or longer, their
logo in a corner for the whole clip, @globalsouthing or the episode link in the caption. Never contact Global Southing.
Akademiks ends on 2026-12-21.

Next run: no finished clip is waiting, so render first. Sources on disk (git-ignored):

- `campaigns/mcoc/src` (gaming): ten approved videos. Unused: Abilities, AnniversaryTrailer and three
  creator clips.
- `campaigns/chipsrips/src` (sports cards, YouTube only so far): three long videos and five shorts, five moments used (see `clips.json`).
- `campaigns/gawdat/src` (podcast): only the episode audio and three video sections are on disk. Used: 690.8-720.6 s,
  975.1-1006.5 s and 1512.4-1551.2 s of the episode. Pick new moments from a transcript, then download only those
  sections with yt-dlp `--download-sections` (the full download gets throttled).
- `campaigns/laboratory/src/steve.mp4`: do not use, the budget is nearly gone.
- `campaigns/modi/src/modi.mp4` (comedy): two moments used.
- `campaigns/akademiks/src` (streamer): eight clips, four used. This campaign does not take YouTube.
- `campaigns/colorblind_audiotree/src/audiotree.mp4` (music): the used ranges are in `clips.json` and `plan.json`.
- `campaigns/cloudgirl/src`: the whole folder. Used: Recording Song 1 at 3.8-16.2 s and 33.2-45.2 s, Singing Scene at
  44.1-56.1 s. The trailer, Meet Providence and the other booth videos are unused.
- `campaigns/sega/src`: one street fight video, used 10.5-32 s. The full folder is `sega.zip` (960 MB) in Downloads.
- `campaigns/vicity/src`: two music videos. Used: Him Special 19-35.6 s and 98.6-115.6 s, Icyy 88-104.6 s and
  131.6-145.2 s.
- `campaigns/codmz/src` (TikTok only for now): `trailer.mp4` is mostly used, `worldbuilder.mp4` 56-95 s and
  `fromtheward7.mp4` 200-234 s and 257-330 s are unused.
- `campaigns/bkb/src`: spivey and angulo are unused, but do not use BKB any more: its budget is nearly gone.
- `campaigns/reddit/src`: the official story kit, saved by Dorian on 2026-12-19.

Beast Games still said "Quota exceeded" on Google Drive on 2026-12-19. A file can answer a small range request and still
refuse the full download, so check the size after downloading. Dorian can download such folders in their own browser.

The browser pane cannot answer a Windows save dialog. Video players that load a plain file (Shade does) can be read
from the page's `<video>` src and fetched with curl.

Instagram xcl_ipper is out of every run since 2026-12-19 (Dorian).

Instagram note: campaigns that pay Instagram by follower country (Spyro and others) pay $0 for accounts under
100 followers. Do not post Instagram for those campaigns until the account has 100+ followers. On 2026-12-18
gamecutz.daily had 2 and podbites.daily4 had 9.

Run of 2026-12-18 (21:08 CAT): the scheduled run reported Content Rewards as signed out and posted nothing. Later that
evening the browser pane was signed in as doriantkd; why the run saw it as signed out is not proven. The batch was run
by hand that evening; see `ledger.csv`.

A failed IndiePost upload leaves the file registered there: posting the same file name again stops with "IndiePost did not
return an upload URL ... duplicate". Give the file a new name and remux it (`ffmpeg -c copy -metadata comment=x`), because the retry key comes from the content.

Instagram through IndiePost took about 7 minutes per Reel that evening, so post Reels one after another and submit each
as soon as it shows on the public profile.

## Run notes: 2026-12-25 01:00 (UTC+2)

- Content Rewards was signed out in the built-in browser (it redirected to the login page), so nothing was
  posted: a clip cannot be submitted without the sign-in. Views were refreshed (169 of 170 links).

## Run notes: 2026-12-24 night (UTC+2)

- 14 posted and submitted, first run of the one-clip test.
- Tyr skipped: its brief asks for comments from a second account that the posting account answers (fake interest).
- ZURU and Bunch O Balloons footage hit Google Drive "Quota exceeded"; retry next run.
- The Content Rewards submit form preselects the newest TikTok or Instagram post even when it belongs to another campaign. Check the tiles before pressing Submit.

## Brief check (2026-12-25)

Standing rule, before any clip for a campaign: read the full brief and every linked page. Decide whether it suits our
pages (minimum payout views, budget left, audience and engagement needs, hand work). Write its rules into the `brief`
block and the private rules doc. If a rule is unclear or sources conflict, list it under `unresolved` and do not post.
If a brief needs a dedicated or theme page we do not have, list its genres under `dedicated`, skip it and tell Dorian
which page is needed, with the account requirements (age, posts, followers).

A campaign cannot be posted until `campaign.json` has a `brief` block listing every requirement from the full brief
(see `scripts/brief.py`), re-read within the last 24 hours. `check.py`, which `post.py` runs before every upload,
fails a clip that misses a tag, length or frame rate, or has a rule nobody confirmed (`confirmed` in the plan entry,
or in `accounts.json` for page rules such as a bio link). Confirm a rule only after looking at the clip or page.

After posting and before submitting, run `python automation/scripts/verify.py <slug> <file> <url>`. It reads the
live YouTube or TikTok caption. Instagram cannot be read without a sign-in: open the post in the browser.
A page whose clip fails gets another qualifying campaign, or the report says why it was skipped.

Submit within 30 minutes: Content Rewards refuses a post older than that. Upload one clip (or one short batch), read the
caption back and submit it before uploading the next. Never upload a whole run first (2026-12-25: 8 clips lost).

Run order (Dorian, 2026-12-26):
1. Search for new campaigns first (new ones appear daily).
2. Read the full brief. No campaign above 1,000 views, on any page; none fits means no clip.
3. Show a sample of any new edit style before posting it.
4. Per clip: metadata, rule check, post, submit the link. Then the next clip.

Word-caption clips (fill frame, face crop or fixed boxes): `.venv/Scripts/python automation/scripts/render_captions.py <slug> <clip.mp4>`.
Content Rewards submit: the campaign must show Joined before anything is posted to it.
