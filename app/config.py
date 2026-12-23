"""FreeBatch Studio - application configuration.

API keys are read from settings, which loads them from the `.env` file and/or
the process environment. They are never
stored in SQLite or returned to the frontend.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "FreeBatch Studio"
    version: str = "1.0.0"
    host: str = "127.0.0.1"
    port: int = 8737

    free_only_mode: bool = True

    data_dir: str = "data"
    output_dir: str = "data/outputs"
    logs_dir: str = "logs"
    db_path: str = "data/app.db"
    production_output_dir: str = "data/productions"
    editor_upload_dir: str = "data/editor"
    log_level: str = "INFO"

    poll_interval_seconds: int = 15
    max_attempts: int = 3
    request_timeout_seconds: int = 300
    poll_timeout_seconds: int = 60
    download_timeout_seconds: int = 300

    max_download_size_mb: int = 2048
    max_reference_size_mb: int = 50

    pricing_stale_days: int = 14
    large_batch_warn_threshold: int = 50

    horde_anonymous: bool = True
    horde_steps: int = 20
    horde_max_dimension: int = 1024

    zip_include_metadata: bool = True

    # Local production toolchain. FFmpeg/ffprobe may resolve from PATH; Piper
    # stays disabled until both its executable and a voice model are provided.
    ffmpeg_path: str = "ffmpeg"
    ffprobe_path: str = "ffprobe"
    piper_path: str = ""
    piper_model_path: str = ""
    whisper_path: str = ""
    whisper_model_path: str = ""
    render_timeout_seconds: int = 3600

    # Secrets (read from .env / environment via pydantic-settings; never
    # stored in SQLite or returned to the frontend).
    agnes_api_key: str = ""
    ai_horde_api_key: str = ""
    cloudflare_account_id: str = ""
    cloudflare_api_token: str = ""
    pollinations_api_key: str = ""
    nvidia_api_key: str = ""
    google_api_key: str = ""
    google_planning_model: str = "gemini-3.8-flash"
    google_planning_fallback_model: str = "gemini-3.1-flash-lite"
    google_tts_model: str = "gemini-3.8-flash-lite-tts"
    google_tts_fallback_model: str = "gemini-2.5-flash-preview-tts"
    google_tts_voice: str = "Kore"
    # Optional single-user deployment credential. When configured, every page
    # and API route (except login and health checks) requires either the signed
    # browser session cookie or ``Authorization: Bearer <token>``.
    freebatch_access_token: str = ""
    # Public URL and exact Host/Origin allowlists for the remote MCP endpoint.
    # The defaults intentionally permit localhost only; hosted deployments must
    # set PUBLIC_BASE_URL or MCP_ALLOWED_HOSTS before a remote client can connect.
    public_base_url: str = ""
    mcp_allowed_hosts: str = "127.0.0.1:*,localhost:*,[::1]:*"
    mcp_allowed_origins: str = ""

    # Private S3-compatible storage for temporary reference images. Cloudflare
    # R2 is the low-cost default, but any private S3-compatible bucket works.
    r2_endpoint_url: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket: str = ""
    reference_url_ttl_seconds: int = 3600
    max_upload_size_mb: int = 10
    max_audio_upload_size_mb: int = 50
    max_video_upload_size_mb: int = 500

    # -- Derived paths -------------------------------------------------
    def data_dir_path(self) -> Path:
        p = Path(self.data_dir)
        if not p.is_absolute():
            p = BASE_DIR / p
        return p

    def output_dir_path(self) -> Path:
        p = Path(self.output_dir)
        if not p.is_absolute():
            p = BASE_DIR / p
        return p

    def logs_dir_path(self) -> Path:
        p = Path(self.logs_dir)
        if not p.is_absolute():
            p = BASE_DIR / p
        return p

    def production_output_dir_path(self) -> Path:
        p = Path(self.production_output_dir)
        if not p.is_absolute():
            p = BASE_DIR / p
        return p

    def editor_upload_dir_path(self) -> Path:
        p = Path(self.editor_upload_dir)
        if not p.is_absolute():
            p = BASE_DIR / p
        return p

    def db_path_resolved(self) -> Path:
        p = Path(self.db_path)
        if not p.is_absolute():
            p = BASE_DIR / p
        return p

    def mcp_host_allowlist(self) -> list[str]:
        values = [item.strip().lower() for item in self.mcp_allowed_hosts.split(",")]
        values = [item for item in values if item]
        public = urlsplit(self.public_base_url.strip()) if self.public_base_url else None
        if public and public.hostname:
            host = public.hostname.lower()
            rendered = f"{host}:{public.port}" if public.port else host
            if rendered not in values:
                values.append(rendered)
        return values

    def mcp_origin_allowlist(self) -> list[str]:
        values = [item.strip() for item in self.mcp_allowed_origins.split(",")]
        values = [item for item in values if item]
        public = self.public_base_url.strip().rstrip("/")
        if public and public not in values:
            values.append(public)
        return values

    def ensure_dirs(self) -> None:
        self.data_dir_path().mkdir(parents=True, exist_ok=True)
        self.output_dir_path().mkdir(parents=True, exist_ok=True)
        self.logs_dir_path().mkdir(parents=True, exist_ok=True)
        self.production_output_dir_path().mkdir(parents=True, exist_ok=True)
        self.editor_upload_dir_path().mkdir(parents=True, exist_ok=True)

    # -- Default rate limits (provider/model/type -> RPM) --------------
    DEFAULT_RATE_LIMITS: dict[str, int] = {
        "agnes_image:1k": 20,
        "agnes_image:2k": 10,
        "agnes_image:3k": 1,
        "agnes_image:4k": 1,
        "agnes_image:default": 20,
        "agnes_video:default": 1,
        "agnes_video:poll": 1,
        "ai_horde:submit": 10,
        "ai_horde:poll": 20,
        "ai_horde:default": 10,
        "cloudflare_image:default": 20,
        "pollinations_image:default": 20,
        "pollinations_video:submit": 10,
        "pollinations_video:poll": 20,
        "nvidia_image:default": 20,
        "nvidia_video:default": 10,
    }

    def defaults_map(self) -> dict[str, Any]:
        return {
            "output_dir": self.output_dir,
            "poll_interval_seconds": self.poll_interval_seconds,
            "max_attempts": self.max_attempts,
            "request_timeout_seconds": self.request_timeout_seconds,
            "download_timeout_seconds": self.download_timeout_seconds,
            "max_download_size_mb": self.max_download_size_mb,
            "max_reference_size_mb": self.max_reference_size_mb,
            "pricing_stale_days": self.pricing_stale_days,
            "large_batch_warn_threshold": self.large_batch_warn_threshold,
            "free_only_mode": "true" if self.free_only_mode else "false",
            "horde_anonymous": "true" if self.horde_anonymous else "false",
            "horde_steps": str(self.horde_steps),
            "horde_max_dimension": str(self.horde_max_dimension),
            "zip_include_metadata": "true" if self.zip_include_metadata else "false",
            "log_level": self.log_level,
            "rate_limits": _dump_json(self.DEFAULT_RATE_LIMITS),
        }


def _dump_json(data: dict) -> str:
    import json

    return json.dumps(data, ensure_ascii=False)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    kwargs: dict[str, Any] = (
        {"_env_file": None} if os.environ.get("FREEBATCH_IGNORE_DOTENV") == "1" else {}
    )
    s = Settings(**kwargs)
    s.ensure_dirs()
    return s


def _env_or_setting(env_name: str, attr: str) -> str:
    if env_name in os.environ:
        return os.environ[env_name].strip()
    return str(getattr(get_settings(), attr) or "").strip()


def get_agnes_api_key() -> str:
    """Return the Agnes API key from settings (.env file or environment)."""
    return _env_or_setting("AGNES_API_KEY", "agnes_api_key")


def get_horde_api_key() -> str:
    """Return the AI Horde API key from settings (.env file or environment).

    Falls back to the anonymous placeholder when nothing is configured.
    """
    return _env_or_setting("AI_HORDE_API_KEY", "ai_horde_api_key") or "0000000000"


def get_google_api_key() -> str:
    """Return the Google AI Studio key without persisting or exposing it."""
    return _env_or_setting("GOOGLE_API_KEY", "google_api_key")


def get_cloudflare_account_id() -> str:
    """Return the Cloudflare Account ID from settings (.env) or environment."""
    return _env_or_setting("CLOUDFLARE_ACCOUNT_ID", "cloudflare_account_id")


def get_cloudflare_api_token() -> str:
    """Return the Cloudflare Workers AI API token from settings (.env) or environment."""
    return _env_or_setting("CLOUDFLARE_API_TOKEN", "cloudflare_api_token")


def get_pollinations_api_key() -> str:
    """Return the Pollinations API key from settings (.env) or environment."""
    return _env_or_setting("POLLINATIONS_API_KEY", "pollinations_api_key")


def get_nvidia_api_key() -> str:
    """Return the NVIDIA NIM API key (nvapi-...) from settings (.env) or environment."""
    return _env_or_setting("NVIDIA_API_KEY", "nvidia_api_key")
