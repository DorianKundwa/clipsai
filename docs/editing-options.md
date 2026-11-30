# Fonts, looks and master exports

The campaign work made three things obvious: the type has to be chosen per
platform, a hook is a designed card rather than a line of text, and a clip is
only finished once it is encoded to a delivery spec. Those are now part of the
library, the Studio and the web pipeline.

## Fonts

Three Open Font License faces ship in `clipsai/fonts` (Montserrat ExtraBold,
Archivo Black, Noto Serif Bold), plus the common system faces (Arial, Arial
Black, Impact, Georgia).

```python
from clipsai.typography import available_fonts, font_family, load_font, resolve_font

available_fonts()            # menu entries: key, label, family, bundled
resolve_font("archivo-black")  # path for Pillow
font_family("archivo-black")   # family name for libass
load_font(72, "noto-serif")    # PIL font
```

Bundled faces are passed to libass with `fontsdir`, so a preview and a burn use
the same file instead of silently falling back to DejaVu. A preset may also name
any family installed on the host (`"Helvetica Neue"`); the caption renderer
passes the name through unchanged.

## Caption presets and per-render overrides

| preset | look |
| --- | --- |
| `bold` | white caps, yellow active word (default) |
| `kinetic` | Montserrat ExtraBold 52 px, yellow active word that pops, 5-word lines |
| `shorts` | larger kinetic type for fast cuts |
| `clean` | sentence case, thin outline, no highlight |
| `lime` | lime active word |
| `pill` | purple box |
| `boxed` | black type in a yellow box |
| `impact` | Archivo Black caps on a thick outline |
| `editorial` | Noto Serif Bold, sentence case, documentary feel |
| `oneword` | one giant word at a time |

Any preset can be overridden for one render without defining a new class:

```python
from clipsai import build_cues, burn_captions

cues = build_cues(transcription, 12.0, 42.0, preset="kinetic")
burn_captions(
    "clip.mp4", cues, "clip_captioned.mp4",
    preset="kinetic",
    font="archivo-black",
    font_size=58,
    position="center",   # bottom | center | top
    pop=True,            # scale the spoken word
)
```

`position` selects the ASS anchor and its default margin: bottom (2, 110 px),
center (5), top (8, 120 px) for a 1080×1920 frame. Sizes and margins scale with
the target height.

## Hook cards

`render_hook_png` now takes a kicker (a smaller question above the hook), a font,
and the campaign `card` style: a dark plate, a yellow rule across the top, the
kicker in white and the payoff in yellow.

```python
from clipsai.ai.hooks import burn_hook, render_hook_png

image = render_hook_png(
    "Coolest white boy since Mac Miller",
    width=1080,
    style="card",
    kicker="Who knew Ad-Rock's son could rap?",
    font="montserrat-extrabold",
)
image.save("hook.png")
burn_hook("clip.mp4", "Coolest white boy since Mac Miller", "out.mp4",
          style="card", position="upper", font="montserrat-extrabold",
          kicker="Who knew Ad-Rock's son could rap?",
          start=0.0, end=4.0, fade=0.2)
```

`position` is one of `top`, `upper`, `center`, `lower`, `bottom`; `upper` is the
17% band used on the campaign clips. `start`/`end` keep the hook an opening
card instead of covering the whole clip, and `fade` softens the edges.

## Master export profiles

A profile is size, frame rate, bitrate, audio and loudness. `shorts` is the
campaign master: 1080×1920, 60 fps, H.264 ~12 Mbps CBR, AAC 48 kHz 192 kbps,
−14 LUFS, true peak −1.5 dBTP.

| key | target |
| --- | --- |
| `shorts` | 1080×1920 · 60 fps · 12 Mbps |
| `reels` | 1080×1920 · 30 fps · 10 Mbps · ≤ 90 s |
| `tiktok` | 1080×1920 · 30 fps · 10 Mbps |
| `youtube` | 1920×1080 · 30 fps · 12 Mbps |
| `square` | 1080×1080 · 30 fps · 8 Mbps |

```python
from clipsai.render import export_clip, finish_clip, verify_output

export_clip("clip.mp4", "master.mp4", "shorts", pad="blur", grade="warm")
report = verify_output("master.mp4", "shorts")
report["ok"]           # every check passed
report["checks"]       # resolution, fps, codecs, duration, LUFS, true peak
```

`pad` controls what happens when the source aspect does not match:

* `blur` (default) fills the frame with a blurred copy of the picture — no black
  bars, and the same trick the 4:5 masters needed;
* `crop` fills the frame and crops the edges;
* `black` fits the picture inside a black frame.

`finish_clip` is the one-pass master: grade → punch-ins → hook → captions, then
the platform encode. Burning the hook and captions in the same encode as the
grade avoids stacking two or three lossy generations.

```python
finish_clip(
    "clip_vertical.mp4", "clip_final.mp4", "shorts",
    pad="blur", grade="punchy",
    punch_ins=[1.0, 3.5],              # 102% → 108% cadence
    cues=cues, caption_preset="kinetic",
    hook_png="clip_hook.png", hook_seconds=4.0,
)
```

## Colour, punch-ins and crop

`GRADES` provides `none`, `warm`, `cool`, `punchy`, `film` and `mono`.
`build_punch_in_filter` turns a list of seconds into the campaign cadence.
`CropWindow(top, bottom, left, right)` (or the string `"0,0.28,0,0"`) removes a
fraction of each edge before reframing — the fix for sources with burned-in app
captions or a padded 4:5 band.

```python
from clipsai.render import CropWindow, finish_clip

finish_clip("reel.mp4", "master.mp4", "reels",
            crop=CropWindow(bottom=0.28), pad="blur")
```

## Effect types

The AI edit planner (and `build_filter_string`) now understands `warm`, `cool`,
`grain` and `shake` in addition to `zoom_in`, `punch_in`, `zoom_out`,
`zoom_pulse`, `color_pop`, `bw_moment`, `flash` and `vignette`. Zoom is still
refused when captions are already burned, because the zoom would crop them;
in the pipeline, use the master export stage so zooms and captions are composed
in the right order instead.

## In the Studio

* **Output & captions**: caption font, position, size (0 = preset), pop toggle.
* **Master & look**: export profile, colour grade, punch-in cadence, source crop.
* **Delivery, brand & audio**: fill mode, auto band detection, safe zones, the
  QA gate, extra platform variants, loudness, music bed, brand kit, glossary,
  caption guards and schedule spacing.
* **Packaging & publishing**: hook style, position, font, on-screen seconds and
  an optional kicker.
* **Preview & hooks**: five looks from one frame, and hook A/B variants.

The `Master export` stage composes every layer in one encode — grade, AI
effects, punch-ins, hook card, handle watermark and captions — from the cleanest
render (the reframed clip, not the already-burned one). It writes
`clip_<n>_final.mp4`, optional variants such as `clip_<n>_final_reels.mp4`, and
publishing prefers the primary file. The web pipeline exposes the same fields
through `GET /api/pipeline/options` and the job config endpoints.

## Automatic band and crop detection

`clipsai.analysis.detect_crop_window` runs ffmpeg's `cropdetect` over the first
seconds of a clip and returns a `CropWindow` for the picture inside black
letterbox or pillarbox bands. Enable **Auto-detect the picture band** instead of
measuring the crop by hand. It keeps the largest picture rectangle it sees, so a
full-frame scene (or a dark shot that reads as a band) never makes it cut real
picture, and a detection that would leave less than 35% of the frame is ignored.

```python
from clipsai.analysis import detect_crop_window
window = detect_crop_window("reel.mp4")   # CropWindow(top=0.09, bottom=0.09, ...)
```

## Audio-aware punch-ins and selection

`clipsai.analysis.energy_peaks` decodes a mono RMS envelope and returns the
loudest moments, so punch-ins land on the beat of a sentence rather than on a
2.5s metronome. Set **Punch-in timing** to `energy`. With **Audio selection**
(`audio_selection=True`) the clip finder keeps the loudest candidates instead of
the first N, which is usually where the laughter, applause or punchline is.

## Delivery gate

The `Master export` stage runs `verify_output` on every file it writes:
resolution, frame rate, codecs, sample rate, duration, integrated loudness and
true peak against the export profile. A file that fails is reported with the
expected and measured value and the stage fails, so a bad master is never
published. Turn it off with `verify_master=False`.

## Platform-safe layout and variants

`clipsai.safezones` holds the fraction of each edge covered by TikTok's rail,
Reels' caption card, Shorts' UI and so on. With **Keep text out of platform UI**
the caption margin and hook anchor are clamped inside that band, per profile.

Extra profiles (`extra_profiles=("reels", "tiktok")`) render additional
variants from the same composition, each verified against its own spec.

## Brand kits

A brand kit is one JSON file that supplies the look and the publish rules:

```json
{
  "name": "8lanco",
  "handle": "@8lanco",
  "font": "archivo-black",
  "caption_preset": "shorts",
  "caption_position": "bottom",
  "hook_style": "card",
  "grade": "warm",
  "watermark": "handle.png",
  "hashtags": ["#8lanco", "#newmusic"],
  "banned_words": ["free", "guaranteed"],
  "required_phrases": ["out now"],
  "max_seconds": 60,
  "loudness": -14,
  "captions_required": true,
  "brand_lock": true
}
```

`BrandKit.apply` fills pipeline settings the kit names, `append_hashtags`
completes the caption, and `compliance_report` returns pass/fail checks. With
`brand_lock` a failing clip is held back from publishing with the reason shown.

## Transcript review: glossary, fillers, lyrics guard

`clipsai.captions.review` rewrites the transcript before captions are burned:

* **Glossary** — a JSON object or `wrong => right` lines, including multi-word
  phrases (`mac miller => Mac Miller`).
* **Fillers** — drops `um`, `uh`, `erm`, `hmm` and friends.
* **Lyrics guard** — flags any cue whose words are mostly absent from the
  transcript window. This is the misheard-lyric failure mode caught before it
  reaches the file. Every caption render writes `<prefix>.review.json`.

## Montage shot lists

`clipsai.montage` cuts several moments of one source into a single clip with
crossfades, from a shot list:

```text
0.0,3.2,hook
12.4,18.0,photo panel
31.0,38.5,payoff
```

```python
from clipsai.montage import build_montage
build_montage("talk.mp4", "shots.txt", "montage.mp4", crossfade=0.3)
```

`POST /api/montage` exposes the same render to the web UI.

## Instant looks and hook A/B

`clipsai.previews.look_previews` renders one frame per named look (campaign,
punch, cinema, mono, clean) through the real master graph, and
`render_hook_variants` writes each hook wording plus a review sheet.

* `POST /api/pipeline/preview/look` → base64 frames
* `POST /api/pipeline/hooks/variants` → variants and a sheet
* Studio tab **Preview & hooks** → galleries

## Music beds with ducking

`clipsai.audio_bed.music_chain` loops a track under the clip, ducks it with a
sidechain compressor while the speaker talks, and normalises the mix. Pass
`music=` to `finish_clip` (or fill **Music bed path** in the Studio) and the bed
is mixed in the same single pass as the picture.

## Campaign scheduling

Set `schedule_spacing_hours` or `schedule_posts_per_day` and the publish stage
uploads each master once, then hands the posts to IndiePost's `schedule_batch`
with `{start, timezone, spacingHours | postsPerDay}`. No per-clip post call.

## Resumable jobs, queue and cancel

Every job writes its state to `manifest.json`, and `JobStore.get()` rehydrates a
job left by an earlier server run, so finishing or publishing survives a
restart. `JobStore.enqueue(job_id, stages)` queues stages on a small worker pool
(`JobStore(max_workers=1)` by default, so two masters never fight for the same
encoder), `queue_state()` reports stage, fraction and message, and
`cancel(job_id)` stops at the next safe point. Queued runs publish progress into
the same live events a foreground run uses, so the Studio progress bar moves for
them too.

* `POST /api/pipeline/queue` — enqueue a job
* `GET /api/pipeline/queue` — queue snapshot
* `POST /api/pipeline/jobs/<id>/cancel` — cancel

## Same loudness across a batch

`render.match_loudness_file` measures a finished master and, when it is off the
target, re-encodes only the audio with a correcting gain (the video stream is
copied) until it is within 0.3 LU. Enable **Match every clip to the same LUFS**
(`match_loudness`) and a batch lands on the same number instead of "close to"
it. Verification runs afterwards, so the report shows the matched value.

## True-peak ceiling

`loudnorm` caps peaks on the way in, but the AAC encode and the loudness-matching
gain can put inter-sample peaks back over the ceiling. Every finished master
therefore passes `render.cap_true_peak`, which measures the file and, only when
it is over the profile's dBTP limit (−1.5 dBTP by default), re-encodes the audio
with a small gain cut plus `alimiter` as a second net. The video stream is
copied, so the pass costs no picture quality. The report records the final true
peak and how much gain was taken; the delivery gate then checks it.

## Per-clip overrides

`clip_overrides` keys a small look set by clip index, so one campaign can grade
its lead clip differently without re-running everything:

```json
{"clip_overrides": {"0": {"grade": "warm", "hook_text": "Lead line", "hook_seconds": 3}}}
```

Allowed keys: font, grade, caption preset/position/pop, hook style/position/
seconds/text, pad, punch source, safe zones, loudness and music gain. Values are
validated against the same catalogues as the batch settings (an unknown key or
bad preset is a config error, not a render-time surprise), and the Studio shows
them as a per-clip table.

## Uploads, covers, waveform and timings

* `POST /api/pipeline/uploads` stores a brand kit, glossary or music bed in
  `outputs/.library/` and returns its path; the Studio's **Upload** buttons use
  it instead of asking for a typed path.
* `POST /api/pipeline/jobs/<id>/poster` renders cover frames from the same
  master graph (the primary profile plus 1:1 by default).
* `GET /api/pipeline/jobs/<id>/waveform` returns normalised peaks and the
  punch-in times, which the Studio draws as a waveform strip.
* `manifest.json` records `timings` per stage, shown in the job header.

## Media path allowlist

The path-taking preview and montage endpoints only read inside the project
folder and the user's home folder. Set `CLIPSAI_ALLOWED_ROOTS` (one path per
`os.pathsep`) to replace that list, for example to work from an external drive:

```bash
CLIPSAI_ALLOWED_ROOTS=/Volumes/Media python app.py
```

Paths outside the roots are refused with 403 instead of being rendered.
