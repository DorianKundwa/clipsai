"""
Unified FastAPI web server for ClipsAI Studio.

Serves the built SvelteKit frontend with cross-origin isolation headers
(for multithreaded ``ffmpeg.wasm``) alongside the Python AI pipeline
(``clipsai.workflow``), DeepSeek metadata, and IndiePost publishing endpoints
on a single origin and port.
"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hmac
import importlib.metadata
import importlib.util
import json
import logging
import mimetypes
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import sys
import tempfile
import threading
from urllib.parse import unquote, urlparse

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    StreamingResponse,
)

from clipsai.ai import LLMClient, LLMError, LLMResponseError, MissingAPIKeyError
from clipsai.config import AISettings, IndiePostSettings, load_env, service_status
from clipsai.publish.indiepost import (
    IndiePostAuthError,
    IndiePostClient,
    IndiePostError,
    extract_external_ids,
)
from clipsai.analysis import waveform as analyse_waveform
from clipsai.montage import build_montage
from clipsai.previews import (
    LOOKS,
    hook_variants,
    look_previews,
    prune_previews,
    render_hook_variants,
    render_poster,
)
from clipsai.safezones import SAFE_ZONE_PLATFORMS, describe
from clipsai.publish.models import (
    MAX_MEDIA_BYTES,
    PLATFORMS,
    TIKTOK_PRIVACY_LEVELS,
    PlatformOptions,
    PublishError,
    build_post_payload,
    validate_platforms,
)
from clipsai.workflow import (
    ASPECT_RATIOS,
    REQUIRES,
    STAGE_LABELS,
    STAGES,
    JobStore,
    PipelineConfig,
    PipelineConfigError,
    StageResult,
)

# Windows registry entries sometimes map .js/.mjs unexpectedly or omit .wasm,
# which breaks ES module scripts and ffmpeg.wasm loading under strict browsers.
mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/javascript", ".mjs")

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_DIR = Path(
    os.environ.get("CLIPSAI_OUTPUT_DIR", str(BASE_DIR / "outputs"))
)
DEFAULT_WEB_DIR = BASE_DIR / "web" / "build" / "client"

ISOLATION_HEADERS = {
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Embedder-Policy": "require-corp",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Origin-Agent-Cluster": "?1",
}

MODEL_SIZES = ["auto", "tiny", "base", "small", "medium", "large-v1", "large-v2"]
DEVICES = ["auto", "cpu", "cuda"]
LANGUAGES = ["auto", "en", "fr", "de", "es", "it", "ja", "zh", "nl", "uk", "pt"]
CUTOFF_POLICIES = ["high", "average", "low"]
from clipsai.ai.hooks import HOOK_POSITIONS, HOOK_STYLES
from clipsai.captions.captions import CAPTION_POSITIONS, CAPTION_PRESETS
from clipsai.render import EXPORT_PROFILES, GRADE_NAMES, PAD_MODES
from clipsai.typography import available_fonts

CAPTION_STYLES = list(CAPTION_PRESETS)
AI_LANGUAGES = [
    "en",
    "es",
    "fr",
    "de",
    "pt",
    "it",
    "nl",
    "pl",
    "uk",
    "ru",
    "tr",
    "ar",
    "hi",
    "ja",
    "ko",
    "zh",
    "id",
    "vi",
]

_TAG_RE = re.compile(r"^[a-z0-9_]{2,30}$")
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_UPLOAD_CHUNK_BYTES = 1024 * 1024
_PUBLISH_CHUNK_BYTES = 64 * 1024

_METADATA_SYSTEM_PROMPT = """You write publishing metadata for short-form video clips.

You receive facts about one exported clip: its file name, trimmed length, aspect
ratio, colour look, the platforms it will be posted to, and an optional note from
the editor describing the content.

Rules:
- title: one line for YouTube, at most 90 characters. No hashtags, no emoji, no
  quotation marks, no clickbait. It must make sense on its own. Never headline
  technical facts (duration, aspect ratio, colour look): those describe the file,
  not the story. Prefer the editor's note, then the file name, but never copy
  the note verbatim: condense it into a headline with no trailing period.
- caption: one or two sentences usable on TikTok and Instagram, at most 220
  characters. No hashtags, no emoji, plain text, no leading label. If an existing
  caption is supplied, keep its intent and improve it instead of starting over.
- hashtags: 6 to 8 lowercase tags, letters/digits/underscore only, without '#'.
  Use real, widely searched words. No invented compounds, no spelled-out numbers,
  no tags about the aspect ratio or file format.
- Ground every word in the supplied facts or the editor's note. Never invent
  people, brands, places, events or claims that are not supported by them.
- Match the tone to the listed platforms; keep it neutral when the facts are thin.

Respond with JSON only, exactly this shape:
{"title":"...","caption":"...","hashtags":["..."]}"""


#: Files the Studio accepts as supporting material (brand kit, glossary, music,
#: watermark) rather than as the clip source itself.
_LIBRARY_EXTS = {
    ".json",
    ".txt",
    ".srt",
    ".vtt",
    ".mp4",
    ".mov",
    ".mkv",
    ".webm",
    ".m4v",
    ".mp3",
    ".wav",
    ".m4a",
    ".aac",
    ".ogg",
    ".flac",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
}

#: Extra folders the preview/montage endpoints may read from, appended to the
#: project folder and the user's home folder.
_ALLOWED_ROOTS_ENV = "CLIPSAI_ALLOWED_ROOTS"


def _allowed_roots(out_dir: Path) -> "list[Path]":
    """Folders a path-taking endpoint is allowed to read.

    The Studio is a local app, but its API is reachable from a browser: without
    a bound, ``source_path`` would render any file the server can read.
    """
    raw = os.environ.get(_ALLOWED_ROOTS_ENV, "").strip()
    roots = []
    if raw:
        # An explicit list replaces the defaults, so a locked-down deployment
        # can narrow the surface instead of only widening it.
        for part in raw.split(os.pathsep):
            text = part.strip()
            if not text:
                continue
            try:
                roots.append(Path(text).expanduser().resolve())
            except OSError:
                continue
    else:
        roots = [BASE_DIR.resolve(), Path.home().resolve()]
    roots.append(Path(out_dir).resolve())
    unique = []
    for root in roots:
        if root not in unique:
            unique.append(root)
    return unique


def _temp_run_dir(prefix: str, *, max_age_seconds: float = 24 * 3600) -> Path:
    """A fresh temp folder for preview output, pruning older leftovers."""
    import time

    base = Path(tempfile.gettempdir()) / "clipsai-previews"
    base.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for child in base.iterdir():
        try:
            if not child.is_dir() or not child.name.startswith(prefix):
                continue
            if now - child.stat().st_mtime < float(max_age_seconds):
                continue
            shutil.rmtree(child, ignore_errors=True)
        except OSError:
            continue
    return Path(tempfile.mkdtemp(prefix=prefix, dir=str(base)))


def _safe_filename(name: str, fallback: str = "upload.bin") -> str:
    base = Path(str(name or "")).name.strip()
    cleaned = _SAFE_NAME_RE.sub("_", base).strip("._")
    return cleaned[:180] or fallback


def _refresh_env(env_file: Path) -> None:
    if env_file.is_file():
        load_env(env_file, override=True)


def _request_origin(request: Request) -> "tuple[str, str]":
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    proto = proto.split(",")[0].strip().lower()
    host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    if host:
        host = host.split(",")[0].strip().lower()
    else:
        host = (request.url.netloc or "").lower()
    return proto, host


def _check_same_origin(request: Request) -> None:
    header = request.headers.get("origin")
    if not header:
        return
    try:
        parsed = urlparse(header)
        origin_pair = (parsed.scheme.lower(), parsed.netloc.lower())
    except ValueError as exc:
        raise HTTPException(
            status_code=403, detail="Cross-origin requests are not allowed."
        ) from exc
    if not origin_pair[0] or origin_pair != _request_origin(request):
        raise HTTPException(
            status_code=403, detail="Cross-origin requests are not allowed."
        )


def _normalize_metadata(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raw = {}
    title = str(raw.get("title") or "").strip()[:100].rstrip(".。")
    caption = str(raw.get("caption") or "").strip()[:700]
    raw_tags = raw.get("hashtags") if isinstance(raw.get("hashtags"), list) else []
    hashtags: "list[str]" = []
    seen: "set[str]" = set()
    for item in raw_tags:
        tag = str(item).strip().lstrip("#").lower()
        if _TAG_RE.match(tag) and tag not in seen:
            seen.add(tag)
            hashtags.append(tag)
            if len(hashtags) >= 8:
                break
    if not title or not caption:
        raise HTTPException(
            status_code=502,
            detail="DeepSeek returned incomplete metadata. Try again.",
        )
    return {"title": title, "caption": caption, "hashtags": hashtags}


def _decode_publish_header(raw: "str | None") -> "dict | None":
    if not raw:
        return None
    try:
        padded = raw + "=" * (-len(raw) % 4)
        payload = base64.urlsafe_b64decode(padded.encode("ascii"))
        parsed = json.loads(payload.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:  # noqa: BLE001
        return None


def _normalize_platforms(value) -> "list[str]":
    if isinstance(value, list):
        items = value
    elif isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                items = parsed if isinstance(parsed, list) else []
            except ValueError:
                items = []
        else:
            items = text.split(",")
    else:
        items = []
    seen: "list[str]" = []
    for item in items:
        name = str(item).strip().lower()
        if name and name not in seen:
            seen.append(name)
    return seen


def _file_url(job_id: str, job_root: Path, raw_path: "str | None") -> "str | None":
    if not raw_path:
        return None
    try:
        target = Path(raw_path).resolve()
        root_resolved = job_root.resolve()
        if not target.is_relative_to(root_resolved):
            return None
        rel = target.relative_to(root_resolved).as_posix()
        return "/api/pipeline/jobs/{}/files/{}".format(job_id, rel)
    except OSError:
        return None


def _file_size(raw_path: "str | None") -> int:
    if not raw_path:
        return 0
    try:
        return Path(raw_path).stat().st_size
    except OSError:
        return 0


def _config_from_payload(
    data: dict, base: "PipelineConfig | None" = None
) -> PipelineConfig:
    method_raw = str(data.get("method", base.method if base else "texttiling"))
    method = (
        "deepseek"
        if method_raw.strip().lower().startswith("deepseek")
        else "texttiling"
    )
    platforms_raw = data.get("platforms", base.platforms if base else ())
    if isinstance(platforms_raw, str):
        platforms = tuple(p.strip() for p in platforms_raw.split(",") if p.strip())
    else:
        platforms = tuple(
            str(p).strip() for p in (platforms_raw or ()) if str(p).strip()
        )

    extra_raw = data.get("extra_profiles", base.extra_profiles if base else ())
    if isinstance(extra_raw, str):
        extra_profiles = tuple(p.strip() for p in extra_raw.split(",") if p.strip())
    else:
        extra_profiles = tuple(
            str(p).strip() for p in (extra_raw or ()) if str(p).strip()
        )

    def pick(key: str, default):
        return data[key] if key in data and data[key] is not None else default

    cfg = PipelineConfig(
        source_path=str(pick("source_path", base.source_path if base else "")),
        transcript_path=str(
            pick("transcript_path", base.transcript_path if base else "")
        ),
        model_size=pick("model_size", base.model_size if base else "auto"),
        language=pick("language", base.language if base else "auto"),
        device=pick("device", base.device if base else "auto"),
        method=method,
        min_clip_duration=int(
            pick("min_clip_duration", base.min_clip_duration if base else 15)
        ),
        max_clip_duration=int(
            pick("max_clip_duration", base.max_clip_duration if base else 60)
        ),
        top_n=int(pick("top_n", base.top_n if base else 3)),
        cutoff_policy=str(
            pick("cutoff_policy", base.cutoff_policy if base else "high")
        ),
        aspect_ratio=str(pick("aspect_ratio", base.aspect_ratio if base else "9:16")),
        render_vertical=bool(
            pick("render_vertical", base.render_vertical if base else True)
        ),
        keep_trimmed=bool(pick("keep_trimmed", base.keep_trimmed if base else True)),
        captions=bool(pick("captions", base.captions if base else False)),
        caption_preset=str(
            pick("caption_preset", base.caption_preset if base else "bold")
        ),
        translate_to=str(
            pick("translate_to", base.translate_to if base else "off") or "off"
        ),
        font=str(pick("font", base.font if base else "montserrat-extrabold")),
        caption_size=int(pick("caption_size", base.caption_size if base else 0) or 0),
        caption_position=str(
            pick("caption_position", base.caption_position if base else "bottom")
        ),
        caption_pop=bool(
            pick("caption_pop", base.caption_pop if base else False)
        ),
        package=bool(pick("package", base.package if base else False)),
        hook=bool(pick("hook", base.hook if base else False)),
        thumbnail=bool(pick("thumbnail", base.thumbnail if base else False)),
        effects=bool(pick("effects", base.effects if base else False)),
        hook_style=str(pick("hook_style", base.hook_style if base else "card")),
        hook_position=str(
            pick("hook_position", base.hook_position if base else "upper")
        ),
        hook_font=str(
            pick("hook_font", base.hook_font if base else "montserrat-extrabold")
        ),
        hook_kicker=str(pick("hook_kicker", base.hook_kicker if base else "")),
        hook_seconds=float(
            pick("hook_seconds", base.hook_seconds if base else 4.0) or 4.0
        ),
        export_profile=str(
            pick("export_profile", base.export_profile if base else "off") or "off"
        ),
        extra_profiles=extra_profiles,
        grade=str(pick("grade", base.grade if base else "none") or "none"),
        punch_ins=bool(pick("punch_ins", base.punch_ins if base else False)),
        punch_source=str(
            pick("punch_source", base.punch_source if base else "cadence")
            or "cadence"
        ),
        source_crop=str(
            pick("source_crop", base.source_crop if base else "") or ""
        ),
        pad=str(pick("pad", base.pad if base else "blur") or "blur"),
        auto_crop=bool(pick("auto_crop", base.auto_crop if base else False)),
        safe_zones=bool(pick("safe_zones", base.safe_zones if base else False)),
        verify_master=bool(
            pick("verify_master", base.verify_master if base else True)
        ),
        loudness=float(pick("loudness", base.loudness if base else 0.0) or 0.0),
        brand_kit=str(pick("brand_kit", base.brand_kit if base else "") or ""),
        brand_lock=bool(pick("brand_lock", base.brand_lock if base else False)),
        glossary=str(pick("glossary", base.glossary if base else "") or ""),
        lyrics_guard=bool(
            pick("lyrics_guard", base.lyrics_guard if base else False)
        ),
        drop_fillers=bool(
            pick("drop_fillers", base.drop_fillers if base else False)
        ),
        music=str(pick("music", base.music if base else "") or ""),
        music_gain=float(
            pick("music_gain", base.music_gain if base else -20.0) or -20.0
        ),
        music_duck=bool(pick("music_duck", base.music_duck if base else True)),
        match_loudness=bool(
            pick("match_loudness", base.match_loudness if base else False)
        ),
        clip_overrides=pick("clip_overrides", base.clip_overrides if base else {}),
        audio_selection=bool(
            pick("audio_selection", base.audio_selection if base else False)
        ),
        publish=bool(pick("publish", base.publish if base else False)),
        platforms=platforms,
        publish_caption=str(
            pick("publish_caption", base.publish_caption if base else "")
        ),
        youtube_title=str(pick("youtube_title", base.youtube_title if base else "")),
        youtube_format=str(
            pick("youtube_format", base.youtube_format if base else "short")
        ),
        tiktok_privacy=str(
            pick(
                "tiktok_privacy", base.tiktok_privacy if base else "PUBLIC_TO_EVERYONE"
            )
        ),
        ai_generated=bool(pick("ai_generated", base.ai_generated if base else False)),
        when=str(pick("when", base.when if base else "now") or "now"),
        schedule_spacing_hours=float(
            pick(
                "schedule_spacing_hours",
                base.schedule_spacing_hours if base else 0.0,
            )
            or 0.0
        ),
        schedule_posts_per_day=int(
            pick(
                "schedule_posts_per_day",
                base.schedule_posts_per_day if base else 0,
            )
            or 0
        ),
        schedule_timezone=str(
            pick("schedule_timezone", base.schedule_timezone if base else "UTC")
            or "UTC"
        ),
    )
    return cfg.validate()


def _workspace_roots(out_dir: Path) -> "dict[str, Path]":
    """Folders whose non-job subdirectories count as campaign workspaces.

    The output directory always qualifies (``outputs/<campaign>``); ``work`` holds
    the scratch material behind those campaigns. ``CLIPSAI_WORKSPACE_DIRS`` adds
    more, comma separated and relative to the repository root.
    """
    roots = {"outputs": out_dir, "work": BASE_DIR / "work"}
    raw = os.environ.get("CLIPSAI_WORKSPACE_DIRS")
    if raw:
        for part in str(raw).split(","):
            candidate = Path(part.strip())
            if not str(candidate).strip() or str(candidate) == ".":
                continue
            resolved = candidate if candidate.is_absolute() else BASE_DIR / candidate
            roots[candidate.name or str(len(roots))] = resolved
    return roots


def _retention_settings() -> dict:
    """Job-folder retention from the environment (0 disables a rule).

    Defaults keep a month of jobs and the newest 20 folders, which stops the
    output directory from growing without bound on a busy machine.
    """

    def read(name: str, default, cast):
        raw = os.environ.get(name)
        if raw is None or str(raw).strip() == "":
            return default
        try:
            return max(cast(str(raw).strip()), 0)
        except ValueError:
            return default

    return {
        "older_than_days": read("CLIPSAI_RETENTION_DAYS", 30.0, float),
        "keep_latest": read("CLIPSAI_KEEP_JOBS", 20, int),
        "max_total_gb": read("CLIPSAI_STORAGE_BUDGET_GB", 0.0, float),
    }


def _serialize_job(job, runtime_state: "dict | None" = None) -> dict:
    manifest = job.manifest()
    rows = job.clip_rows()
    selected_set = set(job.selected)
    clips = []
    for row in rows:
        idx = row[0]
        rec = manifest["clips"][idx] if idx < len(manifest["clips"]) else {}
        clips.append(
            {
                "index": idx,
                "selected": idx in selected_set,
                "start_time": row[1],
                "end_time": row[2],
                "duration": row[3],
                "score": row[4],
                "hook": row[5],
                "title": row[6],
                "reason": rec.get("why", ""),
                "text": row[7],
            }
        )

    trimmed = []
    for idx, path in zip(job.selected, job.trimmed):
        url = _file_url(job.id, job.root, path)
        if url:
            trimmed.append(
                {
                    "index": idx,
                    "name": Path(path).name,
                    "url": url,
                    "size": _file_size(path),
                }
            )

    reframed = []
    for idx, path in sorted(job.reframed_by_index.items()):
        url = _file_url(job.id, job.root, path)
        if url:
            reframed.append(
                {
                    "index": idx,
                    "name": Path(path).name,
                    "url": url,
                    "size": _file_size(path),
                }
            )

    captions = []
    for item in job.captions:
        captions.append(
            {
                "index": item.get("index"),
                "name": Path(item.get("video") or item.get("srt") or "captions").name,
                "video_url": _file_url(job.id, job.root, item.get("video")),
                "srt_url": _file_url(job.id, job.root, item.get("srt")),
                "size": _file_size(item.get("video") or item.get("srt")),
            }
        )

    packages = []
    for item in job.packages:
        packages.append(
            {
                "index": item.get("index"),
                "hook": item.get("hook", ""),
                "title": item.get("title", ""),
                "youtube_titles": item.get("youtube_titles", []),
                "tiktok_caption": item.get("tiktok_caption", ""),
                "instagram_caption": item.get("instagram_caption", ""),
                "hashtags": item.get("hashtags", []),
                "summary": item.get("summary", ""),
                "hooked_url": _file_url(job.id, job.root, item.get("hooked")),
                "thumbnail_url": _file_url(job.id, job.root, item.get("thumbnail")),
                "effects_url": _file_url(job.id, job.root, item.get("effects")),
                "package_url": _file_url(job.id, job.root, item.get("package")),
                "edits": item.get("edits", []),
            }
        )

    final = []
    for idx, path in sorted(job.final.items()):
        url = _file_url(job.id, job.root, path)
        if url:
            final.append(
                {
                    "index": idx,
                    "name": Path(path).name,
                    "url": url,
                    "size": _file_size(path),
                }
            )

    source_url = _file_url(job.id, job.root, job.config.source_path)
    state = runtime_state or {}
    return {
        "job_id": job.id,
        "created": job.created,
        "updated": manifest["updated"],
        "root": str(job.root),
        "config": manifest["config"],
        "completed": manifest["completed"],
        "stage_state": manifest["stages"],
        "timings": manifest.get("timings", {}),
        "next_options": job.next_options(),
        "next_stage": job.next_enabled_stage(),
        "clips": clips,
        "selected": list(job.selected),
                    "variants": {
                str(index): {
                    key: _file_url(job.id, job.root, path)
                    for key, path in sorted(profile_paths.items())
                }
                for index, profile_paths in sorted(job.variants.items())
            },
            "final_reports": {
                str(index): report
                for index, report in sorted(job.final_reports.items())
            },
            "artifacts": {
                "source_url": source_url,
            "source_name": (
                Path(job.config.source_path).name if job.config.source_path else ""
            ),
            "transcript_url": _file_url(
                job.id, job.root, manifest["artifacts"].get("transcript")
            ),
            "clips_url": _file_url(
                job.id, job.root, manifest["artifacts"].get("clips")
            ),
            "trimmed": trimmed,
            "reframed": reframed,
            "captions": captions,
            "packages": packages,
            "final": final,
            "published": manifest["artifacts"].get("published", []),
        },
        "running": bool(state.get("running", False)),
        "progress": {
            "stage": state.get("stage", ""),
            "fraction": float(state.get("fraction", 0.0)),
            "message": state.get("message", ""),
        },
        "last_result": state.get("last_result"),
    }


def _env_summary(output_dir: Path) -> dict:
    checks = {}
    for module, dist_names, label in (
        ("torch", ("torch",), "torch"),
        ("whisperx", ("whisperx",), "whisperx"),
        ("mediapipe", ("mediapipe",), "mediapipe"),
        ("magic", ("python-magic", "python-magic-bin"), "python-magic"),
        ("gradio", ("gradio",), "gradio"),
    ):
        spec = importlib.util.find_spec(module)
        if spec is None:
            checks[label] = {"installed": False, "error": "Not installed"}
            continue
        ver = "ok"
        for dist in dist_names:
            try:
                ver = importlib.metadata.version(dist)
                break
            except importlib.metadata.PackageNotFoundError:
                continue
        checks[label] = {"installed": True, "version": ver}
    return {
        "python": sys.version.split()[0],
        "output_dir": str(output_dir),
        "ffmpeg": shutil.which("ffmpeg"),
        "packages": checks,
    }


def _check_basic_auth(request: Request, auth: "tuple[str, str]") -> bool:
    header = request.headers.get("authorization") or ""
    if not header.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:].strip()).decode("utf-8")
        username, sep, password = decoded.partition(":")
        if not sep:
            return False
        user_ok = hmac.compare_digest(username.encode("utf-8"), auth[0].encode("utf-8"))
        pass_ok = hmac.compare_digest(password.encode("utf-8"), auth[1].encode("utf-8"))
        return user_ok and pass_ok
    except Exception:  # noqa: BLE001
        return False


def create_app(
    output_dir: "str | Path | None" = None,
    static_dir: "str | Path | None" = None,
    env_file: "str | Path | None" = None,
    auth: "tuple[str, str] | None" = None,
    max_upload_bytes: int = MAX_MEDIA_BYTES,
    workspace_dirs: "dict[str, str | Path] | None" = None,
) -> FastAPI:
    """Build the unified FastAPI application serving API routes and the web UI."""
    out_dir = Path(output_dir or DEFAULT_OUTPUT_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    web_dir = Path(static_dir or DEFAULT_WEB_DIR)
    env_path = Path(
        env_file or os.environ.get("CLIPSAI_ENV_FILE") or (BASE_DIR / ".env")
    )
    _refresh_env(env_path)

    store = JobStore(
        out_dir,
        workspaces=(
            {key: Path(value) for key, value in workspace_dirs.items()}
            if workspace_dirs is not None
            else _workspace_roots(out_dir)
        ),
    )
    state_lock = threading.Lock()
    run_states: "dict[str, dict]" = {}
    subscribers: "dict[str, list[queue.Queue]]" = {}

    app = FastAPI(title="ClipsAI Studio", docs_url="/api/docs", openapi_url=None)

    @app.middleware("http")
    async def _headers_and_auth(request: Request, call_next):
        if auth and request.url.path != "/api/health":
            if not _check_basic_auth(request, auth):
                return Response(
                    content="Authentication required",
                    status_code=401,
                    headers={
                        "WWW-Authenticate": 'Basic realm="ClipsAI Studio"',
                        **ISOLATION_HEADERS,
                    },
                )
        response = await call_next(request)
        for name, value in ISOLATION_HEADERS.items():
            response.headers[name] = value
        return response

    def _get_state(job_id: str) -> dict:
        with state_lock:
            return dict(run_states.get(job_id, {}))

    def _set_state(job_id: str, **updates) -> dict:
        with state_lock:
            current = dict(run_states.get(job_id, {}))
            current.update(updates)
            run_states[job_id] = current
            return dict(current)

    def _broadcast(job_id: str, event_type: str, payload: dict) -> None:
        with state_lock:
            targets = list(subscribers.get(job_id, ()))
        message = {"type": event_type, **payload}
        for sub in targets:
            try:
                sub.put_nowait(message)
            except queue.Full:
                pass

    def _queue_progress(job_id: str, fraction: float, desc: str) -> None:
        """Carry background-queue progress into the same live state the SSE uses."""
        try:
            value = max(0.0, min(1.0, float(fraction or 0.0)))
        except (TypeError, ValueError):
            value = 0.0
        state = _set_state(job_id, fraction=value, message=str(desc or ""))
        _broadcast(job_id, "progress", {"progress": state, "job_id": job_id})

    store.on_progress = _queue_progress

    def _require_job(job_id: str):
        job = store.get(job_id)
        if job is None:
            raise HTTPException(
                status_code=404, detail="Job '{}' not found.".format(job_id)
            )
        return job

    media_roots = _allowed_roots(out_dir)

    def _media_path(raw, *, label: str = "file") -> Path:
        """Resolve a caller-supplied path, refusing anything outside the roots."""
        text = str(raw or "").strip()
        if not text:
            raise HTTPException(
                status_code=400, detail="A {} is required.".format(label)
            )
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            candidate = BASE_DIR / candidate
        try:
            resolved = candidate.resolve()
        except OSError as exc:
            raise HTTPException(status_code=400, detail="Invalid path.") from exc
        for root in media_roots:
            try:
                resolved.relative_to(root)
            except ValueError:
                continue
            return resolved
        raise HTTPException(
            status_code=403,
            detail=(
                "'{}' is outside the allowed media folders. Set {} to add one."
            ).format(text, _ALLOWED_ROOTS_ENV),
        )

    def _start_worker(job, runner) -> dict:
        with state_lock:
            current = run_states.get(job.id, {})
            if current.get("running"):
                raise HTTPException(
                    status_code=409,
                    detail="A pipeline stage is already running for this job.",
                )
            run_states[job.id] = {
                "running": True,
                "stage": "",
                "fraction": 0.0,
                "message": "Starting...",
                "last_result": current.get("last_result"),
            }

        def _progress(fraction: float, desc: str = "") -> None:
            clamped = max(0.0, min(1.0, float(fraction or 0.0)))
            state = _set_state(job.id, fraction=clamped, message=str(desc or ""))
            _broadcast(job.id, "progress", {"progress": state, "job_id": job.id})

        def _worker() -> None:
            try:
                last_res: "StageResult | None" = runner(_progress)
                result_dict = last_res.to_dict() if last_res is not None else None
                state = _set_state(
                    job.id,
                    running=False,
                    fraction=1.0 if (last_res and last_res.ok) else 0.0,
                    message=last_res.message if last_res else "",
                    last_result=result_dict,
                )
            except Exception as exc:  # noqa: BLE001
                logging.exception("Unexpected error in pipeline worker")
                state = _set_state(
                    job.id,
                    running=False,
                    fraction=0.0,
                    message="",
                    last_result={"stage": "", "ok": False, "error": str(exc)},
                )
            _broadcast(job.id, "done", {"job": _serialize_job(job, state)})

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()
        return _serialize_job(job, _get_state(job.id))

    # ------------------------------------------------------------------ #
    # Health / Services / Options
    # ------------------------------------------------------------------ #

    @app.get("/api/health")
    def api_health() -> dict:
        return {"ok": True}

    @app.get("/api/services")
    def api_services() -> JSONResponse:
        _refresh_env(env_path)
        payload = service_status()
        payload["env"] = _env_summary(out_dir)
        payload["env_file"] = str(env_path) if env_path.is_file() else None
        payload["web_built"] = (web_dir / "index.html").is_file()
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @app.get("/api/pipeline/options")
    def api_pipeline_options() -> dict:
        return {
            "model_sizes": MODEL_SIZES,
            "devices": DEVICES,
            "languages": LANGUAGES,
            "selection_methods": [
                {"id": "texttiling", "label": "TextTiling (fast, local)"},
                {"id": "deepseek", "label": "DeepSeek AI"},
            ],
            "cutoff_policies": CUTOFF_POLICIES,
            "aspect_ratios": list(ASPECT_RATIOS),
            "caption_styles": CAPTION_STYLES,
            "caption_positions": list(CAPTION_POSITIONS),
            "fonts": [
                {"key": face["key"], "label": face["label"], "family": face["family"]}
                for face in available_fonts()
            ],
            "hook_styles": list(HOOK_STYLES),
            "hook_positions": list(HOOK_POSITIONS),
            "export_profiles": [
                {"key": "off", "label": "Off — keep the current render"},
                *[profile.as_dict() for profile in EXPORT_PROFILES.values()],
            ],
            "grades": list(GRADE_NAMES),
            "pad_modes": list(PAD_MODES),
            "punch_sources": ["cadence", "energy"],
            "looks": [
                {"key": key, **value} for key, value in LOOKS.items()
            ],
            "safe_zones": [
                describe(platform) for platform in SAFE_ZONE_PLATFORMS
            ],
            "ai_languages": ["off"] + AI_LANGUAGES,
            "platforms": list(PLATFORMS),
            "tiktok_privacy": list(TIKTOK_PRIVACY_LEVELS),
            "youtube_formats": ["short", "long"],
            "stages": list(STAGES),
            "stage_labels": STAGE_LABELS,
            "requires": {k: list(v) for k, v in REQUIRES.items()},
        }

    # ------------------------------------------------------------------ #
    # Looks, hook A/B, montage and the job queue
    # ------------------------------------------------------------------ #

    def _data_url(path: Path) -> str:
        mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        return "data:{};base64,{}".format(mime, encoded)

    def _preview_source(body: dict):
        """``(path, cues, config, base_dir)`` for a preview request."""
        job_id = str(body.get("job_id") or "").strip()
        index = int(body.get("index") or 0)
        job = store.get(job_id) if job_id else None
        if job is not None:
            path = job.reframed_by_index.get(index) or job._clean_video(index)
            base_dir = job.root / "previews"
            prune_previews(str(base_dir), max_age_seconds=7 * 24 * 3600)
            return path, job._master_cues(index), job.config, base_dir
        path = str(body.get("source_path") or "").strip()
        if not path:
            return "", None, None, _temp_run_dir("source-")
        return (
            str(_media_path(path, label="source video")),
            None,
            None,
            _temp_run_dir("source-"),
        )

    @app.post("/api/pipeline/preview/look")
    async def api_preview_look(request: Request) -> JSONResponse:
        _check_same_origin(request)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "Expected a JSON body."}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "Expected a JSON body."}, status_code=400)

        try:
            path, cues, config, base_dir = _preview_source(body)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)}, status_code=400)
        if not path or not os.path.isfile(path):
            return JSONResponse(
                {"error": "No rendered clip to preview yet."}, status_code=400
            )

        profile = str(body.get("profile") or "")
        if not profile or profile == "off":
            profile = config.export_profile if config and config.export_profile != "off" else "shorts"
        try:
            frames = await run_in_threadpool(
                look_previews,
                path,
                str(base_dir),
                at=float(body.get("at") or 1.5),
                looks=body.get("looks"),
                profile=profile,
                cues=cues,
                caption_font=getattr(config, "font", None),
                caption_position=getattr(config, "caption_position", None),
                caption_pop=getattr(config, "caption_pop", None),
                safe_zones=bool(getattr(config, "safe_zones", False)),
            )
        except Exception as exc:  # noqa: BLE001 - surfaced to the Studio
            logging.exception("Look preview failed")
            return JSONResponse({"error": str(exc)}, status_code=500)
        return JSONResponse(
            {
                "frames": [
                    {
                        "name": frame["name"],
                        "look": frame["look"],
                        "image": _data_url(Path(frame["path"])),
                    }
                    for frame in frames
                ]
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/pipeline/hooks/variants")
    async def api_hook_variants(request: Request) -> JSONResponse:
        _check_same_origin(request)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "Expected a JSON body."}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "Expected a JSON body."}, status_code=400)
        text = str(body.get("text") or "").strip()
        if not text:
            return JSONResponse({"error": "A hook is required."}, status_code=400)

        _refresh_env(env_path)
        client = LLMClient() if AISettings.from_env().is_configured() else None
        try:
            variants = await run_in_threadpool(
                hook_variants,
                text,
                count=int(body.get("count") or 3),
                client=client,
            )
            out_dir = _temp_run_dir("hooks-")
            sheet = await run_in_threadpool(
                render_hook_variants,
                variants,
                str(out_dir),
                width=int(body.get("width") or 1080),
                style=str(body.get("style") or "card"),
                kicker=str(body.get("kicker") or ""),
            )
        except Exception as exc:  # noqa: BLE001 - surfaced to the Studio
            logging.exception("Hook variants failed")
            return JSONResponse({"error": str(exc)}, status_code=500)

        payload = {
            "variants": [
                {
                    "text": item["text"],
                    "image": _data_url(Path(item["path"])),
                }
                for item in sheet["variants"]
            ],
            "sheet": _data_url(Path(sheet["sheet"])) if sheet["sheet"] else "",
            "model": "deepseek" if client else "structural",
        }
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @app.post("/api/montage")
    async def api_montage(request: Request) -> JSONResponse:
        _check_same_origin(request)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "Expected a JSON body."}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "Expected a JSON body."}, status_code=400)
        try:
            source = str(_media_path(body.get("source_path"), label="source video"))
        except HTTPException:
            raise
        if not os.path.isfile(source):
            return JSONResponse(
                {"error": "A source video is required."}, status_code=400
            )
        target_dir = out_dir / "montage"
        target_dir.mkdir(parents=True, exist_ok=True)
        output = target_dir / "montage_{}.mp4".format(secrets.token_hex(4))
        try:
            result = await run_in_threadpool(
                build_montage,
                source,
                body.get("shots"),
                str(output),
                fps=float(body.get("fps") or 30.0),
                width=int(body.get("width") or 1080),
                height=int(body.get("height") or 1920),
                crossfade=float(body.get("crossfade") or 0.0),
            )
        except Exception as exc:  # noqa: BLE001 - surfaced to the caller
            logging.exception("Montage render failed")
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/api/pipeline/uploads")
    async def api_pipeline_upload(request: Request) -> JSONResponse:
        """Store one supporting file (brand kit, glossary, music, watermark).

        The form used to ask for a typed path; a local upload keeps the file next
        to the job that needs it and works from any browser.
        """
        _check_same_origin(request)
        content_type = (request.headers.get("content-type") or "").lower()
        if "multipart/form-data" not in content_type:
            return JSONResponse(
                {"error": "Expected a multipart upload."}, status_code=400
            )
        form = await request.form()
        field = form.get("file")
        if field is None or not getattr(field, "filename", ""):
            return JSONResponse(
                {"error": "Choose a file to upload."}, status_code=400
            )
        name = _safe_filename(field.filename, "upload.bin")
        suffix = Path(name).suffix.lower()
        if suffix not in _LIBRARY_EXTS:
            return JSONResponse(
                {
                    "error": "'{}' files are not accepted here. Use: {}.".format(
                        suffix or "extension-less", ", ".join(sorted(_LIBRARY_EXTS))
                    )
                },
                status_code=400,
            )
        library = out_dir / ".library"
        library.mkdir(parents=True, exist_ok=True)
        dest = library / "{}_{}".format(secrets.token_hex(4), name)
        total = 0
        try:
            with dest.open("wb") as handle:
                while True:
                    chunk = await field.read(_UPLOAD_CHUNK_BYTES)
                    if not chunk:
                        break
                    total += len(chunk)
                    if max_upload_bytes and total > max_upload_bytes:
                        raise HTTPException(
                            status_code=413,
                            detail="Uploaded file exceeds maximum allowed size.",
                        )
                    handle.write(chunk)
        except HTTPException:
            try:
                dest.unlink()
            except OSError:
                pass
            raise
        except Exception:
            # A broken connection mid-upload must not leave a partial file that
            # looks like a valid brand kit or music bed.
            try:
                dest.unlink()
            except OSError:
                pass
            raise
        return JSONResponse(
            {"path": str(dest), "name": name, "size": total},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/pipeline/jobs/{job_id}/poster")
    async def api_pipeline_poster(job_id: str, request: Request) -> JSONResponse:
        """Cover frames from the same master graph, one per aspect."""
        _check_same_origin(request)
        job = _require_job(job_id)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}
        raw_index = body.get("index")
        try:
            index = int(raw_index) if raw_index is not None else None
        except (TypeError, ValueError):
            index = None
        if index is None:
            index = job.selected[0] if job.selected else 0
        try:
            base = job.reframed_by_index.get(index) or job._clean_video(index)
        except Exception:  # noqa: BLE001 - an empty job has no clip 0
            base = ""
        if not base or not os.path.isfile(base):
            return JSONResponse(
                {"error": "Clip {} has no rendered video yet.".format(index)},
                status_code=400,
            )

        config = job.config
        primary = (
            config.export_profile
            if config.export_profile in EXPORT_PROFILES
            else "shorts"
        )
        requested = body.get("profiles")
        if not isinstance(requested, list) or not requested:
            requested = [primary, "square"]
        profiles = [str(item) for item in requested if str(item) in EXPORT_PROFILES]
        if not profiles:
            profiles = [primary]

        try:
            posters = await run_in_threadpool(
                render_poster,
                base,
                str(job.root / "posters"),
                at=float(body.get("at") or 0.8),
                profiles=profiles,
                grade=config.grade,
                pad=config.pad,
                cues=job._master_cues(index),
                caption_font=config.font,
                caption_position=config.caption_position,
                caption_pop=config.caption_pop,
                safe_zones=bool(config.safe_zones),
            )
        except Exception as exc:  # noqa: BLE001 - surfaced to the Studio
            logging.exception("Poster render failed")
            return JSONResponse({"error": str(exc)}, status_code=500)
        return JSONResponse(
            {
                "index": index,
                "posters": [
                    {
                        "profile": item["profile"],
                        "image": _data_url(Path(item["path"])),
                        "url": _file_url(job.id, job.root, item["path"]),
                        "width": item["width"],
                        "height": item["height"],
                    }
                    for item in posters
                ],
            },
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/pipeline/jobs/{job_id}/waveform")
    def api_pipeline_waveform(job_id: str, index: int = 0, bins: int = 600) -> JSONResponse:
        """Peaks and punch-in moments for the editor's waveform strip."""
        job = _require_job(job_id)
        try:
            index = int(index)
        except (TypeError, ValueError):
            index = 0
        try:
            path = job.reframed_by_index.get(index) or job._clean_video(index)
        except Exception:  # noqa: BLE001 - an empty job has no clip 0
            path = ""
        if not path or not os.path.isfile(path):
            return JSONResponse(
                {"error": "Clip {} has no rendered video yet.".format(index)},
                status_code=400,
            )
        data = analyse_waveform(path, bins=bins)
        data["punch_times"] = job._punch_times(
            path, float(data.get("duration") or 0.0)
        )
        data["index"] = index
        data["name"] = Path(path).name
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @app.get("/api/pipeline/queue")
    def api_queue_state() -> JSONResponse:
        return JSONResponse(store.queue_state(), headers={"Cache-Control": "no-store"})

    @app.post("/api/pipeline/queue")
    async def api_queue_enqueue(request: Request) -> JSONResponse:
        _check_same_origin(request)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "Expected a JSON body."}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "Expected a JSON body."}, status_code=400)
        try:
            state = store.enqueue(
                str(body.get("job_id") or ""), stages=body.get("stages") or None
            )
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse(state, headers={"Cache-Control": "no-store"})

    @app.post("/api/pipeline/jobs/{job_id}/cancel")
    def api_pipeline_cancel(job_id: str, request: Request) -> JSONResponse:
        _check_same_origin(request)
        if not store.cancel(job_id):
            return JSONResponse(
                {"error": "Job '{}' not found.".format(job_id)}, status_code=404
            )
        return JSONResponse(
            {"cancelled": True, "queue": store.queue_state()},
            headers={"Cache-Control": "no-store"},
        )

    # ------------------------------------------------------------------ #
    # DeepSeek AI metadata (browser studio compatible)
    # ------------------------------------------------------------------ #

    @app.get("/api/ai/metadata")
    def api_ai_metadata_status() -> JSONResponse:
        _refresh_env(env_path)
        ai = AISettings.from_env()
        return JSONResponse(
            {"configured": ai.is_configured(), "model": ai.model},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/ai/metadata")
    async def api_ai_metadata_generate(request: Request) -> JSONResponse:
        _check_same_origin(request)
        _refresh_env(env_path)
        ai = AISettings.from_env()
        if not ai.is_configured():
            return JSONResponse(
                {
                    "error": (
                        "DeepSeek is not configured. Add DEEPSEEK_API_KEY to "
                        "the repository .env file."
                    )
                },
                status_code=503,
            )

        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "Expected a JSON body."}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "Expected a JSON body."}, status_code=400)

        name = str(body.get("name") or "").strip()
        if not name:
            return JSONResponse(
                {"error": "A clip name is required to write metadata."}, status_code=400
            )

        raw_platforms = body.get("platforms")
        platforms = (
            [str(p) for p in raw_platforms if p]
            if isinstance(raw_platforms, list)
            else []
        )

        start = float(body.get("start") or 0.0)
        end = float(body.get("end") or 0.0)
        facts = {
            "file": name,
            "length_seconds": round(max(0.0, end - start), 2),
            "aspect_ratio": str(body.get("aspect") or "source"),
            "colour_look": str(body.get("look") or "none"),
            "platforms": platforms,
            "editor_note": str(body.get("brief") or "").strip() or None,
            "existing_caption": str(body.get("existingCaption") or "").strip() or None,
        }

        def _generate() -> dict:
            client = LLMClient()
            payload = client.complete_json(
                json.dumps(facts),
                system=_METADATA_SYSTEM_PROMPT,
                temperature=0.7,
                max_tokens=600,
            )
            result = _normalize_metadata(payload)
            result["model"] = ai.model
            return result

        try:
            result = await run_in_threadpool(_generate)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except MissingAPIKeyError as exc:
            return JSONResponse({"error": str(exc)}, status_code=503)
        except (LLMError, LLMResponseError) as exc:
            msg = str(exc)
            status = 401 if ("401" in msg or "403" in msg) else 502
            return JSONResponse({"error": msg}, status_code=status)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)}, status_code=502)

    # ------------------------------------------------------------------ #
    # IndiePost endpoints (browser studio compatible)
    # ------------------------------------------------------------------ #

    def _indiepost_client() -> IndiePostClient:
        _refresh_env(env_path)
        settings = IndiePostSettings.from_env()
        return IndiePostClient(api_key=settings.api_key, base_url=settings.base_url)

    @app.get("/api/indiepost/accounts")
    async def api_indiepost_accounts() -> JSONResponse:
        client = _indiepost_client()
        if not client.is_configured():
            return JSONResponse(
                {
                    "configured": False,
                    "workspace": None,
                    "accounts": [],
                    "message": (
                        "INDIEPOST_API_KEY is not set in the repository .env file."
                    ),
                }
            )
        try:
            payload = await run_in_threadpool(client.list_accounts)
            workspaces = (
                payload.get("workspaces") if isinstance(payload, dict) else None
            ) or []
            ws = next(
                (w for w in workspaces if isinstance(w, dict) and w.get("isDefault")),
                workspaces[0] if workspaces else None,
            )
            if not isinstance(ws, dict):
                return JSONResponse(
                    {"configured": True, "workspace": None, "accounts": []},
                    headers={"Cache-Control": "no-store"},
                )
            workspace = (
                {"id": str(ws["id"]), "name": str(ws.get("name") or "Default")}
                if ws.get("id")
                else None
            )
            accounts = [
                {
                    "platform": str(acc["platform"]),
                    "connected": acc.get("connected") is True,
                    "username": str(acc["username"]) if acc.get("username") else None,
                }
                for acc in (ws.get("accounts") or [])
                if isinstance(acc, dict) and isinstance(acc.get("platform"), str)
            ]
            return JSONResponse(
                {"configured": True, "workspace": workspace, "accounts": accounts},
                headers={"Cache-Control": "no-store"},
            )
        except IndiePostAuthError as exc:
            return JSONResponse(
                {
                    "configured": True,
                    "workspace": None,
                    "accounts": [],
                    "message": str(exc),
                },
                status_code=401,
            )
        except IndiePostError as exc:
            return JSONResponse(
                {
                    "configured": True,
                    "workspace": None,
                    "accounts": [],
                    "message": str(exc),
                },
                status_code=502,
            )

    @app.get("/api/indiepost/media")
    async def api_indiepost_media() -> JSONResponse:
        client = _indiepost_client()
        if not client.is_configured():
            return JSONResponse(
                {
                    "configured": False,
                    "items": [],
                    "message": (
                        "INDIEPOST_API_KEY is not set in the repository .env file."
                    ),
                }
            )
        try:
            payload = await run_in_threadpool(client.list_media)
            raw_items = (
                payload.get("items") if isinstance(payload, dict) else None
            ) or []
            items = []
            for entry in raw_items:
                if not isinstance(entry, dict):
                    continue
                media_id = str(entry.get("mediaId") or entry.get("id") or "")
                if not media_id:
                    continue
                items.append(
                    {
                        "mediaId": media_id,
                        "filename": str(entry.get("filename") or ""),
                        "mime": str(entry.get("mime") or ""),
                        "size": int(entry.get("size") or 0),
                        "inUse": entry.get("inUse") is True,
                    }
                )
            return JSONResponse(
                {"configured": True, "items": items},
                headers={"Cache-Control": "no-store"},
            )
        except IndiePostAuthError as exc:
            return JSONResponse(
                {"configured": True, "items": [], "message": str(exc)}, status_code=401
            )
        except IndiePostError as exc:
            return JSONResponse(
                {"configured": True, "items": [], "message": str(exc)}, status_code=502
            )

    @app.delete("/api/indiepost/media/{media_id}")
    async def api_indiepost_delete_media(
        media_id: str, request: Request
    ) -> JSONResponse:
        _check_same_origin(request)
        client = _indiepost_client()
        if not client.is_configured():
            return JSONResponse(
                {
                    "error": (
                        "IndiePost is not configured. Set INDIEPOST_API_KEY in "
                        "the repository .env file."
                    )
                },
                status_code=503,
            )
        clean_id = media_id.strip()
        if not clean_id:
            return JSONResponse({"error": "A media id is required."}, status_code=400)
        try:
            await run_in_threadpool(client.delete_media, clean_id)
            return JSONResponse({"ok": True})
        except IndiePostAuthError as exc:
            return JSONResponse({"error": str(exc)}, status_code=401)
        except IndiePostError as exc:
            return JSONResponse({"error": str(exc)}, status_code=502)

    @app.get("/api/indiepost/posts")
    async def api_indiepost_posts(request: Request) -> JSONResponse:
        client = _indiepost_client()
        if not client.is_configured():
            return JSONResponse(
                {
                    "configured": False,
                    "posts": [],
                    "message": (
                        "INDIEPOST_API_KEY is not set in the repository .env file."
                    ),
                }
            )
        now = datetime.now(timezone.utc)
        from_ts = request.query_params.get("from") or (
            now - timedelta(days=14)
        ).isoformat().replace("+00:00", "Z")
        to_ts = request.query_params.get("to") or (
            now + timedelta(days=14)
        ).isoformat().replace("+00:00", "Z")
        for val in (from_ts, to_ts):
            try:
                datetime.fromisoformat(val.replace("Z", "+00:00"))
            except ValueError:
                return JSONResponse(
                    {"error": "from and to must be ISO 8601 timestamps."},
                    status_code=400,
                )
        try:
            payload = await run_in_threadpool(client.list_posts, from_ts, to_ts)
            raw_posts = (
                payload.get("posts") if isinstance(payload, dict) else None
            ) or []
            posts = []
            for entry in raw_posts:
                if not isinstance(entry, dict):
                    continue
                group_id = str(entry.get("postGroupId") or entry.get("id") or "")
                if not group_id:
                    continue
                sub_posts = [
                    {
                        "platform": str(p.get("platform") or ""),
                        "status": str(p.get("status") or ""),
                        "format": str(p["format"]) if p.get("format") else None,
                        "externalPostId": (
                            str(p["externalPostId"])
                            if p.get("externalPostId")
                            else None
                        ),
                        "postedAt": str(p["postedAt"]) if p.get("postedAt") else None,
                    }
                    for p in (entry.get("posts") or [])
                    if isinstance(p, dict)
                ]
                posts.append(
                    {
                        "postGroupId": group_id,
                        "status": str(entry.get("status") or ""),
                        "scheduledAt": (
                            str(entry["scheduledAt"])
                            if entry.get("scheduledAt")
                            else None
                        ),
                        "platforms": [str(p) for p in (entry.get("platforms") or [])],
                        "posts": sub_posts,
                    }
                )
            return JSONResponse(
                {"configured": True, "from": from_ts, "to": to_ts, "posts": posts},
                headers={"Cache-Control": "no-store"},
            )
        except IndiePostAuthError as exc:
            return JSONResponse(
                {
                    "configured": True,
                    "from": from_ts,
                    "to": to_ts,
                    "posts": [],
                    "message": str(exc),
                },
                status_code=401,
            )
        except IndiePostError as exc:
            return JSONResponse(
                {
                    "configured": True,
                    "from": from_ts,
                    "to": to_ts,
                    "posts": [],
                    "message": str(exc),
                },
                status_code=502,
            )

    @app.delete("/api/indiepost/posts/{post_id}")
    async def api_indiepost_delete_post(post_id: str, request: Request) -> JSONResponse:
        _check_same_origin(request)
        client = _indiepost_client()
        if not client.is_configured():
            return JSONResponse(
                {
                    "error": (
                        "IndiePost is not configured. Set INDIEPOST_API_KEY in "
                        "the repository .env file."
                    )
                },
                status_code=503,
            )
        clean_id = post_id.strip()
        if not clean_id:
            return JSONResponse(
                {"error": "A post group id is required."}, status_code=400
            )
        try:
            await run_in_threadpool(client.delete_post, clean_id)
            return JSONResponse({"ok": True})
        except IndiePostAuthError as exc:
            return JSONResponse({"error": str(exc)}, status_code=401)
        except IndiePostError as exc:
            return JSONResponse({"error": str(exc)}, status_code=502)

    @app.post("/api/indiepost/publish")
    async def api_indiepost_publish(request: Request) -> JSONResponse:
        _check_same_origin(request)
        client = _indiepost_client()
        if not client.is_configured():
            return JSONResponse(
                {
                    "error": (
                        "IndiePost is not configured. Set INDIEPOST_API_KEY in "
                        "the repository .env file."
                    )
                },
                status_code=503,
            )

        try:
            declared = int(request.headers.get("x-clip-size") or "")
        except ValueError:
            declared = 0
        if declared <= 0:
            return JSONResponse(
                {"error": "Expected the clip size in the x-clip-size header."},
                status_code=411,
            )
        if declared > MAX_MEDIA_BYTES:
            return JSONResponse(
                {"error": "IndiePost accepts files up to 2 GB."}, status_code=413
            )

        raw_cl = request.headers.get("content-length")
        if raw_cl:
            try:
                content_length = int(raw_cl)
            except ValueError:
                content_length = -1
            if content_length > 0 and content_length != declared:
                return JSONResponse(
                    {"error": "The upload size did not match the clip size."},
                    status_code=400,
                )

        metadata = _decode_publish_header(request.headers.get("x-clipsai-publish"))
        if not metadata:
            return JSONResponse(
                {"error": "The publish details are missing or unreadable."},
                status_code=400,
            )

        platforms_raw = _normalize_platforms(metadata.get("platforms"))
        options = PlatformOptions(
            youtube_title=str(metadata.get("youtubeTitle") or "").strip(),
            youtube_format=(
                "long" if metadata.get("youtubeFormat") == "long" else "short"
            ),
            tiktok_privacy=(
                str(metadata.get("tiktokPrivacy"))
                if metadata.get("tiktokPrivacy") in TIKTOK_PRIVACY_LEVELS
                else "PUBLIC_TO_EVERYONE"
            ),
            ai_generated=metadata.get("aiGenerated") is True,
        )
        try:
            platforms = validate_platforms(platforms_raw, options)
        except PublishError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        caption = str(metadata.get("caption") or "")[:2200]
        when = str(metadata.get("when") or "now").strip() or "now"
        idem_key = str(metadata.get("idempotencyKey") or "").strip()[
            :128
        ] or "clipsai-web-{}".format(secrets.token_hex(8))

        clip_name = _safe_filename(
            unquote(request.headers.get("x-clip-name") or "clip.mp4"),
            fallback="clip.mp4",
        )
        mime_type = request.headers.get("content-type") or "video/mp4"

        tmp_path: "str | None" = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix="clipsai_pub_",
                suffix=Path(clip_name).suffix or ".mp4",
                delete=False,
            ) as tmp:
                tmp_path = tmp.name
                received = 0
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    received += len(chunk)
                    if received > MAX_MEDIA_BYTES:
                        return JSONResponse(
                            {"error": "IndiePost accepts files up to 2 GB."},
                            status_code=413,
                        )
                    tmp.write(chunk)

            if received <= 0:
                return JSONResponse(
                    {"error": "No video file was uploaded."}, status_code=400
                )

            def _do_publish() -> dict:
                init = client.init_media(clip_name, mime_type, received)
                media_id = init.get("media_id")
                client._upload(init["upload_url"], tmp_path, mime_type)
                if media_id:
                    client.confirm_media(media_id)
                payload = build_post_payload(
                    [media_id] if media_id else [],
                    platforms,
                    caption=caption,
                    when=when,
                    options=options,
                    idempotency_key=idem_key,
                )
                post = client.create_post(payload, idem_key)
                return {
                    "mediaId": str(media_id) if media_id else None,
                    "platforms": platforms,
                    "post": post,
                    "links": extract_external_ids(post),
                }

            result = await run_in_threadpool(_do_publish)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except IndiePostAuthError as exc:
            return JSONResponse({"error": str(exc)}, status_code=401)
        except IndiePostError as exc:
            return JSONResponse({"error": str(exc)}, status_code=502)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)}, status_code=502)
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    # ------------------------------------------------------------------ #
    # Auto Pipeline endpoints (/api/pipeline/*)
    # ------------------------------------------------------------------ #

    @app.get("/api/pipeline/jobs")
    def api_pipeline_list_jobs() -> JSONResponse:
        jobs = sorted(store.all(), key=lambda j: j.created, reverse=True)
        return JSONResponse(
            {"jobs": [_serialize_job(j, _get_state(j.id)) for j in jobs]},
            headers={"Cache-Control": "no-store"},
        )

    # ------------------------------------------------------------------ #
    # Storage: usage, deletion, retention
    # ------------------------------------------------------------------ #

    def _is_running(job_id: str) -> bool:
        return bool(_get_state(job_id).get("running"))

    def _auto_cleanup() -> None:
        """Apply the retention policy once at startup."""
        settings = _retention_settings()
        older = settings["older_than_days"] or None
        keep = settings["keep_latest"] or None
        max_gb = settings["max_total_gb"] or 0.0
        if older is None and keep is None and not max_gb:
            return
        try:
            result = store.cleanup(
                older_than_days=older,
                keep_latest=keep,
                max_total_bytes=int(max_gb * (1024 ** 3)) if max_gb else None,
                is_running=_is_running,
            )
        except Exception:  # noqa: BLE001
            logging.exception("Automatic storage cleanup failed")
            return
        if result["removed"]:
            logging.info(
                "Storage cleanup removed %d old job(s), freed %.1f MB",
                len(result["removed"]),
                result["freed_bytes"] / 1e6,
            )

    @app.get("/api/storage")
    def api_storage() -> JSONResponse:
        payload = store.usage()
        for job in payload["jobs"]:
            job["running"] = _is_running(job["job_id"])
        payload["retention"] = _retention_settings()
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @app.delete("/api/pipeline/jobs/{job_id}")
    def api_pipeline_delete_job(job_id: str, request: Request) -> JSONResponse:
        _check_same_origin(request)
        try:
            path = store.path_for(job_id)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        if _is_running(job_id):
            return JSONResponse(
                {"error": "Cannot delete a job while a stage is running."},
                status_code=409,
            )
        if not path.is_dir():
            return JSONResponse(
                {"error": "Job '{}' not found.".format(job_id)}, status_code=404
            )
        freed = store.delete(job_id)
        with state_lock:
            run_states.pop(job_id, None)
            subscribers.pop(job_id, None)
        return JSONResponse(
            {"deleted": job_id, "freed_bytes": freed},
            headers={"Cache-Control": "no-store"},
        )

    @app.delete("/api/storage/workspaces/{root_key}/{name}")
    def api_delete_workspace(root_key: str, name: str, request: Request) -> JSONResponse:
        _check_same_origin(request)
        try:
            freed = store.delete_workspace(root_key, name)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except FileNotFoundError:
            return JSONResponse(
                {"error": "Workspace '{}' not found under '{}'.".format(name, root_key)},
                status_code=404,
            )
        except OSError as exc:
            return JSONResponse(
                {"error": "Could not delete '{}': {}".format(name, exc)}, status_code=500
            )
        return JSONResponse(
            {"deleted": name, "root": root_key, "freed_bytes": freed},
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/pipeline/jobs/{job_id}/compact")
    def api_pipeline_compact_job(job_id: str, request: Request) -> JSONResponse:
        _check_same_origin(request)
        if _is_running(job_id):
            return JSONResponse(
                {"error": "Cannot compact a job while a stage is running."},
                status_code=409,
            )
        try:
            result = store.compact(job_id)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except FileNotFoundError:
            return JSONResponse(
                {"error": "Job '{}' not found.".format(job_id)}, status_code=404
            )
        job = store.get(job_id)
        if job is not None:
            job._save_manifest()
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/api/storage/cleanup")
    async def api_storage_cleanup(request: Request) -> JSONResponse:
        _check_same_origin(request)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}

        def _number(key: str, cast):
            raw = body.get(key)
            if raw is None or raw == "":
                return None
            try:
                value = cast(raw)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="Invalid {}.".format(key))
            if value < 0:
                raise HTTPException(status_code=400, detail="Invalid {}.".format(key))
            return value

        try:
            older = _number("older_than_days", float)
            keep = _number("keep_latest", int)
            max_gb = _number("max_total_gb", float)
        except HTTPException as exc:
            return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

        result = store.cleanup(
            older_than_days=older,
            keep_latest=keep,
            max_total_bytes=None if max_gb is None else int(max_gb * (1024 ** 3)),
            dry_run=bool(body.get("dry_run")),
            is_running=_is_running,
        )
        with state_lock:
            for job in result["removed"]:
                run_states.pop(job["job_id"], None)
                subscribers.pop(job["job_id"], None)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.post("/api/pipeline/jobs")
    async def api_pipeline_create_job(request: Request) -> JSONResponse:
        _check_same_origin(request)
        content_type = (request.headers.get("content-type") or "").lower()

        config_data: dict = {}
        video_upload = None
        transcript_upload = None

        if "multipart/form-data" in content_type:
            form = await request.form()
            raw_cfg = form.get("config")
            if isinstance(raw_cfg, str) and raw_cfg.strip():
                try:
                    parsed = json.loads(raw_cfg)
                    if isinstance(parsed, dict):
                        config_data = parsed
                except ValueError:
                    return JSONResponse(
                        {"error": "Invalid config JSON."}, status_code=400
                    )
            video_field = form.get("video")
            if (
                video_field is not None
                and hasattr(video_field, "filename")
                and video_field.filename
            ):
                video_upload = video_field
            transcript_field = form.get("transcript")
            if (
                transcript_field is not None
                and hasattr(transcript_field, "filename")
                and transcript_field.filename
            ):
                transcript_upload = transcript_field
        elif "application/json" in content_type:
            try:
                parsed = await request.json()
                config_data = parsed if isinstance(parsed, dict) else {}
            except Exception:  # noqa: BLE001
                return JSONResponse({"error": "Invalid JSON body."}, status_code=400)

        try:
            initial_cfg = _config_from_payload(config_data)
        except PipelineConfigError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        job = store.create(initial_cfg)
        uploads_dir = job.root / "uploads"
        if video_upload is not None or transcript_upload is not None:
            uploads_dir.mkdir(parents=True, exist_ok=True)

        try:
            if video_upload is not None:
                dest = uploads_dir / _safe_filename(video_upload.filename, "source.mp4")
                total = 0
                with dest.open("wb") as handle:
                    while True:
                        chunk = await video_upload.read(_UPLOAD_CHUNK_BYTES)
                        if not chunk:
                            break
                        total += len(chunk)
                        if max_upload_bytes and total > max_upload_bytes:
                            raise HTTPException(
                                status_code=413,
                                detail="Uploaded video exceeds maximum allowed size.",
                            )
                        handle.write(chunk)
                config_data["source_path"] = str(dest)

            if transcript_upload is not None:
                dest = uploads_dir / _safe_filename(
                    transcript_upload.filename, "transcript.json"
                )
                with dest.open("wb") as handle:
                    while True:
                        chunk = await transcript_upload.read(_UPLOAD_CHUNK_BYTES)
                        if not chunk:
                            break
                        handle.write(chunk)
                config_data["transcript_path"] = str(dest)

            final_cfg = _config_from_payload(config_data, base=initial_cfg)
            job.set_config(final_cfg)
        except HTTPException:
            raise
        except PipelineConfigError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

        return JSONResponse(
            _serialize_job(job, _get_state(job.id)),
            status_code=201,
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/pipeline/jobs/{job_id}")
    def api_pipeline_get_job(job_id: str) -> JSONResponse:
        job = _require_job(job_id)
        return JSONResponse(
            _serialize_job(job, _get_state(job.id)),
            headers={"Cache-Control": "no-store"},
        )

    @app.put("/api/pipeline/jobs/{job_id}/config")
    async def api_pipeline_update_config(job_id: str, request: Request) -> JSONResponse:
        _check_same_origin(request)
        job = _require_job(job_id)
        if _get_state(job.id).get("running"):
            return JSONResponse(
                {"error": "Cannot modify settings while a stage is running."},
                status_code=409,
            )
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "Invalid JSON body."}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "Expected a JSON object."}, status_code=400)
        try:
            cfg = _config_from_payload(body, base=job.config)
            job.set_config(cfg)
        except PipelineConfigError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse(
            _serialize_job(job, _get_state(job.id)),
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/pipeline/jobs/{job_id}/reset")
    def api_pipeline_reset_job(job_id: str, request: Request) -> JSONResponse:
        _check_same_origin(request)
        job = _require_job(job_id)
        if _get_state(job.id).get("running"):
            return JSONResponse(
                {"error": "Cannot reset while a stage is running."},
                status_code=409,
            )
        job.reset()
        state = _set_state(
            job.id, running=False, stage="", fraction=0.0, message="", last_result=None
        )
        return JSONResponse(
            _serialize_job(job, state),
            headers={"Cache-Control": "no-store"},
        )

    @app.post("/api/pipeline/jobs/{job_id}/run")
    async def api_pipeline_run_stage(job_id: str, request: Request) -> JSONResponse:
        _check_same_origin(request)
        _refresh_env(env_path)
        job = _require_job(job_id)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}

        if isinstance(body.get("config"), dict):
            try:
                job.set_config(_config_from_payload(body["config"], base=job.config))
            except PipelineConfigError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)

        stage = str(body.get("stage") or "").strip().lower() or job.next_enabled_stage()
        if not stage:
            return JSONResponse(
                _serialize_job(job, _get_state(job.id)),
                headers={"Cache-Control": "no-store"},
            )
        if stage not in STAGES:
            return JSONResponse(
                {"error": "Unknown stage '{}'.".format(stage)}, status_code=400
            )

        sync_mode = request.query_params.get("sync") in ("1", "true", "yes")
        if sync_mode:
            result = await run_in_threadpool(job.run, stage)
            state = _set_state(
                job.id,
                running=False,
                stage=stage,
                fraction=1.0 if result.ok else 0.0,
                message=result.message if result.ok else result.error,
                last_result=result.to_dict(),
            )
            return JSONResponse(
                _serialize_job(job, state), headers={"Cache-Control": "no-store"}
            )

        def _run(progress_cb):
            _set_state(job.id, stage=stage, message=STAGE_LABELS.get(stage, stage))
            return job.run(stage, progress=progress_cb)

        snapshot = _start_worker(job, _run)
        return JSONResponse(
            snapshot, status_code=202, headers={"Cache-Control": "no-store"}
        )

    @app.post("/api/pipeline/jobs/{job_id}/run-all")
    async def api_pipeline_run_all(job_id: str, request: Request) -> JSONResponse:
        _check_same_origin(request)
        _refresh_env(env_path)
        job = _require_job(job_id)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}

        if isinstance(body.get("config"), dict):
            try:
                job.set_config(_config_from_payload(body["config"], base=job.config))
            except PipelineConfigError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)

        sync_mode = request.query_params.get("sync") in ("1", "true", "yes")
        if sync_mode:
            results = await run_in_threadpool(job.run_all)
            last = results[-1] if results else None
            state = _set_state(
                job.id,
                running=False,
                stage=last.stage if last else "",
                fraction=1.0 if (last and last.ok) else 0.0,
                message=(
                    last.message if (last and last.ok) else (last.error if last else "")
                ),
                last_result=last.to_dict() if last else None,
            )
            return JSONResponse(
                _serialize_job(job, state), headers={"Cache-Control": "no-store"}
            )

        def _run_all(progress_cb):
            results = job.run_all(progress=progress_cb)
            if not results:
                return None
            last = results[-1]
            if len(results) > 1 and last.ok:
                last.message = "\n".join(
                    "- {}: {}".format(r.stage.replace("_", " ").title(), r.message)
                    for r in results
                )
            return last

        snapshot = _start_worker(job, _run_all)
        return JSONResponse(
            snapshot, status_code=202, headers={"Cache-Control": "no-store"}
        )

    @app.get("/api/pipeline/jobs/{job_id}/events")
    async def api_pipeline_events(job_id: str) -> StreamingResponse:
        job = _require_job(job_id)
        sub_q: queue.Queue = queue.Queue(maxsize=64)
        with state_lock:
            subscribers.setdefault(job.id, []).append(sub_q)

        async def _stream():
            try:
                initial = _serialize_job(job, _get_state(job.id))
                yield "data: {}\n\n".format(
                    json.dumps({"type": "snapshot", "job": initial})
                )
                while True:
                    try:
                        event = await run_in_threadpool(sub_q.get, True, 2.0)
                        yield "data: {}\n\n".format(json.dumps(event))
                        if event.get("type") == "done":
                            break
                    except queue.Empty:
                        if not _get_state(job.id).get("running"):
                            final_job = _serialize_job(job, _get_state(job.id))
                            yield "data: {}\n\n".format(
                                json.dumps({"type": "done", "job": final_job})
                            )
                            break
                        yield ": keepalive\n\n"
            finally:
                with state_lock:
                    lst = subscribers.get(job.id, [])
                    if sub_q in lst:
                        lst.remove(sub_q)

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/pipeline/jobs/{job_id}/files/{file_path:path}")
    def api_pipeline_file(job_id: str, file_path: str) -> Response:
        job = _require_job(job_id)
        root_resolved = job.root.resolve()
        try:
            target = (root_resolved / file_path).resolve()
        except OSError as exc:
            raise HTTPException(status_code=400, detail="Invalid file path.") from exc
        if not target.is_relative_to(root_resolved):
            raise HTTPException(status_code=403, detail="Access denied.")
        if not target.is_file():
            raise HTTPException(status_code=404, detail="File not found.")
        media_type, _ = mimetypes.guess_type(str(target))
        return FileResponse(target, media_type=media_type or "application/octet-stream")

    # ------------------------------------------------------------------ #
    # Unified SvelteKit SPA frontend
    # ------------------------------------------------------------------ #

    @app.get("/{full_path:path}")
    def serve_frontend(full_path: str) -> Response:
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint not found.")

        if web_dir.is_dir():
            web_resolved = web_dir.resolve()
            rel = full_path.lstrip("/")
            if rel:
                try:
                    candidate = (web_resolved / rel).resolve()
                    if candidate.is_relative_to(web_resolved) and candidate.is_file():
                        media_type, _ = mimetypes.guess_type(str(candidate))
                        return FileResponse(
                            candidate,
                            media_type=media_type or "application/octet-stream",
                        )
                except OSError:
                    pass

            index_file = web_resolved / "index.html"
            if index_file.is_file():
                return FileResponse(index_file, media_type="text/html")

        return HTMLResponse(
            "<h1>ClipsAI Studio frontend not built yet</h1>"
            "<p>Run <code>npm --prefix web run build</code>, or launch the legacy "
            "Gradio interface with <code>python app.py --gradio</code>.</p>",
            status_code=503,
        )

    _auto_cleanup()

    return app
