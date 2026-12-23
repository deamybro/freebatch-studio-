from __future__ import annotations

import pytest
from app.reference_storage import ReferenceStorage, ReferenceStorageError
from tests.conftest import make_settings


class FakeS3:
    def __init__(self, url: str = "https://signed.example/reference.png") -> None:
        self.url = url
        self.puts: list[dict] = []
        self.signs: list[dict] = []

    def put_object(self, **kwargs):
        self.puts.append(kwargs)

    def generate_presigned_url(self, operation, **kwargs):
        self.signs.append({"operation": operation, **kwargs})
        return self.url


def _configured_settings(**overrides):
    values = {
        "r2_endpoint_url": "https://account.r2.cloudflarestorage.com",
        "r2_access_key_id": "access",
        "r2_secret_access_key": "secret",
        "r2_bucket": "references",
    }
    values.update(overrides)
    return make_settings(**values)


def test_private_upload_uses_generated_key_and_presigned_get():
    client = FakeS3()
    storage = ReferenceStorage(_configured_settings(), client=client)

    stored = storage.upload(b"image-data", "image/png")

    assert stored.url.startswith("https://")
    assert stored.expires_in_seconds == 3600
    upload = client.puts[0]
    assert upload["Bucket"] == "references"
    assert upload["Key"].startswith("references/")
    assert upload["Key"].endswith(".png")
    assert "ACL" not in upload
    assert client.signs[0]["operation"] == "get_object"
    assert client.signs[0]["ExpiresIn"] == 3600


def test_unconfigured_storage_fails_closed():
    storage = ReferenceStorage(make_settings())
    with pytest.raises(ReferenceStorageError, match="not configured"):
        storage.upload(b"image-data", "image/png")


def test_insecure_presigned_url_is_rejected():
    storage = ReferenceStorage(
        _configured_settings(), client=FakeS3("http://insecure.example/a.png"),
    )
    with pytest.raises(ReferenceStorageError, match="secure signed URL"):
        storage.upload(b"image-data", "image/png")


def test_unsupported_type_is_rejected_before_upload():
    client = FakeS3()
    storage = ReferenceStorage(_configured_settings(), client=client)
    with pytest.raises(ReferenceStorageError, match="unsupported"):
        storage.upload(b"not-an-image", "text/plain")
    assert client.puts == []
