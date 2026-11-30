"""Configuration for the guided ClipsAI Studio pipeline."""

# standard library imports
from __future__ import annotations

from dataclasses import dataclass, field, replace

ASPECT_RATIOS = ("9:16", "3:4", "4:5", "1:1", "16:9")
SELECTION_METHODS = ("texttiling", "deepseek")

#: Look settings one clip may override, keyed by clip index in
#: ``PipelineConfig.clip_overrides`` (``{"0": {"grade": "warm"}}``). One
#: campaign often wants a different grade or hook on its lead clip without
#: re-running the batch.
CLIP_OVERRIDE_FIELDS = (
    "font",
    "grade",
    "caption_preset",
    "caption_position",
    "caption_pop",
    "hook_style",
    "hook_position",
    "hook_seconds",
    "hook_text",
    "pad",
    "punch_source",
    "safe_zones",
    "loudness",
    "music_gain",
)


class PipelineConfigError(Exception):
    """Raised when pipeline settings are invalid."""


@dataclass
class PipelineConfig:
    """Every setting the pipeline stages need."""

    # source
    source_path: str = ""
    transcript_path: str = ""

    # transcription
    model_size: "str | None" = None
    device: "str | None" = None
    precision: "str | None" = None
    language: "str | None" = None
    batch_size: int = 16

    # clip selection
    method: str = "texttiling"
    audio_selection: bool = False
    min_clip_duration: int = 15
    max_clip_duration: int = 60
    top_n: int = 3
    cutoff_policy: str = "high"

    # output
    aspect_ratio: str = "9:16"
    render_vertical: bool = True
    keep_trimmed: bool = True
    crf: int = 18
    preset: str = "veryfast"

    # captions
    captions: bool = False
    caption_preset: str = "bold"
    translate_to: str = "off"
    # look: fonts and caption placement (the campaign typography)
    font: str = "montserrat-extrabold"
    caption_size: int = 0
    caption_position: str = "bottom"
    caption_pop: bool = False

    # master export
    export_profile: str = "off"
    extra_profiles: tuple = field(default_factory=tuple)
    grade: str = "none"
    punch_ins: bool = False
    punch_source: str = "cadence"
    source_crop: str = ""
    pad: str = "blur"
    auto_crop: bool = False
    safe_zones: bool = False
    verify_master: bool = True
    loudness: float = 0.0
    match_loudness: bool = False

    # brand, transcript review and audio
    brand_kit: str = ""
    brand_lock: bool = False
    glossary: str = ""
    lyrics_guard: bool = False
    drop_fillers: bool = False
    music: str = ""
    music_gain: float = -20.0
    music_duck: bool = True

    # packaging
    package: bool = False
    hook: bool = False
    thumbnail: bool = False
    effects: bool = False
    hook_style: str = "card"
    hook_position: str = "upper"
    hook_font: str = "montserrat-extrabold"
    hook_kicker: str = ""
    hook_seconds: float = 4.0

    # publishing
    publish: bool = False
    platforms: tuple = field(default_factory=tuple)
    publish_caption: str = ""
    youtube_title: str = ""
    youtube_format: str = "short"
    tiktok_privacy: str = "PUBLIC_TO_EVERYONE"
    ai_generated: bool = False
    when: str = "now"
    schedule_spacing_hours: float = 0.0
    schedule_posts_per_day: int = 0
    schedule_timezone: str = "UTC"

    #: ``{"<clip index>": {<CLIP_OVERRIDE_FIELDS key>: value}}``
    clip_overrides: dict = field(default_factory=dict)

    def normalized(self) -> "PipelineConfig":
        """Coerce UI-style values ('auto', lists) into canonical ones."""
        self.method = str(self.method or "texttiling").strip().lower()
        self.model_size = _auto_to_none(self.model_size)
        self.device = _auto_to_none(self.device)
        self.precision = _auto_to_none(self.precision)
        self.language = _auto_to_none(self.language)
        if isinstance(self.platforms, str):
            self.platforms = tuple(
                part.strip() for part in self.platforms.split(",") if part.strip()
            )
        else:
            self.platforms = tuple(str(p).strip() for p in (self.platforms or ()))
        self.platforms = tuple(dict.fromkeys(p for p in self.platforms if p))
        if isinstance(self.extra_profiles, str):
            self.extra_profiles = tuple(
                part.strip() for part in self.extra_profiles.split(",") if part.strip()
            )
        else:
            self.extra_profiles = tuple(
                str(p).strip() for p in (self.extra_profiles or ()) if str(p).strip()
            )
        self.extra_profiles = tuple(dict.fromkeys(self.extra_profiles))
        self.when = str(self.when or "now").strip() or "now"
        self.pad = str(self.pad or "blur").strip().lower()
        self.punch_source = str(self.punch_source or "cadence").strip().lower()
        self.schedule_timezone = str(self.schedule_timezone or "UTC").strip() or "UTC"
        if not isinstance(self.clip_overrides, dict):
            self.clip_overrides = {}
        self.clip_overrides = {
            str(key).strip(): dict(value) if isinstance(value, dict) else value
            for key, value in self.clip_overrides.items()
        }
        return self

    def for_clip(self, index: int) -> "PipelineConfig":
        """This config with one clip's overrides applied.

        ``hook_text`` is a per-clip value, not a config field, so it is handled
        by :meth:`hook_text_for` instead of by ``dataclasses.replace``.
        """
        override = dict((self.clip_overrides or {}).get(str(index)) or {})
        override.pop("hook_text", None)
        if not override:
            return self
        return replace(self, clip_overrides={}, **override).normalized()

    def hook_text_for(self, index: int) -> str:
        """A per-clip hook card wording, if one was set."""
        override = (self.clip_overrides or {}).get(str(index)) or {}
        return str(override.get("hook_text") or "")

    def validate(self) -> "PipelineConfig":
        """Validate settings and return the normalized config."""
        self.normalized()
        errors = []

        if self.method not in SELECTION_METHODS:
            errors.append(
                "Selection method must be one of: {}.".format(
                    ", ".join(SELECTION_METHODS)
                )
            )

        try:
            min_duration = int(self.min_clip_duration)
            max_duration = int(self.max_clip_duration)
            if min_duration <= 0 or max_duration <= 0:
                errors.append("Clip durations must be positive.")
            elif min_duration >= max_duration:
                errors.append(
                    "Max clip duration must be greater than the min duration."
                )
            elif max_duration > 1800:
                errors.append("Max clip duration cannot exceed 1800 seconds.")
        except (TypeError, ValueError):
            errors.append("Clip durations must be whole numbers.")

        try:
            if not 1 <= int(self.top_n) <= 50:
                errors.append("Number of clips must be between 1 and 50.")
        except (TypeError, ValueError):
            errors.append("Number of clips must be a whole number.")

        if self.aspect_ratio not in ASPECT_RATIOS:
            errors.append(
                "Aspect ratio must be one of: {}.".format(", ".join(ASPECT_RATIOS))
            )

        if self.caption_preset not in _caption_presets():
            errors.append(
                "Unknown caption preset '{}'. Choose one of: {}.".format(
                    self.caption_preset, ", ".join(_caption_presets())
                )
            )

        if self.translate_to and self.translate_to != "off" and not str(
            self.translate_to
        ).strip():
            errors.append("Translation language is empty.")

        if not str(self.font or "").strip():
            errors.append("A caption font is required.")
        try:
            self.caption_size = int(self.caption_size or 0)
            if not 0 <= self.caption_size <= 200:
                errors.append("Caption size must be between 0 (preset) and 200.")
        except (TypeError, ValueError):
            errors.append("Caption size must be a whole number.")

        from clipsai.captions.captions import CAPTION_POSITIONS

        if self.caption_position not in CAPTION_POSITIONS:
            errors.append(
                "Caption position must be one of: {}.".format(
                    ", ".join(CAPTION_POSITIONS)
                )
            )

        from clipsai.ai.hooks import HOOK_POSITIONS, HOOK_STYLES
        from clipsai.render import EXPORT_PROFILES, GRADE_NAMES, parse_crop, RenderError

        if self.hook_style not in HOOK_STYLES:
            errors.append(
                "Hook style must be one of: {}.".format(", ".join(HOOK_STYLES))
            )
        if self.hook_position not in HOOK_POSITIONS:
            errors.append(
                "Hook position must be one of: {}.".format(
                    ", ".join(HOOK_POSITIONS)
                )
            )
        try:
            self.hook_seconds = float(self.hook_seconds)
            if not 0.5 <= self.hook_seconds <= 60:
                errors.append("Hook duration must be between 0.5 and 60 seconds.")
        except (TypeError, ValueError):
            errors.append("Hook duration must be a number.")
        if not str(self.hook_font or "").strip():
            errors.append("A hook font is required.")

        if self.export_profile not in ("off",) + tuple(EXPORT_PROFILES):
            errors.append(
                "Export profile must be 'off' or one of: {}.".format(
                    ", ".join(EXPORT_PROFILES)
                )
            )
        if self.grade not in GRADE_NAMES:
            errors.append(
                "Grade must be one of: {}.".format(", ".join(GRADE_NAMES))
            )
        try:
            parse_crop(self.source_crop)
        except RenderError as exc:
            errors.append(str(exc))

        from clipsai.render import PAD_MODES

        if self.pad not in PAD_MODES:
            errors.append(
                "Pad mode must be one of: {}.".format(", ".join(PAD_MODES))
            )
        if self.punch_source not in ("cadence", "energy"):
            errors.append("Punch-in timing must be 'cadence' or 'energy'.")
        unknown = [key for key in self.extra_profiles if key not in EXPORT_PROFILES]
        if unknown:
            errors.append(
                "Unknown extra export profile(s): {}.".format(", ".join(unknown))
            )
        if self.extra_profiles and self.export_profile == "off":
            errors.append("Extra profiles need a master export profile.")

        if not isinstance(self.clip_overrides, dict):
            errors.append("Per-clip overrides must be an object keyed by clip index.")
        else:
            for raw_index, override in self.clip_overrides.items():
                try:
                    index = int(raw_index)
                except (TypeError, ValueError):
                    errors.append(
                        "Per-clip overrides use clip indexes as keys, not '{}'.".format(
                            raw_index
                        )
                    )
                    continue
                if not isinstance(override, dict):
                    errors.append("Overrides for clip {} must be an object.".format(index))
                    continue
                unknown_overrides = sorted(set(override) - set(CLIP_OVERRIDE_FIELDS))
                if unknown_overrides:
                    errors.append(
                        "Clip {} has unknown override(s): {}. Allowed: {}.".format(
                            index,
                            ", ".join(unknown_overrides),
                            ", ".join(CLIP_OVERRIDE_FIELDS),
                        )
                    )
                    continue
                if "font" in override and not str(override["font"] or "").strip():
                    errors.append("Clip {} needs a caption font.".format(index))
                if "grade" in override and override["grade"] not in GRADE_NAMES:
                    errors.append(
                        "Clip {} grade {!r} must be one of: {}.".format(
                            index, override["grade"], ", ".join(GRADE_NAMES)
                        )
                    )
                if "pad" in override and override["pad"] not in PAD_MODES:
                    errors.append(
                        "Clip {} fill mode {!r} must be one of: {}.".format(
                            index, override["pad"], ", ".join(PAD_MODES)
                        )
                    )
                if (
                    "caption_preset" in override
                    and override["caption_preset"] not in _caption_presets()
                ):
                    errors.append(
                        "Clip {} caption preset {!r} must be one of: {}.".format(
                            index,
                            override["caption_preset"],
                            ", ".join(_caption_presets()),
                        )
                    )
                if (
                    "caption_position" in override
                    and override["caption_position"] not in CAPTION_POSITIONS
                ):
                    errors.append(
                        "Clip {} caption position {!r} must be one of: {}.".format(
                            index,
                            override["caption_position"],
                            ", ".join(CAPTION_POSITIONS),
                        )
                    )
                if "hook_style" in override and override["hook_style"] not in HOOK_STYLES:
                    errors.append(
                        "Clip {} hook style {!r} must be one of: {}.".format(
                            index, override["hook_style"], ", ".join(HOOK_STYLES)
                        )
                    )
                if (
                    "hook_position" in override
                    and override["hook_position"] not in HOOK_POSITIONS
                ):
                    errors.append(
                        "Clip {} hook position {!r} must be one of: {}.".format(
                            index,
                            override["hook_position"],
                            ", ".join(HOOK_POSITIONS),
                        )
                    )
                if "hook_seconds" in override:
                    try:
                        value = float(override["hook_seconds"])
                        if not 0.5 <= value <= 60:
                            errors.append(
                                "Clip {} hook duration must be between 0.5 and 60 seconds.".format(
                                    index
                                )
                            )
                    except (TypeError, ValueError):
                        errors.append(
                            "Clip {} hook duration must be a number.".format(index)
                        )
                if (
                    "punch_source" in override
                    and override["punch_source"] not in ("cadence", "energy")
                ):
                    errors.append(
                        "Clip {} punch-in timing must be 'cadence' or 'energy'.".format(
                            index
                        )
                    )
                if "loudness" in override:
                    try:
                        value = float(override["loudness"] or 0.0)
                        if value and not -24.0 <= value <= -6.0:
                            errors.append(
                                "Clip {} loudness must be between -24 and -6 LUFS.".format(
                                    index
                                )
                            )
                    except (TypeError, ValueError):
                        errors.append(
                            "Clip {} loudness must be a number.".format(index)
                        )
                for flag in ("safe_zones", "caption_pop"):
                    if flag in override and not isinstance(override[flag], bool):
                        errors.append(
                            "Clip {} {} must be true or false.".format(index, flag)
                        )
        try:
            self.loudness = float(self.loudness or 0.0)
            if self.loudness and not -24.0 <= self.loudness <= -6.0:
                errors.append("Loudness target must be between -24 and -6 LUFS.")
        except (TypeError, ValueError):
            errors.append("Loudness target must be a number.")

        try:
            self.schedule_spacing_hours = float(self.schedule_spacing_hours or 0.0)
            if self.schedule_spacing_hours < 0:
                errors.append("Schedule spacing cannot be negative.")
            self.schedule_posts_per_day = int(self.schedule_posts_per_day or 0)
            if not 0 <= self.schedule_posts_per_day <= 24:
                errors.append("Posts per day must be between 0 and 24.")
        except (TypeError, ValueError):
            errors.append("Schedule spacing and posts per day must be numbers.")

        if self.brand_kit:
            from clipsai.brand import BrandError, BrandKit

            try:
                BrandKit.load(self.brand_kit)
            except BrandError as exc:
                errors.append(str(exc))
        if self.glossary:
            from clipsai.captions.review import ReviewError, load_glossary

            try:
                load_glossary(self.glossary)
            except ReviewError as exc:
                errors.append(str(exc))
        if self.music and not __import__("os").path.isfile(self.music):
            errors.append("Music bed '{}' does not exist.".format(self.music))

        if self.publish:
            from clipsai.publish.models import TIKTOK_PRIVACY_LEVELS, validate_platforms
            from clipsai.publish.models import PlatformOptions

            if not self.platforms:
                errors.append("Publishing needs at least one platform.")
            if not self.when:
                errors.append("Publish time is required ('now' or an ISO timestamp).")
            if self.platforms:
                try:
                    validate_platforms(
                        self.platforms,
                        PlatformOptions(
                            youtube_title=self.youtube_title or "placeholder title",
                            youtube_format=self.youtube_format,
                            tiktok_privacy=self.tiktok_privacy,
                        ),
                    )
                except Exception as exc:  # noqa: BLE001 - surfaced as validation
                    errors.append(str(exc))
                if self.tiktok_privacy not in TIKTOK_PRIVACY_LEVELS:
                    errors.append("Invalid TikTok privacy level.")

        if errors:
            raise PipelineConfigError(" ".join(errors))
        return self


def _auto_to_none(value):
    if value in (None, "", "auto"):
        return None
    return value


def _caption_presets():
    from clipsai.captions.captions import CAPTION_PRESETS

    return tuple(CAPTION_PRESETS)
