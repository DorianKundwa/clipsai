"""
Guided pipeline job: fixed stages, artifacts on disk, next-step options.

Stages: transcribe -> find_clips -> trim -> reframe -> captions -> package ->
publish. Each stage enforces its prerequisites, stores its artifacts under
``outputs/<job_id>/`` and returns a ``StageResult`` with the choices that make
sense next.
"""

# standard library imports
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path

# current package imports
from . import media
from .config import PipelineConfig

STAGES = (
    "transcribe",
    "find_clips",
    "trim",
    "reframe",
    "captions",
    "package",
    "finish",
    "publish",
)

STAGE_LABELS = {
    "transcribe": "Transcribe",
    "find_clips": "Find clips",
    "trim": "Trim clips",
    "reframe": "Reframe to vertical",
    "captions": "Add captions",
    "package": "AI packaging",
    "finish": "Master export",
    "publish": "Publish",
}

REQUIRES = {
    "transcribe": (),
    "find_clips": ("transcribe",),
    "trim": ("find_clips",),
    "reframe": ("trim",),
    "captions": ("trim",),
    "package": ("find_clips",),
    "finish": ("trim",),
    "publish": ("trim",),
}


_JOB_ID_RE = re.compile(r"^[0-9a-f]{10}$")
_CLIP_RENDER_RE = re.compile(r"^clip_(\d+)_(?:captions|hook|effects)\.mp4$")
_CLIP_PLAIN_RE = re.compile(r"^clip_(\d+)(?:_vertical)?\.mp4$")
_TEMP_FILE_RE = re.compile(r"^(?:\..*\.part|.*\.tmp)$")


def _dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def _disk_entry(path: Path, *, live: bool) -> dict:
    """Size and age of one job folder, using its manifest when it has one."""
    created = ""
    updated = ""
    manifest = path / "manifest.json"
    if manifest.is_file():
        try:
            with open(manifest, encoding="utf-8") as handle:
                data = json.load(handle)
            created = str(data.get("created") or "")
            updated = str(data.get("updated") or "")
        except (OSError, ValueError):
            pass

    files = 0
    size = 0
    for root, _dirs, names in os.walk(path):
        for name in names:
            try:
                size += os.path.getsize(os.path.join(root, name))
                files += 1
            except OSError:
                pass

    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0.0
    stamp = updated or created
    try:
        moment = datetime.fromisoformat(stamp) if stamp else datetime.fromtimestamp(mtime)
    except ValueError:
        moment = datetime.fromtimestamp(mtime)

    return {
        "job_id": path.name,
        "path": str(path),
        "size": int(size),
        "files": int(files),
        "created": created,
        "updated": moment.isoformat(timespec="seconds"),
        "age_days": round(max(0.0, (datetime.now() - moment).total_seconds() / 86400), 2),
        "live": bool(live),
    }


def _workspace_entry(path: Path, *, root_key: str) -> dict:
    """Size and age of one campaign workspace folder."""
    files = 0
    size = 0
    for root, _dirs, names in os.walk(path):
        for name in names:
            try:
                size += os.path.getsize(os.path.join(root, name))
                files += 1
            except OSError:
                pass
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0.0
    return {
        "name": path.name,
        "root": root_key,
        "path": str(path),
        "size": int(size),
        "files": int(files),
        "updated": datetime.fromtimestamp(mtime).isoformat(timespec="seconds"),
        "age_days": round(max(0.0, (datetime.now().timestamp() - mtime) / 86400), 2),
    }


class WorkflowError(Exception):
    """A pipeline stage could not complete."""


@dataclass
class StoredClip:
    """The few clip fields a restored job still needs."""

    start_time: float = 0.0
    end_time: float = 0.0
    score: float = 0.0
    hook: str = ""
    title: str = ""
    reason: str = ""


@dataclass
class StageResult:
    stage: str
    ok: bool
    message: str = ""
    error: str = ""
    artifacts: dict = field(default_factory=dict)
    options: "list[dict]" = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _write_json(path: Path, payload) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False, default=str)
    return str(path)


class PipelineJob:
    """One pipeline run: settings, artifacts and stage results."""

    def __init__(
        self,
        config: PipelineConfig,
        root: "str | Path",
        store: "JobStore | None" = None,
        llm_client=None,
        publish_client=None,
    ) -> None:
        self.id = uuid.uuid4().hex[:10]
        self.root = Path(root) / self.id
        self.root.mkdir(parents=True, exist_ok=True)
        self.config = config
        self._store = store
        self._llm = llm_client
        self._publish = publish_client
        self._lock = threading.Lock()
        self.created = datetime.now().isoformat(timespec="seconds")

        self.transcription = None
        self.clips: "list" = []
        self.selected: "list[int]" = []
        self.trimmed: "list[str]" = []
        self.reframed: "list[str]" = []
        self.reframed_by_index: "dict[int, str]" = {}
        self.captions: "list[dict]" = []
        self.packages: "list[dict]" = []
        self.final: "dict[int, str]" = {}
        self.final_reports: "dict[int, dict]" = {}
        self.variants: "dict[int, dict]" = {}
        self.published: "list[dict]" = []
        self.completed: "set[str]" = set()
        self.stage_state: "dict[str, dict]" = {}
        self.timings: "dict[str, float]" = {}
        self.transcript_file = ""
        self.cancel_requested = False
        self._save_manifest()

    # ------------------------------------------------------------------ #
    # Config / artifacts
    # ------------------------------------------------------------------ #

    def set_config(self, config: PipelineConfig) -> None:
        config.validate()
        source_changed = config.source_path != self.config.source_path
        transcript_changed = config.transcript_path != self.config.transcript_path
        self.config = config
        if source_changed or transcript_changed:
            self.reset()

    def reset(self) -> None:
        self.transcription = None
        self.clips = []
        self.selected = []
        self.trimmed = []
        self.reframed = []
        self.reframed_by_index = {}
        self.captions = []
        self.packages = []
        self.final = {}
        self.final_reports = {}
        self.variants = {}
        self.published = []
        self.completed = set()
        self.stage_state = {}
        self.timings = {}
        self.transcript_file = ""
        self.cancel_requested = False
        self._save_manifest()

    def _clip(self, index: int):
        return self.clips[index]

    def _ensure_transcription(self) -> None:
        """Re-read the saved transcript for a job restored after a restart."""
        if self.transcription is not None or not self.transcript_file:
            return
        if not os.path.isfile(self.transcript_file):
            return
        from clipsai import Transcription
        from clipsai.filesys.json_file import JSONFile

        self.transcription = Transcription(JSONFile(self.transcript_file))

    def request_cancel(self) -> None:
        """Ask the running stage to stop at the next safe point."""
        self.cancel_requested = True

    def _best_video(self, index: int) -> str:
        if self.final.get(index):
            return self.final[index]
        for group in (self.packages, self.captions, self.reframed):
            if group and isinstance(group[0], dict):
                for item in group:
                    if item.get("index") == index:
                        for key in ("effects", "hooked", "video"):
                            if item.get(key):
                                return item[key]
        if index in self.reframed_by_index:
            return self.reframed_by_index[index]
        # ``trimmed`` is parallel to ``selected``, not indexed by clip number:
        # clip 7 can be the first (only) file written to disk.
        if index in self.selected:
            position = self.selected.index(index)
            if position < len(self.trimmed):
                return self.trimmed[position]
        return ""

    def _clean_video(self, index: int) -> str:
        """Prefer un-hooked/un-captioned video for clean thumbnail frames."""
        if index in self.selected:
            position = self.selected.index(index)
            if position < len(self.trimmed) and self.trimmed[position]:
                return self.trimmed[position]
        if index in self.reframed_by_index and self.reframed_by_index[index]:
            return self.reframed_by_index[index]
        return self._best_video(index)

    def _reset_outputs(self, stage: str, include_stage: bool = False) -> None:
        """Forget the artifacts of ``stage`` (optionally) and of every later stage.

        Called after a successful stage to drop stale downstream output, and
        after a failed one so a half-written artifact cannot look complete.
        """
        start = STAGES.index(stage) + (0 if include_stage else 1)
        cleared = set(STAGES[start:])
        for name in cleared:
            self.completed.discard(name)
            self.stage_state.pop(name, None)
        if "transcribe" in cleared:
            self.transcription = None
        if "find_clips" in cleared:
            self.clips = []
            self.selected = []
        if "trim" in cleared:
            self.trimmed = []
        if "reframe" in cleared:
            self.reframed = []
            self.reframed_by_index = {}
        if "captions" in cleared:
            self.captions = []
        if "package" in cleared:
            self.packages = []
        if "finish" in cleared:
            self.final = {}
            self.final_reports = {}
            self.variants = {}
        if "publish" in cleared:
            self.published = []

    def clip_rows(self) -> "list[list]":
        """Rows for the UI clip table."""
        rows = []
        for index, clip in enumerate(self.clips):
            start = float(getattr(clip, "start_time", 0.0))
            end = float(getattr(clip, "end_time", 0.0))
            text = ""
            if self.transcription is not None:
                try:
                    chars = self.transcription.get_char_info(start, end)
                    text = " ".join(
                        "".join(str(c.get("char") or "") for c in chars).split()
                    )[:180]
                except Exception:  # noqa: BLE001 - table text is best effort
                    text = ""
            rows.append(
                [
                    index,
                    round(start, 2),
                    round(end, 2),
                    round(end - start, 2),
                    round(float(getattr(clip, "score", 0.0)), 1),
                    getattr(clip, "hook", ""),
                    getattr(clip, "title", ""),
                    text,
                ]
            )
        return rows

    # ------------------------------------------------------------------ #
    # Run
    # ------------------------------------------------------------------ #

    def run(self, stage: str, progress=None) -> StageResult:
        stage = str(stage or "").strip().lower()
        if stage not in STAGES:
            return StageResult(
                stage=stage,
                ok=False,
                error="Unknown stage '{}'. Choose one of: {}.".format(
                    stage, ", ".join(STAGES)
                ),
                options=self.next_options(),
            )
        if self.cancel_requested:
            self.cancel_requested = False
            return StageResult(
                stage=stage,
                ok=False,
                error="Cancelled.",
                options=self.next_options(),
            )
        missing = [name for name in REQUIRES[stage] if name not in self.completed]
        if missing:
            labels = ", ".join(STAGE_LABELS[name] for name in missing)
            return StageResult(
                stage=stage,
                ok=False,
                error="Run {} first.".format(labels),
                options=self.next_options(),
            )

        with self._lock:
            started = time.perf_counter()
            try:
                self.config.validate()
                handler = getattr(self, "_stage_" + stage)
                message, artifacts = handler(progress)
            except Exception as exc:  # noqa: BLE001 - surfaced to the UI
                logging.exception("Pipeline stage '%s' failed", stage)
                # Drop this stage's half-written artifacts and everything that
                # depended on them, so no stale file looks like a finished run.
                self._reset_outputs(stage, include_stage=True)
                self.stage_state[stage] = {
                    "ok": False,
                    "message": str(exc),
                    "at": datetime.now().isoformat(timespec="seconds"),
                }
                self._save_manifest()
                return StageResult(
                    stage=stage,
                    ok=False,
                    error=str(exc),
                    options=self.next_options(),
                )

            self._reset_outputs(stage)
            self.completed.add(stage)
            self.timings[stage] = round(time.perf_counter() - started, 2)
            self.stage_state[stage] = {
                "ok": True,
                "message": message,
                "at": datetime.now().isoformat(timespec="seconds"),
            }
            self._save_manifest()
            return StageResult(
                stage=stage,
                ok=True,
                message=message,
                artifacts=artifacts,
                options=self.next_options(),
            )

    def run_all(self, progress=None) -> "list[StageResult]":
        order = ["transcribe", "find_clips", "trim"]
        if self.config.render_vertical:
            order.append("reframe")
        if self.config.captions:
            order.append("captions")
        if self.config.package:
            order.append("package")
        if str(self.config.export_profile or "off") != "off":
            order.append("finish")
        if self.config.publish:
            order.append("publish")

        results = []
        for stage in order:
            if self.cancel_requested:
                self.cancel_requested = False
                results.append(
                    StageResult(
                        stage=stage,
                        ok=False,
                        error="Cancelled.",
                        options=self.next_options(),
                    )
                )
                break
            result = self.run(stage, progress=progress)
            results.append(result)
            if not result.ok:
                break
        return results

    # ------------------------------------------------------------------ #
    # Stage implementations
    # ------------------------------------------------------------------ #

    def _stage_transcribe(self, progress) -> "tuple[str, dict]":
        transcript_path = self.root / "transcript.json"
        if self.config.transcript_path:
            if not os.path.isfile(self.config.transcript_path):
                raise WorkflowError(
                    "Transcript file '{}' does not exist.".format(
                        self.config.transcript_path
                    )
                )
            from clipsai import Transcription
            from clipsai.filesys.json_file import JSONFile

            transcription = Transcription(JSONFile(self.config.transcript_path))
            transcription.store_as_json_file(str(transcript_path))
        else:
            if not self.config.source_path or not os.path.isfile(
                self.config.source_path
            ):
                raise WorkflowError("Choose a source video or an existing transcript.")
            transcription = media.transcribe_media(
                self.config.source_path,
                self.config,
                progress=progress,
            )
            transcription.store_as_json_file(str(transcript_path))

        self.transcription = transcription
        self.transcript_file = str(transcript_path)
        return (
            "Transcribed {:.1f}s of audio ({} words).".format(
                float(transcription.end_time), len(transcription.get_word_info())
            ),
            {"transcript": str(transcript_path)},
        )

    def _stage_find_clips(self, progress) -> "tuple[str, dict]":
        self._ensure_transcription()
        if self.transcription is None:
            raise WorkflowError("No transcription available.")
        clips = media.find_clips(self.transcription, self.config)
        if not clips:
            raise WorkflowError("No clips were found in this transcription.")
        self.clips = list(clips)
        self.selected = list(range(min(len(clips), int(self.config.top_n))))
        if getattr(self.config, "audio_selection", False) and self.config.source_path:
            # Loudest candidates first, but keep the table in transcript order so
            # clip numbers still match clips.json.
            try:
                from clipsai.analysis import rank_by_energy

                ranked = rank_by_energy(self.config.source_path, self.clips)
                chosen = [
                    index
                    for index, _clip, _energy in ranked[: int(self.config.top_n)]
                ]
                if chosen:
                    self.selected = sorted(chosen)
            except Exception:  # noqa: BLE001 - ranking is an optimisation
                logging.exception("Audio ranking failed; keeping transcript order")
        clips_path = self.root / "clips.json"
        _write_json(clips_path, [self._clip_record(c) for c in self.clips])
        return (
            "Found {} clip(s); selected {} for export.".format(
                len(self.clips), len(self.selected)
            ),
            {"clips": str(clips_path)},
        )

    def _stage_trim(self, progress) -> "tuple[str, dict]":
        if not self.config.source_path or not os.path.isfile(self.config.source_path):
            raise WorkflowError("A source video is required to trim clips.")
        if not self.selected:
            raise WorkflowError("No clips are selected.")
        trimmed = []
        for index in self.selected:
            clip = self._clip(index)
            out_path = self.root / "clip_{}.mp4".format(index)
            media.trim_clip(
                self.config.source_path,
                float(clip.start_time),
                float(clip.end_time),
                str(out_path),
            )
            trimmed.append(str(out_path))
        # Committed at the end: a failure halfway leaves ``trimmed`` untouched.
        self.trimmed = trimmed
        return (
            "Trimmed {} clip(s).".format(len(trimmed)),
            {"trimmed": list(trimmed)},
        )

    def _stage_reframe(self, progress) -> "tuple[str, dict]":
        if not self.config.render_vertical:
            raise WorkflowError(
                "Vertical rendering is disabled. Enable it in Output & captions."
            )
        if not self.trimmed:
            raise WorkflowError("Trim the clips first.")
        reframed = []
        reframed_by_index = {}
        for index, path in zip(self.selected, self.trimmed):
            out_path = self.root / "clip_{}_vertical.mp4".format(index)
            media.reframe_clip(path, str(out_path), self.config, progress=progress)
            reframed.append(str(out_path))
            reframed_by_index[index] = str(out_path)
        self.reframed = reframed
        self.reframed_by_index = reframed_by_index
        return (
            "Reframed {} clip(s) to {}.".format(len(reframed), self.config.aspect_ratio),
            {"reframed": list(reframed)},
        )

    def _stage_captions(self, progress) -> "tuple[str, dict]":
        self._ensure_transcription()
        if self.transcription is None:
            raise WorkflowError("No transcription available.")
        captions = []
        for index in self.selected:
            clip = self._clip(index)
            prefix = str(self.root / "clip_{}_captions".format(index))
            video_path = self._best_video(index) or None
            result = media.build_and_burn_captions(
                self.transcription,
                float(clip.start_time),
                float(clip.end_time),
                video_path,
                prefix,
                self.config,
            )
            result["index"] = index
            captions.append(result)
        self.captions = captions
        return (
            "Created captions for {} clip(s){}.".format(
                len(captions),
                " and translated them" if self.config.translate_to not in ("", "off") else "",
            ),
            {"captions": [c["video"] or c["srt"] for c in captions]},
        )

    def _stage_package(self, progress) -> "tuple[str, dict]":
        from clipsai.ai import (
            LLMClient,
            apply_edits,
            burn_hook,
            create_thumbnail,
            package_clip,
            suggest_edits,
            transcript_text,
        )

        self._ensure_transcription()
        if self.transcription is None:
            raise WorkflowError("No transcription available.")
        client = self._llm or LLMClient()
        client.assert_ready()
        packages = []

        for index in self.selected:
            clip = self._clip(index)
            start = float(clip.start_time)
            end = float(clip.end_time)
            metadata = package_clip(
                client,
                self.transcription,
                start,
                end,
                language=self.transcription.language or "en",
            )
            package_path = _write_json(
                self.root / "clip_{}_package.json".format(index), metadata
            )
            record = dict(metadata)
            record.update({"index": index, "package": package_path})

            video = self._best_video(index)
            clean_video = self._clean_video(index)
            hook_text = metadata.get("hook") or metadata.get("title") or ""

            if self.config.hook and hook_text and video:
                hooked = self.root / "clip_{}_hook.mp4".format(index)
                burn_hook(
                    video,
                    hook_text,
                    str(hooked),
                    style=self.config.hook_style,
                    position=self.config.hook_position,
                    font=self.config.hook_font,
                    kicker=self.config.hook_kicker,
                    start=0.0,
                    end=float(self.config.hook_seconds),
                )
                record["hooked"] = str(hooked)
                video = str(hooked)

            if self.config.thumbnail and hook_text and clean_video:
                thumb = self.root / "clip_{}_thumb.jpg".format(index)
                create_thumbnail(clean_video, hook_text, str(thumb), position="left")
                record["thumbnail"] = str(thumb)

            if self.config.effects and video:
                text = transcript_text(self.transcription, start, end)
                edits = suggest_edits(
                    client,
                    text,
                    duration=end - start,
                    language=self.transcription.language or "en",
                    has_captions=bool(self.captions),
                )
                if edits:
                    effects_path = self.root / "clip_{}_effects.mp4".format(index)
                    apply_edits(
                        video,
                        edits,
                        str(effects_path),
                        has_captions=bool(self.captions),
                    )
                    record["effects"] = str(effects_path)
                    record["edits"] = edits

            packages.append(record)

        self.packages = packages
        return (
            "Packaged {} clip(s) with AI copy{}.".format(
                len(packages), " and thumbnails" if self.config.thumbnail else ""
            ),
            {"packages": [p["package"] for p in packages]},
        )

    def _punch_times(self, video: str, duration: float, config=None) -> "list[float]":
        """Punch-in moments: the loud beats when asked, else the fixed cadence."""
        config = config or self.config
        if not config.punch_ins:
            return []
        if str(getattr(config, "punch_source", "cadence")) == "energy":
            try:
                from clipsai.analysis import energy_peaks

                peaks = energy_peaks(video, count=6)
                if peaks:
                    return peaks
            except Exception:  # noqa: BLE001 - fall back to the cadence
                logging.exception("Audio punch-in detection failed")
        punch_times = []
        moment = 1.0
        while moment < duration - 0.6 and len(punch_times) < 6:
            punch_times.append(round(moment, 2))
            moment += 2.5
        return punch_times

    def _master_cues(self, index: int, config=None):
        """Rebuild a clip's caption cues from the transcript, with cleanup."""
        config = config or self.config
        if not config.captions:
            return None
        self._ensure_transcription()
        if self.transcription is None:
            return None
        from clipsai.captions.captions import build_cues
        from clipsai.captions.review import (
            apply_glossary,
            drop_fillers,
            load_glossary,
        )

        clip = self._clip(index)
        try:
            cues = build_cues(
                self.transcription,
                float(clip.start_time),
                float(clip.end_time),
                preset=config.caption_preset,
            )
            glossary = load_glossary(getattr(config, "glossary", ""))
            if glossary:
                apply_glossary(cues, glossary)
            if getattr(config, "drop_fillers", False):
                drop_fillers(cues)
            cues = [cue for cue in cues if cue.words]
            return cues or None
        except Exception:  # noqa: BLE001 - fall back to the burned captions
            logging.exception("Could not rebuild captions for clip %s", index)
            return None

    def _stage_finish(self, progress) -> "tuple[str, dict]":
        """Compose every layer of each clip in one master pass, then verify it."""
        if str(self.config.export_profile or "off") == "off":
            raise WorkflowError(
                "Choose an export profile (Shorts, Reels, TikTok, YouTube or Square)."
            )
        if not self.selected:
            raise WorkflowError("No clips are selected.")

        from clipsai.analysis import detect_crop_window
        from clipsai.ai.hooks import render_hook_png
        from clipsai.brand import load_brand_kit
        from clipsai.render import (
            EXPORT_PROFILES,
            cap_true_peak,
            finish_clip,
            match_loudness_file,
            parse_crop,
            verify_output,
        )
        from clipsai.safezones import caption_margin, platform_for_profile, safe_insets

        kit = load_brand_kit(getattr(self.config, "brand_kit", ""))
        if kit:
            # The kit overrides validated settings, so the merged config has to
            # be validated again before anything is rendered with it.
            try:
                cfg = kit.apply(self.config).validate()
            except Exception as exc:  # noqa: BLE001 - surfaced as a stage error
                raise WorkflowError(
                    "Brand kit '{}' is not valid: {}".format(
                        kit.name or self.config.brand_kit, exc
                    )
                )
        else:
            cfg = self.config
        # The effective look is what the stage actually used, even when a brand
        # kit supplied it instead of the form.
        self.config = cfg

        primary = cfg.export_profile
        profiles = [primary] + [
            key for key in (cfg.extra_profiles or ()) if key != primary
        ]
        finals = {}
        variants = {}
        reports = {}
        watermark = kit.watermark if kit else ""

        for index in self.selected:
            clip = self._clip(index)
            duration = float(clip.end_time) - float(clip.start_time)
            base = self.reframed_by_index.get(index) or self._clean_video(index)
            if not base or not os.path.isfile(base):
                raise WorkflowError(
                    "Clip {} has no rendered video to finish.".format(index)
                )

            clip_cfg = cfg.for_clip(index)
            crop = parse_crop(clip_cfg.source_crop)
            if crop is None and getattr(clip_cfg, "auto_crop", False):
                crop = detect_crop_window(base)

            cues = self._master_cues(index, clip_cfg)
            effects = None
            record = next(
                (item for item in self.packages if item.get("index") == index), {}
            )
            if not cues and clip_cfg.captions:
                # The transcript is gone (an imported job): finish the render
                # that already carries the burned captions and effects.
                fallback = self._best_video(index)
                if fallback and os.path.isfile(fallback):
                    base = fallback
                effects = None
            elif getattr(clip_cfg, "effects", False):
                effects = record.get("edits") or None

            hook_text = (
                cfg.hook_text_for(index)
                or record.get("hook")
                or record.get("title")
                or ""
            )
            punch_times = self._punch_times(base, duration, clip_cfg)
            variants[index] = {}

            for profile_key in profiles:
                target = EXPORT_PROFILES[profile_key]
                insets = (
                    safe_insets(platform_for_profile(profile_key), target.width, target.height)
                    if getattr(clip_cfg, "safe_zones", False)
                    else None
                )
                margin_v = (
                    caption_margin(clip_cfg.caption_position, insets, target.height, 0)
                    if insets
                    else None
                )

                hook_png = None
                if clip_cfg.hook and hook_text:
                    png_path = self.root / "clip_{}_hook_{}.png".format(index, profile_key)
                    render_hook_png(
                        hook_text,
                        width=target.width,
                        style=clip_cfg.hook_style,
                        font=clip_cfg.hook_font or None,
                        kicker=clip_cfg.hook_kicker,
                    ).save(str(png_path))
                    hook_png = str(png_path)

                suffix = "" if profile_key == primary else "_" + profile_key
                out_path = self.root / "clip_{}_final{}.mp4".format(index, suffix)
                finish_clip(
                    base,
                    str(out_path),
                    profile_key,
                    pad=clip_cfg.pad,
                    grade=clip_cfg.grade,
                    crop=crop,
                    punch_ins=punch_times,
                    effects=effects,
                    cues=cues,
                    caption_preset=clip_cfg.caption_preset,
                    caption_font=clip_cfg.font,
                    caption_position=clip_cfg.caption_position,
                    caption_pop=clip_cfg.caption_pop,
                    caption_margin_v=margin_v,
                    hook_png=hook_png,
                    hook_seconds=float(clip_cfg.hook_seconds),
                    hook_position=clip_cfg.hook_position,
                    hook_fade=0.15,
                    watermark_png=watermark or None,
                    safe_insets=insets,
                    music=clip_cfg.music or None,
                    music_gain_db=float(clip_cfg.music_gain),
                    duck_music=bool(clip_cfg.music_duck),
                    loudness=float(clip_cfg.loudness) or None,
                )
                variants[index][profile_key] = str(out_path)
                if profile_key == primary:
                    finals[index] = str(out_path)

                if getattr(clip_cfg, "match_loudness", False):
                    target_lufs = float(clip_cfg.loudness or target.loudness)
                    try:
                        match_loudness_file(str(out_path), target_lufs)
                    except Exception as exc:  # noqa: BLE001 - surfaced as a stage error
                        raise WorkflowError(
                            "Clip {} could not be matched to {:g} LUFS: {}".format(
                                index, target_lufs, exc
                            )
                        )

                try:
                    peak = cap_true_peak(str(out_path), target.true_peak)
                except Exception as exc:  # noqa: BLE001 - surfaced as a stage error
                    raise WorkflowError(
                        "Clip {} could not be capped to {:g} dBTP: {}".format(
                            index, target.true_peak, exc
                        )
                    )

                if getattr(clip_cfg, "verify_master", False):
                    try:
                        report = verify_output(str(out_path), profile_key)
                    except Exception as exc:  # noqa: BLE001 - the gate is the point
                        raise WorkflowError(
                            "Clip {} did not meet the {} delivery spec: {}".format(
                                index, profile_key, exc
                            )
                        )
                    report["true_peak_cap"] = peak
                    reports.setdefault(index, {})[profile_key] = report
                    if not report["ok"]:
                        failed = "; ".join(
                            "{}: expected {}, got {}".format(
                                item["name"], item["expected"], item["actual"]
                            )
                            for item in report["checks"]
                            if not item["ok"]
                        )
                        raise WorkflowError(
                            "Clip {} did not meet the {} delivery spec: {}".format(
                                index, profile_key, failed
                            )
                        )

        self.final = finals
        self.variants = variants
        self.final_reports = reports
        message = "Mastered {} clip(s) to {}.".format(len(finals), primary)
        if len(profiles) > 1:
            message += " Variants: {}.".format(", ".join(profiles[1:]))
        if reports:
            message += " Delivery checks passed."
        return message, {"final": list(finals.values())}

    def _platform_options(self, title: str):
        from clipsai.publish import PlatformOptions

        vertical = self.config.aspect_ratio in ("9:16", "3:4", "4:5")
        return PlatformOptions(
            youtube_title=title,
            youtube_format=self.config.youtube_format,
            tiktok_privacy=self.config.tiktok_privacy,
            ai_generated=self.config.ai_generated,
            instagram_format="reel" if vertical else "post",
            facebook_format="reel" if vertical else "post",
        )

    def _publish_scheduled(self, client, planned, errors) -> "list[dict]":
        """Upload once and let IndiePost place the posts on its cadence."""
        from datetime import datetime, timezone

        posts = []
        uploaded = []
        for item in planned:
            try:
                media_id = client.upload_media(item["path"])
            except Exception as exc:  # noqa: BLE001 - report per clip
                errors.append("clip {}: upload failed: {}".format(item["index"], exc))
                continue
            if not media_id:
                errors.append("clip {}: upload returned no media id".format(item["index"]))
                continue
            uploaded.append(item)
            posts.append({"mediaIds": [media_id], "caption": item["caption"]})

        if not posts:
            return []

        start = str(self.config.when or "now")
        if start.strip().lower() in ("", "now"):
            start = datetime.now(timezone.utc).isoformat(timespec="seconds")
        cadence = {
            "start": start,
            "timezone": str(self.config.schedule_timezone or "UTC"),
        }
        if int(self.config.schedule_posts_per_day or 0) > 0:
            cadence["postsPerDay"] = int(self.config.schedule_posts_per_day)
        if float(self.config.schedule_spacing_hours or 0) > 0:
            cadence["spacingHours"] = float(self.config.schedule_spacing_hours)

        batch = client.schedule_batch(
            {"platforms": list(self.config.platforms)},
            cadence,
            posts,
            idempotency_key="clipsai-{}-batch".format(self.id),
        )
        return [
            {
                "index": item["index"],
                "path": item["path"],
                "title": item["title"],
                "platforms": list(self.config.platforms),
                "batch": batch,
                "scheduled_start": start,
                "compliance": item["compliance"],
            }
            for item in uploaded
        ]

    def _stage_publish(self, progress) -> "tuple[str, dict]":
        from clipsai.brand import compliance_report, load_brand_kit
        from clipsai.publish import IndiePostClient

        client = self._publish or IndiePostClient()
        client.assert_ready()

        kit = load_brand_kit(getattr(self.config, "brand_kit", ""))
        results = []
        errors = []
        planned = []

        for index in self.selected:
            path = self._best_video(index)
            if not path:
                errors.append("clip {}: no rendered file".format(index))
                continue
            record = next(
                (p for p in self.packages if p.get("index") == index), {}
            )
            caption = (
                self.config.publish_caption
                or record.get("tiktok_caption")
                or record.get("instagram_caption")
                or record.get("summary", "")
            )
            if kit:
                caption = kit.append_hashtags(caption)
            title = (
                self.config.youtube_title
                or record.get("title", "")
                or "ClipsAI short {}".format(index)
            )
            clip = self._clip(index)
            duration = float(clip.end_time) - float(clip.start_time)
            report = compliance_report(
                kit,
                caption=caption,
                hooks=(record.get("hook", ""), record.get("title", "")),
                duration=duration,
                has_captions=bool(self.config.captions),
            )
            locked = bool(self.config.brand_lock or (kit and kit.brand_lock))
            if not report["ok"] and locked:
                errors.append(
                    "clip {}: brand compliance: {}".format(
                        index, "; ".join(report["issues"])
                    )
                )
                continue
            planned.append(
                {
                    "index": index,
                    "path": path,
                    "caption": caption,
                    "title": title,
                    "compliance": report,
                }
            )

        scheduled = bool(
            float(getattr(self.config, "schedule_spacing_hours", 0.0) or 0) > 0
            or int(getattr(self.config, "schedule_posts_per_day", 0) or 0) > 0
        )
        if planned and scheduled:
            results = self._publish_scheduled(client, planned, errors)
        else:
            for item in planned:
                try:
                    result = client.publish_media(
                        item["path"],
                        self.config.platforms,
                        caption=item["caption"],
                        options=self._platform_options(item["title"]),
                        when=self.config.when,
                        job_id=self.id,
                        clip_index=item["index"],
                    )
                    result.update(
                        {
                            "index": item["index"],
                            "path": item["path"],
                            "title": item["title"],
                            "compliance": item["compliance"],
                        }
                    )
                    results.append(result)
                except Exception as exc:  # noqa: BLE001 - report per clip
                    errors.append("clip {}: {}".format(item["index"], exc))

        self.published = results
        if not results:
            raise WorkflowError(
                "Publishing failed: {}".format("; ".join(errors) or "no clips")
            )
        message = "Published {} clip(s) to {}".format(
            len(results), ", ".join(self.config.platforms)
        )
        message += " on a schedule." if scheduled else "."
        if errors:
            message += " Some clips were held back: {}".format("; ".join(errors))
        return message, {"published": results}

    # ------------------------------------------------------------------ #
    # Options / manifest
    # ------------------------------------------------------------------ #

    def next_options(self) -> "list[dict]":
        """Every stage with its availability after the current progress."""
        options = []
        for stage in STAGES:
            missing = [name for name in REQUIRES[stage] if name not in self.completed]
            done = stage in self.completed
            enabled = not missing and not done
            reason = ""
            if missing:
                reason = "Run {} first.".format(
                    ", ".join(STAGE_LABELS[name] for name in missing)
                )
            elif done:
                reason = "Already done."
            options.append(
                {
                    "stage": stage,
                    "label": STAGE_LABELS[stage],
                    "enabled": enabled,
                    "done": done,
                    "reason": reason,
                }
            )
        return options

    def next_enabled_stage(self) -> str:
        for option in self.next_options():
            if option["enabled"]:
                return option["stage"]
        return ""

    def _clip_record(self, clip) -> dict:
        record = {
            "start_time": round(float(clip.start_time), 3),
            "end_time": round(float(clip.end_time), 3),
        }
        if hasattr(clip, "score"):
            record.update(
                {
                    "predicted_score": float(getattr(clip, "score", 0.0)),
                    "viral_hook_text": getattr(clip, "hook", ""),
                    "video_title_for_youtube_short": getattr(clip, "title", ""),
                    "why": getattr(clip, "reason", ""),
                }
            )
        return record

    def manifest(self) -> dict:
        return {
            "job_id": self.id,
            "created": self.created,
            "updated": datetime.now().isoformat(timespec="seconds"),
            "config": asdict(self.config),
            "completed": sorted(self.completed, key=STAGES.index),
            "stages": self.stage_state,
            "clips": [self._clip_record(clip) for clip in self.clips],
            "selected": list(self.selected),
            "artifacts": {
                "transcript": str(self.root / "transcript.json")
                if self.transcription is not None
                else "",
                "clips": str(self.root / "clips.json") if self.clips else "",
                "trimmed": list(self.trimmed),
                "reframed": list(self.reframed),
                "captions": self.captions,
                "packages": [p.get("package", "") for p in self.packages],
                "final": list(self.final.values()),
                "final_reports": {str(k): v for k, v in self.final_reports.items()},
                "published": [
                    {
                        "index": r.get("index"),
                        "platforms": r.get("platforms"),
                        "external_ids": r.get("external_ids"),
                        "idempotency_key": r.get("idempotency_key"),
                        "media_id": r.get("media_id"),
                    }
                    for r in self.published
                ],
            },
            "variants": {str(k): v for k, v in self.variants.items()},
            "timings": dict(self.timings),
            "state": {
                "transcript": self.transcript_file,
                "selected": list(self.selected),
                "trimmed": list(self.trimmed),
                "reframed": list(self.reframed),
                "reframed_by_index": {
                    str(k): v for k, v in self.reframed_by_index.items()
                },
                "captions": self.captions,
                "packages": self.packages,
                "final": {str(k): v for k, v in self.final.items()},
                "published": self.published,
            },
        }

    def _save_manifest(self) -> str:
        return _write_json(self.root / "manifest.json", self.manifest())

    @classmethod
    def load(cls, folder: "str | Path", store: "JobStore | None" = None) -> "PipelineJob":
        """Rehydrate a job from its manifest so a restart can resume it."""
        folder = Path(folder)
        with open(folder / "manifest.json", encoding="utf-8") as handle:
            data = json.load(handle)

        known = {item.name for item in fields(PipelineConfig)}
        raw_config = {
            key: value
            for key, value in (data.get("config") or {}).items()
            if key in known
        }
        config = PipelineConfig(**raw_config).normalized()

        job = cls.__new__(cls)
        job.id = folder.name
        job.root = folder
        job.config = config
        job._store = store
        job._llm = None
        job._publish = None
        job._lock = threading.Lock()
        job.created = str(data.get("created") or "")
        job.transcription = None
        job.cancel_requested = False

        state = data.get("state") or {}
        artifacts = data.get("artifacts") or {}
        job.transcript_file = str(state.get("transcript") or artifacts.get("transcript") or "")

        job.clips = [
            StoredClip(
                start_time=float(record.get("start_time") or 0.0),
                end_time=float(record.get("end_time") or 0.0),
                score=float(record.get("predicted_score") or 0.0),
                hook=str(record.get("viral_hook_text") or ""),
                title=str(record.get("video_title_for_youtube_short") or ""),
                reason=str(record.get("why") or ""),
            )
            for record in (data.get("clips") or [])
        ]
        job.selected = [int(value) for value in (state.get("selected") or data.get("selected") or [])]
        job.trimmed = [str(value) for value in (state.get("trimmed") or artifacts.get("trimmed") or [])]
        job.reframed = [str(value) for value in (state.get("reframed") or artifacts.get("reframed") or [])]
        job.reframed_by_index = {
            int(key): str(value)
            for key, value in (state.get("reframed_by_index") or {}).items()
        }
        if not job.reframed_by_index and job.reframed:
            job.reframed_by_index = dict(zip(job.selected, job.reframed))
        job.captions = list(state.get("captions") or artifacts.get("captions") or [])
        job.packages = list(state.get("packages") or [])
        job.final = {
            int(key): str(value) for key, value in (state.get("final") or {}).items()
        }
        if not job.final:
            for path in artifacts.get("final") or []:
                match = re.search(r"clip_(\d+)_final\.mp4$", str(path))
                if match:
                    job.final[int(match.group(1))] = str(path)
        job.variants = {
            int(key): dict(value)
            for key, value in (data.get("variants") or {}).items()
        }
        job.final_reports = {
            int(key): value
            for key, value in (
                data.get("final_reports")
                or artifacts.get("final_reports")
                or {}
            ).items()
        }
        job.published = list(state.get("published") or artifacts.get("published") or [])
        job.completed = set(data.get("completed") or [])
        job.stage_state = dict(data.get("stages") or {})
        job.timings = {
            str(key): float(value)
            for key, value in (data.get("timings") or {}).items()
            if value is not None
        }
        return job


class JobStore:
    """In-process registry of pipeline jobs, keyed by id."""

    def __init__(
        self,
        root: "str | Path" = "outputs",
        workspaces: "dict[str, str | Path] | None" = None,
        *,
        max_workers: int = 1,
    ) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._jobs: "dict[str, PipelineJob]" = {}
        self._queue: "dict[str, dict]" = {}
        self._lock = threading.Lock()
        # A queue of real jobs: one worker by default, so two masters never
        # fight for the same encoder, and the Studio can raise the limit.
        self.max_workers = max(1, int(max_workers or 1))
        self.on_progress = None
        self._pending: "deque" = deque()
        self._wake = threading.Condition(self._lock)
        self._workers: "list[threading.Thread]" = []
        self.workspaces: "dict[str, Path]" = {
            str(key): Path(value)
            for key, value in (workspaces or {}).items()
            if str(value or "")
        }

    def create(self, config: PipelineConfig, **kwargs) -> PipelineJob:
        config.validate()
        job = PipelineJob(config, self.root, store=self, **kwargs)
        with self._lock:
            self._jobs[job.id] = job
        return job

    def get(self, job_id: str) -> "PipelineJob | None":
        """A live job, or one rehydrated from its manifest after a restart."""
        key = str(job_id or "")
        with self._lock:
            job = self._jobs.get(key)
        if job is not None:
            return job
        try:
            folder = self.path_for(key)
        except ValueError:
            return None
        if not (folder / "manifest.json").is_file():
            return None
        try:
            job = PipelineJob.load(folder, store=self)
        except Exception:  # noqa: BLE001 - a corrupt manifest is not a job
            logging.exception("Could not restore job %s", key)
            return None
        with self._lock:
            self._jobs.setdefault(job.id, job)
            return self._jobs[job.id]

    def all(self) -> "list[PipelineJob]":
        with self._lock:
            return list(self._jobs.values())

    # ------------------------------------------------------------------ #
    # Queue
    # ------------------------------------------------------------------ #

    def enqueue(self, job_id: str, stages=None) -> dict:
        """Run a job's stages in the background; returns the queue state."""
        job = self.get(job_id)
        if job is None:
            raise ValueError("Unknown job: {!r}".format(job_id))
        order = [str(name).strip().lower() for name in (stages or ()) if str(name).strip()]
        with self._lock:
            current = self._queue.get(job.id) or {}
            if current.get("status") in ("queued", "running"):
                raise ValueError("Job {} is already queued.".format(job.id))
            # A cancel left over from an earlier run must not kill this one.
            job.cancel_requested = False
            self._queue[job.id] = {
                "status": "queued",
                "stages": order or None,
                "results": [],
                "error": "",
                "started": "",
                "finished": "",
                "stage": "",
                "fraction": 0.0,
                "message": "Waiting for a worker...",
            }
            self._pending.append((job, order or None))
            self._wake.notify()
        self._ensure_workers()
        return self.queue_state()

    def _ensure_workers(self) -> None:
        """Start the pool on first use, never more than ``max_workers``."""
        with self._lock:
            while len(self._workers) < self.max_workers:
                worker = threading.Thread(
                    target=self._worker_loop,
                    daemon=True,
                    name="clipsai-queue-{}".format(len(self._workers) + 1),
                )
                self._workers.append(worker)
                worker.start()

    def _worker_loop(self) -> None:
        while True:
            with self._wake:
                while not self._pending:
                    self._wake.wait()
                job, stages = self._pending.popleft()
            if job.cancel_requested:
                job.cancel_requested = False
                with self._lock:
                    entry = self._queue.get(job.id)
                    if entry is not None:
                        entry.update(
                            {
                                "status": "cancelled",
                                "finished": datetime.now().isoformat(timespec="seconds"),
                            }
                        )
                continue
            self._run_queued(job, stages)

    def _run_queued(self, job: "PipelineJob", stages) -> None:
        def _progress(fraction: float, desc: str = "") -> None:
            try:
                value = max(0.0, min(1.0, float(fraction or 0.0)))
            except (TypeError, ValueError):
                value = 0.0
            with self._lock:
                entry = self._queue.get(job.id)
                if entry is not None:
                    entry["fraction"] = round(value, 4)
                    entry["message"] = str(desc or "")
            callback = self.on_progress
            if callback is not None:
                try:
                    callback(job.id, value, str(desc or ""))
                except Exception:  # noqa: BLE001 - progress is best effort
                    logging.exception("Queue progress callback failed")

        with self._lock:
            entry = self._queue.setdefault(job.id, {})
            entry.update(
                {
                    "status": "running",
                    "started": datetime.now().isoformat(timespec="seconds"),
                    "stage": "",
                    "fraction": 0.0,
                    "message": "",
                }
            )
        results = []
        try:
            if stages:
                for stage in stages:
                    with self._lock:
                        current = self._queue.get(job.id)
                        if current is not None:
                            current["stage"] = stage
                            current["message"] = STAGE_LABELS.get(stage, stage)
                    result = job.run(stage, progress=_progress)
                    results.append(result.to_dict())
                    if not result.ok:
                        break
            else:
                results = [
                    result.to_dict() for result in job.run_all(progress=_progress)
                ]
        except Exception as exc:  # noqa: BLE001 - reported in the queue state
            logging.exception("Queued job %s failed", job.id)
            with self._lock:
                self._queue[job.id].update(
                    {
                        "status": "error",
                        "error": str(exc),
                        "results": results,
                        "finished": datetime.now().isoformat(timespec="seconds"),
                    }
                )
            return

        cancelled = any(item.get("error") == "Cancelled." for item in results)
        failed = [item for item in results if not item.get("ok")]
        with self._lock:
            self._queue[job.id].update(
                {
                    "status": "cancelled" if cancelled else ("error" if failed else "done"),
                    "error": "" if not failed else str(failed[-1].get("error") or ""),
                    "results": results,
                    "finished": datetime.now().isoformat(timespec="seconds"),
                }
            )

    def queue_state(self) -> dict:
        """Snapshot of the background queue (no thread objects)."""
        with self._lock:
            jobs = {key: dict(value) for key, value in self._queue.items()}
            workers = len(self._workers)
            pending = len(self._pending)
        return {
            "jobs": jobs,
            "queued": sum(1 for item in jobs.values() if item.get("status") == "queued"),
            "running": sum(1 for item in jobs.values() if item.get("status") == "running"),
            "workers": workers,
            "max_workers": self.max_workers,
            "pending": pending,
        }

    def cancel(self, job_id: str) -> bool:
        """Ask a queued or running job to stop; returns whether it existed."""
        job = self.get(job_id)
        if job is None:
            return False
        job.request_cancel()
        with self._lock:
            entry = self._queue.get(job.id)
            if entry is not None and entry.get("status") == "queued":
                entry["status"] = "cancelling"
        return True

    # ------------------------------------------------------------------ #
    # Storage: per-job size, deletion, retention
    # ------------------------------------------------------------------ #

    def path_for(self, job_id: str) -> Path:
        """Folder of one job, rejecting ids that could escape ``root``."""
        job_id = str(job_id or "").strip()
        if not _JOB_ID_RE.match(job_id):
            raise ValueError("Invalid job id: {!r}".format(job_id))
        return self.root / job_id

    def delete(self, job_id: str) -> int:
        """Delete one job's folder, whether it is live or left from an old run.

        Returns the number of bytes freed.
        """
        path = self.path_for(job_id)
        with self._lock:
            entry = self._queue.get(str(job_id)) or {}
        if entry.get("status") in ("queued", "running", "cancelling"):
            raise ValueError(
                "Job {} is still running; cancel it before deleting.".format(job_id)
            )
        freed = _dir_size(path)
        with self._lock:
            self._jobs.pop(str(job_id), None)
            self._queue.pop(str(job_id), None)
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=False)
        return freed

    def disk_jobs(self) -> "list[dict]":
        """Every pipeline job folder on disk, newest first.

        Jobs live in memory only, so folders written by an earlier server run are
        listed here too: they are the ones that otherwise pile up unseen.
        """
        entries = []
        if not self.root.is_dir():
            return entries
        with self._lock:
            live_ids = set(self._jobs)
        for child in self.root.iterdir():
            try:
                if not child.is_dir() or not _JOB_ID_RE.match(child.name):
                    continue
            except OSError:
                continue
            entries.append(_disk_entry(child, live=child.name in live_ids))
        entries.sort(key=lambda e: (e["updated"], e["job_id"]), reverse=True)
        return entries

    def workspace_entries(self) -> "list[dict]":
        """Campaign workspaces: every non-job folder in the workspace roots.

        These are the hand-built campaign folders (``outputs/<campaign>``) and the
        scratch material behind them (``work/<project>``), which the pipeline
        never lists but which take most of the space in practice.
        """
        entries = []
        for root_key, base in self.workspaces.items():
            if not base.is_dir():
                continue
            for child in base.iterdir():
                try:
                    if not child.is_dir() or child.name.startswith("."):
                        continue
                    if _JOB_ID_RE.match(child.name):
                        continue
                except OSError:
                    continue
                entries.append(_workspace_entry(child, root_key=root_key))
        entries.sort(key=lambda e: e["size"], reverse=True)
        return entries

    def delete_workspace(self, root_key: str, name: str) -> int:
        """Delete one campaign workspace folder; returns the bytes freed."""
        base = self.workspaces.get(str(root_key or ""))
        if base is None:
            raise ValueError("Unknown workspace root: {!r}".format(root_key))
        name = str(name or "").strip()
        if not name or name in (".", "..") or "/" in name or "\\" in name:
            raise ValueError("Invalid workspace name: {!r}".format(name))
        base_resolved = base.resolve()
        target = (base_resolved / name).resolve()
        if target.parent != base_resolved:
            raise ValueError("Invalid workspace name: {!r}".format(name))
        if not target.is_dir():
            raise FileNotFoundError(str(target))
        freed = _dir_size(target)
        shutil.rmtree(target)
        return freed

    def usage(self) -> dict:
        """Disk footprint of the output root, its jobs, workspaces and free space."""
        jobs = self.disk_jobs()
        jobs_bytes = sum(job["size"] for job in jobs)
        workspaces = self.workspace_entries()
        try:
            total, _used, free = shutil.disk_usage(str(self.root))
        except OSError:
            total, free = 0, 0
        return {
            "root": str(self.root.resolve()),
            "jobs": jobs,
            "jobs_bytes": jobs_bytes,
            "jobs_count": len(jobs),
            "workspaces": workspaces,
            "workspaces_bytes": sum(item["size"] for item in workspaces),
            "workspace_roots": {key: str(path.resolve()) for key, path in self.workspaces.items()},
            "disk_total_bytes": int(total),
            "disk_free_bytes": int(free),
        }

    def cleanup(
        self,
        *,
        older_than_days: "float | None" = None,
        keep_latest: "int | None" = None,
        max_total_bytes: "int | None" = None,
        dry_run: bool = False,
        is_running=None,
    ) -> dict:
        """Delete old job folders according to a retention policy.

        The newest ``keep_latest`` jobs are always protected, as is anything a
        stage is currently writing. ``max_total_bytes`` keeps deleting the oldest
        removable job until the remaining jobs fit the budget.
        """
        jobs = self.disk_jobs()
        running = is_running or (lambda job_id: False)
        with self._lock:
            busy = {
                key
                for key, entry in self._queue.items()
                if entry.get("status") in ("queued", "running", "cancelling")
            }

        protected = {
            job["job_id"]
            for job in jobs
            if job["live"] and (running(job["job_id"]) or job["job_id"] in busy)
        }
        if keep_latest and keep_latest > 0:
            protected.update(job["job_id"] for job in jobs[: int(keep_latest)])

        removable = [job for job in jobs if job["job_id"] not in protected]
        doomed = []

        if older_than_days is not None and older_than_days >= 0:
            doomed.extend(
                job for job in removable if job["age_days"] >= float(older_than_days)
            )

        chosen = {job["job_id"] for job in doomed}
        if max_total_bytes is not None and max_total_bytes >= 0:
            remaining = sum(job["size"] for job in jobs if job["job_id"] not in chosen)
            for job in sorted(removable, key=lambda j: j["updated"]):
                if remaining <= max_total_bytes:
                    break
                if job["job_id"] in chosen:
                    continue
                chosen.add(job["job_id"])
                doomed.append(job)
                remaining -= job["size"]

        removed = []
        freed = 0
        for job in doomed:
            if not dry_run:
                try:
                    freed += self.delete(job["job_id"])
                except OSError as exc:  # noqa: BLE001
                    logging.warning("Could not delete job %s: %s", job["job_id"], exc)
                    continue
            else:
                freed += job["size"]
            removed.append(job)

        return {
            "removed": removed,
            "freed_bytes": int(freed),
            "kept": len(jobs) - len(removed),
            "dry_run": bool(dry_run),
            "policy": {
                "older_than_days": older_than_days,
                "keep_latest": keep_latest,
                "max_total_bytes": max_total_bytes,
            },
        }

    def compact(self, job_id: str, *, dry_run: bool = False) -> dict:
        """Drop intermediates a finished job no longer needs.

        Once a captioned / hooked / effects render exists for a clip, the plain
        trimmed cut and the silent vertical reframe that produced it are dead
        weight. Source uploads, transcripts, manifests and every final render are
        kept so the job still lists and publishes.
        """
        path = self.path_for(job_id)
        removed = []
        freed = 0
        if not path.is_dir():
            raise FileNotFoundError(str(path))

        renders = set()
        for child in path.iterdir():
            if not child.is_file():
                continue
            match = _CLIP_RENDER_RE.match(child.name)
            if match:
                renders.add(int(match.group(1)))

        targets = []
        for child in path.iterdir():
            if not child.is_file():
                continue
            if _TEMP_FILE_RE.match(child.name):
                targets.append(child)
                continue
            match = _CLIP_PLAIN_RE.match(child.name)
            if match and int(match.group(1)) in renders:
                targets.append(child)

        for target in targets:
            try:
                size = target.stat().st_size
            except OSError:
                continue
            if not dry_run:
                try:
                    target.unlink()
                except OSError as exc:  # noqa: BLE001
                    logging.warning("Could not remove %s: %s", target, exc)
                    continue
            freed += size
            removed.append({"name": target.name, "size": size})

        return {"job_id": job_id, "removed": removed, "freed_bytes": int(freed),
                "dry_run": bool(dry_run)}
