"""Pydantic API schemas (request/response payloads)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.constants import (
    AGNES_IMAGE_RATIOS,
    AGNES_IMAGE_TIERS,
    DURATION_PRESETS,
    MAX_PRODUCTION_SCENES,
    MAX_PRODUCTION_SOURCE_CHARS,
    MAX_SCENE_CHARACTERS,
    JobType,
)


class JobRequest(BaseModel):
    job_index: int = 0
    type: JobType
    prompt: str
    negative_prompt: str | None = None
    provider: str
    model: str | None = None
    fallback_provider: str | None = None
    max_attempts: int = 3
    requested_settings: dict[str, Any] = Field(default_factory=dict)


class BatchCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    media_type: Literal["image", "video"]
    jobs: list[JobRequest] = Field(default_factory=list)
    pricing_acknowledged: bool = False
    fallback_provider: str | None = None


class ImageBatchDefaults(BaseModel):
    provider: str = "agnes_image"
    model: str = "agnes-image-2.1-flash"
    fallback_provider: str | None = "ai_horde"
    size: str = "1K"
    ratio: str = "1:1"
    output_format: Literal["url", "b64_json"] = "url"
    max_attempts: int = 3

    @field_validator("size")
    @classmethod
    def _size(cls, v: str) -> str:
        v = v.upper()
        if v not in AGNES_IMAGE_TIERS:
            raise ValueError(f"size must be one of {AGNES_IMAGE_TIERS}")
        return v

    @field_validator("ratio")
    @classmethod
    def _ratio(cls, v: str) -> str:
        if v not in AGNES_IMAGE_RATIOS:
            raise ValueError(f"ratio must be one of {AGNES_IMAGE_RATIOS}")
        return v


class VideoBatchDefaults(BaseModel):
    provider: str = "agnes_video"
    model: str = "agnes-video-2.5-flash"
    fallback_provider: str | None = None
    kind: Literal["text_to_video", "image_to_video", "keyframes"] = "text_to_video"
    duration: Literal["4s", "5s", "8s", "10s", "12s"] = "5s"
    fps: int = 24
    ratio: str = "16:9"
    tier: Literal["720p"] = "720p"
    seed: int | None = None
    negative_prompt: str | None = None
    image_url: str | None = None
    keyframe_urls: list[str] = Field(default_factory=list)
    max_attempts: int = 3

    def seconds(self) -> int:
        return DURATION_PRESETS[self.duration]


class ParseRequest(BaseModel):
    """Parsed batch preview request."""

    media_type: Literal["image", "video"]
    text: str | None = None
    csv: str | None = None
    defaults_image: ImageBatchDefaults | None = None
    defaults_video: VideoBatchDefaults | None = None


class SettingsUpdate(BaseModel):
    values: dict[str, Any]


class EditPlanUpdate(BaseModel):
    plan: dict[str, Any]


CharacterReferenceId = Annotated[int, Field(gt=0, le=2**63 - 1)]
SceneTransition = Literal[
    "cut", "crossfade", "fade", "dip_to_black",
    "slide_left", "slide_right", "fade_in", "fade_out",
]
StylePreset = Literal[
    "auto", "anime_story", "cartoon_explainer", "panel_scroll",
    "editorial_doc", "atmospheric_doc", "shorts_viral",
]
FramingMode = Literal["auto", "full_frame", "framed_card"]
CaptionStyle = Literal["cinematic", "anime_accent", "shorts_clean", "bold_karaoke"]
MusicStyle = Literal["auto", "drama", "explainer", "tension", "mystery", "none"]
RenderEngine = Literal["media", "explainer"]
ImageProviderChoice = Literal[
    "auto", "agnes_image", "cloudflare_image", "pollinations_image",
    "nvidia_image", "ai_horde",
]
MediaProviderChoice = Literal[
    "auto", "agnes_image", "cloudflare_image", "pollinations_image",
    "nvidia_image", "ai_horde", "agnes_video", "pollinations_video", "nvidia_video",
]


class ProductionSceneRequest(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    narration: str | None = Field(default=None, max_length=5000)
    visual_prompt: str = Field(min_length=3, max_length=5000)
    negative_prompt: str | None = Field(default=None, max_length=2000)
    duration_seconds: float = Field(default=5, ge=1.5, le=12)
    transition: SceneTransition = "cut"
    character_reference_ids: list[CharacterReferenceId] = Field(
        default_factory=list, max_length=MAX_SCENE_CHARACTERS,
    )


class ProductionCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    brief: str | None = Field(default=None, max_length=10000)
    script: str = Field(default="", max_length=MAX_PRODUCTION_SOURCE_CHARS)
    aspect_ratio: Literal["16:9", "9:16", "1:1"] = "16:9"
    resolution: Literal["720p", "1080p"] = "1080p"
    fps: Literal[24, 25, 30] = 24
    language: str = Field(default="en", min_length=2, max_length=20)
    voice: str | None = Field(default=None, max_length=100)
    visuals_mode: Literal["stills", "motion"] = "motion"
    media_provider: MediaProviderChoice = "auto"
    pace_to_narration: bool = False
    style_preset: StylePreset = "auto"
    framing_mode: FramingMode = "auto"
    captions_enabled: bool = True
    sfx_enabled: bool = True
    multi_voice_enabled: bool = True
    caption_style: CaptionStyle = "cinematic"
    music_style: MusicStyle = "auto"
    render_engine: RenderEngine = "media"
    explainer_spec: str | None = None
    series_id: CharacterReferenceId | None = None
    target_duration_seconds: float | None = Field(default=None, ge=1, le=7200)
    scenes: list[ProductionSceneRequest] = Field(min_length=1, max_length=MAX_PRODUCTION_SCENES)


class AutoProductionRequest(BaseModel):
    idea: str = Field(default="", max_length=10000)
    script: str | None = Field(default=None, max_length=MAX_PRODUCTION_SOURCE_CHARS)
    audience: str | None = Field(default=None, max_length=2000)
    duration_seconds: int = Field(default=30, ge=10, le=600)
    fit_script: bool = False
    snappy_pacing: bool = False
    visual_style: str = Field(default="", max_length=500)
    style_preset: StylePreset = "auto"
    framing_mode: FramingMode = "auto"
    captions_enabled: bool = True
    sfx_enabled: bool = True
    multi_voice_enabled: bool = True
    caption_style: CaptionStyle = "cinematic"
    music_style: MusicStyle = "auto"
    render_engine: RenderEngine = "media"
    auto_fact_check: bool = False
    edit_style: Literal["auto", "cinematic", "explainer", "energetic", "atmospheric"] = "auto"
    aspect_ratio: Literal["16:9", "9:16", "1:1"] = "16:9"
    resolution: Literal["720p", "1080p"] = "1080p"
    fps: Literal[24, 25, 30] = 24
    language: str = Field(default="en", min_length=2, max_length=20)
    voice: str | None = Field(default=None, max_length=100)
    auto_start: bool = True
    visuals_mode: Literal["stills", "motion"] = "motion"
    media_provider: MediaProviderChoice = "auto"
    series_id: CharacterReferenceId | None = None
    character_reference_ids: list[CharacterReferenceId] = Field(
        default_factory=list, max_length=MAX_SCENE_CHARACTERS,
    )

    @field_validator("script")
    @classmethod
    def _clean_script(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @field_validator("idea")
    @classmethod
    def _clean_idea(cls, value: str) -> str:
        return value.strip()

    def model_post_init(self, __context: Any) -> None:
        if not self.idea and not self.script:
            raise ValueError("provide an idea or a script")
        if self.fit_script and not self.script:
            raise ValueError("paste a script to fit the video length to it")


class AutoImageRequest(BaseModel):
    prompt: str = Field(min_length=3, max_length=10000)
    negative_prompt: str | None = Field(default=None, max_length=2000)
    count: int = Field(default=1, ge=1, le=8)
    aspect_ratio: Literal["1:1", "3:4", "4:3", "16:9", "9:16", "2:3", "3:2", "21:9"] = "1:1"
    quality: Literal["1K", "2K"] = "1K"
    provider: ImageProviderChoice = "auto"
    model: str | None = Field(default=None, max_length=120)
    series_id: CharacterReferenceId | None = None
    character_reference_ids: list[CharacterReferenceId] = Field(
        default_factory=list, max_length=MAX_SCENE_CHARACTERS,
    )


class HealthResponse(BaseModel):
    provider: str
    display_name: str
    configured: bool
    enabled: bool
    reachable: bool | None = None
    authenticated: bool | None = None
    rate_limited: bool | None = None
    detail: str = ""
    checked_at: str | None = None


class ProviderInfoResponse(BaseModel):
    name: str
    display_name: str
    media_types: list[str]
    enabled: bool
    configured: bool
    capabilities: dict[str, Any]
    health: HealthResponse | None = None
    pricing: dict[str, Any] | None = None


class JobOut(BaseModel):
    id: int
    job_index: int
    type: str
    prompt: str
    negative_prompt: str | None
    provider: str
    model: str | None
    fallback_provider: str | None
    requested_settings: dict[str, Any]
    actual_settings: dict[str, Any]
    status: str
    attempts: int
    max_attempts: int
    remote_task_id: str | None
    remote_video_id: str | None
    remote_output_url: str | None
    local_output_path: str | None
    error_type: str | None
    error_message: str | None
    created_at: str
    started_at: str | None
    completed_at: str | None
    updated_at: str


class BatchOut(BaseModel):
    id: int
    name: str
    media_type: str
    status: str
    total_jobs: int
    completed_jobs: int
    failed_jobs: int
    pricing_acknowledged: bool
    fallback_provider: str | None
    created_at: str
    updated_at: str


class DashboardStats(BaseModel):
    batches_today: int
    total_batches: int
    jobs_pending: int
    jobs_queued_remote: int
    jobs_processing: int
    jobs_polling: int
    jobs_completed: int
    jobs_failed: int
    jobs_cancelled: int
    free_only_mode: bool
    providers_online: int
    providers_offline: int
    pricing_stale: bool
    storage_used_mb: float | None = None
