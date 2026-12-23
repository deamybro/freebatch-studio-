"""Unit tests for Cloudflare Workers AI, Pollinations, and NVIDIA NIM providers."""

from __future__ import annotations

import base64
import json

import httpx
import pytest
import respx
from app.providers.base import classify_http_error
from app.providers.cloudflare_image import (
    BASE_URL as CF_BASE,
)
from app.providers.cloudflare_image import (
    FLUX2_MODEL,
    CloudflareImageProvider,
)
from app.providers.nvidia_nim import (
    COSMOS_URL,
    GENAI_BASE,
    MODELS_URL,
    SVD_URL,
    NvidiaImageProvider,
    NvidiaVideoProvider,
)
from app.providers.pollinations import (
    BASE_URL as POLL_BASE,
)
from app.providers.pollinations import (
    PollinationsImageProvider,
    PollinationsVideoProvider,
)
from app.rate_limiter import RateLimiter

JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
MP4_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"


def _rl() -> RateLimiter:
    rl = RateLimiter()
    rl.load_rates(None, {"default": 100000})
    return rl


class _FakeSettings:
    def get(self, key, default=None):
        return default


class TestQuotaClassification:
    def test_402_maps_to_retryable_quota(self):
        resp = httpx.Response(402, text="payment or daily quota exhausted")
        req = httpx.Request("GET", "https://example.com")
        exc = classify_http_error(httpx.HTTPStatusError("402", request=req, response=resp))
        assert exc.category == "quota"
        assert exc.retryable is True


class TestCloudflareImageProvider:
    def test_is_configured_requires_account_and_token(self, monkeypatch):
        p = CloudflareImageProvider(httpx.AsyncClient(), _FakeSettings(), _rl(), None)
        assert p.is_configured() is False
        monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acc-123")
        assert p.is_configured() is False
        monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok-xyz")
        assert p.is_configured() is True

    @respx.mock
    async def test_submit_schnell_json_returns_b64(self, db, monkeypatch):
        monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acc-1")
        monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok-1")
        b64 = base64.b64encode(JPEG_BYTES).decode()
        route = respx.post(
            f"{CF_BASE}/accounts/acc-1/ai/run/@cf/black-forest-labs/flux-1-schnell"
        ).mock(return_value=httpx.Response(200, json={"success": True, "result": {"image": b64}}))

        p = CloudflareImageProvider(httpx.AsyncClient(), _FakeSettings(), _rl(), db)
        res = await p.submit({
            "id": 1,
            "type": "text_to_image",
            "prompt": "Neon samurai in rain",
            "requested_settings": {"ratio": "16:9", "steps": 4},
        })
        sent = json.loads(route.calls.last.request.content)
        assert sent == {"prompt": "Neon samurai in rain", "steps": 4}
        assert res.b64_output == b64

    @respx.mock
    async def test_submit_character_refs_uses_flux2_multipart(self, db, monkeypatch):
        monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acc-1")
        monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok-1")
        cid = db.create_character_reference("Sora", "Silver armor", JPEG_BYTES)["id"]
        b64 = base64.b64encode(JPEG_BYTES).decode()
        route = respx.post(f"{CF_BASE}/accounts/acc-1/ai/run/{FLUX2_MODEL}").mock(
            return_value=httpx.Response(200, json={"success": True, "result": {"image": b64}})
        )

        p = CloudflareImageProvider(httpx.AsyncClient(), _FakeSettings(), _rl(), db)
        res = await p.submit({
            "id": 2,
            "type": "image_to_image",
            "prompt": "Sora standing on a cliff",
            "requested_settings": {"ratio": "16:9", "character_reference_ids": [cid]},
        })
        assert "multipart/form-data" in route.calls.last.request.headers["content-type"]
        assert res.model == FLUX2_MODEL
        assert res.b64_output == b64

    @respx.mock
    async def test_quota_error_triggers_quota_category(self, db, monkeypatch):
        from app.providers.base import ProviderError

        monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acc-1")
        monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok-1")
        respx.post(f"{CF_BASE}/accounts/acc-1/ai/run/@cf/black-forest-labs/flux-1-schnell").mock(
            return_value=httpx.Response(429, text="Daily 10000 neuron limit exceeded")
        )
        p = CloudflareImageProvider(httpx.AsyncClient(), _FakeSettings(), _rl(), db)
        with pytest.raises(ProviderError) as exc_info:
            await p.submit({"id": 3, "type": "text_to_image", "prompt": "test", "requested_settings": {}})
        assert exc_info.value.category == "quota"


class TestPollinationsProviders:
    @respx.mock
    async def test_image_submit_returns_raw_bytes(self, db, monkeypatch):
        monkeypatch.setenv("POLLINATIONS_API_KEY", "sk_test_123")
        route = respx.get(url__startswith=f"{POLL_BASE}/image/").mock(
            return_value=httpx.Response(200, content=PNG_BYTES, headers={"content-type": "image/png"})
        )
        p = PollinationsImageProvider(httpx.AsyncClient(), _FakeSettings(), _rl(), db)
        res = await p.submit({
            "id": 10,
            "type": "text_to_image",
            "prompt": "A red lantern",
            "requested_settings": {"ratio": "16:9"},
        })
        assert route.calls.last.request.headers["authorization"] == "Bearer sk_test_123"
        assert res.raw_output == PNG_BYTES
        assert res.actual_settings["extension"] == "png"

    @respx.mock
    async def test_video_async_submit_and_poll_result_bytes(self, db, monkeypatch):
        monkeypatch.setenv("POLLINATIONS_API_KEY", "sk_test_123")
        sub_route = respx.get(url__startswith=f"{POLL_BASE}/video/").mock(
            return_value=httpx.Response(202, json={"id": "job-42", "status": "pending"})
        )
        respx.get(f"{POLL_BASE}/v1/jobs/job-42").mock(
            return_value=httpx.Response(200, json={"id": "job-42", "status": "succeeded"})
        )
        respx.get(f"{POLL_BASE}/v1/jobs/job-42/result").mock(
            return_value=httpx.Response(200, content=MP4_BYTES, headers={"content-type": "video/mp4"})
        )

        pv = PollinationsVideoProvider(httpx.AsyncClient(), _FakeSettings(), _rl(), db)
        sub = await pv.submit({
            "id": 11,
            "type": "text_to_video",
            "prompt": "Ocean waves at sunrise",
            "model": "seedance",
            "requested_settings": {"seconds": 5, "ratio": "16:9"},
        })
        assert sub_route.calls.last.request.headers["prefer"] == "respond-async"
        assert sub.status == "queued_remote"
        assert sub.remote_task_id == "job-42"

        polled = await pv.poll({"id": 11, "remote_task_id": "job-42", "model": "seedance"})
        assert polled.status == "completed"
        assert polled.raw_output == MP4_BYTES

    @respx.mock
    async def test_active_models_normalization(self, db):
        respx.get(f"{POLL_BASE}/image/models").mock(
            return_value=httpx.Response(200, json=["flux", {"id": "wan"}])
        )
        p = PollinationsImageProvider(httpx.AsyncClient(), _FakeSettings(), _rl(), db)
        models = await p.active_models(force=True)
        assert [m["name"] for m in models] == ["flux", "wan"]


class TestNvidiaProviders:
    @respx.mock
    async def test_healthcheck_and_image_submit(self, db, monkeypatch):
        monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-secret")
        respx.get(MODELS_URL).mock(return_value=httpx.Response(200, json={"data": []}))
        b64 = base64.b64encode(JPEG_BYTES).decode()
        route = respx.post(f"{GENAI_BASE}/black-forest-labs/flux.2-klein-4b").mock(
            return_value=httpx.Response(200, json={"artifacts": [{"base64": b64}]})
        )

        p = NvidiaImageProvider(httpx.AsyncClient(), _FakeSettings(), _rl(), db)
        health = await p.healthcheck()
        assert health.authenticated is True

        res = await p.submit({
            "id": 20,
            "type": "text_to_image",
            "prompt": "Cyberpunk temple",
            "requested_settings": {"ratio": "16:9", "seed": 42},
        })
        sent = json.loads(route.calls.last.request.content)
        assert sent["width"] == 1344 and sent["height"] == 768
        assert sent["steps"] == 4
        assert "seed" not in sent
        assert res.b64_output == b64

    @respx.mock
    async def test_video_text_and_portrait_svd(self, db, monkeypatch):
        monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-secret")
        cid = db.create_character_reference("Ren", "Black cloak", JPEG_BYTES)["id"]
        b64_vid = base64.b64encode(MP4_BYTES).decode()

        cosmos_route = respx.post(COSMOS_URL).mock(
            return_value=httpx.Response(200, json={"b64_video": b64_vid})
        )
        svd_route = respx.post(SVD_URL).mock(
            return_value=httpx.Response(200, json={"b64_video": b64_vid})
        )

        pv = NvidiaVideoProvider(httpx.AsyncClient(), _FakeSettings(), _rl(), db)
        t2v = await pv.submit({
            "id": 21,
            "type": "text_to_video",
            "prompt": "Lantern floating over water",
            "requested_settings": {"ratio": "16:9", "fps": 24},
        })
        assert t2v.raw_output == MP4_BYTES
        assert json.loads(cosmos_route.calls.last.request.content)["resolution"] == "480_16_9"

        i2v = await pv.submit({
            "id": 22,
            "type": "text_to_video",
            "prompt": "Ren turns toward camera",
            "requested_settings": {"ratio": "16:9", "character_reference_ids": [cid]},
        })
        assert i2v.raw_output == MP4_BYTES
        assert json.loads(svd_route.calls.last.request.content)["image"].startswith("data:image/jpeg;base64,")
