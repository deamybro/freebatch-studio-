"""Cloudflare Workers AI image generation provider (free daily Neurons tier).

Official REST API (developers.cloudflare.com/workers-ai):
  GET  /accounts/{account_id}/ai/models/search?search=flux   model / auth check
  POST /accounts/{account_id}/ai/run/{model}                 run inference
  - @cf/black-forest-labs/flux-1-schnell: JSON {prompt, steps}, returns {result: {image: b64}}
  - @cf/black-forest-labs/flux-2-dev: multipart/form-data {prompt, steps, width, height, image_0..3}
  - Free tier: 10,000 Neurons/day resetting at 00:00 UTC
"""

from __future__ import annotations

import asyncio
import io
from typing import Any

import httpx
from PIL import Image

from app.config import get_cloudflare_account_id, get_cloudflare_api_token
from app.constants import (
    CLOUDFLARE_RATIO_DIMENSIONS,
    PROVIDER_CLOUDFLARE_IMAGE,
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

BASE_URL = "https://api.cloudflare.com/client/v4"
MODEL = "@cf/black-forest-labs/flux-1-schnell"
FLUX2_MODEL = "@cf/black-forest-labs/flux-2-dev"
LUCID_MODEL = "@cf/leonardo/lucid-origin"
DOC_URL = "https://developers.cloudflare.com/workers-ai/models/flux-1-schnell/"

VALID_MIMES = {"image/png", "image/jpeg", "image/webp", "image/gif"}

_MODEL_ALIASES = {
    "flux-1-schnell": MODEL,
    "flux-2-dev": FLUX2_MODEL,
    "lucid-origin": LUCID_MODEL,
}

_EXT_BY_MIME = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}


def _resolve_model(raw: str | None, *, has_references: bool) -> str:
    chosen = (raw or "").strip()
    if chosen in _MODEL_ALIASES:
        chosen = _MODEL_ALIASES[chosen]
    if has_references and (not chosen or chosen == MODEL):
        return FLUX2_MODEL
    return chosen or MODEL


def _uses_multipart(model: str) -> bool:
    return "flux-2-dev" in model or "lucid-origin" in model


def _fit_reference_portrait(portrait: bytes, max_side: int = 512) -> bytes:
    """Keep multipart character portraits compact (<=512px) for FLUX.2 Dev."""
    try:
        with Image.open(io.BytesIO(portrait)) as img:
            rgb = img.convert("RGB")
            rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=90)
            return buf.getvalue()
    except OSError:
        return portrait


def _looks_like_quota(body: str) -> bool:
    lower = body.lower()
    return any(tok in lower for tok in ("neuron", "quota", "daily limit", "exhausted", "10000"))


def _looks_like_content_policy(body: str) -> bool:
    lower = body.lower()
    return "nsfw" in lower or "8007" in lower or "safety filter" in lower


class CloudflareImageProvider(BaseProvider):
    name = PROVIDER_CLOUDFLARE_IMAGE
    display_name = "Cloudflare Workers AI"
    media_types = ("image",)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._auth_verified: bool | None = None

    def is_configured(self) -> bool:
        return bool(get_cloudflare_account_id() and get_cloudflare_api_token())

    def _headers(self, *, json_body: bool = True) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {get_cloudflare_api_token()}"}
        if json_body:
            headers["Content-Type"] = "application/json"
        return headers

    def capabilities(self) -> dict[str, Any]:
        return {
            **super().capabilities(),
            "models": [MODEL, FLUX2_MODEL, LUCID_MODEL],
            "job_types": ["text_to_image", "image_to_image", "multi_image"],
            "sizes": ["1K", "2K"],
            "ratios": list(CLOUDFLARE_RATIO_DIMENSIONS),
            "dimensions": {
                (ratio, "1K"): f"{w}x{h}"
                for ratio, (w, h) in CLOUDFLARE_RATIO_DIMENSIONS.items()
            },
            "doc_url": DOC_URL,
            "supports_base64": True,
            "note": "Free 10,000 Neurons/day (~40 FLUX.1-schnell images/day). "
            "Saved character portraits automatically use FLUX.2 Dev (up to 4).",
        }

    async def healthcheck(self) -> HealthStatus:
        if not self.is_configured():
            return HealthStatus(
                state="configured",
                detail="Set CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN in .env",
                reachable=None,
                authenticated=False,
            )
        account_id = get_cloudflare_account_id()
        try:
            resp = await self.client.get(
                f"{BASE_URL}/accounts/{account_id}/ai/models/search",
                params={"search": "flux", "per_page": 5},
                headers=self._headers(),
                timeout=httpx.Timeout(5),
            )
            if resp.status_code == 200:
                self._auth_verified = True
                return HealthStatus(
                    state="authenticated",
                    detail="Workers AI gateway reachable and token valid",
                    reachable=True,
                    authenticated=True,
                )
            if resp.status_code in (401, 403):
                self._auth_verified = False
                return HealthStatus(
                    state="authenticated",
                    detail=f"reachable but token rejected (HTTP {resp.status_code})",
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

    async def verify(self) -> HealthStatus:
        if not self.is_configured():
            return HealthStatus(
                state="configured",
                detail="Set CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN in .env",
                reachable=None,
                authenticated=False,
            )
        try:
            await self._invoke(
                MODEL,
                json_payload={"prompt": "Minimalist blue cube on a light grey desk, soft daylight", "steps": 4},
            )
            self._auth_verified = True
            return HealthStatus(
                state="authenticated",
                detail="1 FLUX.1-schnell generation succeeded",
                reachable=True,
                authenticated=True,
            )
        except ProviderError as exc:
            self._auth_verified = exc.category not in ("auth",)
            return HealthStatus(
                state="authenticated" if exc.category == "auth" else "unavailable",
                detail=f"generation failed ({exc.category})",
                reachable=exc.category != "network",
                authenticated=False if exc.category == "auth" else None,
            )

    async def validate_job(self, job: dict) -> None:
        if not self.is_configured():
            raise ProviderError(
                "auth",
                "CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN are not configured",
            )
        prompt = (job.get("prompt") or "").strip()
        if not prompt:
            raise ProviderError("invalid_request", "prompt is required")
        settings = job.get("requested_settings") or {}
        job_type = job.get("type", "text_to_image")
        if job_type in ("image_to_image", "multi_image") and not settings.get("character_reference_ids"):
            raise ProviderError(
                "invalid_request",
                "Cloudflare Workers AI reference generation uses saved character portraits",
            )
        ratio = settings.get("ratio") or "1:1"
        if ratio not in CLOUDFLARE_RATIO_DIMENSIONS:
            raise ProviderError(
                "invalid_request",
                f"ratio must be one of {tuple(CLOUDFLARE_RATIO_DIMENSIONS)}",
            )

    async def _invoke(
        self,
        model: str,
        *,
        json_payload: dict[str, Any] | None = None,
        multipart_fields: list[tuple[str, tuple[str | None, Any, str | None] | tuple[None, str]]] | None = None,
    ) -> tuple[str | None, bytes | None]:
        account_id = get_cloudflare_account_id()
        url = f"{BASE_URL}/accounts/{account_id}/ai/run/{model}"
        timeout = httpx.Timeout(self._setting("request_timeout_seconds", 300))
        try:
            if multipart_fields is not None:
                resp = await self.client.post(
                    url,
                    headers=self._headers(json_body=False),
                    files=multipart_fields,
                    timeout=timeout,
                )
            else:
                resp = await self.client.post(
                    url,
                    headers=self._headers(json_body=True),
                    json=json_payload,
                    timeout=timeout,
                )
            if resp.status_code >= 400:
                if _looks_like_quota(resp.text):
                    raise ProviderError(
                        "quota",
                        "Cloudflare daily free Neurons quota reached",
                        status_code=resp.status_code,
                        http_body=resp.text[:2000],
                    )
                if _looks_like_content_policy(resp.text):
                    raise ProviderError(
                        "content_policy",
                        "Cloudflare content safety filter rejected the prompt",
                        status_code=resp.status_code,
                        http_body=resp.text[:2000],
                    )
                raise classify_http_error(
                    httpx.HTTPStatusError(
                        f"cloudflare image failed: {resp.status_code}",
                        request=resp.request,
                        response=resp,
                    )
                )
        except httpx.TimeoutException as exc:
            raise ProviderError(
                "timeout", "Cloudflare Workers AI timed out", http_body=str(exc)
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                "network", f"connection error: {exc}", http_body=str(exc)
            ) from exc

        content_type = (resp.headers.get("content-type") or "").lower()
        if content_type.startswith("image/"):
            return None, resp.content

        try:
            data = resp.json()
        except ValueError as exc:
            mime = sniff_mime(resp.content[:1024])
            if mime in VALID_MIMES:
                return None, resp.content
            raise ProviderError("provider_rejected", "invalid JSON from Cloudflare") from exc

        if data.get("success") is False:
            errors = data.get("errors") or []
            msg = "; ".join(str(e.get("message") or e) for e in errors) or "Cloudflare error"
            if _looks_like_quota(msg):
                raise ProviderError("quota", msg, http_body=str(data)[:1000])
            raise ProviderError("provider_rejected", msg, http_body=str(data)[:1000])

        result = data.get("result")
        b64 = result.get("image") if isinstance(result, dict) else data.get("image")
        if not b64:
            raise ProviderError(
                "provider_rejected",
                "Cloudflare response contained no image",
                http_body=str(data)[:1000],
            )
        return str(b64), None

    async def submit(self, job: dict) -> SubmitResult:
        await self.validate_job(job)
        settings = job.get("requested_settings") or {}
        ids = list(settings.get("character_reference_ids") or [])
        model = _resolve_model(job.get("model"), has_references=bool(ids))
        prompt = (job.get("prompt") or "").strip()
        ratio = settings.get("ratio") or "1:1"
        width, height = CLOUDFLARE_RATIO_DIMENSIONS.get(ratio, (1024, 1024))

        portraits: list[bytes] = []
        if ids:
            try:
                raw_portraits = await asyncio.to_thread(load_character_portraits, self.db, ids[:4])
                portraits = await asyncio.to_thread(
                    lambda: [_fit_reference_portrait(p) for p in raw_portraits]
                )
            except ReferenceStorageError as exc:
                raise ProviderError("invalid_request", str(exc)) from exc

        await self._rate_acquire("cloudflare_image:default")

        if _uses_multipart(model):
            steps = min(25, max(4, int(settings.get("steps") or 20)))
            fields: list[tuple[str, Any]] = [
                ("prompt", (None, prompt)),
                ("steps", (None, str(steps))),
                ("width", (None, str(width))),
                ("height", (None, str(height))),
            ]
            for idx, portrait in enumerate(portraits):
                fields.append((f"image_{idx}", (f"ref_{idx}.jpg", portrait, "image/jpeg")))
            self._log(
                job.get("id"), "submit", model=model, width=width, height=height,
                steps=steps, references=len(portraits),
            )
            b64, raw_bytes = await self._invoke(model, multipart_fields=fields)
            actual = {"model": model, "width": width, "height": height, "steps": steps, "extension": "jpg"}
            sanitized = {"model": model, "width": width, "height": height, "steps": steps, "references": len(portraits)}
        else:
            steps = min(8, max(1, int(settings.get("steps") or 4)))
            payload = {"prompt": prompt, "steps": steps}
            self._log(job.get("id"), "submit", model=model, steps=steps)
            b64, raw_bytes = await self._invoke(model, json_payload=payload)
            actual = {"model": model, "width": 1024, "height": 1024, "steps": steps, "extension": "jpg"}
            sanitized = {"model": model, "steps": steps}

        if raw_bytes:
            mime = sniff_mime(raw_bytes[:1024])
            if mime in _EXT_BY_MIME:
                actual["extension"] = _EXT_BY_MIME[mime]

        self._log(job.get("id"), "submit_ok", model=model, has_b64=bool(b64), has_raw=bool(raw_bytes))
        return SubmitResult(
            status="processing",
            b64_output=b64,
            raw_output=raw_bytes,
            actual_settings=actual,
            model=model,
            sanitized_payload=sanitized,
            sanitized_response={"model": model},
        )

    async def poll(self, job: dict) -> PollResult:
        raise ProviderError("invalid_request", "Cloudflare Workers AI is synchronous")

    async def cancel(self, job: dict) -> None:
        self._log(job.get("id"), "cancel", note="sync provider - no remote cancel")

    def output_mime(self) -> set[str]:
        return VALID_MIMES

    def expected_extension(self, job: dict, actual: dict) -> str:
        return str((actual or {}).get("extension") or "jpg")
