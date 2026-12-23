"""Agnes Video 2.5 Flash provider (asynchronous).

Official API (verified against wiki.agnes-ai.com/en/docs/agnes-video-25-flash):
  POST https://apihub.agnes-ai.com/v1/videos          create task
  GET  https://apihub.agnes-ai.com/agnesapi?video_id=  recommended result lookup
  - task statuses: queued | in_progress | completed | failed
  - seconds is a string in the range 4..12
  - Flash output is fixed to size 720P
  - modes: text, keyframe, reference
  - on completion the MP4 URL is in the top-level url field
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app.config import get_agnes_api_key
from app.constants import DURATION_PRESETS, PROVIDER_AGNES_VIDEO
from app.providers.base import (
    BaseProvider,
    HealthStatus,
    PollResult,
    ProviderError,
    SubmitResult,
    classify_http_error,
)
from app.reference_storage import (
    ReferenceStorage, ReferenceStorageError, load_character_portraits,
)

BASE_URL = "https://apihub.agnes-ai.com"
CREATE_ENDPOINT = "/v1/videos"
RESULT_ENDPOINT = "/agnesapi"
MODEL = "agnes-video-2.5-flash"
DOC_URL = "https://wiki.agnes-ai.com/en/docs/agnes-video-25-flash"

VALID_MIMES = {"video/mp4", "video/quicktime"}


def normalize_seconds(settings: dict[str, Any]) -> int:
    """Return an Agnes 2.5 Flash duration, preserving old queued-job data."""
    raw = settings.get("seconds") or settings.get("duration") or "5"
    if isinstance(raw, str):
        raw = raw.strip().lower().removesuffix("s")
    try:
        seconds = round(float(raw))
    except (TypeError, ValueError):
        seconds = 5
    return max(4, min(12, seconds))


class AgnesVideoProvider(BaseProvider):
    name = PROVIDER_AGNES_VIDEO
    display_name = "Agnes Video"
    media_types = ("video",)
    supports_async = True

    def __init__(self, *args: Any, reference_storage: ReferenceStorage | None = None,
                 **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._auth_verified: bool | None = None
        self.reference_storage = reference_storage

    def is_configured(self) -> bool:
        return bool(get_agnes_api_key())

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {get_agnes_api_key()}",
            "Content-Type": "application/json",
        }

    def capabilities(self) -> dict[str, Any]:
        return {
            **super().capabilities(),
            "models": [MODEL],
            "job_types": ["text_to_video", "image_to_video", "keyframes"],
            "duration_presets": DURATION_PRESETS,
            "duration_seconds": [4, 5, 6, 7, 8, 9, 10, 11, 12],
            "tiers": ["720p"],
            "ratios": ["21:9", "16:9", "4:3", "1:1", "3:4", "9:16"],
            "doc_url": DOC_URL,
            "asynchronous": True,
            "notes": (
                "Free promotional model; fixed 720P output. Image and keyframe "
                "modes require publicly accessible HTTPS image URLs."
            ),
        }

    async def healthcheck(self) -> HealthStatus:
        if not self.is_configured():
            return HealthStatus(
                state="configured", detail="API key not configured",
                reachable=None, authenticated=False,
            )
        try:
            resp = await self.client.get(
                f"{BASE_URL}/v1/models", headers=self._headers(),
                timeout=httpx.Timeout(5),
            )
            reachable = resp.status_code == 200
            if not reachable and resp.status_code in (401, 403):
                return HealthStatus(
                    state="authenticated",
                    detail="reachable but authentication rejected (HTTP "
                    + str(resp.status_code) + ")",
                    reachable=True, authenticated=False,
                )
            return HealthStatus(
                state="reachable",
                detail="API gateway reachable; auth not yet verified",
                reachable=reachable, authenticated=bool(self._auth_verified),
            )
        except httpx.HTTPError as exc:
            return HealthStatus(
                state="unavailable", detail=f"connection error: {exc}",
                reachable=False, authenticated=None,
            )

    async def verify(self) -> HealthStatus:
        """Prove the key works with a minimal text-to-video task creation.

        Only creates a task; does not wait for or download the video.
        """
        if not self.is_configured():
            return HealthStatus(
                state="configured", detail="API key not configured",
                reachable=None, authenticated=False,
            )
        body = {
            "model": MODEL,
            "prompt": "A brief clip of a cat stretching.",
            "seconds": "4",
            "mode": "text",
            "size": "720P",
            "aspect_ratio": "16:9",
            "n": 1,
        }
        try:
            resp = await self.client.post(
                f"{BASE_URL}{CREATE_ENDPOINT}", headers=self._headers(),
                json=body, timeout=httpx.Timeout(60),
            )
            if resp.status_code >= 400:
                raise classify_http_error(httpx.HTTPStatusError(
                    f"verify failed: {resp.status_code}", request=resp.request,
                    response=resp,
                ))
            self._auth_verified = True
            return HealthStatus(
                state="authenticated", detail="task creation succeeded",
                reachable=True, authenticated=True,
            )
        except httpx.HTTPError as exc:
            return HealthStatus(
                state="unavailable", detail=f"connection error: {exc}",
                reachable=False, authenticated=None,
            )
        except ProviderError as exc:
            self._auth_verified = False
            return HealthStatus(
                state="authenticated",
                detail=f"task creation failed ({exc.category})",
                reachable=True, authenticated=False,
            )

    # -- validation -----------------------------------------------------
    async def validate_job(self, job: dict) -> None:
        if not self.is_configured():
            raise ProviderError(
                "auth", "AGNES_API_KEY is not configured in the environment"
            )
        if not (job.get("prompt") or "").strip():
            raise ProviderError("invalid_request", "prompt is required")
        settings = job.get("requested_settings") or {}
        job_type = job.get("type", "text_to_video")
        if job_type == "image_to_video" and not (settings.get("image_url") or "").strip():
            raise ProviderError(
                "invalid_request",
                "image_to_video requires a public HTTPS image_url",
            )
        if job_type == "keyframes":
            keyframes = settings.get("keyframe_urls") or []
            if not keyframes:
                raise ProviderError(
                    "invalid_request", "keyframes requires keyframe_urls"
                )
        seconds = normalize_seconds(settings)
        if not 4 <= seconds <= 12:
            raise ProviderError(
                "invalid_request",
                f"seconds must be within 4..12, got {seconds}",
            )
        ratio = settings.get("ratio") or "16:9"
        if ratio not in {"21:9", "16:9", "4:3", "1:1", "3:4", "9:16"}:
            raise ProviderError("invalid_request", f"unsupported aspect ratio: {ratio}")
        if job_type == "keyframes" and len(settings.get("keyframe_urls") or []) > 2:
            raise ProviderError(
                "invalid_request", "keyframes supports at most first and last frame"
            )

    # -- submit ---------------------------------------------------------
    async def submit(self, job: dict) -> SubmitResult:
        await self.validate_job(job)
        settings = job.get("requested_settings") or {}
        job_type = job.get("type", "text_to_video")

        seconds = normalize_seconds(settings)
        ratio = settings.get("ratio") or "16:9"
        prompt = job.get("prompt", "")
        negative = settings.get("negative_prompt") or job.get("negative_prompt")
        if negative:
            prompt = f"{prompt}\nAvoid: {negative}"
        body: dict[str, Any] = {
            "model": MODEL,
            "prompt": prompt,
            "seconds": str(seconds),
            "mode": "text",
            "size": "720P",
            "aspect_ratio": ratio,
            "n": 1,
        }
        if settings.get("seed") is not None:
            body["seed"] = int(settings["seed"])

        if ids := settings.get("character_reference_ids"):
            if not self.reference_storage or not self.reference_storage.configured:
                raise ProviderError("invalid_request", "Motion character references require private R2 storage")
            try:
                portraits = await asyncio.to_thread(load_character_portraits, self.db, ids)
            except ReferenceStorageError as exc:
                raise ProviderError("invalid_request", str(exc)) from exc
            try:
                images = await asyncio.to_thread(
                    lambda: [self.reference_storage.share_character_portrait(portrait).url
                             for portrait in portraits],
                )
            except ReferenceStorageError as exc:
                raise ProviderError("server", "Could not share character portraits with Agnes Video") from exc
            body.update(mode="reference", images=images)
        elif job_type == "image_to_video":
            body["mode"] = "keyframe"
            body["first_frame"] = settings.get("image_url")
        elif job_type == "keyframes":
            keyframes = list(settings.get("keyframe_urls") or [])
            body["mode"] = "keyframe"
            if keyframes:
                body["first_frame"] = keyframes[0]
            if len(keyframes) > 1:
                body["last_frame"] = keyframes[-1]
        elif job_type == "text_to_video" and settings.get("image_url"):
            body["mode"] = "keyframe"
            body["first_frame"] = settings.get("image_url")

        await self._rate_acquire("agnes_video:default")

        self._log(job.get("id"), "submit", model=MODEL, job_type=job_type,
                  seconds=seconds, size="720P", aspect_ratio=ratio)
        try:
            resp = await self.client.post(
                f"{BASE_URL}{CREATE_ENDPOINT}", headers=self._headers(),
                json=body,
                timeout=httpx.Timeout(self._setting("request_timeout_seconds", 300)),
            )
            if resp.status_code >= 400:
                raise classify_http_error(httpx.HTTPStatusError(
                    f"agres video create failed: {resp.status_code}",
                    request=resp.request, response=resp,
                ))
        except httpx.TimeoutException as exc:
            raise ProviderError(
                "timeout", "Agnes Video create timed out", http_body=str(exc)
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                "network", f"connection error: {exc}", http_body=str(exc)
            ) from exc

        try:
            data = resp.json()
        except ValueError as exc:
            raise ProviderError(
                "provider_rejected", "invalid JSON in create response"
            ) from exc

        video_id = data.get("video_id") or data.get("task_id")
        task_id = data.get("task_id") or data.get("id")
        if not video_id:
            raise ProviderError(
                "provider_rejected", "create response missing video_id",
                http_body=str(data)[:1000],
            )

        actual = {
            "seconds": seconds,
            "size": "720P",
            "aspect_ratio": ratio,
            "mode": body["mode"],
            "reported_size": data.get("size"),
            "reported_seconds": data.get("seconds"),
            "status": data.get("status"),
        }
        self._log(job.get("id"), "submit_ok", video_id=video_id, task_id=task_id,
                  size=data.get("size"), status=data.get("status"))
        return SubmitResult(
            status="queued_remote",
            remote_task_id=task_id,
            remote_video_id=video_id,
            actual_settings=actual,
            model=MODEL,
            sanitized_payload=(
                {key: value for key, value in body.items() if key != "images"}
                if ids else self._sanitize(body)
            ),
            sanitized_response={
                "id": data.get("id"),
                "task_id": data.get("task_id"),
                "video_id": data.get("video_id"),
                "status": data.get("status"),
                "progress": data.get("progress"),
                "size": data.get("size"),
                "seconds": data.get("seconds"),
            },
        )

    # -- poll -----------------------------------------------------------
    async def poll(self, job: dict) -> PollResult:
        video_id = job.get("remote_video_id") or job.get("remote_task_id")
        if not video_id:
            raise ProviderError(
                "not_found", "no remote video_id stored for this job"
            )
        await self._rate_acquire("agnes_video:poll")
        params = {"video_id": video_id, "model_name": MODEL}
        self._log(job.get("id"), "poll", video_id=video_id)
        try:
            resp = await self.client.get(
                f"{BASE_URL}{RESULT_ENDPOINT}", params=params,
                headers=self._headers(),
                timeout=httpx.Timeout(self._setting("poll_timeout_seconds", 60)),
            )
            if resp.status_code >= 400:
                raise classify_http_error(httpx.HTTPStatusError(
                    f"agres video poll failed: {resp.status_code}",
                    request=resp.request, response=resp,
                ))
        except httpx.TimeoutException as exc:
            raise ProviderError(
                "timeout", "Agnes Video poll timed out", http_body=str(exc)
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                "network", f"connection error: {exc}", http_body=str(exc)
            ) from exc

        try:
            data = resp.json()
        except ValueError as exc:
            raise ProviderError(
                "provider_rejected", "invalid JSON in poll response"
            ) from exc

        status = (data.get("status") or "").lower()
        actual = {
            "reported_size": data.get("size"),
            "reported_seconds": data.get("seconds"),
            "progress": data.get("progress"),
            "quality": data.get("quality"),
        }

        if status == "completed":
            url = data.get("url") or (data.get("metadata") or {}).get("url")
            if not url:
                raise ProviderError(
                    "provider_rejected",
                    "video marked completed but metadata.url is missing",
                    http_body=str(data)[:1000],
                )
            self._log(job.get("id"), "poll_completed", url=url, size=data.get("size"))
            return PollResult(
                status="completed",
                progress=100,
                remote_output_url=url,
                actual_settings=actual,
                model=MODEL,
                sanitized_response={
                    "status": status, "size": data.get("size"),
                    "seconds": data.get("seconds"),
                    "progress": data.get("progress"),
                },
            )
        if status == "failed":
            err = data.get("error") or {}
            message = err.get("message") if isinstance(err, dict) else str(err)
            return PollResult(
                status="failed", error=message or "video generation failed",
                sanitized_response={"status": status},
            )
        if status == "queued":
            return PollResult(
                status="queued", progress=data.get("progress"),
                actual_settings=actual,
                sanitized_response={"status": status, "progress": data.get("progress")},
            )
        if status == "in_progress":
            return PollResult(
                status="processing", progress=data.get("progress"),
                actual_settings=actual,
                sanitized_response={"status": status, "progress": data.get("progress")},
            )
        return PollResult(
            status="processing", progress=data.get("progress"),
            sanitized_response={"status": status or "unknown"},
        )

    async def cancel(self, job: dict) -> None:
        # Agnes Video's official API does not document a cancel endpoint.
        self._log(
            job.get("id"), "cancel",
            note="no documented cancel endpoint; local polling stopped, "
            "remote computation may still finish",
        )

    def output_mime(self) -> set[str]:
        return VALID_MIMES

    def expected_extension(self, job: dict, actual: dict) -> str:
        return "mp4"
