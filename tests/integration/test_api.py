"""Integration tests for the FastAPI application (hermetic; no network).

We point every setting at temp directories BEFORE importing ``app.main`` so the
module-level ``app_state`` is fully isolated. The queue worker/poller loops are
NOT started; a real QueueManager is built with fake providers so batch control
endpoints exercise real queue code without touching the network.
"""

from __future__ import annotations

import json
import os
import tempfile
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from PIL import Image

_TMP = Path(tempfile.mkdtemp(prefix="freebatch-it-"))
os.environ["DATA_DIR"] = str(_TMP / "data")
os.environ["OUTPUT_DIR"] = str(_TMP / "outputs")
os.environ["PRODUCTION_OUTPUT_DIR"] = str(_TMP / "productions")
os.environ["EDITOR_UPLOAD_DIR"] = str(_TMP / "editor")
os.environ["FFMPEG_PATH"] = str(_TMP / "missing-ffmpeg.exe")
os.environ["FFPROBE_PATH"] = str(_TMP / "missing-ffprobe.exe")
os.environ["LOGS_DIR"] = str(_TMP / "logs")
os.environ["DB_PATH"] = str(_TMP / "app.db")
os.environ["LOG_LEVEL"] = "CRITICAL"
os.environ["FREE_ONLY_MODE"] = "true"
os.environ["AGNES_API_KEY"] = "itest-key"
os.environ["AI_HORDE_API_KEY"] = "0000000000"

from app.main import app, app_state  # noqa: E402
from app.media_toolchain import ToolchainStatus  # noqa: E402
from app.providers.base import HealthStatus, SubmitResult  # noqa: E402
from app.providers.registry import seed_metadata  # noqa: E402


class FakeProvider:
    name = "fake"
    display_name = "Fake"
    media_types = ("image",)
    supports_async = False

    def __init__(self, name, display_name, media_types=("image",)):
        self.name = name
        self.display_name = display_name
        self.media_types = media_types

    def is_configured(self):
        return True

    def capabilities(self):
        return {"name": self.name, "job_types": ["text_to_image"]}

    async def healthcheck(self):
        return HealthStatus(state="reachable", detail="fake", reachable=True,
                            authenticated=True, checked_at="now")

    async def verify(self):
        return HealthStatus(state="authenticated", reachable=True, authenticated=True)

    async def submit(self, job):
        return SubmitResult(status="processing")


class FakeQueue:
    """Real QueueManager with fake providers (no loops started)."""

    def __init__(self, providers):
        from app.queue_manager import QueueManager

        self._inner = QueueManager(
            app_state.db, app_state.runtime, app_state.rate_limiter,
            providers, app_state.client,
        )

    def pause_batch(self, bid):
        self._inner.pause_batch(bid)

    def resume_batch(self, bid):
        self._inner.resume_batch(bid)

    def cancel_batch(self, bid):
        self._inner.cancel_batch(bid)

    def retry_failed_batch(self, bid):
        return self._inner.retry_failed_batch(bid)

    def retry_job(self, jid):
        self._inner.retry_job(jid)


@pytest.fixture
def client():
    transport = httpx.ASGITransport(app=app)
    c = httpx.AsyncClient(transport=transport, base_url="http://testserver")
    app_state.csrf.check_env_setup()
    app_state.client = httpx.AsyncClient()
    providers = {
        "agnes_image": FakeProvider("agnes_image", "Agnes Image"),
        "agnes_video": FakeProvider("agnes_video", "Agnes Video", ("video",)),
        "ai_horde": FakeProvider("ai_horde", "AI Horde"),
        "wangp": FakeProvider("wangp", "WanGP"),
        "comfyui": FakeProvider("comfyui", "ComfyUI"),
    }
    app_state.providers = providers
    app_state.queue = FakeQueue(providers)
    app_state.health_cache.clear()
    seed_metadata(app_state.db)
    return c


async def _csrf(c):
    r = await c.get("/api/csrf")
    return r.json()["token"]


async def _headers(c):
    return {"x-csrf-token": await _csrf(c), "content-type": "application/json"}


def _image_jobs():
    return [
        {
            "type": "text_to_image",
            "prompt": "red circle",
            "provider": "agnes_image",
            "model": "agnes-image-2.1-flash",
            "requested_settings": {"size": "1K", "ratio": "1:1"},
        }
    ]


def _production_payload():
    return {
        "title": "A strong short film",
        "brief": "An optimistic story for a broad audience.",
        "script": "The day begins. People build something meaningful.",
        "aspect_ratio": "16:9",
        "resolution": "720p",
        "fps": 24,
        "language": "en",
        "scenes": [
            {
                "title": "Opening",
                "narration": "The day begins.",
                "visual_prompt": "Cinematic sunrise over a quiet coastal city",
                "duration_seconds": 5,
            },
            {
                "title": "Build",
                "narration": "People build something meaningful.",
                "visual_prompt": "A diverse creative team building together",
                "duration_seconds": 5,
                "transition": "crossfade",
            },
        ],
    }


class TestCsrf:
    async def test_get_csrf_token(self, client):
        r = await client.get("/api/csrf")
        assert r.status_code == 200
        assert len(r.json()["token"]) >= 20

    async def test_mutating_without_token_forbidden(self, client):
        r = await client.post("/api/batches", json={"name": "x", "media_type": "image",
                                                    "jobs": _image_jobs()})
        assert r.status_code == 403
        assert "CSRF" in r.json()["detail"]


class TestVideoEditor:
    async def test_editor_page_loads(self, client):
        response = await client.get("/editor")
        assert response.status_code == 200
        assert "AI Video Editor" in response.text
        assert "Create editing workspace" in response.text

    async def test_upload_suggest_save_approve_and_stream(self, client, monkeypatch):
        monkeypatch.setattr(
            app_state.media, "status",
            lambda: ToolchainStatus(ffmpeg=False, ffprobe=False, piper=False),
        )
        headers = {"x-csrf-token": await _csrf(client)}
        fake_mp4 = b"\x00\x00\x00\x18ftypisom" + (b"\x00" * 128)
        response = await client.post(
            "/api/editor/projects",
            headers=headers,
            data={
                "title": "Social launch cut",
                "instructions": "Make a short vertical reel with captions and clean audio",
            },
            files={"file": ("launch.mp4", fake_mp4, "video/mp4")},
        )
        assert response.status_code == 201
        project = response.json()
        assert project["status"] == "ready"
        assert project["source_name"] == "launch.mp4"
        assert "source_path" not in project

        suggested = await client.post(
            f"/api/editor/projects/{project['id']}/suggest", headers=headers,
        )
        assert suggested.status_code == 200
        body = suggested.json()
        assert body["status"] == "review"
        assert body["analysis"]["ai_connected"] is False
        action_types = {action["type"] for action in body["plan"]["actions"]}
        assert {"reframe", "captions", "audio_cleanup", "pacing_review"} <= action_types

        custom_plan = {
            "version": 1,
            "approval_required": True,
            "actions": [{"order": 1, "type": "trim", "params": {"end": 8}}],
        }
        saved = await client.put(
            f"/api/editor/projects/{project['id']}/plan",
            headers={**headers, "content-type": "application/json"},
            json={"plan": custom_plan},
        )
        assert saved.status_code == 200
        assert saved.json()["plan"] == custom_plan

        approved = await client.post(
            f"/api/editor/projects/{project['id']}/approve", headers=headers,
        )
        assert approved.status_code == 200
        assert approved.json()["status"] == "approved"

        source = await client.get(f"/api/editor/projects/{project['id']}/source")
        assert source.status_code == 200
        assert source.content == fake_mp4
        assert source.headers["content-type"].startswith("video/mp4")
        assert source.headers["content-disposition"].startswith("inline")

        listing = await client.get("/api/editor/projects")
        assert listing.status_code == 200
        assert listing.json()["total"] >= 1

    async def test_rejects_non_video_upload(self, client, monkeypatch):
        monkeypatch.setattr(
            app_state.media, "status",
            lambda: ToolchainStatus(ffmpeg=False, ffprobe=False, piper=False),
        )
        response = await client.post(
            "/api/editor/projects",
            headers={"x-csrf-token": await _csrf(client)},
            files={"file": ("notes.mp4", b"this is not a video", "video/mp4")},
        )
        assert response.status_code == 400
        assert "invalid video" in response.json()["detail"]


class TestAutomaticProduction:
    async def test_script_check_counts_narration_separately_from_images(self, client, monkeypatch):
        monkeypatch.setattr(app_state.google_ai, "api_key", "")
        response = await client.post(
            "/api/productions/check-script", headers=await _headers(client),
            json={"script": "IMAGE PROMPT: " + "Draw the rainy cemetery. " * 2048 +
                  "\nNARRATOR: The phone lit up."},
        )
        assert response.status_code == 200
        assert response.json() == {
            "estimated_seconds": 4, "shot_count": 1, "spoken_words": 4, "issue": None,
        }

    @pytest.mark.parametrize(("script", "reason"), [
        ("IMAGE PROMPT: A phone in the rain.", "found no spoken lines"),
        ("IMAGE PROMPT: A phone in the rain.\nNARRATOR: The rain fell.\n" * 501, "up to 500 shots"),
    ])
    async def test_script_check_matches_production_error(self, client, monkeypatch, script, reason):
        monkeypatch.setattr(app_state.google_ai, "api_key", "configured-for-test")
        headers = await _headers(client)
        report = await client.post("/api/productions/check-script", headers=headers, json={"script": script})
        assert report.status_code == 200
        issue = report.json()["issue"]
        assert reason in issue
        response = await client.post(
            "/api/productions/auto", headers=headers, json={"script": script, "fit_script": True},
        )
        assert response.status_code == 422
        assert response.json()["detail"] == issue

    async def test_fit_keeps_every_line_and_queues_a_fifty_minute_production(self, client, monkeypatch):
        lines = [
            f"Shot{number} " + "The relentless thunderstorm swept through abandoned industrial neighborhoods. " * 2 +
            ("Everyone stayed inside together tonight." if number <= 34 else "Everyone stayed inside.")
            for number in range(1, 302)
        ]
        script = "\n".join(
            f"IMAGE PROMPT: An empty street in the rain, composition {number}.\nNARRATOR: {line}"
            for number, line in enumerate(lines, 1)
        )
        planner_requests = []

        async def fake_visuals(model, payload, _fallback):
            prompt = payload["contents"][0]["parts"][0]["text"]
            shots = json.loads(prompt.rsplit("\nShots: ", 1)[1])
            planner_requests.append(len(shots))
            plan = {
                "title": "The Rain",
                "brief": "A rainy night.",
                "scenes": [
                    {"shot_number": shot["shot_number"], "visual_prompt": "Rain in the street"}
                    for shot in shots
                ],
            }
            return {"candidates": [{"content": {"parts": [{"text": json.dumps(plan)}]}}]}, model

        monkeypatch.setattr(app_state.google_ai, "api_key", "configured-for-test")
        monkeypatch.setattr(app_state.google_ai, "_generate_content", fake_visuals)
        headers = await _headers(client)
        report = await client.post("/api/productions/check-script", headers=headers, json={"script": script})
        assert report.status_code == 200
        assert report.json()["estimated_seconds"] == 3044
        assert report.json()["issue"] is None

        response = await client.post(
            "/api/productions/auto", headers=headers,
            json={"script": script, "fit_script": True, "visuals_mode": "stills", "auto_start": False},
        )
        assert response.status_code == 201
        production = response.json()
        assert production["status"] == "draft"
        assert production["generation_batch_id"] is None
        assert [scene["narration"] for scene in production["scenes"]] == lines
        assert production["script"]["content"] == "\n\n".join(lines)
        assert len(production["script"]["content"]) > 50_000
        assert planner_requests == [18] * 16 + [13]

        url = f"/api/productions/{production['id']}"
        approved = await client.post(url + "/approve-script", headers=headers)
        assert approved.status_code == 200
        started = await client.post(url + "/start", headers=headers)
        assert started.status_code == 200
        assert app_state.db.count_jobs(started.json()["generation_batch_id"]) == 301

    async def test_requires_server_side_google_configuration(self, client, monkeypatch):
        monkeypatch.setattr(app_state.google_ai, "api_key", "")
        response = await client.post(
            "/api/productions/auto", headers=await _headers(client),
            json={"idea": "A seed brings back the rain", "duration_seconds": 20},
        )
        assert response.status_code == 409
        assert "GOOGLE_API_KEY" in response.json()["detail"]

    async def test_builds_and_starts_full_auto_project(self, client, monkeypatch):
        from app.schemas import ProductionCreateRequest

        plan = ProductionCreateRequest.model_validate(_production_payload())

        async def fake_plan(payload):
            return plan

        monkeypatch.setattr(app_state.google_ai, "api_key", "configured-for-test")
        monkeypatch.setattr(app_state.google_ai, "plan_production", fake_plan)
        response = await client.post(
            "/api/productions/auto", headers=await _headers(client),
            json={
                "idea": "A concise optimistic story", "duration_seconds": 10,
                "aspect_ratio": "16:9", "auto_start": True,
            },
        )
        assert response.status_code == 201
        body = response.json()
        assert body["auto_run"] is True
        assert body["script"]["status"] == "approved"
        assert body["status"] == "generating"
        assert body["generation_batch_id"] is not None

    async def test_auto_stills_1080p_uses_2k_and_accepts_kokoro_voice(self, client, monkeypatch):
        from types import SimpleNamespace

        from app.schemas import ProductionCreateRequest

        plan = ProductionCreateRequest.model_validate({**_production_payload(), "resolution": "1080p"})

        async def fake_plan(payload):
            return plan

        monkeypatch.setattr(app_state.google_ai, "api_key", "configured-for-test")
        monkeypatch.setattr(app_state.google_ai, "plan_production", fake_plan)
        monkeypatch.setattr(app_state.media, "kokoro", SimpleNamespace(voices=("af_bella",)))
        headers = await _headers(client)
        bad = await client.post(
            "/api/productions/auto", headers=headers,
            json={"idea": "A concise story", "voice": "kokoro:missing"},
        )
        assert bad.status_code == 422

        response = await client.post(
            "/api/productions/auto", headers=headers,
            json={
                "idea": "A concise optimistic story", "duration_seconds": 10,
                "visuals_mode": "stills", "resolution": "1080p",
                "voice": "kokoro:af_bella", "auto_start": True,
            },
        )
        assert response.status_code == 201
        body = response.json()
        assert body["voice"] == "kokoro:af_bella"
        jobs = app_state.db.list_jobs(body["generation_batch_id"], limit=10)
        assert all(json.loads(job["requested_settings"])["size"] == "2K" for job in jobs)


class TestAutomaticImages:
    async def test_creates_image_only_batch_without_google(self, client, monkeypatch):
        monkeypatch.setattr(app_state.google_ai, "api_key", "")
        response = await client.post(
            "/api/images/auto", headers=await _headers(client),
            json={
                "prompt": "A hopeful seed growing through concrete",
                "count": 2, "aspect_ratio": "16:9", "quality": "1K",
            },
        )
        assert response.status_code == 201
        body = response.json()
        assert body["media_type"] == "image"
        assert body["total_jobs"] == 2
        jobs = app_state.db.list_jobs(body["id"], limit=10)
        assert all(job["type"] == "text_to_image" for job in jobs)


class TestParseAndCreate:
    async def test_parse_text(self, client):
        r = await client.post("/api/batches/parse",
                              headers=await _headers(client),
                              json={"media_type": "image", "text": "a\nb\n"})
        assert r.status_code == 200
        body = r.json()
        assert body["count"] == 2
        assert body["jobs"][0]["provider"] == "agnes_image"

    async def test_parse_csv(self, client):
        r = await client.post("/api/batches/parse",
                              headers=await _headers(client),
                              json={"media_type": "video", "csv": "prompt\nclip\n"})
        assert r.status_code == 200
        assert r.json()["count"] == 1
        assert r.json()["jobs"][0]["type"] == "text_to_video"

    async def test_parse_bad_media_type(self, client):
        r = await client.post("/api/batches/parse",
                              headers=await _headers(client),
                              json={"media_type": "audio"})
        assert r.status_code == 400

    async def test_create_batch(self, client):
        r = await client.post("/api/batches",
                              headers=await _headers(client),
                              json={"name": "Test", "media_type": "image",
                                    "jobs": _image_jobs()})
        assert r.status_code == 201
        body = r.json()
        assert body["name"] == "Test"
        assert body["total_jobs"] == 1

    async def test_create_batch_idempotent_replay(self, client):
        headers = await _headers(client)
        headers["Idempotency-Key"] = "same-production-request"
        payload = {"name": "Once", "media_type": "image", "jobs": _image_jobs()}
        first = await client.post("/api/batches", headers=headers, json=payload)
        second = await client.post("/api/batches", headers=headers, json=payload)
        assert first.status_code == 201
        assert second.status_code == 201
        assert second.json()["id"] == first.json()["id"]
        assert second.json()["idempotent_replay"] is True

    async def test_idempotency_key_reuse_with_different_payload_conflicts(self, client):
        headers = await _headers(client)
        headers["Idempotency-Key"] = "conflicting-request"
        first = await client.post(
            "/api/batches", headers=headers,
            json={"name": "One", "media_type": "image", "jobs": _image_jobs()},
        )
        second = await client.post(
            "/api/batches", headers=headers,
            json={"name": "Two", "media_type": "image", "jobs": _image_jobs()},
        )
        assert first.status_code == 201
        assert second.status_code == 409

    async def test_create_batch_no_jobs(self, client):
        r = await client.post("/api/batches",
                              headers=await _headers(client),
                              json={"name": "x", "media_type": "image", "jobs": []})
        assert r.status_code == 400

    async def test_create_batch_unknown_provider_blocked(self, client):
        r = await client.post("/api/batches",
                              headers=await _headers(client),
                              json={"name": "x", "media_type": "image",
                                    "jobs": [{"type": "text_to_image", "prompt": "p",
                                              "provider": "not_real",
                                              "requested_settings": {}}]})
        assert r.status_code == 400

    async def test_create_batch_large_stale_requires_ack(self, client):
        # Force stale pricing so a large batch needs acknowledgement.
        from datetime import UTC, datetime, timedelta

        old = (datetime.now(UTC) - timedelta(days=30)).isoformat()
        for row in app_state.db.provider_metadata():
            app_state.db._run(
                "UPDATE provider_metadata SET last_verified=? WHERE id=?",
                (old, row["id"]),
            )
        jobs = _image_jobs() * 60
        r = await client.post("/api/batches",
                              headers=await _headers(client),
                              json={"name": "big", "media_type": "image", "jobs": jobs})
        assert r.status_code == 400
        assert "Acknowledge" in r.json()["detail"]
        # with acknowledgement it succeeds
        r = await client.post("/api/batches",
                              headers=await _headers(client),
                              json={"name": "big", "media_type": "image", "jobs": jobs,
                                    "pricing_acknowledged": True})
        assert r.status_code == 201


class TestDeploymentSecurity:
    async def test_health_and_security_headers(self, client):
        response = await client.get("/healthz")
        assert response.status_code == 200
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"

    async def test_system_capabilities_do_not_expose_paths_or_secrets(self, client):
        response = await client.get("/api/system/capabilities")
        assert response.status_code == 200
        body = response.json()
        assert set(body["media"]) == {
            "ffmpeg", "ffprobe", "piper", "google_tts", "kokoro",
            "editing_ready", "narration_ready",
        }
        assert all(isinstance(value, bool) for value in body["media"].values())

    async def test_bearer_auth_when_configured(self, client):
        previous = app_state.settings.freebatch_access_token
        app_state.settings.freebatch_access_token = "private-test-token"
        try:
            denied = await client.get("/api/batches")
            mcp_denied = await client.post("/mcp")
            allowed = await client.get(
                "/api/batches",
                headers={"Authorization": "Bearer private-test-token"},
            )
            assert denied.status_code == 401
            assert mcp_denied.status_code == 401
            assert allowed.status_code == 200
        finally:
            app_state.settings.freebatch_access_token = previous


class TestStorageApi:
    async def test_owner_can_clear_cache_or_delete_selected_items(self, client, monkeypatch):
        monkeypatch.setattr(app_state.settings, 'freebatch_access_token', '')
        assert (await client.get('/api/storage')).status_code == 403
        monkeypatch.setattr(app_state.settings, 'freebatch_access_token', 'owner-storage-test')
        assert (await client.get('/api/storage')).status_code == 401
        client.headers['Authorization'] = 'Bearer owner-storage-test'
        headers = await _headers(client)
        page = await client.get('/storage')
        assert page.status_code == 200 and 'Review deletion' in page.text

        response = await client.post('/api/productions', json=_production_payload(), headers=headers)
        assert response.status_code == 201
        project = response.json()['id']
        db = app_state.db
        batch = db.create_batch('Linked completed batch', 'image', None)
        db._run('UPDATE productions SET generation_batch_id=?, status=? WHERE id=?', (batch, 'completed', project))
        folder = app_state.settings.production_output_dir_path() / str(project)
        cache = folder / 'work'
        cache.mkdir(parents=True)
        (cache / 'scene_0000.mp4').write_bytes(b'cache')
        final = folder / 'final.mp4'
        final.write_bytes(b'finished video')
        batch_folder = app_state.runtime.output_dir_path() / str(batch)
        batch_folder.mkdir(parents=True)
        shot = batch_folder / 'shot.png'
        shot.write_bytes(b'generated still')

        active = await client.post('/api/batches', json={'name': 'Pending', 'media_type': 'image', 'jobs': _image_jobs()}, headers=headers)
        assert active.status_code == 201
        active_key = f"batch:{active.json()['id']}"
        unrelated = app_state.settings.editor_upload_dir_path() / 'owner-video.mp4'
        unrelated.write_bytes(b'recording to keep')
        editor = db.create_edit_project('Editor recording', unrelated.name, str(unrelated), 17, None, {})

        storage = (await client.get('/api/storage')).json()
        items = {item['key']: item for item in storage['items']}
        assert items[f'cache:{project}']['bytes'] == 5
        assert items[f'batch:{batch}']['requires'] == [f'production:{project}']
        assert 'unfinished' in items[active_key]['blocked']
        assert items[f'editor:{editor}']['bytes'] == 17

        async def delete(keys, confirmation='DELETE', *, request_headers=headers):
            return await client.post('/api/storage/delete', json={'keys': keys, 'confirmation': confirmation},
                                     headers=request_headers)

        assert (await delete([f'cache:{project}'], 'no')).status_code == 422
        assert (await delete([f'cache:{project}'], request_headers={})).status_code == 403
        assert (await delete([f'batch:{batch}'])).status_code == 409
        assert (await delete([f'cache:{project}', active_key])).status_code == 409
        assert final.is_file() and cache.is_dir() and shot.is_file()
        cache_cleanup = await delete([f'cache:{project}'])
        assert cache_cleanup.json() == {'removed': 1, 'removed_bytes': 5, 'pending': 0}
        assert final.is_file() and not cache.exists() and db.get_production(project)
        removed = await delete([f'production:{project}', f'batch:{batch}'])
        assert removed.status_code == 200 and removed.json()['pending'] == 0
        assert not folder.exists() and not batch_folder.exists()
        assert db.get_production(project) is None and db.get_batch(batch) is None
        assert unrelated.is_file() and db.get_edit_project(editor)

        original_unlink = Path.unlink

        def file_in_use(path, *args, **kwargs):
            if path == unrelated:
                raise PermissionError('An open editor upload is locked')
            return original_unlink(path, *args, **kwargs)

        with monkeypatch.context() as locked:
            locked.setattr(Path, 'unlink', file_in_use)
            deferred = await delete([f'editor:{editor}'])
        assert deferred.json() == {'removed': 1, 'removed_bytes': 0, 'pending': 1}
        assert unrelated.is_file() and db.get_edit_project(editor) is None
        retry = await client.post('/api/storage/retry', headers=headers)
        assert retry.json() == {'removed_bytes': 17, 'pending': 0}
        assert not unrelated.exists()


class TestProductionsApi:
    async def test_kokoro_narrator_is_previewable_and_saved_per_production(self, client, monkeypatch):
        from types import SimpleNamespace

        calls = []

        def narrate(text, destination, voice, pace):
            calls.append((text, voice, pace))
            destination.write_bytes(b"RIFF-test-voice")
            return destination

        monkeypatch.setattr(app_state.media, "kokoro", SimpleNamespace(
            voices=("af_bella", "am_michael"), synthesize=narrate,
        ))
        headers = await _headers(client)
        created = await client.post("/api/productions", json=_production_payload(), headers=headers)
        assert created.status_code == 201
        project = created.json()
        url = f"/api/productions/{project['id']}"
        invalid = await client.put(url + "/voice", json={"voice": "kokoro:missing"}, headers=headers)
        assert invalid.status_code == 422
        saved = await client.put(url + "/voice", json={"voice": "kokoro:af_bella", "direction": "Measured"}, headers=headers)
        assert saved.json() == {"voice": "kokoro:af_bella", "direction": "Measured"}
        scene = project["scenes"][0]
        preview = await client.post(f"{url}/scenes/{scene['id']}/voice-preview",
                                    json={"voice": "kokoro:am_michael", "direction": "Brisk"}, headers=headers)
        assert preview.status_code == 200 and preview.content == b"RIFF-test-voice"
        assert calls == [(scene["narration"], "am_michael", "Brisk")]
        assert (await client.get(url)).json()["voice"] == "kokoro:af_bella"

    async def test_series_thumbnail_and_recorded_voice_workspaces(self, client, monkeypatch):
        headers = await _headers(client)
        multipart_headers = {"x-csrf-token": headers["x-csrf-token"]}
        created_series = await client.post(
            "/api/series", headers=headers, json={"name": "Workspace episode test"},
        )
        assert created_series.status_code == 201
        series_id = created_series.json()["id"]
        created = await client.post(
            "/api/productions", headers=headers,
            json={**_production_payload(), "series_id": series_id},
        )
        assert created.status_code == 201
        project = created.json()
        assert project["series_id"] == series_id
        path = f"/productions/{project['id']}"
        voice = await client.get(path + "/voice")
        assert 'microphone=(self)' in voice.headers["permissions-policy"]
        assert "Record or upload a take" in voice.text
        assert 'microphone=()' in (await client.get(path + "/thumbnail")).headers["permissions-policy"]
        page = await client.get(f"/series/{series_id}")
        assert project["title"] in page.text
        assert "New episode" in page.text
        separate = await client.post(
            "/api/productions", headers=headers,
            json={**_production_payload(), "title": "Separate production"},
        )
        assert separate.status_code == 201
        filtered = await client.get(f"/series/{series_id}")
        assert filtered.status_code == 200
        assert f'href="{path}/voice"' in filtered.text
        assert f'href="/productions/{separate.json()["id"]}/voice"' not in filtered.text
        saved_direction = await client.put(
            "/api" + path + "/voice", headers=headers, json={"direction": "Pause before the reveal."},
        )
        assert saved_direction.status_code == 200

        art = BytesIO()
        Image.new("RGB", (1280, 720), "#19382d").save(art, "PNG")
        thumbnail = await client.post(
            "/api" + path + "/thumbnail", headers=multipart_headers,
            files={"file": ("art.png", art.getvalue(), "image/png")},
        )
        assert thumbnail.status_code == 200, thumbnail.text
        served = await client.get("/api" + path + "/thumbnail")
        assert served.headers["content-type"] == "image/jpeg"
        assert Image.open(BytesIO(served.content)).size == (1280, 720)

        async def clean(source, destination, *, trim, denoise, cuts):
            assert cuts == [(0.2, 0.45)]
            assert trim and denoise
            destination.write_bytes(source.read_bytes())

        monkeypatch.setattr(app_state.media, "status", lambda: ToolchainStatus(True, True, False, False))
        monkeypatch.setattr(app_state.media, "clean_voice_take", clean)
        scene_path = "/api" + path + f"/scenes/{project['scenes'][0]['id']}/voice"
        audio = b"RIFF\x00\x00\x00\x00WAVE"
        saved_take = await client.post(
            scene_path, headers=multipart_headers,
            data={"cuts": "[[0.2,0.45]]"}, files={"file": ("take.wav", audio, "audio/wav")},
        )
        assert saved_take.status_code == 200, saved_take.text
        assert (await client.get(scene_path)).content == audio
        assert (await client.get(scene_path + "?original=true")).content == audio
        assert (await client.get("/api" + path)).json()["voice_direction"] == "Pause before the reveal."

    async def test_saved_names_anchor_only_the_matching_scenes(self, client):
        headers = await _headers(client)
        portrait = BytesIO()
        Image.new("RGB", (32, 32), "tan").save(portrait, format="PNG")

        async def save(name):
            saved = await client.post(
                "/api/characters", headers={"x-csrf-token": headers["x-csrf-token"]},
                data={"name": name},
                files={"file": ("portrait.png", portrait.getvalue(), "image/png")},
            )
            assert saved.status_code == 201, saved.text
            return saved.json()["id"]

        amara = await save("Amara")
        kofi = await save("Kofi")
        await save("Ko")
        picture = await client.get(f"/api/characters/{amara}/portrait")
        assert picture.headers["content-type"] == "image/jpeg"
        assert picture.headers["cache-control"] == "private, no-store"
        listing = (await client.get("/api/characters")).json()["characters"]
        assert all("image" not in character for character in listing)

        payload = _production_payload()
        payload["visuals_mode"] = "stills"
        payload["scenes"][0]["visual_prompt"] = "AMARA and Kofi walk over the bridge."
        payload["scenes"][1]["visual_prompt"] = "The Amaranta district at dawn."
        created = await client.post("/api/productions", json=payload, headers=headers)
        assert created.status_code == 201
        project = created.json()
        assert [scene["character_reference_ids"] for scene in project["scenes"]] == [[amara, kofi], []]
        assert [character["name"] for character in project["characters"]] == ["Amara", "Kofi"]
        url = f"/api/productions/{project['id']}"
        await client.post(url + "/approve-script", headers=headers)
        started = await client.post(url + "/start", headers=headers)
        batch_id = started.json()["generation_batch_id"]
        jobs = (await client.get(f"/api/batches/{batch_id}/jobs")).json()["jobs"]
        assert [job["type"] for job in jobs] == ["multi_image", "text_to_image"]
        assert jobs[0]["requested_settings"]["character_reference_ids"] == [amara, kofi]
        assert "Reference image 1 depicts Amara" in jobs[0]["prompt"]
        assert "Reference image 2 depicts Kofi" in jobs[0]["prompt"]

    async def test_create_list_and_get_production(self, client):
        created = await client.post(
            "/api/productions", headers=await _headers(client),
            json=_production_payload(),
        )
        assert created.status_code == 201
        body = created.json()
        assert body["status"] == "draft"
        assert len(body["scenes"]) == 2
        listed = await client.get("/api/productions")
        assert listed.status_code == 200
        assert any(row["id"] == body["id"] for row in listed.json()["productions"])
        detail = await client.get(f"/api/productions/{body['id']}")
        assert detail.status_code == 200

    @pytest.mark.parametrize(("visuals_mode", "batch_type", "job_type"), [
        ("motion", "video", "text_to_video"),
        ("stills", "image", "text_to_image"),
    ])
    async def test_script_approval_required_before_start(self, client, visuals_mode, batch_type, job_type):
        created = await client.post(
            "/api/productions", headers=await _headers(client),
            json={**_production_payload(), "visuals_mode": visuals_mode},
        )
        pid = created.json()["id"]
        headers = await _headers(client)
        blocked = await client.post(f"/api/productions/{pid}/start", headers=headers)
        assert blocked.status_code == 409
        approved = await client.post(
            f"/api/productions/{pid}/approve-script", headers=headers,
        )
        assert approved.status_code == 200
        started = await client.post(f"/api/productions/{pid}/start", headers=headers)
        assert started.status_code == 200
        assert started.json()["status"] == "generating"
        assert started.json()["visuals_mode"] == visuals_mode
        batch_id = started.json()["generation_batch_id"]
        batch = await client.get(f"/api/batches/{batch_id}")
        jobs = await client.get(f"/api/batches/{batch_id}/jobs")
        assert batch.json()["media_type"] == batch_type
        assert [job["type"] for job in jobs.json()["jobs"]] == [job_type, job_type]

    async def test_failed_video_scenes_can_fallback_to_images(self, client):
        headers = await _headers(client)
        created = await client.post(
            "/api/productions", headers=headers, json=_production_payload(),
        )
        pid = created.json()["id"]
        await client.post(f"/api/productions/{pid}/approve-script", headers=headers)
        started = await client.post(f"/api/productions/{pid}/start", headers=headers)
        first, second = started.json()["scenes"]
        app_state.db._run(
            "UPDATE jobs SET status='completed', local_output_path='scene-one.mp4' WHERE id=?",
            (first["generation_job_id"],),
        )
        app_state.db._run(
            "UPDATE jobs SET status='failed', error_type='content_policy' WHERE id=?",
            (second["generation_job_id"],),
        )
        url = f"/api/productions/{pid}"
        blocked = await client.post(url + "/fallback-images", headers=headers)
        assert blocked.status_code == 409
        app_state.db._run(
            "UPDATE jobs SET error_type='server', error_message='server error (HTTP 503)',"
            " attempts=3 WHERE id=?", (second["generation_job_id"],),
        )
        failed = (await client.get(url)).json()
        assert failed["status"] == "needs_attention"
        assert failed["can_use_image_fallback"] is True
        assert failed["scenes"][1]["error_message"] == "server error (HTTP 503)"
        assert failed["scenes"][1]["generation_attempts"] == 3
        response = await client.post(
            url + "/fallback-images", headers=headers,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "generating"
        assert body["auto_run"] is True
        assert body["scenes"][0]["generation_job_id"] == first["generation_job_id"]
        assert body["scenes"][0]["visual_asset_path"] == "scene-one.mp4"
        assert body["scenes"][1]["error_message"] is None
        assert app_state.db.get_batch(body["generation_batch_id"])["status"] == "running"
        jobs = app_state.db.list_jobs(body["generation_batch_id"], limit=100)
        assert [job["id"] for job in jobs] == [body["scenes"][1]["generation_job_id"]]
        assert all(job["provider"] == "agnes_image" for job in jobs)
        assert all(job["type"] == "text_to_image" for job in jobs)

        duplicate = await client.post(url + "/fallback-images", headers=headers)
        assert duplicate.status_code == 409

        app_state.db._run(
            "UPDATE jobs SET status='failed', error_type='server', error_message='image provider unavailable'"
            " WHERE id=?", (jobs[0]["id"],),
        )
        image_failed = (await client.get(url)).json()
        assert image_failed["status"] == "needs_attention"
        assert image_failed["can_use_image_fallback"] is False
        retried = await client.post(
            f"/api/batches/{body['generation_batch_id']}/retry-failed", headers=headers,
        )
        assert retried.json()["requeued"] == 1
        running = (await client.get(url)).json()
        assert running["status"] == "generating"
        assert [scene["status"] for scene in running["scenes"]] == ["completed", "pending"]
        assert running["scenes"][1]["error_message"] is None

    async def test_background_music_upload_is_private_and_project_scoped(self, client):
        created = await client.post(
            "/api/productions", headers=await _headers(client),
            json=_production_payload(),
        )
        pid = created.json()["id"]
        headers = await _headers(client)
        headers.pop("content-type")
        response = await client.post(
            f"/api/productions/{pid}/background-music",
            headers=headers,
            data={"volume": "0.12"},
            files={"file": ("licensed.mp3", b"ID3" + (b"0" * 64), "audio/mpeg")},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["background_music_volume"] == 0.12
        relative = body["background_music_path"]
        stored = Path(os.environ["PRODUCTION_OUTPUT_DIR"]) / relative
        assert stored.is_file()
        assert stored.name == "background_music.mp3"

    async def test_assemble_requires_media_tools(self, client):
        created = await client.post(
            "/api/productions", headers=await _headers(client),
            json=_production_payload(),
        )
        pid = created.json()["id"]
        headers = await _headers(client)
        await client.post(f"/api/productions/{pid}/approve-script", headers=headers)
        started = await client.post(f"/api/productions/{pid}/start", headers=headers)
        for scene in started.json()["scenes"]:
            app_state.db.finalize_job(
                scene["generation_job_id"], f"fake/{scene['id']}.mp4", {}, None, "m",
            )
        response = await client.post(
            f"/api/productions/{pid}/assemble", headers=headers,
        )
        assert response.status_code == 409
        assert "FFmpeg" in response.json()["detail"]


class TestBatches:
    async def test_list_batches(self, client):
        r = await client.get("/api/batches")
        assert r.status_code == 200
        assert "batches" in r.json()

    async def test_get_batch_and_jobs(self, client):
        r = await client.post("/api/batches",
                              headers=await _headers(client),
                              json={"name": "T", "media_type": "image",
                                    "jobs": _image_jobs()})
        bid = r.json()["id"]
        r = await client.get(f"/api/batches/{bid}")
        assert r.status_code == 200
        r = await client.get(f"/api/batches/{bid}/jobs")
        assert r.status_code == 200
        assert r.json()["total"] == 1

    async def test_get_missing_batch(self, client):
        assert (await client.get("/api/batches/999")).status_code == 404
        assert (await client.get("/api/batches/999/jobs")).status_code == 404

    async def test_pause_resume_cancel(self, client):
        r = await client.post("/api/batches",
                              headers=await _headers(client),
                              json={"name": "T", "media_type": "image",
                                    "jobs": _image_jobs()})
        bid = r.json()["id"]
        h = await _headers(client)
        assert (await client.post(f"/api/batches/{bid}/pause", headers=h)).status_code == 200
        assert (await client.get(f"/api/batches/{bid}")).json()["status"] == "paused"
        assert (await client.post(f"/api/batches/{bid}/resume", headers=h)).status_code == 200
        assert (await client.post(f"/api/batches/{bid}/cancel", headers=h)).status_code == 200
        assert (await client.get(f"/api/batches/{bid}")).json()["status"] == "cancelled"

    async def test_retry_failed(self, client):
        r = await client.post("/api/batches",
                              headers=await _headers(client),
                              json={"name": "T", "media_type": "image",
                                    "jobs": _image_jobs()})
        bid = r.json()["id"]
        job = (await client.get(f"/api/batches/{bid}/jobs")).json()["jobs"][0]
        app_state.db.fail_job(job["id"], "auth", "x")
        r = await client.post(f"/api/batches/{bid}/retry-failed",
                              headers=await _headers(client))
        assert r.status_code == 200
        assert r.json()["requeued"] == 1

    async def test_duplicate(self, client):
        r = await client.post("/api/batches",
                              headers=await _headers(client),
                              json={"name": "T", "media_type": "image",
                                    "jobs": _image_jobs()})
        bid = r.json()["id"]
        r = await client.post(f"/api/batches/{bid}/duplicate",
                              headers=await _headers(client))
        assert r.status_code == 200
        assert r.json()["new_batch_id"] != bid

    async def test_manifest_export(self, client):
        r = await client.post("/api/batches",
                              headers=await _headers(client),
                              json={"name": "T", "media_type": "image",
                                    "jobs": _image_jobs()})
        bid = r.json()["id"]
        r = await client.get(f"/api/batches/{bid}/manifest")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("application/json")
        r = await client.get(f"/api/batches/{bid}/manifest.csv")
        assert r.status_code == 200
        assert "text/csv" in r.headers["content-type"]

    async def test_zip_export(self, client):
        r = await client.post("/api/batches",
                              headers=await _headers(client),
                              json={"name": "T", "media_type": "image",
                                    "jobs": _image_jobs()})
        bid = r.json()["id"]
        out = app_state.runtime.settings.output_dir_path() / str(bid)
        out.mkdir(parents=True, exist_ok=True)
        (out / "0001_red_circle.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)
        r = await client.get(f"/api/batches/{bid}/zip")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("application/zip")

    async def test_zip_export_missing_dir(self, client):
        r = await client.post("/api/batches",
                              headers=await _headers(client),
                              json={"name": "T", "media_type": "image",
                                    "jobs": _image_jobs()})
        bid = r.json()["id"]
        assert (await client.get(f"/api/batches/{bid}/zip")).status_code == 404

    async def test_control_missing_batch(self, client):
        h = await _headers(client)
        assert (await client.post("/api/batches/999/pause", headers=h)).status_code == 404


class TestJobs:
    async def test_retry_job(self, client):
        r = await client.post("/api/batches",
                              headers=await _headers(client),
                              json={"name": "T", "media_type": "image",
                                    "jobs": _image_jobs()})
        bid = r.json()["id"]
        job = (await client.get(f"/api/batches/{bid}/jobs")).json()["jobs"][0]
        r = await client.post(f"/api/jobs/{job['id']}/retry",
                              headers=await _headers(client))
        assert r.status_code == 200

    async def test_retry_missing_job(self, client):
        assert (await client.post("/api/jobs/999/retry",
                                  headers=await _headers(client))).status_code == 404

    async def test_job_file(self, client):
        r = await client.post("/api/batches",
                              headers=await _headers(client),
                              json={"name": "T", "media_type": "image",
                                    "jobs": _image_jobs()})
        bid = r.json()["id"]
        job = (await client.get(f"/api/batches/{bid}/jobs")).json()["jobs"][0]
        out = app_state.runtime.settings.output_dir_path() / str(bid)
        out.mkdir(parents=True, exist_ok=True)
        f = out / "0001_red_circle.png"
        f.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)
        app_state.db.finalize_job(job["id"], str(f.relative_to(
            app_state.runtime.settings.output_dir_path())), {}, None, "m")
        r = await client.get(f"/api/jobs/{job['id']}/file")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("image/png")

    async def test_job_file_missing(self, client):
        assert (await client.get("/api/jobs/999/file")).status_code == 404

    async def test_job_events(self, client):
        r = await client.post("/api/batches",
                              headers=await _headers(client),
                              json={"name": "T", "media_type": "image",
                                    "jobs": _image_jobs()})
        bid = r.json()["id"]
        job = (await client.get(f"/api/batches/{bid}/jobs")).json()["jobs"][0]
        app_state.db.log_event(job["id"], "agnes_image", "submit")
        r = await client.get(f"/api/jobs/{job['id']}/events")
        assert r.status_code == 200
        assert len(r.json()) == 1


class TestProvidersApi:
    async def test_list_providers(self, client):
        r = await client.get("/api/providers")
        assert r.status_code == 200
        body = r.json()
        assert body["free_only_mode"] is True
        names = {p["name"] for p in body["providers"]}
        assert "agnes_image" in names
        assert "wangp" in names
        wangp = next(p for p in body["providers"] if p["name"] == "wangp")
        assert wangp["enabled"] is False

    async def test_provider_health(self, client):
        r = await client.post("/api/providers/agnes_image/health",
                              headers=await _headers(client))
        assert r.status_code == 200
        assert r.json()["reachable"] is True

    async def test_provider_health_unknown(self, client):
        r = await client.post("/api/providers/nope/health",
                              headers=await _headers(client))
        assert r.status_code == 404

    async def test_provider_verify_future_blocked(self, client):
        r = await client.post("/api/providers/wangp/verify",
                              headers=await _headers(client))
        assert r.status_code == 400

    async def test_provider_verify_ok(self, client):
        r = await client.post("/api/providers/agnes_image/verify",
                              headers=await _headers(client))
        assert r.status_code == 200
        assert r.json()["authenticated"] is True

    async def test_provider_models_unsupported(self, client):
        r = await client.get("/api/providers/agnes_image/models")
        assert r.status_code == 400

    async def test_provider_models_unknown(self, client):
        assert (await client.get("/api/providers/nope/models")).status_code == 404


class TestSettingsApi:
    async def test_get_settings(self, client, monkeypatch):
        monkeypatch.setenv("AGNES_API_KEY", "itest-key")
        r = await client.get("/api/settings")
        assert r.status_code == 200
        body = r.json()
        assert body["secret_status"]["AGNES_API_KEY"] != "(not configured)"

    async def test_update_settings(self, client):
        r = await client.put("/api/settings",
                             headers=await _headers(client),
                             json={"values": {"max_attempts": 5}})
        assert r.status_code == 200
        assert r.json()["max_attempts"] == 5

    async def test_update_settings_unknown_key(self, client):
        r = await client.put("/api/settings",
                             headers=await _headers(client),
                             json={"values": {"hacker_key": 1}})
        assert r.status_code == 400


class TestLogs:
    async def test_get_logs(self, client):
        r = await client.get("/api/logs")
        assert r.status_code == 200
        assert "lines" in r.json()


class TestValidateUrl:
    async def test_public_url_ok(self, client):
        r = await client.post("/api/validate-url",
                              headers=await _headers(client),
                              json={"url": "https://example.com/a.png"})
        assert r.json()["ok"] is True

    async def test_private_url_rejected(self, client):
        r = await client.post("/api/validate-url",
                              headers=await _headers(client),
                              json={"url": "https://127.0.0.1/a.png"})
        assert r.json()["ok"] is False


class TestReferenceUpload:
    async def test_private_storage_is_required(self, client):
        headers = await _headers(client)
        headers.pop("content-type")
        r = await client.post(
            "/api/upload-image",
            headers=headers,
            files={
                "file": (
                    "reference.png",
                    b"\x89PNG\r\n\x1a\n" + (b"0" * 32),
                    "image/png",
                ),
            },
        )
        assert r.status_code == 503
        assert "private reference storage" in r.json()["detail"]


class TestDashboard:
    async def test_dashboard(self, client):
        r = await client.get("/api/dashboard")
        assert r.status_code == 200
        body = r.json()
        assert "total_batches" in body
        assert body["free_only_mode"] is True


class TestPages:
    async def test_index(self, client):
        r = await client.get("/")
        assert r.status_code == 200
        assert "FreeBatch" in r.text

    async def test_new_batch_pages(self, client):
        assert (await client.get("/batches/new-image")).status_code == 200
        assert (await client.get("/batches/new-video")).status_code == 200

    async def test_batches_page(self, client):
        assert (await client.get("/batches")).status_code == 200

    async def test_production_pages(self, client):
        assert (await client.get("/productions")).status_code == 200
        assert (await client.get("/productions/new")).status_code == 200
        created = await client.post(
            "/api/productions", headers=await _headers(client),
            json=_production_payload(),
        )
        pid = created.json()["id"]
        assert (await client.get(f"/productions/{pid}")).status_code == 200
        assert (await client.get("/productions/999999")).status_code == 404

    async def test_batch_detail(self, client):
        r = await client.post("/api/batches",
                              headers=await _headers(client),
                              json={"name": "T", "media_type": "image",
                                    "jobs": _image_jobs()})
        bid = r.json()["id"]
        assert (await client.get(f"/batches/{bid}")).status_code == 200
        assert (await client.get("/batches/999")).status_code == 404

    async def test_providers_settings_logs_pages(self, client):
        assert (await client.get("/providers")).status_code == 200
        assert (await client.get("/settings")).status_code == 200
        assert (await client.get("/logs")).status_code == 200

    async def test_static_css(self, client):
        r = await client.get("/static/css/style.css")
        assert r.status_code == 200


class TestExampleCsv:
    async def test_image_example(self, client):
        r = await client.get("/api/examples/image.csv")
        assert r.status_code == 200
        assert "prompt" in r.text

    async def test_unknown_example(self, client):
        assert (await client.get("/api/examples/bogus.csv")).status_code == 404


class TestPhase2StyleAndPacing:
    async def test_check_script_snappy_splits_more_shots(self, client):
        script = (
            "First beat wakes up the sleeping kingdom quickly. "
            "Second beat reveals the hidden sword inside the stone vault."
        )
        r_default = await client.post(
            "/api/productions/check-script",
            headers=await _headers(client),
            json={"script": script},
        )
        r_snappy = await client.post(
            "/api/productions/check-script",
            headers=await _headers(client),
            json={"script": script, "snappy": True},
        )
        assert r_default.status_code == 200
        assert r_snappy.status_code == 200
        assert r_default.json()["shot_count"] == 1
        assert r_snappy.json()["shot_count"] == 2

    async def test_auto_production_persists_style_framing_and_captions(self, client, monkeypatch):
        import json as _json

        import httpx
        from app.google_ai import GoogleAIClient
        from app.routes import api as api_routes

        plan = {
            "title": "Sky Tower",
            "brief": "High-stakes anime recap",
            "script": "He drew the blade. Lightning tore the clouds apart.",
            "scenes": [
                {
                    "title": "Blade Drawn",
                    "narration": "He drew the blade.",
                    "visual_prompt": "Anime swordsman raising a glowing sword under red storm clouds",
                    "negative_prompt": "blurry, watermark",
                    "duration_seconds": 2.5,
                    "transition": "cut",
                    "character_reference_ids": [],
                },
                {
                    "title": "Storm Strike",
                    "narration": "Lightning tore the clouds apart.",
                    "visual_prompt": "Wide low-angle anime shot of crimson lightning splitting dark clouds",
                    "negative_prompt": "blurry, watermark",
                    "duration_seconds": 2.5,
                    "transition": "cut",
                    "character_reference_ids": [],
                },
            ],
        }

        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "candidates": [{"content": {"parts": [{"text": _json.dumps(plan)}]}}],
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
            google = GoogleAIClient("test-key", "planner", "tts", client=http_client)
            monkeypatch.setattr(api_routes.app_state, "google_ai", google)
            created = await client.post(
                "/api/productions/auto",
                headers=await _headers(client),
                json={
                    "idea": "An exiled knight climbs the sky tower",
                    "visuals_mode": "stills",
                    "style_preset": "anime_story",
                    "framing_mode": "framed_card",
                    "snappy_pacing": True,
                    "captions_enabled": False,
                    "duration_seconds": 30,
                    "auto_start": False,
                },
            )
            assert created.status_code == 201
            body = created.json()
            assert body["style_preset"] == "anime_story"
            assert body["framing_mode"] == "framed_card"
            assert body["captions_enabled"] is False

            fetched = await client.get(f"/api/productions/{body['id']}")
            assert fetched.status_code == 200
            detail = fetched.json()
            assert detail["style_preset"] == "anime_story"
            assert detail["framing_mode"] == "framed_card"
            assert detail["captions_enabled"] is False


class TestBackupProvidersApi:
    async def test_providers_include_cloudflare_pollinations_and_nvidia(self, client, monkeypatch):
        from app.providers.registry import build_providers

        monkeypatch.setattr(
            app_state,
            "providers",
            build_providers(
                app_state.settings, app_state.client, app_state.rate_limiter,
                app_state.db, app_state.reference_storage,
            ),
        )
        r = await client.get("/api/providers")
        assert r.status_code == 200
        providers = {p["name"]: p for p in r.json()["providers"]}
        for expected in (
            "cloudflare_image",
            "pollinations_image",
            "nvidia_image",
        ):
            assert expected in providers
            assert providers[expected]["enabled"] is True
            assert providers[expected]["pricing"][0]["pricing_status"] == "free"
        assert providers["pollinations_video"]["pricing"][0]["pricing_status"] == "paid"

    async def test_settings_secret_status_includes_backup_providers(self, client, monkeypatch):
        monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "cf-acc-123456")
        monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "cf-tok-123456")
        monkeypatch.setenv("POLLINATIONS_API_KEY", "sk_poll_123456")
        monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-123456")
        r = await client.get("/api/settings")
        assert r.status_code == 200
        secrets = r.json()["secret_status"]
        assert secrets["CLOUDFLARE_ACCOUNT_ID"].startswith("Configured:")
        assert secrets["CLOUDFLARE_API_TOKEN"].startswith("Configured:")
        assert secrets["POLLINATIONS_API_KEY"].startswith("Configured:")
        assert secrets["NVIDIA_API_KEY"].startswith("Configured:")

    async def test_auto_images_selects_cloudflare_and_chains_fallbacks(self, client, monkeypatch):
        from app.providers.registry import build_providers

        monkeypatch.setenv("AGNES_API_KEY", "agnes-1")
        monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "cf-acc-1")
        monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "cf-tok-1")
        monkeypatch.setenv("POLLINATIONS_API_KEY", "sk_poll_1")
        monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-1")
        monkeypatch.setattr(
            app_state,
            "providers",
            build_providers(
                app_state.settings, app_state.client, app_state.rate_limiter,
                app_state.db, app_state.reference_storage,
            ),
        )

        r = await client.post(
            "/api/images/auto",
            headers=await _headers(client),
            json={
                "prompt": "Minimalist red mountain at dawn",
                "count": 1,
                "provider": "cloudflare_image",
            },
        )
        assert r.status_code == 201
        body = r.json()
        assert body["provider"] == "cloudflare_image"
        jobs = app_state.db.list_jobs(body["id"], limit=5)
        assert jobs[0]["provider"] == "cloudflare_image"
        assert jobs[0]["model"] == "@cf/black-forest-labs/flux-1-schnell"
        assert jobs[0]["fallback_provider"] == "agnes_image"
        req = json.loads(jobs[0]["requested_settings"])
        assert req["_fallback_chain"] == ["pollinations_image", "nvidia_image", "ai_horde"]

    async def test_auto_production_persists_media_provider(self, client, monkeypatch):
        import json as _json

        import httpx
        from app.google_ai import GoogleAIClient
        from app.routes import api as api_routes

        plan = {
            "title": "Backup Motion",
            "brief": "Motion clip test",
            "script": "A wave breaks on silver sand.",
            "scenes": [
                {
                    "title": "Wave",
                    "narration": "A wave breaks on silver sand.",
                    "visual_prompt": "Ocean wave crashing on silver beach at sunrise",
                    "negative_prompt": "blurry",
                    "duration_seconds": 5,
                    "transition": "cut",
                    "character_reference_ids": [],
                },
            ],
        }

        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "candidates": [{"content": {"parts": [{"text": _json.dumps(plan)}]}}],
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
            google = GoogleAIClient("test-key", "planner", "tts", client=http_client)
            monkeypatch.setattr(api_routes.app_state, "google_ai", google)
            created = await client.post(
                "/api/productions/auto",
                headers=await _headers(client),
                json={
                    "idea": "Waves crashing on shore",
                    "visuals_mode": "motion",
                    "media_provider": "pollinations_video",
                    "duration_seconds": 15,
                    "auto_start": False,
                },
            )
            assert created.status_code == 201
            assert created.json()["media_provider"] == "pollinations_video"
            detail = await client.get(f"/api/productions/{created.json()['id']}")
            assert detail.status_code == 200
            assert detail.json()["media_provider"] == "pollinations_video"
