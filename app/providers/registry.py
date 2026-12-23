"""Provider registry and FREE-ONLY pricing metadata seeding."""

from __future__ import annotations

from typing import Any

from app.config import (
    Settings,
    get_agnes_api_key,
    get_cloudflare_account_id,
    get_cloudflare_api_token,
    get_horde_api_key,
    get_nvidia_api_key,
    get_pollinations_api_key,
)
from app.constants import (
    PROVIDER_AGNES_IMAGE,
    PROVIDER_AGNES_VIDEO,
    PROVIDER_AI_HORDE,
    PROVIDER_CLOUDFLARE_IMAGE,
    PROVIDER_COMFYUI,
    PROVIDER_NVIDIA_IMAGE,
    PROVIDER_NVIDIA_VIDEO,
    PROVIDER_POLLINATIONS_IMAGE,
    PROVIDER_POLLINATIONS_VIDEO,
    PROVIDER_WANGP,
)
from app.providers.agnes_image import DOC_URL as AGNES_IMAGE_DOC
from app.providers.agnes_image import MODEL as AGNES_IMAGE_MODEL
from app.providers.agnes_image import AgnesImageProvider
from app.providers.agnes_video import DOC_URL as AGNES_VIDEO_DOC
from app.providers.agnes_video import MODEL as AGNES_VIDEO_MODEL
from app.providers.agnes_video import AgnesVideoProvider
from app.providers.ai_horde import DOC_URL as HORDE_DOC
from app.providers.ai_horde import AIHordeProvider
from app.providers.base import BaseProvider
from app.providers.cloudflare_image import DOC_URL as CLOUDFLARE_IMAGE_DOC
from app.providers.cloudflare_image import MODEL as CLOUDFLARE_IMAGE_MODEL
from app.providers.cloudflare_image import CloudflareImageProvider
from app.providers.comfyui_future import ComfyuiProvider
from app.providers.nvidia_nim import DEFAULT_IMAGE_MODEL as NVIDIA_IMAGE_MODEL
from app.providers.nvidia_nim import DEFAULT_VIDEO_MODEL as NVIDIA_VIDEO_MODEL
from app.providers.nvidia_nim import DOC_URL as NVIDIA_DOC
from app.providers.nvidia_nim import NvidiaImageProvider, NvidiaVideoProvider
from app.providers.pollinations import DEFAULT_IMAGE_MODEL as POLLINATIONS_IMAGE_MODEL
from app.providers.pollinations import DEFAULT_VIDEO_MODEL as POLLINATIONS_VIDEO_MODEL
from app.providers.pollinations import DOC_URL as POLLINATIONS_DOC
from app.providers.pollinations import (
    PollinationsImageProvider,
    PollinationsVideoProvider,
)
from app.providers.wangp_future import WangpProvider
from app.reference_storage import ReferenceStorage


def build_providers(
    settings: Settings,
    client: Any,
    rate_limiter: Any,
    db: Any,
    reference_storage: ReferenceStorage | None = None,
) -> dict[str, BaseProvider]:
    return {
        PROVIDER_AGNES_IMAGE: AgnesImageProvider(client, settings, rate_limiter, db),
        PROVIDER_CLOUDFLARE_IMAGE: CloudflareImageProvider(client, settings, rate_limiter, db),
        PROVIDER_POLLINATIONS_IMAGE: PollinationsImageProvider(
            client, settings, rate_limiter, db, reference_storage=reference_storage,
        ),
        PROVIDER_NVIDIA_IMAGE: NvidiaImageProvider(client, settings, rate_limiter, db),
        PROVIDER_AGNES_VIDEO: AgnesVideoProvider(
            client, settings, rate_limiter, db, reference_storage=reference_storage,
        ),
        PROVIDER_POLLINATIONS_VIDEO: PollinationsVideoProvider(
            client, settings, rate_limiter, db, reference_storage=reference_storage,
        ),
        PROVIDER_NVIDIA_VIDEO: NvidiaVideoProvider(client, settings, rate_limiter, db),
        PROVIDER_AI_HORDE: AIHordeProvider(client, settings, rate_limiter, db),
        PROVIDER_WANGP: WangpProvider(client, settings, rate_limiter, db),
        PROVIDER_COMFYUI: ComfyuiProvider(client, settings, rate_limiter, db),
    }


def seed_metadata(db: Any) -> None:
    """Seed provider pricing metadata used by the FREE-ONLY guard.

    Prices reflect the official documentation at build time. These values can
    change and are not guaranteed forever - hence the stale-pricing warning.
    """
    agnes_image_configured = "yes" if get_agnes_api_key() else "no"
    agnes_video_configured = "yes" if get_agnes_api_key() else "no"
    horde_configured = "yes" if get_horde_api_key() else "no"
    cloudflare_configured = (
        "yes" if (get_cloudflare_account_id() and get_cloudflare_api_token()) else "no"
    )
    pollinations_configured = "yes" if get_pollinations_api_key() else "no"
    nvidia_configured = "yes" if get_nvidia_api_key() else "no"

    db.seed_provider_metadata(
        [
            {
                "provider": PROVIDER_AGNES_IMAGE,
                "model": AGNES_IMAGE_MODEL,
                "pricing_status": "free",
                "doc_label": AGNES_IMAGE_DOC,
                "enabled": True,
                "expected_price": "0 (docs: $0/image current, $0.003/image standard)",
                "notes": f"configured={agnes_image_configured}. "
                "Free pricing can change. Verify provider pricing before very "
                "large batches.",
            },
            {
                "provider": PROVIDER_CLOUDFLARE_IMAGE,
                "model": CLOUDFLARE_IMAGE_MODEL,
                "pricing_status": "free",
                "doc_label": CLOUDFLARE_IMAGE_DOC,
                "enabled": True,
                "expected_price": "0 (10,000 free Neurons/day; ~250 Neurons/image on FLUX.1-schnell)",
                "notes": f"configured={cloudflare_configured}. "
                "Resets daily at 00:00 UTC without a credit card.",
            },
            {
                "provider": PROVIDER_POLLINATIONS_IMAGE,
                "model": POLLINATIONS_IMAGE_MODEL,
                "pricing_status": "free",
                "doc_label": POLLINATIONS_DOC,
                "enabled": True,
                "expected_price": "0 (free daily Pollen allowance on enter.pollinations.ai)",
                "notes": f"configured={pollinations_configured}. "
                "Supports Flux, Z-Image and other open image models.",
            },
            {
                "provider": PROVIDER_NVIDIA_IMAGE,
                "model": NVIDIA_IMAGE_MODEL,
                "pricing_status": "free",
                "doc_label": NVIDIA_DOC,
                "enabled": True,
                "expected_price": "0 (free NVIDIA Developer prototyping tier; non-commercial)",
                "notes": f"configured={nvidia_configured}. "
                "RPM rate-limited developer prototyping without a credit card.",
            },
            {
                "provider": PROVIDER_AGNES_VIDEO,
                "model": AGNES_VIDEO_MODEL,
                "pricing_status": "free",
                "doc_label": AGNES_VIDEO_DOC,
                "enabled": True,
                "expected_price": "0 trial (docs: $0.025/sec list price)",
                "notes": f"configured={agnes_video_configured}. "
                "Free pricing can change. Verify provider pricing before very "
                "large batches.",
            },
            {
                "provider": PROVIDER_POLLINATIONS_VIDEO,
                "model": POLLINATIONS_VIDEO_MODEL,
                "pricing_status": "paid",
                "doc_label": POLLINATIONS_DOC,
                "enabled": True,
                "expected_price": "$0.01-$0.18/sec (all Pollinations video models require paid Pollen balance)",
                "notes": f"configured={pollinations_configured}. "
                "Paid Pollen top-up required for Wan / Seedance / Veo video; "
                "FREE-ONLY mode blocks paid runs automatically.",
            },
            {
                "provider": PROVIDER_NVIDIA_VIDEO,
                "model": NVIDIA_VIDEO_MODEL,
                "pricing_status": "free",
                "doc_label": NVIDIA_DOC,
                "enabled": True,
                "expected_price": "0 (requires provisioned NVIDIA Cosmos / self-hosted NIM access)",
                "notes": f"configured={nvidia_configured}. "
                "Public free NVIDIA Developer keys support FLUX.2/FLUX.3 images only.",
            },
            {
                "provider": PROVIDER_AI_HORDE,
                "model": "dynamic (community models)",
                "pricing_status": "free",
                "doc_label": HORDE_DOC,
                "enabled": True,
                "expected_price": "0 (free/community provider)",
                "notes": f"configured={horde_configured}; anonymous mode supported. "
                "Anonymous requests have lowest queue priority.",
            },
            {
                "provider": PROVIDER_WANGP,
                "model": "future",
                "pricing_status": "unknown",
                "doc_label": "",
                "enabled": False,
                "expected_price": "n/a",
                "notes": "Not configured - intended for future local GPU hardware.",
            },
            {
                "provider": PROVIDER_COMFYUI,
                "model": "future",
                "pricing_status": "unknown",
                "doc_label": "",
                "enabled": False,
                "expected_price": "n/a",
                "notes": "Not configured - intended for future local GPU hardware.",
            },
        ]
    )
