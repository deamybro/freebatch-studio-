"""Pollinations AI image & video generation providers (gen.pollinations.ai).

Official unified API (enter.pollinations.ai / gen.pollinations.ai):
  GET /image/models                             list models (open metadata)
  GET /image/{prompt}?model=...&width=...       sync image bytes
  GET /video/{prompt}?model=...&duration=...    async video (Prefer: respond-async) or cached MP4
  GET /v1/jobs/{job_id}                         poll async job status
  GET /v1/jobs/{job_id}/result                  fetch completed async output
"""

from __future__ import annotations

import asyncio
import time
from typing import Any
from urllib.parse import quote

import httpx

from app.config import get_pollinations_api_key
from app.constants import (
    POLLINATIONS_RATIO_DIMENSIONS,
    PROVIDER_POLLINATIONS_IMAGE,
    PROVIDER_POLLINATIONS_VIDEO,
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
from app.reference_storage import (
    ReferenceStorage,
    ReferenceStorageError,
    load_character_portraits,
)
from app.security import SecurityError, validate_remote_url

BASE_URL = "https://gen.pollinations.ai"
DOC_URL = "https://enter.pollinations.ai"
DEFAULT_IMAGE_MODEL = "flux"
DEFAULT_VIDEO_MODEL = "wan"

VALID_IMAGE_MIMES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
VALID_VIDEO_MIMES = {"video/mp4", "video/quicktime", "video/webm"}
_VIDEO_RATIOS = {"21:9", "16:9", "4:3", "1:1", "3:4", "9:16"}

_EXT_BY_MIME = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
    "video/mp4": "mp4",
    "video/quicktime": "mov",
    "video/webm": "webm",
}


def normalize_pollinations_seconds(settings: dict[str, Any]) -> int:
    raw = settings.get("seconds") or settings.get("duration") or 5
    if isinstance(raw, str):
        raw = raw.strip().lower().removesuffix("s")
    try:
        seconds = round(float(raw))
    except (TypeError, ValueError):
        seconds = 5
    return max(2, min(10, seconds))


def _image_dimensions(settings: dict[str, Any]) -> tuple[int, int]:
    ratio = settings.get("ratio") or "1:1"
    w, h = POLLINATIONS_RATIO_DIMENSIONS.get(ratio, (1024, 1024))
    if (settings.get("size") or "1K").upper() == "2K":
        scale = min(1.5, 1536 / max(w, h))
        w = max(512, round((w * scale) / 16) * 16)
        h = max(512, round((h * scale) / 16) * 16)
    return w, h


def _classify_pollinations_http(resp: httpx.Response, label: str) -> ProviderError:
    body = resp.text[:2000]
    lower = body.lower()
    if resp.status_code in (402, 403) and any(
        tok in lower for tok in ("pollen", "balance", "insufficient", "quota", "credit")
    ):
        return ProviderError(
            "quota",
            "Pollinations free Pollen quota exhausted",
            status_code=resp.status_code,
            http_body=body,
        )
    return classify_http_error(
        httpx.HTTPStatusError(
            f"{label}: HTTP {resp.status_code}",
            request=resp.request,
            response=resp,
        )
    )


class _PollinationsBase(BaseProvider):
    _models_endpoint = "/image/models"

    def __init__(
        self,
        *args: Any,
        reference_storage: ReferenceStorage | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.reference_storage = reference_storage
        self._auth_verified: bool | None = None
        self._models_cache: list[dict[str, Any]] = []
        self._models_ts = 0.0

    def is_configured(self) -> bool:
        return bool(get_pollinations_api_key())

    def _headers(self, *, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {get_pollinations_api_key()}",
            "User-Agent": "FreeBatchStudio/1.0",
        }
        if extra:
            headers.update(extra)
        return headers

    async def active_models(self, force: bool = False) -> list[dict[str, Any]]:
        if self._models_cache and not force and (time.time() - self._models_ts) < 300:
            return self._models_cache
        try:
            resp = await self.client.get(
                f"{BASE_URL}{self._models_endpoint}",
                headers=self._headers() if self.is_configured() else None,
                timeout=httpx.Timeout(20),
            )
            if resp.status_code >= 400:
                raise _classify_pollinations_http(resp, "pollinations models")
            raw = resp.json()
            items = raw.get("data", []) if isinstance(raw, dict) else raw
            normalized: list[dict[str, Any]] = []
            for item in items if isinstance(items, list) else []:
                if isinstance(item, str):
                    normalized.append({"name": item})
                elif isinstance(item, dict):
                    name = item.get("name") or item.get("id")
                    if name:
                        normalized.append({**item, "name": str(name)})
            self._models_cache = normalized
            self._models_ts = time.time()
            return normalized
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderError("network", f"could not fetch Pollinations models: {exc}") from exc

    async def healthcheck(self) -> HealthStatus:
        if not self.is_configured():
            return HealthStatus(
                state="configured",
                detail="Set POLLINATIONS_API_KEY from enter.pollinations.ai in .env",
                reachable=None,
                authenticated=False,
            )
        try:
            resp = await self.client.get(f"{BASE_URL}/image/models", timeout=httpx.Timeout(5))
            if resp.status_code == 200:
                auth_state = bool(self._auth_verified)
                return HealthStatus(
                    state="authenticated" if auth_state else "reachable",
                    detail=(
                        "API gateway reachable and verified"
                        if auth_state
                        else "API gateway reachable; API key configured"
                    ),
                    reachable=True,
                    authenticated=auth_state,
                )
            return HealthStatus(
                state="unavailable",
                detail=f"HTTP {resp.status_code}",
                reachable=False,
                authenticated=None,
            )
        except httpx.HTTPError as exc:
            return HealthStatus(
                state="unavailable",
                detail=f"connection error: {exc}",
                reachable=False,
                authenticated=None,
            )


class PollinationsImageProvider(_PollinationsBase):
    name = PROVIDER_POLLINATIONS_IMAGE
    display_name = "Pollinations Image"
    media_types = ("image",)

    def capabilities(self) -> dict[str, Any]:
        return {
            **super().capabilities(),
            "models": ["flux", "zimage", "black-forest-labs/flux.1-schnell", "tongyi-mai/z-image-turbo"],
            "job_types": ["text_to_image", "image_to_image"],
            "sizes": ["1K", "2K"],
            "ratios": list(POLLINATIONS_RATIO_DIMENSIONS),
            "dimensions": {
                (ratio, "1K"): f"{w}x{h}"
                for ratio, (w, h) in POLLINATIONS_RATIO_DIMENSIONS.items()
            },
            "doc_url": DOC_URL,
            "supports_base64": False,
            "note": "Unified gateway (gen.pollinations.ai) with free daily Pollen on enter.pollinations.ai.",
        }

    async def validate_job(self, job: dict) -> None:
        if not self.is_configured():
            raise ProviderError("auth", "POLLINATIONS_API_KEY is not configured in .env")
        if not (job.get("prompt") or "").strip():
            raise ProviderError("invalid_request", "prompt is required")
        settings = job.get("requested_settings") or {}
        if settings.get("character_reference_ids") and (
            not self.reference_storage or not self.reference_storage.configured
        ):
            raise ProviderError(
                "invalid_request",
                "Pollinations saved portraits require R2 storage; use Agnes Image or Cloudflare Workers AI",
            )
        ratio = settings.get("ratio") or "1:1"
        if ratio not in POLLINATIONS_RATIO_DIMENSIONS:
            raise ProviderError(
                "invalid_request", f"ratio must be one of {tuple(POLLINATIONS_RATIO_DIMENSIONS)}"
            )

    async def _fetch_image(self, prompt: str, params: dict[str, Any]) -> bytes:
        encoded = quote(prompt, safe="")
        try:
            resp = await self.client.get(
                f"{BASE_URL}/image/{encoded}",
                params=params,
                headers=self._headers(),
                timeout=httpx.Timeout(self._setting("request_timeout_seconds", 300)),
            )
            if resp.status_code >= 400:
                raise _classify_pollinations_http(resp, "pollinations image")
        except httpx.TimeoutException as exc:
            raise ProviderError("timeout", "Pollinations Image timed out", http_body=str(exc)) from exc
        except httpx.HTTPError as exc:
            raise ProviderError("network", f"connection error: {exc}", http_body=str(exc)) from exc

        mime = sniff_mime(resp.content[:1024])
        if mime not in VALID_IMAGE_MIMES:
            raise ProviderError(
                "provider_rejected",
                f"Pollinations returned unsupported content type {mime!r}",
                http_body=resp.text[:500],
            )
        return resp.content

    async def verify(self) -> HealthStatus:
        if not self.is_configured():
            return HealthStatus(
                state="configured",
                detail="POLLINATIONS_API_KEY not configured",
                reachable=None,
                authenticated=False,
            )
        try:
            await self._fetch_image(
                "A single red circle on a white background",
                {"model": DEFAULT_IMAGE_MODEL, "width": 512, "height": 512, "nologo": "true"},
            )
            self._auth_verified = True
            return HealthStatus(
                state="authenticated",
                detail="1 Pollinations image generation succeeded",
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
        settings = job.get("requested_settings") or {}
        prompt = (job.get("prompt") or "").strip()
        model = (job.get("model") or DEFAULT_IMAGE_MODEL).strip()
        width, height = _image_dimensions(settings)
        params: dict[str, Any] = {
            "model": model,
            "width": width,
            "height": height,
            "nologo": "true",
        }
        if settings.get("seed") is not None:
            params["seed"] = int(settings["seed"])
        if negative := (settings.get("negative_prompt") or job.get("negative_prompt")):
            params["negative_prompt"] = str(negative)
        urls = list(settings.get("image_urls") or [])
        if ids := settings.get("character_reference_ids"):
            try:
                portraits = await asyncio.to_thread(load_character_portraits, self.db, ids[:1])
                shared = await asyncio.to_thread(
                    lambda: self.reference_storage.share_character_portrait(portraits[0]).url
                )
                urls = [shared]
            except ReferenceStorageError as exc:
                raise ProviderError("invalid_request", str(exc)) from exc
        if urls:
            params["image"] = urls[0]

        await self._rate_acquire("pollinations_image:default")
        self._log(job.get("id"), "submit", model=model, width=width, height=height)
        raw_bytes = await self._fetch_image(prompt, params)
        mime = sniff_mime(raw_bytes[:1024]) or "image/jpeg"
        ext = _EXT_BY_MIME.get(mime, "jpg")
        self._auth_verified = True
        self._log(job.get("id"), "submit_ok", model=model, bytes=len(raw_bytes))
        return SubmitResult(
            status="processing",
            raw_output=raw_bytes,
            actual_settings={"model": model, "width": width, "height": height, "extension": ext},
            model=model,
            sanitized_payload={"model": model, "width": width, "height": height},
            sanitized_response={"bytes": len(raw_bytes), "mime": mime},
        )

    async def poll(self, job: dict) -> PollResult:
        raise ProviderError("invalid_request", "Pollinations Image is synchronous")

    async def cancel(self, job: dict) -> None:
        self._log(job.get("id"), "cancel", note="sync provider - no remote cancel")

    def output_mime(self) -> set[str]:
        return VALID_IMAGE_MIMES

    def expected_extension(self, job: dict, actual: dict) -> str:
        return str((actual or {}).get("extension") or "jpg")


class PollinationsVideoProvider(_PollinationsBase):
    name = PROVIDER_POLLINATIONS_VIDEO
    display_name = "Pollinations Video"
    media_types = ("video",)
    supports_async = True
    _models_endpoint = "/video/models"

    def capabilities(self) -> dict[str, Any]:
        return {
            **super().capabilities(),
            "models": ["wan", "seedance", "alibaba/wan-2.2-fast", "bytedance/seedance-2.0"],
            "job_types": ["text_to_video", "image_to_video"],
            "duration_seconds": [2, 3, 4, 5, 6, 7, 8, 9, 10],
            "ratios": sorted(_VIDEO_RATIOS),
            "doc_url": DOC_URL,
            "asynchronous": True,
            "note": "Generates clips with Wan / Seedance via gen.pollinations.ai (all video models require paid Pollen balance; disable FREE-ONLY mode after topping up).",
        }

    async def validate_job(self, job: dict) -> None:
        if not self.is_configured():
            raise ProviderError("auth", "POLLINATIONS_API_KEY is not configured in .env")
        if not (job.get("prompt") or "").strip():
            raise ProviderError("invalid_request", "prompt is required")
        settings = job.get("requested_settings") or {}
        job_type = job.get("type", "text_to_video")
        if job_type == "keyframes":
            raise ProviderError(
                "provider_rejected",
                "Pollinations Video supports text_to_video and single-frame image_to_video",
            )
        if job_type == "image_to_video" and not (settings.get("image_url") or "").strip():
            raise ProviderError("invalid_request", "image_to_video requires a public HTTPS image_url")
        if settings.get("character_reference_ids") and (
            not self.reference_storage or not self.reference_storage.configured
        ):
            raise ProviderError("invalid_request", "Motion character references require private R2 storage")
        ratio = settings.get("ratio") or "16:9"
        if ratio not in _VIDEO_RATIOS:
            raise ProviderError("invalid_request", f"unsupported aspect ratio: {ratio}")

    async def verify(self) -> HealthStatus:
        if not self.is_configured():
            return HealthStatus(
                state="configured",
                detail="POLLINATIONS_API_KEY not configured",
                reachable=None,
                authenticated=False,
            )
        try:
            resp = await self.client.get(
                f"{BASE_URL}/video/{quote('A single ocean wave rolling gently', safe='')}",
                params={"model": DEFAULT_VIDEO_MODEL, "duration": 2, "aspectRatio": "16:9", "nologo": "true"},
                headers=self._headers(extra={"Prefer": "respond-async"}),
                timeout=httpx.Timeout(30),
            )
            if resp.status_code >= 400:
                raise _classify_pollinations_http(resp, "pollinations video verify")
            self._auth_verified = True
            return HealthStatus(
                state="authenticated",
                detail="video task creation succeeded",
                reachable=True,
                authenticated=True,
            )
        except ProviderError as exc:
            self._auth_verified = exc.category != "auth"
            return HealthStatus(
                state="authenticated" if exc.category == "auth" else "unavailable",
                detail=f"video check failed ({exc.category})",
                reachable=exc.category != "network",
                authenticated=False if exc.category == "auth" else None,
            )
        except httpx.HTTPError as exc:
            return HealthStatus(
                state="unavailable",
                detail=f"connection error: {exc}",
                reachable=False,
                authenticated=None,
            )

    async def submit(self, job: dict) -> SubmitResult:
        await self.validate_job(job)
        settings = job.get("requested_settings") or {}
        prompt = (job.get("prompt") or "").strip()
        if negative := (settings.get("negative_prompt") or job.get("negative_prompt")):
            prompt = f"{prompt}\nAvoid: {negative}"
        model = (job.get("model") or DEFAULT_VIDEO_MODEL).strip()
        seconds = normalize_pollinations_seconds(settings)
        ratio = settings.get("ratio") or "16:9"
        params: dict[str, Any] = {
            "model": model,
            "duration": seconds,
            "aspectRatio": ratio,
            "nologo": "true",
        }
        if settings.get("seed") is not None:
            params["seed"] = int(settings["seed"])

        if ids := settings.get("character_reference_ids"):
            try:
                portraits = await asyncio.to_thread(load_character_portraits, self.db, ids[:1])
                params["image"] = await asyncio.to_thread(
                    lambda: self.reference_storage.share_character_portrait(portraits[0]).url
                )
            except ReferenceStorageError as exc:
                raise ProviderError("invalid_request", str(exc)) from exc
        elif image_url := (settings.get("image_url") or "").strip():
            try:
                params["image"] = validate_remote_url(image_url)
            except SecurityError as exc:
                raise ProviderError("invalid_request", str(exc)) from exc

        await self._rate_acquire("pollinations_video:submit")
        self._log(job.get("id"), "submit", model=model, seconds=seconds, aspect_ratio=ratio)

        try:
            resp = await self.client.get(
                f"{BASE_URL}/video/{quote(prompt, safe='')}",
                params=params,
                headers=self._headers(extra={"Prefer": "respond-async"}),
                timeout=httpx.Timeout(self._setting("request_timeout_seconds", 300)),
            )
            if resp.status_code >= 400:
                raise _classify_pollinations_http(resp, "pollinations video create")
        except httpx.TimeoutException as exc:
            raise ProviderError("timeout", "Pollinations Video timed out", http_body=str(exc)) from exc
        except httpx.HTTPError as exc:
            raise ProviderError("network", f"connection error: {exc}", http_body=str(exc)) from exc

        mime = sniff_mime(resp.content[:1024])
        if resp.status_code == 200 and mime in VALID_VIDEO_MIMES:
            self._auth_verified = True
            return SubmitResult(
                status="processing",
                raw_output=resp.content,
                actual_settings={"model": model, "seconds": seconds, "aspect_ratio": ratio},
                model=model,
                sanitized_payload={"model": model, "seconds": seconds, "aspect_ratio": ratio},
                sanitized_response={"bytes": len(resp.content), "mime": mime},
            )

        try:
            data = resp.json()
        except ValueError:
            data = {}
        task_id = (
            (data.get("id") or data.get("job_id")) if isinstance(data, dict) else None
        )
        if not task_id and (loc := resp.headers.get("location")):
            task_id = loc.rstrip("/").rsplit("/", 1)[-1]
        if not task_id:
            raise ProviderError(
                "provider_rejected",
                "Pollinations Video did not return a job ID or MP4 video",
                http_body=resp.text[:1000],
            )
        self._auth_verified = True
        self._log(job.get("id"), "submit_ok", task_id=task_id, model=model)
        return SubmitResult(
            status="queued_remote",
            remote_task_id=str(task_id),
            actual_settings={"model": model, "seconds": seconds, "aspect_ratio": ratio},
            model=model,
            sanitized_payload={"model": model, "seconds": seconds, "aspect_ratio": ratio},
            sanitized_response={"id": task_id, "status": data.get("status") if isinstance(data, dict) else "pending"},
        )

    async def poll(self, job: dict) -> PollResult:
        task_id = job.get("remote_task_id")
        if not task_id:
            raise ProviderError("invalid_request", "missing remote_task_id")
        await self._rate_acquire("pollinations_video:poll")
        try:
            resp = await self.client.get(
                f"{BASE_URL}/v1/jobs/{task_id}",
                headers=self._headers(),
                timeout=httpx.Timeout(self._setting("poll_timeout_seconds", 60)),
            )
            if resp.status_code >= 400:
                raise _classify_pollinations_http(resp, "pollinations video poll")
            data = resp.json()
        except httpx.TimeoutException as exc:
            raise ProviderError("timeout", "Pollinations Video poll timed out", http_body=str(exc)) from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderError("network", f"poll failed: {exc}", http_body=str(exc)) from exc

        status = str(data.get("status") or "").lower()
        if status in ("pending", "queued", "created"):
            return PollResult(status="queued", actual_settings={"status": status}, sanitized_response=data)
        if status in ("processing", "running", "in_progress"):
            return PollResult(status="processing", actual_settings={"status": status}, sanitized_response=data)
        if status == "cancelled":
            return PollResult(status="cancelled", sanitized_response=data)
        if status in ("failed", "error"):
            return PollResult(
                status="failed",
                error=str(data.get("error") or data.get("message") or "Pollinations Video failed"),
                sanitized_response=data,
            )
        if status in ("succeeded", "completed"):
            direct_url = data.get("url") or data.get("output_url")
            if direct_url:
                return PollResult(
                    status="completed",
                    remote_output_url=str(direct_url),
                    actual_settings={"status": status},
                    model=job.get("model"),
                    sanitized_response=data,
                )
            try:
                res = await self.client.get(
                    f"{BASE_URL}/v1/jobs/{task_id}/result",
                    headers=self._headers(),
                    timeout=httpx.Timeout(self._setting("download_timeout_seconds", 300)),
                    follow_redirects=True,
                )
                if res.status_code >= 400:
                    raise _classify_pollinations_http(res, "pollinations video result")
            except httpx.TimeoutException as exc:
                raise ProviderError("timeout", "Pollinations Video result timed out") from exc
            except httpx.HTTPError as exc:
                raise ProviderError("network", f"result fetch failed: {exc}") from exc

            mime = sniff_mime(res.content[:1024])
            if mime in VALID_VIDEO_MIMES:
                return PollResult(
                    status="completed",
                    raw_output=res.content,
                    actual_settings={"status": status, "bytes": len(res.content)},
                    model=job.get("model"),
                    sanitized_response={"bytes": len(res.content), "mime": mime},
                )
            try:
                payload = res.json()
            except ValueError as exc:
                raise ProviderError("provider_rejected", "Pollinations video result was not a valid MP4") from exc
            if url := (payload.get("url") or payload.get("output_url")):
                return PollResult(
                    status="completed",
                    remote_output_url=str(url),
                    actual_settings={"status": status},
                    model=job.get("model"),
                    sanitized_response=payload,
                )
            raise ProviderError("provider_rejected", "Pollinations result payload had no video")

        return PollResult(status="processing", actual_settings={"status": status}, sanitized_response=data)

    def output_mime(self) -> set[str]:
        return VALID_VIDEO_MIMES

    def expected_extension(self, job: dict, actual: dict) -> str:
        return "mp4"
