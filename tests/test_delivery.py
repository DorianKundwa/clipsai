"""Tests for the delivery layer: analysis, brand, guard, montage, previews, queue."""

import json
import os
import subprocess
import time

import pytest

import shutil

from clipsai.analysis import detect_crop_window, energy_peaks, waveform
from clipsai.brand import BrandError, compliance_report, load_brand_kit
from clipsai.captions.captions import CaptionCue, CaptionWord
from clipsai.captions.review import (
    apply_glossary,
    drop_fillers,
    find_ungrounded_cues,
    parse_glossary,
    review_report,
)
from clipsai.montage import MontageError, build_montage, parse_shots
from clipsai.previews import hook_variants, look_previews
from clipsai.render import (
    RenderError,
    cap_true_peak,
    finish_clip,
    match_loudness_file,
    measure_loudness,
)
from clipsai.safezones import caption_margin, hook_y, safe_insets
from clipsai.workflow import JobStore, PipelineConfig, PipelineConfigError


def _run(command):
    subprocess.run(command, check=True, capture_output=True)


@pytest.fixture(scope="module")
def sample_video(tmp_path_factory):
    path = tmp_path_factory.mktemp("delivery") / "source.mp4"
    _run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=s=640x360:d=4:r=30",
            "-f", "lavfi", "-i", "sine=frequency=330:duration=4",
            "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            str(path),
        ]
    )
    return str(path)


def test_waveform_returns_normalised_peaks(sample_video):
    data = waveform(sample_video, bins=64)
    assert data["duration"] == pytest.approx(4.0, abs=0.3)
    assert data["peaks"] and max(data["peaks"]) == 1.0
    assert all(0.0 <= peak <= 1.0 for peak in data["peaks"])


def test_match_loudness_file_pulls_a_master_onto_the_target(tmp_path, sample_video):
    target = tmp_path / "clip.mp4"
    shutil.copyfile(sample_video, target)
    before = measure_loudness(str(target))["integrated"]
    target_lufs = round(before - 3.0, 1)
    report = match_loudness_file(str(target), target_lufs)
    assert report["attempts"] >= 1
    assert abs(report["integrated"] - target_lufs) <= 0.6


def test_true_peak_cap_pulls_a_hot_master_under_the_ceiling(tmp_path):
    target = tmp_path / "hot.mp4"
    _run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=s=320x180:d=2:r=30",
            "-f", "lavfi", "-i", "sine=frequency=997:duration=2",
            "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-af", "volume=24dB", "-c:a", "aac",
            str(target),
        ]
    )
    before = measure_loudness(str(target))["true_peak"]
    assert before > -1.5, "fixture should start over the ceiling"

    report = cap_true_peak(str(target), -1.5)
    assert report["capped"] is True
    assert report["attempts"] >= 1
    assert report["gain_db"] < 0
    assert report["true_peak"] <= -1.4
    # The picture is stream-copied, so it still probes as the same H.264 file.
    from clipsai.render import _probe

    assert _probe(str(target))["video_codec"] == "h264"


def test_per_clip_overrides_apply_without_touching_the_batch():
    config = PipelineConfig(export_profile="shorts", grade="none", captions=True)
    config.clip_overrides = {
        "1": {"grade": "warm", "hook_seconds": 2.0, "hook_text": "Lead"}
    }
    config.validate()
    override = config.for_clip(1)
    assert override.grade == "warm"
    assert override.hook_seconds == 2.0
    assert config.for_clip(0) is config
    assert config.hook_text_for(1) == "Lead"
    assert config.hook_text_for(0) == ""


def test_per_clip_overrides_reject_unknown_or_invalid_values():
    with pytest.raises(PipelineConfigError) as unknown:
        PipelineConfig(clip_overrides={"0": {"filter": "vhs"}}).validate()
    assert "unknown override" in str(unknown.value)
    with pytest.raises(PipelineConfigError) as invalid:
        PipelineConfig(clip_overrides={"0": {"caption_preset": "neon"}}).validate()
    assert "caption preset" in str(invalid.value)


def test_crop_detection_finds_the_picture_inside_black_bands(tmp_path):
    path = tmp_path / "letterboxed.mp4"
    _run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=s=320x240:d=1:r=30",
            "-vf", "pad=320:360:0:60:black",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(path),
        ]
    )
    window = detect_crop_window(str(path))
    assert window is not None
    assert window.top == pytest.approx(60 / 360, abs=0.02)
    assert window.bottom == pytest.approx(60 / 360, abs=0.02)
    assert window.left == 0 and window.right == 0


def test_crop_detection_keeps_the_full_frame_when_one_scene_fills_it(tmp_path):
    """A full-frame scene followed by a letterboxed one must not be cropped:
    cutting real picture is worse than leaving a band for the blur pad."""
    path = tmp_path / "mixed.mp4"
    _run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=s=320x360:d=1:r=30",
            "-f", "lavfi", "-i", "testsrc2=s=320x240:d=1:r=30",
            "-filter_complex",
            "[1:v]pad=320:360:0:60:black[p];[0:v][p]concat=n=2:v=1:a=0[v]",
            "-map", "[v]", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(path),
        ]
    )
    assert detect_crop_window(str(path)) is None


def test_crop_detection_ignores_a_tiny_picture_island(tmp_path):
    path = tmp_path / "island.mp4"
    _run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=s=100x100:d=1:r=30",
            "-vf", "pad=320:360:110:130:black",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(path),
        ]
    )
    assert detect_crop_window(str(path)) is None


def test_energy_peaks_land_on_the_loud_beat(tmp_path):
    path = tmp_path / "beats.m4a"
    _run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=6:sample_rate=8000",
            "-af", "volume=enable='between(t,2,2.6)':volume=8",
            "-c:a", "aac",
            str(path),
        ]
    )
    peaks = energy_peaks(str(path), count=3, min_gap=0.5)
    assert peaks, "expected the boosted window to register"
    assert any(1.9 <= moment <= 2.7 for moment in peaks)


def test_brand_kit_locks_the_look_and_completes_hashtags(tmp_path):
    kit_path = tmp_path / "brand.json"
    kit_path.write_text(
        json.dumps(
            {
                "name": "8lanco",
                "font": "archivo-black",
                "caption_preset": "shorts",
                "hook_style": "card",
                "hashtags": ["#8lanco", "#newmusic"],
                "banned_words": ["free"],
                "max_seconds": 45,
                "captions_required": True,
                "brand_lock": True,
            }
        ),
        encoding="utf-8",
    )
    kit = load_brand_kit(str(kit_path))
    assert kit is not None and kit.name == "8lanco"

    config = kit.apply(PipelineConfig())
    assert config.font == "archivo-black"
    assert config.caption_preset == "shorts"
    assert config.safe_zones is True

    caption = kit.append_hashtags("the record is out now")
    assert caption.endswith("#8lanco #newmusic")
    assert kit.append_hashtags(caption) == caption

    ok = compliance_report(kit, caption=caption, duration=30, has_captions=True)
    assert ok["ok"], ok["issues"]
    bad = compliance_report(kit, caption="free download", duration=90, has_captions=False)
    assert not bad["ok"]
    assert {item["name"] for item in bad["checks"] if not item["ok"]} >= {
        "banned words",
        "max duration",
        "captions",
    }

    with pytest.raises(BrandError):
        load_brand_kit(str(tmp_path / "missing.json"))


def test_brand_kit_rejects_unknown_look_values_and_normalises_tags(tmp_path):
    from clipsai.workflow import PipelineConfigError

    kit_path = tmp_path / "bad.json"
    kit_path.write_text(
        json.dumps(
            {
                "name": "bad",
                "caption_preset": "not-a-preset",
                "hook_style": "nope",
                "grade": "ultraviolet",
                "hashtags": ["8lanco"],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(BrandError) as excinfo:
        load_brand_kit(str(kit_path))
    message = str(excinfo.value)
    assert "caption_preset" in message and "grade" in message

    # The pipeline refuses the kit at config time instead of mid-render.
    with pytest.raises(PipelineConfigError):
        PipelineConfig(brand_kit=str(kit_path)).validate()

    kit_path.write_text(json.dumps({"name": "ok", "hashtags": ["8lanco"]}), encoding="utf-8")
    kit = load_brand_kit(str(kit_path))
    assert kit.hashtags == ("#8lanco",)


def test_safe_zones_push_text_out_of_the_app_chrome():
    insets = safe_insets("tiktok", 1080, 1920)
    assert insets["bottom"] > 250 and insets["right"] > 120
    assert caption_margin("bottom", insets, 1920, 110) > 110
    assert caption_margin("center", insets, 1920, 0) == 0
    y = hook_y(0.17, 300, 1920, insets)
    assert y >= insets["top"]
    assert y + 300 <= 1920 - insets["bottom"]


def test_glossary_and_filler_pass_rewrite_cues():
    cues = [
        CaptionCue(
            [
                CaptionWord("8lanco", 0.0, 0.3),
                CaptionWord("um", 0.3, 0.5),
                CaptionWord("mac", 0.5, 0.7),
                CaptionWord("miller", 0.7, 1.0),
            ]
        )
    ]
    mapping = parse_glossary("8lanco => Blanco\nmac miller => Mac Miller")
    assert apply_glossary(cues, mapping) == 3
    assert [word.text for word in cues[0].words] == ["Blanco", "um", "Mac Miller"]
    assert drop_fillers(cues) == 1
    assert cues[0].text == "Blanco Mac Miller"


def test_lyrics_guard_flags_text_that_was_never_said():
    class FakeTranscription:
        def get_word_info(self, start, end):
            return [
                {"word": "real", "start_time": 0.0, "end_time": 0.4},
                {"word": "words", "start_time": 0.4, "end_time": 0.8},
            ]

    good = [CaptionCue([CaptionWord("real", 0.0, 0.4), CaptionWord("words", 0.4, 0.8)])]
    invented = [CaptionCue([CaptionWord("sweet", 0.0, 0.4), CaptionWord("emotion", 0.4, 0.8)])]
    assert find_ungrounded_cues(good, FakeTranscription(), 0.0, 1.0) == []
    flagged = find_ungrounded_cues(invented, FakeTranscription(), 0.0, 1.0)
    assert len(flagged) == 1 and flagged[0]["text"] == "sweet emotion"
    report = review_report(invented, FakeTranscription(), 0.0, 1.0)
    assert report["ok"] is False


def test_montage_cuts_the_shot_list(tmp_path, sample_video):
    shots = parse_shots([{"start": 0.0, "end": 1.0}, {"start": 2.0, "end": 3.0}])
    assert [shot.duration for shot in shots] == [1.0, 1.0]
    out = tmp_path / "montage.mp4"
    report = build_montage(sample_video, shots, str(out), width=540, height=960, crossfade=0.25)
    assert out.is_file()
    assert report["shots"] == 2
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(out)],
        capture_output=True,
        text=True,
    )
    assert abs(float(probe.stdout.strip()) - 1.75) < 0.25
    with pytest.raises(MontageError):
        parse_shots("0,0.05")


def test_hook_variants_are_real_rewrites_and_render(tmp_path):
    from clipsai.previews import render_hook_variants

    variants = hook_variants("Coolest white boy since Mac Miller, and he can rap")
    assert variants[0].startswith("Coolest")
    assert len(variants) >= 2
    assert len(set(v.lower() for v in variants)) == len(variants)

    sheet = render_hook_variants(variants, str(tmp_path), width=540)
    assert os.path.isfile(sheet["sheet"])
    assert len(sheet["variants"]) == len(variants)


def test_look_previews_render_real_frames(tmp_path, sample_video):
    frames = look_previews(
        sample_video,
        str(tmp_path),
        at=1.0,
        looks=["campaign", "mono"],
        profile="square",
    )
    assert [frame["name"] for frame in frames] == ["campaign", "mono"]
    for frame in frames:
        assert os.path.getsize(frame["path"]) > 1000


def test_single_pass_master_composes_captions_hook_and_music(tmp_path, sample_video):
    from clipsai.ai.hooks import render_hook_png

    hook_png = tmp_path / "hook.png"
    render_hook_png("Coolest white boy since Mac Miller", width=1080).save(str(hook_png))
    music = tmp_path / "bed.m4a"
    _run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "sine=frequency=220:duration=4:sample_rate=44100",
            "-c:a", "aac", str(music),
        ]
    )
    cues = [CaptionCue([CaptionWord("HELLO", 0.2, 0.8)])]
    out = tmp_path / "master.mp4"
    finish_clip(
        sample_video,
        str(out),
        "square",
        pad="blur",
        grade="warm",
        cues=cues,
        caption_preset="kinetic",
        hook_png=str(hook_png),
        hook_seconds=1.5,
        hook_position="upper",
        music=str(music),
        loudness=-14.0,
    )
    assert out.is_file()
    assert (tmp_path / "master.ass").is_file()
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
         "-of", "csv=p=0", str(out)],
        capture_output=True,
        text=True,
    )
    assert "audio" in probe.stdout and "video" in probe.stdout


def test_finish_gate_rejects_an_invalid_master(tmp_path, sample_video, monkeypatch):
    from clipsai.workflow import media

    monkeypatch.setattr(
        media, "find_clips", lambda transcription, config: [_clip()]
    )

    def fake_finish(video, out, profile, **kwargs):
        with open(out, "wb") as handle:
            handle.write(b"not a video")
        return out

    monkeypatch.setattr("clipsai.render.finish_clip", fake_finish)
    store = JobStore(tmp_path / "outputs")
    job = store.create(
        PipelineConfig(
            source_path=sample_video,
            render_vertical=False,
            export_profile="shorts",
            verify_master=True,
        )
    )
    job.clips = [_clip()]
    job.selected = [0]
    job.trimmed = [sample_video]
    job.completed = {"trim"}
    result = job.run("finish")
    assert result.ok is False
    assert "delivery spec" in result.error
    with pytest.raises(RenderError):
        from clipsai.render import verify_output

        verify_output(str(tmp_path / "outputs" / job.id / "clip_0_final.mp4"), "shorts")


def test_restored_job_keeps_its_artifacts(tmp_path, sample_video):
    store = JobStore(tmp_path / "outputs")
    job = store.create(
        PipelineConfig(
            source_path=sample_video,
            render_vertical=False,
            export_profile="square",
            brand_kit="",
        )
    )
    job.clips = [_clip()]
    job.selected = [0]
    job.completed = {"transcribe", "find_clips", "trim", "finish"}
    job.final = {0: str(tmp_path / "clip_0_final.mp4")}
    job.final_reports = {0: {"square": {"ok": True, "checks": []}}}
    job._save_manifest()

    fresh = JobStore(tmp_path / "outputs")
    restored = fresh.get(job.id)
    assert restored is not None
    assert restored.id == job.id
    assert restored.config.export_profile == "square"
    assert "finish" in restored.completed
    assert restored.final[0].endswith("clip_0_final.mp4")
    assert restored.final_reports[0]["square"]["ok"] is True


def test_queue_runs_a_job_and_reports_its_state(tmp_path, sample_video):
    store = JobStore(tmp_path / "outputs")
    job = store.create(PipelineConfig(source_path=sample_video, render_vertical=False))

    from clipsai.workflow import StageResult

    job.run = lambda stage, progress=None: StageResult(stage=stage, ok=True)  # type: ignore
    store.enqueue(job.id, ["trim"])
    deadline = time.time() + 5
    while time.time() < deadline:
        state = store.queue_state()
        if state["jobs"][job.id]["status"] not in ("queued", "running"):
            break
        time.sleep(0.05)
    assert state["jobs"][job.id]["status"] == "done"
    assert state["jobs"][job.id]["results"][0]["stage"] == "trim"

    job2 = store.create(PipelineConfig(source_path=sample_video))
    assert store.cancel(job2.id) is True
    assert job2.cancel_requested is True
    assert job2.run("trim").error == "Cancelled."


def test_scheduled_publish_uploads_once_and_uses_the_batch_api(tmp_path, sample_video):
    class FakeBatchClient:
        def __init__(self):
            self.uploads = []
            self.batches = []

        def assert_ready(self):
            return None

        def upload_media(self, path):
            self.uploads.append(path)
            return "media-1"

        def schedule_batch(self, defaults, cadence, posts, idempotency_key=None):
            self.batches.append(
                {
                    "defaults": defaults,
                    "cadence": cadence,
                    "posts": posts,
                    "key": idempotency_key,
                }
            )
            return {"id": "batch-1"}

    client = FakeBatchClient()
    store = JobStore(tmp_path / "outputs")
    job = store.create(
        PipelineConfig(
            source_path=sample_video,
            render_vertical=False,
            export_profile="square",
            publish=True,
            platforms=("instagram",),
            schedule_spacing_hours=6,
            when="2026-12-01T10:00:00Z",
        ),
        publish_client=client,
    )
    job.clips = [_clip()]
    job.selected = [0]
    job.trimmed = [sample_video]
    job.final = {0: sample_video}
    job.completed = {"trim", "finish"}

    result = job.run("publish")
    assert result.ok is True, result.error
    assert client.uploads == [sample_video]
    batch = client.batches[0]
    assert batch["cadence"]["spacingHours"] == 6.0
    assert batch["cadence"]["start"] == "2026-12-01T10:00:00Z"
    assert batch["posts"][0]["mediaIds"] == ["media-1"]
    assert job.published[0]["batch"]["id"] == "batch-1"


def test_finish_stage_renders_variants_and_gates_them(tmp_path, sample_video):
    store = JobStore(tmp_path / "outputs")
    job = store.create(
        PipelineConfig(
            source_path=sample_video,
            render_vertical=False,
            export_profile="square",
            extra_profiles=("reels",),
            verify_master=True,
            safe_zones=True,
            loudness=-14,
        )
    )
    job.clips = [_clip()]
    job.selected = [0]
    job.trimmed = [sample_video]
    job.completed = {"trim"}

    result = job.run("finish")
    assert result.ok is True, result.error
    assert job.final[0].endswith("clip_0_final.mp4")
    assert job.variants[0]["reels"].endswith("clip_0_final_reels.mp4")
    assert job.final_reports[0]["square"]["ok"] is True
    assert job.final_reports[0]["reels"]["ok"] is True
    assert os.path.isfile(job.final[0])
    assert os.path.isfile(job.variants[0]["reels"])


def _clip():
    from clipsai.workflow.job import StoredClip

    return StoredClip(0.0, 2.0, 0.0, "", "", "")
