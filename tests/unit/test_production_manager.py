"""End-to-end tests for durable narration and assembly tasks."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.production_manager import ProductionManager


class FakeMedia:
    def __init__(self, expected_duration: float = 3.0) -> None:
        self.music_mixed = False
        self.expected_duration = expected_duration

    async def synthesize_narration(self, text: str, destination: Path) -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"RIFF-fake-voice:" + text.encode())
        return destination

    async def prepare_scene(
        self, video: Path, narration: Path | None, destination: Path,
        duration: float, width: int, height: int, fps: int,
        *, narration_lead_in: float = 0,
    ) -> Path:
        assert video.is_file()
        assert narration is None or narration.is_file()
        assert duration > 0 and width > 0 and height > 0 and fps > 0
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"prepared")
        return destination

    async def concatenate(
        self, scene_files: list[Path], destination: Path,
        durations: list[float] | None = None,
        transitions: list[str] | None = None,
    ) -> Path:
        assert scene_files and all(path.is_file() for path in scene_files)
        assert durations == [self.expected_duration, self.expected_duration]
        assert transitions == ["cut", "cut"]
        destination.write_bytes(b"fake-final-mp4")
        return destination

    async def probe(self, media: Path) -> dict:
        assert media.is_file()
        return {"streams": [{"codec_type": "video"}, {"codec_type": "audio"}]}

    async def mix_music(
        self, video: Path, music: Path, destination: Path, volume: float = 0.14,
    ) -> Path:
        assert video.is_file() and music.is_file()
        assert volume == 0.12
        self.music_mixed = True
        destination.write_bytes(b"fake-final-with-music")
        return destination


def _scene(title: str, prompt: str, narration: str) -> dict:
    return {
        "title": title,
        "visual_prompt": prompt,
        "narration": narration,
        "duration_seconds": 3,
        "transition": "cut",
    }


@pytest.mark.parametrize("pace_to_narration", [False, True])
async def test_durable_pipeline_completes_after_restart_safe_claims(
    db, runtime, settings, monkeypatch, pace_to_narration,
):
    pid = db.create_production(
        "Film", "Brief", "16:9", "720p", 24, "en", None, 6, "Script",
        [_scene("One", "Sunrise", "First line"), _scene("Two", "Studio", "Second line")],
        visuals_mode="stills" if pace_to_narration else "motion", pace_to_narration=pace_to_narration,
    )
    db.approve_production_script(pid)
    bid = db.create_batch("Scenes", "video", None)
    jobs = [
        {
            "job_index": index, "type": "text_to_video", "prompt": prompt,
            "provider": "agnes_video", "requested_settings": {},
        }
        for index, prompt in enumerate(("Sunrise", "Studio"))
    ]
    db.create_jobs(bid, jobs)
    job_rows = db.list_jobs(bid)
    db.start_production_generation(pid, bid, [row["id"] for row in job_rows])
    for index, job in enumerate(job_rows):
        extension = "png" if pace_to_narration else "mp4"
        relative = Path(str(bid)) / f"scene_{index}.{extension}"
        generated = settings.output_dir_path() / relative
        generated.parent.mkdir(parents=True, exist_ok=True)
        generated.write_bytes(b"fake-generated-video")
        db.finalize_job(job["id"], str(relative), {}, None, "fake")
    db.sync_production_generation(pid)
    assert db.get_production(pid)["status"] == "ready_to_assemble"
    music = settings.production_output_dir_path() / str(pid) / "assets" / "music.mp3"
    music.parent.mkdir(parents=True, exist_ok=True)
    music.write_bytes(b"ID3-fake-music")
    db.set_production_background_music(
        pid, str(music.relative_to(settings.production_output_dir_path())), 0.12,
    )
    tasks = db.enqueue_production_pipeline(pid)
    assert [task["task_type"] for task in tasks] == ["narrate", "narrate", "assemble"]

    monkeypatch.setattr("app.production_manager.narration_duration", lambda _: 1.0)
    fake_media = FakeMedia(28 / 24 if pace_to_narration else 3.0)
    manager = ProductionManager(
        db, runtime, fake_media, settings.production_output_dir_path(),
    )
    for _ in range(2):
        task = db.claim_production_task("test-worker", "2999-01-01T00:00:00+00:00")
        assert task is not None
        await manager._process_task(task)

    for _ in range(2):
        task = db.claim_production_task("test-worker", "2999-01-01T00:00:00+00:00")
        assert task["task_type"] == "assemble"
        db.fail_production_task(task["id"], "Narration did not fit")
    assert db.sync_production_generation(pid)["status"] == "needs_attention"
    assert db.sync_production_generation(pid)["error_message"] == "Narration did not fit"
    tasks = db.enqueue_production_pipeline(pid, retry_failed=True)
    assert [task["status"] for task in tasks] == ["completed", "completed", "pending"]
    task = db.claim_production_task("test-worker", "2999-01-01T00:00:00+00:00")
    assert task["task_type"] == "assemble"
    await manager._process_task(task)

    production = db.get_production(pid)
    assert production["status"] == "completed"
    assert production["final_output_path"].endswith("final.mp4")
    final = settings.production_output_dir_path() / production["final_output_path"]
    assert final.is_file()
    assert fake_media.music_mixed is True
    assert (final.parent / "subtitles.srt").is_file()
    assert all(task["status"] == "completed" for task in db.production_tasks(pid))


async def test_motion_cut_extends_duration_for_longer_narration(
    db, runtime, settings, monkeypatch,
):
    pid = db.create_production(
        "Motion", "Brief", "16:9", "720p", 24, "en", None, 4, "Script",
        [_scene("One", "City street", "A slightly longer line than planned")],
        visuals_mode="motion", pace_to_narration=False,
    )
    db.approve_production_script(pid)
    bid = db.create_batch("Motion", "video", None)
    db.create_jobs(bid, [{
        "job_index": 0, "type": "text_to_video", "prompt": "City street",
        "provider": "agnes_video", "requested_settings": {},
    }])
    job = db.list_jobs(bid)[0]
    db.start_production_generation(pid, bid, [job["id"]])
    rel = Path(str(bid)) / "clip.mp4"
    (settings.output_dir_path() / rel).parent.mkdir(parents=True, exist_ok=True)
    (settings.output_dir_path() / rel).write_bytes(b"mp4")
    db.finalize_job(job["id"], str(rel), {}, None, "fake")
    tasks = db.enqueue_production_pipeline(pid)
    narrate_task = tasks[0]
    db.complete_production_task(narrate_task["id"], None)
    audio = settings.production_output_dir_path() / str(pid) / "audio" / "scene_0000.wav"
    audio.parent.mkdir(parents=True, exist_ok=True)
    audio.write_bytes(b"wav")
    scene = db.production_scenes(pid)[0]
    db.set_scene_narration_audio(scene["id"], str(audio.relative_to(settings.production_output_dir_path())))

    seen_durations = []

    class RecordingFakeMedia(FakeMedia):
        async def prepare_scene(self, video, narration, destination, duration, width, height, fps, *, narration_lead_in=0):
            seen_durations.append(duration)
            return await super().prepare_scene(
                video, narration, destination, duration, width, height, fps, narration_lead_in=narration_lead_in,
            )

        async def concatenate(self, scene_files, destination, durations=None, transitions=None):
            destination.write_bytes(b"final")
            return destination

    monkeypatch.setattr("app.production_manager.narration_duration", lambda _: 6.2)
    manager = ProductionManager(db, runtime, RecordingFakeMedia(), settings.production_output_dir_path())
    assemble_task = db.claim_production_task("w", "2999-01-01T00:00:00+00:00")
    await manager._process_task(assemble_task)
    assert seen_durations and seen_durations[0] > 6.2
    assert db.get_production(pid)["status"] == "completed"


async def test_transient_production_task_failure_sets_backoff_lease(db, runtime, settings):
    pid = db.create_production(
        "Retry", "Brief", "16:9", "720p", 24, "en", None, 4, "Script",
        [_scene("One", "City", "Narration line")],
        visuals_mode="stills",
    )
    db.approve_production_script(pid)
    bid = db.create_batch("Retry", "image", None)
    db.create_jobs(bid, [{"job_index": 0, "type": "text_to_image", "prompt": "City", "provider": "agnes_image", "requested_settings": {}}])
    job = db.list_jobs(bid)[0]
    db.start_production_generation(pid, bid, [job["id"]])
    rel = Path(str(bid)) / "img.png"
    (settings.output_dir_path() / rel).parent.mkdir(parents=True, exist_ok=True)
    (settings.output_dir_path() / rel).write_bytes(b"png")
    db.finalize_job(job["id"], str(rel), {}, None, "fake")
    db.enqueue_production_pipeline(pid)

    class FailingMedia(FakeMedia):
        async def synthesize_narration(self, text, destination):
            raise RuntimeError("Google AI quota is temporarily exhausted (429)")

    manager = ProductionManager(db, runtime, FailingMedia(), settings.production_output_dir_path())
    task = db.claim_production_task("w", "2999-01-01T00:00:00+00:00")
    await manager._process_task(task)
    updated = next(t for t in db.production_tasks(pid) if t["id"] == task["id"])
    assert updated["status"] == "pending"
    assert updated["lease_until"] is not None
    # Immediately claiming again respects lease_until backoff and returns None.
    assert db.claim_production_task("w", "2999-01-01T00:00:00+00:00") is None
