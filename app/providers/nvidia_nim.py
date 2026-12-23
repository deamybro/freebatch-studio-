"""NVIDIA NIM image and video providers (build.nvidia.com free prototyping tier).

Official REST APIs (ai.api.nvidia.com & integrate.api.nvidia.com):
  GET  https://integrate.api.nvidia.com/v1/models                             auth & gateway check
  POST https://ai.api.nvidia.com/v1/genai/black-forest-labs/flux.2-klein-4b   fast 4-step image
  POST https://ai.api.nvidia.com/v1/genai/black-forest-labs/flux-3-image-klein fast image
  POST https://ai.api.nvidia.com/v1/cosmos/nvidia/cosmos3-nano                provisioned/local video
  POST https://ai.api.nvidia.com/v1/genai/stabilityai/stable-video-diffusion  legacy I2V
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from typing import Any

import httpx

from app.config import get_nvidia_api_key
from app.constants import (
    NVIDIA_RATIO_DIMENSIONS,
    PROVIDER_NVIDIA_IMAGE,
    PROVIDER_NVIDIA_VIDEO,
)
from app.downloader import sniff_mime
from app.providers.base import (
    BaseProvider,
    HealthStatus,
    PollResult,
    ProviderError,
    SubmitResult,
    classify_http_error,
)
from app.reference_storage import ReferenceStorageError, load_character_portraits
from app.security import SecurityError, validate_remote_url

MODELS_URL = "https://integrate.api.nvidia.com/v1/models"
GENAI_BASE = "https://ai.api.nvidia.com/v1/genai"
COSMOS_URL = "https://ai.api.nvidia.com/v1/cosmos/nvidia/cosmos3-nano"
SVD_URL = f"{GENAI_BASE}/stabilityai/stable-video-diffusion"
DOC_URL = "https://build.nvidia.com"

DEFAULT_IMAGE_MODEL = "black-forest-labs/flux.2-klein-4b"
DEFAULT_VIDEO_MODEL = "nvidia/cosmos3-nano"

_IMAGE_MODEL_ALIASES = {
    "flux.2-klein-4b": DEFAULT_IMAGE_MODEL,
    "flux.2-klein": DEFAULT_IMAGE_MODEL,
    "flux.1-schnell": DEFAULT_IMAGE_MODEL,
    "flux.1-dev": DEFAULT_IMAGE_MODEL,
    "black-forest-labs/flux.1-schnell": DEFAULT_IMAGE_MODEL,
    "black-forest-labs/flux.1-dev": DEFAULT_IMAGE_MODEL,
    "flux-3-image-klein": "black-forest-labs/flux-3-image-klein",
}

VALID_IMAGE_MIMES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
VALID_VIDEO_MIMES = {"video/mp4", "video/quicktime", "video/webm"}

_COSMOS_RESOLUTIONS = {
    "16:9": "480_16_9",
    "9:16": "480_9_16",
    "1:1": "480_1_1",
}


class _NvidiaBase(BaseProvider):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._auth_verified: bool | None = None

    def is_configured(self) -> bool:
        return bool(get_nvidia_api_key())

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {get_nvidia_api_key()}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    async def healthcheck(self) -> HealthStatus:
        if not self.is_configured():
            return HealthStatus(
                state="configured",
                detail="Set NVIDIA_API_KEY (nvapi-...) from build.nvidia.com in .env",
                reachable=None,
                authenticated=False,
            )
        try:
            resp = await self.client.get(
                MODELS_URL, headers=self._headers(), timeout=httpx.Timeout(5),
            )
            if resp.status_code == 200:
                self._auth_verified = True
                return HealthStatus(
                    state="authenticated",
                    detail="NVIDIA NIM gateway reachable and key accepted",
                    reachable=True,
                    authenticated=True,
                )
            if resp.status_code in (401, 403):
                self._auth_verified = False
                return HealthStatus(
                    state="authenticated",
                    detail=f"reachable but key rejected (HTTP {resp.status_code})",
                    reachable=True,
                    authenticated=False,
                )
            return HealthStatus(
                state="unavailable",
                detail=f"HTTP {resp.status_code}",
                reachable=resp.status_code < 500,
                authenticated=None,
            )
        except httpx.HTTPError as exc:
            return HealthStatus(
                state="unavailable",
                detail=f"connection error: {exc}",
                reachable=False,
                authenticated=None,
            )

    async def _post_genai(self, url: str, payload: dict[str, Any], label: str) -> dict[str, Any]:
        try:
            resp = await self.client.post(
                url,
                headers=self._headers(),
                json=payload,
                timeout=httpx.Timeout(self._setting("request_timeout_seconds", 300)),
            )
            if resp.status_code >= 400:
                raise classify_http_error(
                    httpx.HTTPStatusError(
                        f"{label} failed: {resp.status_code}",
                        request=resp.request,
                        response=resp,
                    )
                )
        except httpx.TimeoutException as exc:
            raise ProviderError("timeout", f"{label} timed out", http_body=str(exc)) from exc
        except httpx.HTTPError as exc:
            raise ProviderError("network", f"connection error: {exc}", http_body=str(exc)) from exc

        try:
            data = resp.json()
        except ValueError as exc:
            raise ProviderError("provider_rejected", f"invalid JSON from {label}") from exc
        if not isinstance(data, dict):
            raise ProviderError("provider_rejected", f"unexpected JSON payload from {label}")
        return data


class NvidiaImageProvider(_NvidiaBase):
    name = PROVIDER_NVIDIA_IMAGE
    display_name = "NVIDIA NIM Image"
    media_types = ("image",)

    def capabilities(self) -> dict[str, Any]:
        return {
            **super().capabilities(),
            "models": [
                DEFAULT_IMAGE_MODEL,
                "black-forest-labs/flux-3-image-klein",
            ],
            "job_types": ["text_to_image"],
            "sizes": ["1K", "2K"],
            "ratios": list(NVIDIA_RATIO_DIMENSIONS),
            "dimensions": {
                (ratio, "1K"): f"{w}x{h}"
                for ratio, (w, h) in NVIDIA_RATIO_DIMENSIONS.items()
            },
            "doc_url": DOC_URL,
            "supports_base64": True,
            "note": "Free NVIDIA Developer prototyping tier (FLUX.2 / FLUX.3 Klein, RPM-limited, non-commercial).",
        }

    async def validate_job(self, job: dict) -> None:
        if not self.is_configured():
            raise ProviderError("auth", "NVIDIA_API_KEY is not configured in .env")
        if not (job.get("prompt") or "").strip():
            raise ProviderError("invalid_request", "prompt is required")
        settings = job.get("requested_settings") or {}
        if job.get("type", "text_to_image") != "text_to_image" or settings.get("character_reference_ids"):
            raise ProviderError(
                "provider_rejected",
                "NVIDIA NIM image endpoints support text_to_image only",
            )
        ratio = settings.get("ratio") or "1:1"
        if ratio not in NVIDIA_RATIO_DIMENSIONS:
            raise ProviderError(
                "invalid_request", f"ratio must be one of {tuple(NVIDIA_RATIO_DIMENSIONS)}"
            )

    def _endpoint_and_payload(self, job: dict) -> tuple[str, str, dict[str, Any], int, int]:
        settings = job.get("requested_settings") or {}
        raw_model = (job.get("model") or DEFAULT_IMAGE_MODEL).strip()
        model = _IMAGE_MODEL_ALIASES.get(raw_model, raw_model)

        ratio = settings.get("ratio") or "1:1"
        width, height = NVIDIA_RATIO_DIMENSIONS.get(ratio, (1024, 1024))
        prompt = (job.get("prompt") or "").strip()
        if negative := (settings.get("negative_prompt") or job.get("negative_prompt")):
            prompt = f"{prompt}\nAvoid: {negative}"

        if "klein" in model or "flux.2" in model or "flux-3" in model:
            steps = min(8, max(1, int(settings.get("steps") or 4)))
            payload: dict[str, Any] = {
                "prompt": prompt,
                "width": width,
                "height": height,
                "steps": steps,
            }
        else:
            steps = min(50, max(1, int(settings.get("steps") or 4)))
            payload = {"prompt": prompt, "steps": steps}
            if settings.get("seed") is not None:
                payload["seed"] = int(settings["seed"])

        slug = model.lstrip("/")
        return f"{GENAI_BASE}/{slug}", model, payload, width, height

    async def verify(self) -> HealthStatus:
        if not self.is_configured():
            return HealthStatus(
                state="configured",
                detail="NVIDIA_API_KEY not configured",
                reachable=None,
                authenticated=False,
            )
        try:
            data = await self._post_genai(
                f"{GENAI_BASE}/{DEFAULT_IMAGE_MODEL}",
                {"prompt": "Minimalist blue cube on wooden desk", "width": 1024, "height": 1024, "steps": 4},
                "nvidia image verify",
            )
            artifacts = data.get("artifacts") or []
            if not artifacts or not artifacts[0].get("base64"):
                raise ProviderError("provider_rejected", "verify response missing artifacts")
            self._auth_verified = True
            return HealthStatus(
                state="authenticated",
                detail="1 FLUX.2-klein generation succeeded",
                reachable=True,
                authenticated=True,
            )
        except ProviderError as exc:
            self._auth_verified = exc.category != "auth"
            return HealthStatus(
                state="authenticated" if exc.category == "auth" else "unavailable",
                detail=f"generation failed ({exc.category})",
                reachable=exc.category != "network",
                authenticated=False if exc.category == "auth" else None,
            )

    async def submit(self, job: dict) -> SubmitResult:
        await self.validate_job(job)
        url, model, payload, width, height = self._endpoint_and_payload(job)
        await self._rate_acquire("nvidia_image:default")
        self._log(job.get("id"), "submit", model=model, width=width, height=height)
        data = await self._post_genai(url, payload, "nvidia image")
        artifacts = data.get("artifacts") or []
        b64 = artifacts[0].get("base64") if artifacts and isinstance(artifacts[0], dict) else data.get("image")
        if not b64:
            raise ProviderError(
                "provider_rejected",
                "NVIDIA NIM response contained no image artifacts",
                http_body=str(data)[:1000],
            )
        self._auth_verified = True
        self._log(job.get("id"), "submit_ok", model=model)
        return SubmitResult(
            status="processing",
            b64_output=str(b64),
            actual_settings={"model": model, "width": width, "height": height, "extension": "jpg"},
            model=model,
            sanitized_payload={"model": model, "width": width, "height": height},
            sanitized_response={"artifact_count": len(artifacts)},
        )

    async def poll(self, job: dict) -> PollResult:
        raise ProviderError("invalid_request", "NVIDIA NIM Image is synchronous")

    async def cancel(self, job: dict) -> None:
        self._log(job.get("id"), "cancel", note="sync provider - no remote cancel")

    def output_mime(self) -> set[str]:
        return VALID_IMAGE_MIMES

    def expected_extension(self, job: dict, actual: dict) -> str:
        return str((actual or {}).get("extension") or "jpg")


class NvidiaVideoProvider(_NvidiaBase):
    name = PROVIDER_NVIDIA_VIDEO
    display_name = "NVIDIA NIM Video"
    media_types = ("video",)
    supports_async = False

    def capabilities(self) -> dict[str, Any]:
        return {
            **super().capabilities(),
            "models": [DEFAULT_VIDEO_MODEL, "stabilityai/stable-video-diffusion"],
            "job_types": ["text_to_video", "image_to_video"],
            "ratios": ["16:9", "9:16", "1:1"],
            "doc_url": DOC_URL,
            "asynchronous": False,
            "note": "Requires NVIDIA account provisioning for Cosmos video endpoints (public free keys support FLUX.2/FLUX.3 images).",
        }

    async def validate_job(self, job: dict) -> None:
        if not self.is_configured():
            raise ProviderError("auth", "NVIDIA_API_KEY is not configured in .env")
        if not (job.get("prompt") or "").strip():
            raise ProviderError("invalid_request", "prompt is required")
        job_type = job.get("type", "text_to_video")
        if job_type == "keyframes":
            raise ProviderError(
                "provider_rejected",
                "NVIDIA NIM Video supports text_to_video and single-frame image_to_video",
            )
        settings = job.get("requested_settings") or {}
        if job_type == "image_to_video" and not (
            (settings.get("image_url") or "").strip() or settings.get("character_reference_ids")
        ):
            raise ProviderError("invalid_request", "image_to_video requires an image_url or portrait")

    async def verify(self) -> HealthStatus:
        return await self.healthcheck()

    async def _load_image_data_url(self, settings: dict[str, Any]) -> str:
        if ids := settings.get("character_reference_ids"):
            try:
                portraits = await asyncio.to_thread(load_character_portraits, self.db, ids[:1])
            except ReferenceStorageError as exc:
                raise ProviderError("invalid_request", str(exc)) from exc
            return "data:image/jpeg;base64," + base64.b64encode(portraits[0]).decode("ascii")

        raw_url = (settings.get("image_url") or "").strip()
        try:
            url = validate_remote_url(raw_url, allow_private=False)
        except SecurityError as exc:
            raise ProviderError("invalid_request", str(exc)) from exc
        try:
            resp = await self.client.get(url, timeout=httpx.Timeout(30), follow_redirects=True)
            if resp.status_code >= 400:
                raise ProviderError("invalid_request", f"could not fetch source image (HTTP {resp.status_code})")
        except httpx.HTTPError as exc:
            raise ProviderError("network", f"could not fetch source image: {exc}") from exc
        mime = sniff_mime(resp.content[:1024]) or "image/jpeg"
        return f"data:{mime};base64," + base64.b64encode(resp.content).decode("ascii")

    async def submit(self, job: dict) -> SubmitResult:
        await self.validate_job(job)
        settings = job.get("requested_settings") or {}
        job_type = job.get("type", "text_to_video")
        ratio = settings.get("ratio") or "16:9"
        fps = int(settings.get("fps") or 24)
        use_svd = (
            job_type == "image_to_video"
            or bool(settings.get("image_url"))
            or bool(settings.get("character_reference_ids"))
            or "stable-video-diffusion" in (job.get("model") or "")
        )

        await self._rate_acquire("nvidia_video:default")

        if use_svd:
            model = "stabilityai/stable-video-diffusion"
            image_data = await self._load_image_data_url(settings)
            payload: dict[str, Any] = {
                "image": image_data,
                "cfg_scale": 2.5,
                "seed": int(settings.get("seed") or 0),
            }
            self._log(job.get("id"), "submit", model=model, mode="image_to_video")
            data = await self._post_genai(SVD_URL, payload, "nvidia video")
        else:
            model = (job.get("model") or DEFAULT_VIDEO_MODEL).strip()
            prompt = (job.get("prompt") or "").strip()
            if negative := (settings.get("negative_prompt") or job.get("negative_prompt")):
                prompt = f"{prompt}\nAvoid: {negative}"
            cosmos_res = _COSMOS_RESOLUTIONS.get(ratio, "480_16_9")
            payload = {
                "model_mode": "text2video",
                "prompt": prompt,
                "num_inference_steps": 35,
                "guidance_scale": 6,
                "fps": fps,
                "resolution": cosmos_res,
                "num_frames": 25,
            }
            self._log(job.get("id"), "submit", model=model, mode="text_to_video", resolution=cosmos_res)
            data = await self._post_genai(COSMOS_URL, payload, "nvidia video")

        b64 = data.get("b64_video") or data.get("video")
        if not b64 and (artifacts := data.get("artifacts")) and isinstance(artifacts[0], dict):
            b64 = artifacts[0].get("base64")
        if not b64:
            raise ProviderError(
                "provider_rejected",
                "NVIDIA NIM video response contained no b64_video payload",
                http_body=str(data)[:1000],
            )
        try:
            raw_video = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ProviderError("provider_rejected", "invalid base64 video payload from NVIDIA NIM") from exc

        self._auth_verified = True
        self._log(job.get("id"), "submit_ok", model=model, bytes=len(raw_video))
        return SubmitResult(
            status="processing",
            raw_output=raw_video,
            actual_settings={"model": model, "fps": fps, "aspect_ratio": ratio},
            model=model,
            sanitized_payload={"model": model, "aspect_ratio": ratio},
            sanitized_response={"bytes": len(raw_video)},
        )

    async def poll(self, job: dict) -> PollResult:
        raise ProviderError("invalid_request", "NVIDIA NIM Video is synchronous")

    async def cancel(self, job: dict) -> None:
        self._log(job.get("id"), "cancel", note="sync provider - no remote cancel")

    def output_mime(self) -> set[str]:
        return VALID_VIDEO_MIMES

    def expected_extension(self, job: dict, actual: dict) -> str:
        return "mp4"
