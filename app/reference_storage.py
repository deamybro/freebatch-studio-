"""Private temporary storage for provider reference images."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from io import BytesIO
from typing import TYPE_CHECKING, Any

from PIL import Image, ImageOps

from app.constants import MAX_SCENE_CHARACTERS

if TYPE_CHECKING:
    from app.config import Settings
    from app.database import Database


class ReferenceStorageError(RuntimeError):
    """A safe, user-facing reference-storage failure."""


@dataclass(frozen=True)
class StoredReference:
    url: str
    expires_in_seconds: int


_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
}


def normalize_character_portrait(data: bytes) -> bytes:
    """Keep only a small, static JPEG portrait without upload metadata."""
    try:
        with Image.open(BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as image:
            if image.width * image.height > 16_000_000 or getattr(image, "is_animated", False):
                raise ReferenceStorageError("use a static portrait under 16 megapixels")
            portrait = ImageOps.exif_transpose(image)
            portrait.thumbnail((1024, 1024))
            output = BytesIO()
            clean = Image.new("RGB", portrait.size, "white")
            rgba = portrait.convert("RGBA")
            clean.paste(rgba, mask=rgba.getchannel("A"))
            clean.save(output, format="JPEG", quality=90)
            return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ReferenceStorageError("upload a valid JPEG, PNG, or WebP portrait") from exc


def load_character_portraits(db: Database, ids: list[int]) -> list[bytes]:
    if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_SCENE_CHARACTERS:
        raise ReferenceStorageError("use one to five character references")
    portraits = []
    for reference_id in ids:
        if type(reference_id) is not int or not 1 <= reference_id <= 2**63 - 1:
            raise ReferenceStorageError("invalid character reference ID")
        reference = db.character_reference(reference_id)
        if not reference:
            raise ReferenceStorageError("a saved character reference could not be found")
        portraits.append(reference["image"])
    return portraits


class ReferenceStorage:
    def __init__(self, settings: Settings, client: Any | None = None) -> None:
        self.settings = settings
        self.configured = bool(
            settings.r2_endpoint_url.strip()
            and settings.r2_access_key_id.strip()
            and settings.r2_secret_access_key.strip()
            and settings.r2_bucket.strip()
        )
        self._client = client
        if self.configured and self._client is None:
            import boto3
            from botocore.config import Config

            self._client = boto3.client(
                "s3",
                endpoint_url=settings.r2_endpoint_url.strip(),
                aws_access_key_id=settings.r2_access_key_id.strip(),
                aws_secret_access_key=settings.r2_secret_access_key.strip(),
                config=Config(
                    signature_version="s3v4",
                    retries={"max_attempts": 3, "mode": "standard"},
                    connect_timeout=10,
                    read_timeout=30,
                ),
                region_name="auto",
            )

    def upload(self, data: bytes, content_type: str) -> StoredReference:
        extension = _EXTENSIONS.get(content_type)
        if not extension:
            raise ReferenceStorageError("unsupported image type")
        now = datetime.now(UTC)
        key = f"references/{now:%Y/%m/%d}/{uuid.uuid4().hex}{extension}"
        ttl = max(60, min(int(self.settings.reference_url_ttl_seconds), 86400))
        return self._upload(data, content_type, key, ttl)

    def share_character_portrait(self, data: bytes) -> StoredReference:
        # A stable private object avoids creating a new copy for every scene.
        key = f"character-references/{hashlib.sha256(data).hexdigest()}.jpg"
        return self._upload(data, "image/jpeg", key, 86400)

    def _upload(self, data: bytes, content_type: str, key: str, ttl: int) -> StoredReference:
        if not self.configured or self._client is None:
            raise ReferenceStorageError(
                "private reference storage is not configured; set the R2 variables "
                "or use a trusted direct HTTPS image URL"
            )
        try:
            self._client.put_object(
                Bucket=self.settings.r2_bucket.strip(),
                Key=key,
                Body=data,
                ContentType=content_type,
                CacheControl="private, max-age=0, no-store",
                Metadata={"purpose": "freebatch-reference"},
            )
            url = self._client.generate_presigned_url(
                "get_object",
                Params={"Bucket": self.settings.r2_bucket.strip(), "Key": key},
                ExpiresIn=ttl,
            )
        except Exception as exc:
            raise ReferenceStorageError("private reference upload failed") from exc
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ReferenceStorageError("storage did not return a secure signed URL")
        return StoredReference(url=url, expires_in_seconds=ttl)
