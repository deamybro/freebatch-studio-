"""SQLite persistence layer.

Schema is created and migrated automatically at startup. All writes happen
inside short-lived connections in WAL mode. Timestamps are ISO-8601 UTC
strings.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    media_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    total_jobs INTEGER NOT NULL DEFAULT 0,
    completed_jobs INTEGER NOT NULL DEFAULT 0,
    failed_jobs INTEGER NOT NULL DEFAULT 0,
    pricing_acknowledged INTEGER NOT NULL DEFAULT 0,
    fallback_provider TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
    job_index INTEGER NOT NULL,
    type TEXT NOT NULL,
    prompt TEXT NOT NULL,
    negative_prompt TEXT,
    provider TEXT NOT NULL,
    model TEXT,
    fallback_provider TEXT,
    requested_settings TEXT,
    actual_settings TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    remote_task_id TEXT,
    remote_video_id TEXT,
    remote_output_url TEXT,
    local_output_path TEXT,
    error_type TEXT,
    error_message TEXT,
    retry_at TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    completed_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_batch ON jobs(batch_id);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_batch_index ON jobs(batch_id, job_index);

CREATE TABLE IF NOT EXISTS provider_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER,
    timestamp TEXT NOT NULL,
    provider TEXT NOT NULL,
    event_type TEXT NOT NULL,
    metadata TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_job ON provider_events(job_id);
CREATE INDEX IF NOT EXISTS idx_events_ts ON provider_events(timestamp);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS provider_metadata (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    pricing_status TEXT NOT NULL DEFAULT 'free',
    last_verified TEXT,
    doc_label TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    expected_price TEXT,
    notes TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_provider_model ON provider_metadata(provider, model);
"""

_MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: (
        "ALTER TABLE jobs ADD COLUMN poll_lease_owner TEXT",
        "ALTER TABLE jobs ADD COLUMN poll_lease_until TEXT",
        """CREATE TABLE idempotency_keys (
            key TEXT NOT NULL,
            scope TEXT NOT NULL,
            request_hash TEXT NOT NULL,
            resource_type TEXT,
            resource_id INTEGER,
            response_json TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (key, scope)
        )""",
        "CREATE INDEX idx_idempotency_updated ON idempotency_keys(updated_at)",
    ),
    2: (
        """CREATE TABLE productions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            brief TEXT,
            status TEXT NOT NULL DEFAULT 'draft',
            aspect_ratio TEXT NOT NULL DEFAULT '16:9',
            resolution TEXT NOT NULL DEFAULT '1080p',
            fps INTEGER NOT NULL DEFAULT 24,
            language TEXT NOT NULL DEFAULT 'en',
            voice TEXT,
            target_duration_seconds REAL,
            generation_batch_id INTEGER REFERENCES batches(id),
            final_output_path TEXT,
            error_message TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""",
        "CREATE INDEX idx_productions_status ON productions(status)",
        """CREATE TABLE production_scripts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            production_id INTEGER NOT NULL REFERENCES productions(id) ON DELETE CASCADE,
            version INTEGER NOT NULL,
            content TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft',
            notes TEXT,
            created_at TEXT NOT NULL,
            approved_at TEXT,
            UNIQUE(production_id, version)
        )""",
        """CREATE TABLE production_scenes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            production_id INTEGER NOT NULL REFERENCES productions(id) ON DELETE CASCADE,
            scene_index INTEGER NOT NULL,
            title TEXT,
            narration TEXT,
            visual_prompt TEXT NOT NULL,
            negative_prompt TEXT,
            duration_seconds REAL NOT NULL,
            transition TEXT NOT NULL DEFAULT 'cut',
            status TEXT NOT NULL DEFAULT 'draft',
            generation_job_id INTEGER REFERENCES jobs(id),
            visual_asset_path TEXT,
            narration_audio_path TEXT,
            error_message TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(production_id, scene_index)
        )""",
        "CREATE INDEX idx_production_scenes_project ON production_scenes(production_id)",
        """CREATE TABLE production_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            production_id INTEGER NOT NULL REFERENCES productions(id) ON DELETE CASCADE,
            timestamp TEXT NOT NULL,
            event_type TEXT NOT NULL,
            metadata TEXT
        )""",
        "CREATE INDEX idx_production_events_project ON production_events(production_id, id)",
    ),
    3: (
        """CREATE TABLE production_tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            production_id INTEGER NOT NULL REFERENCES productions(id) ON DELETE CASCADE,
            scene_id INTEGER REFERENCES production_scenes(id) ON DELETE CASCADE,
            task_key TEXT NOT NULL,
            task_type TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 2,
            lease_owner TEXT,
            lease_until TEXT,
            output_path TEXT,
            error_message TEXT,
            created_at TEXT NOT NULL,
            started_at TEXT,
            completed_at TEXT,
            updated_at TEXT NOT NULL,
            UNIQUE(production_id, task_key)
        )""",
        "CREATE INDEX idx_production_tasks_queue ON production_tasks(status, task_type)",
    ),
    4: (
        "ALTER TABLE productions ADD COLUMN background_music_path TEXT",
        "ALTER TABLE productions ADD COLUMN background_music_volume REAL NOT NULL DEFAULT 0.14",
    ),
    5: (
        """CREATE TABLE edit_projects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            source_name TEXT NOT NULL,
            source_path TEXT NOT NULL,
            source_size_bytes INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'ready',
            instructions TEXT,
            metadata_json TEXT,
            analysis_json TEXT,
            plan_json TEXT,
            output_path TEXT,
            error_message TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            approved_at TEXT
        )""",
        "CREATE INDEX idx_edit_projects_status ON edit_projects(status, updated_at)",
    ),
    6: (
        "ALTER TABLE productions ADD COLUMN auto_run INTEGER NOT NULL DEFAULT 0",
    ),
    7: (
        "ALTER TABLE productions ADD COLUMN visuals_mode TEXT NOT NULL DEFAULT 'motion'"
        " CHECK (visuals_mode IN ('stills', 'motion'))",
    ),
    8: (
        """CREATE TABLE character_references (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            appearance TEXT NOT NULL DEFAULT '',
            image BLOB NOT NULL
        )""",
        "ALTER TABLE production_scenes ADD COLUMN character_reference_ids TEXT NOT NULL DEFAULT '[]'",
    ),
    9: (
        """CREATE TABLE studio_series (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL COLLATE NOCASE UNIQUE,
            description TEXT NOT NULL DEFAULT '',
            character_ids TEXT NOT NULL DEFAULT '[]'
        )""",
        "ALTER TABLE productions ADD COLUMN series_id INTEGER REFERENCES studio_series(id)",
        "CREATE INDEX idx_productions_series ON productions(series_id)",
        "ALTER TABLE productions ADD COLUMN voice_direction TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE production_scenes ADD COLUMN voice_source_path TEXT",
    ),
    10: (
        "CREATE TABLE storage_cleanup (path TEXT PRIMARY KEY, root TEXT NOT NULL)",
    ),
    11: (
        "ALTER TABLE productions ADD COLUMN pace_to_narration INTEGER NOT NULL DEFAULT 0",
    ),
    12: (
        "ALTER TABLE productions ADD COLUMN style_preset TEXT NOT NULL DEFAULT 'auto'",
        "ALTER TABLE productions ADD COLUMN framing_mode TEXT NOT NULL DEFAULT 'auto'",
        "ALTER TABLE productions ADD COLUMN captions_enabled INTEGER NOT NULL DEFAULT 1",
    ),
    13: (
        "ALTER TABLE productions ADD COLUMN media_provider TEXT NOT NULL DEFAULT 'auto'",
    ),
    14: (
        "ALTER TABLE productions ADD COLUMN sfx_enabled INTEGER NOT NULL DEFAULT 1",
        "ALTER TABLE productions ADD COLUMN multi_voice_enabled INTEGER NOT NULL DEFAULT 1",
    ),
    15: (
        "ALTER TABLE productions ADD COLUMN caption_style TEXT NOT NULL DEFAULT 'cinematic'",
        "ALTER TABLE productions ADD COLUMN music_style TEXT NOT NULL DEFAULT 'auto'",
    ),
    16: (
        "ALTER TABLE productions ADD COLUMN render_engine TEXT NOT NULL DEFAULT 'media'",
        "ALTER TABLE productions ADD COLUMN explainer_spec TEXT",
    ),
    17: (
        "ALTER TABLE productions ADD COLUMN fact_check_json TEXT",
    ),
}


def utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def iso_to_epoch(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso).timestamp()
    except ValueError:
        return None


class Database:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(_SCHEMA)
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS schema_migrations ("
                    "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
                )
                applied = {
                    int(row[0])
                    for row in conn.execute("SELECT version FROM schema_migrations")
                }
                for version, statements in sorted(_MIGRATIONS.items()):
                    if version in applied:
                        continue
                    for statement in statements:
                        conn.execute(statement)
                    conn.execute(
                        "INSERT INTO schema_migrations(version, applied_at) VALUES(?,?)",
                        (version, utcnow()),
                    )
                conn.commit()
            finally:
                conn.close()

    def _run(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(sql, tuple(params))
                conn.commit()
                return cur
            finally:
                conn.close()

    def _run_many(self, sql: str, rows: list[tuple]) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executemany(sql, rows)
                conn.commit()
            finally:
                conn.close()

    def _query(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(sql, tuple(params))
                return [dict(r) for r in cur.fetchall()]
            finally:
                conn.close()

    def _query_one(self, sql: str, params: Iterable[Any] = ()) -> dict | None:
        rows = self._query(sql, params)
        return rows[0] if rows else None

    # -- settings -----------------------------------------------------
    def get_setting(self, key: str) -> str | None:
        row = self._query_one("SELECT value FROM settings WHERE key=?", (key,))
        return row["value"] if row else None

    def set_setting(self, key: str, value: str) -> None:
        self._run(
            "INSERT INTO settings(key, value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def all_settings(self) -> dict[str, str]:
        return {r["key"]: r["value"] for r in self._query("SELECT key, value FROM settings")}

    # -- idempotency --------------------------------------------------
    def reserve_idempotency(
        self, key: str, scope: str, request_hash: str,
    ) -> dict[str, Any]:
        """Reserve a request key or return its existing record atomically."""
        now = utcnow()
        with self._lock:
            conn = self._connect()
            try:
                inserted = conn.execute(
                    "INSERT OR IGNORE INTO idempotency_keys"
                    "(key, scope, request_hash, created_at, updated_at)"
                    " VALUES(?,?,?,?,?)",
                    (key, scope, request_hash, now, now),
                )
                row = conn.execute(
                    "SELECT * FROM idempotency_keys WHERE key=? AND scope=?",
                    (key, scope),
                ).fetchone()
                conn.commit()
                result = dict(row)
                result["reserved"] = inserted.rowcount == 1
                return result
            finally:
                conn.close()

    def complete_idempotency(
        self, key: str, scope: str, resource_type: str, resource_id: int,
        response: dict[str, Any],
    ) -> None:
        self._run(
            "UPDATE idempotency_keys SET resource_type=?, resource_id=?,"
            " response_json=?, updated_at=? WHERE key=? AND scope=?",
            (
                resource_type, resource_id,
                json.dumps(response, ensure_ascii=False, default=str),
                utcnow(), key, scope,
            ),
        )

    def release_idempotency(self, key: str, scope: str) -> None:
        self._run(
            "DELETE FROM idempotency_keys WHERE key=? AND scope=? AND resource_id IS NULL",
            (key, scope),
        )

    # -- AI-assisted video editor ------------------------------------
    def create_edit_project(
        self, title: str, source_name: str, source_path: str,
        source_size_bytes: int, instructions: str | None,
        metadata: dict[str, Any],
    ) -> int:
        now = utcnow()
        cur = self._run(
            "INSERT INTO edit_projects(title, source_name, source_path,"
            " source_size_bytes, status, instructions, metadata_json,"
            " created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                title, source_name, source_path, source_size_bytes, "ready",
                instructions, json.dumps(metadata, ensure_ascii=False, default=str),
                now, now,
            ),
        )
        return int(cur.lastrowid)

    def get_edit_project(self, project_id: int) -> dict | None:
        return self._query_one("SELECT * FROM edit_projects WHERE id=?", (project_id,))

    def list_edit_projects(self, limit: int = 50, offset: int = 0) -> list[dict]:
        return self._query(
            "SELECT * FROM edit_projects ORDER BY id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        )

    def count_edit_projects(self) -> int:
        row = self._query_one("SELECT COUNT(*) AS n FROM edit_projects")
        return int(row["n"]) if row else 0

    def save_edit_suggestion(
        self, project_id: int, analysis: dict[str, Any], plan: dict[str, Any],
    ) -> None:
        self._run(
            "UPDATE edit_projects SET status='review', analysis_json=?,"
            " plan_json=?, error_message=NULL, updated_at=? WHERE id=?",
            (
                json.dumps(analysis, ensure_ascii=False, default=str),
                json.dumps(plan, ensure_ascii=False, default=str),
                utcnow(), project_id,
            ),
        )

    def save_edit_plan(self, project_id: int, plan: dict[str, Any]) -> None:
        self._run(
            "UPDATE edit_projects SET status='review', plan_json=?,"
            " updated_at=? WHERE id=?",
            (json.dumps(plan, ensure_ascii=False, default=str), utcnow(), project_id),
        )

    def approve_edit_plan(self, project_id: int) -> None:
        now = utcnow()
        self._run(
            "UPDATE edit_projects SET status='approved', approved_at=?,"
            " updated_at=? WHERE id=?",
            (now, now, project_id),
        )

    # -- character references ----------------------------------------
    def create_character_reference(self, name: str, appearance: str, image: bytes) -> dict:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            names = conn.execute("SELECT name FROM character_references").fetchall()
            if len(names) >= 200:
                raise ValueError("the character library has reached its 200-reference limit")
            if any(row["name"].casefold() == name.casefold() for row in names):
                raise ValueError("a character with that name already exists")
            cursor = conn.execute(
                "INSERT INTO character_references(name, appearance, image) VALUES(?,?,?)",
                (name, appearance, image),
            )
            return {"id": cursor.lastrowid, "name": name, "appearance": appearance}

    def list_character_references(self) -> list[dict]:
        return self._query("SELECT id, name, appearance FROM character_references ORDER BY name")

    def character_reference(self, reference_id: int) -> dict | None:
        return self._query_one(
            "SELECT id, name, appearance, image FROM character_references WHERE id=?",
            (reference_id,),
        )

    # -- productions --------------------------------------------------
    def set_production_fact_check(self, production_id: int, fact_check_json: str | None) -> None:
        cur = self._run(
            "UPDATE productions SET fact_check_json=?, updated_at=? WHERE id=?",
            (fact_check_json, utcnow(), production_id),
        )
        if cur.rowcount == 0:
            raise ValueError("production not found")

    def create_production(
        self, title: str, brief: str | None, aspect_ratio: str,
        resolution: str, fps: int, language: str, voice: str | None,
        target_duration_seconds: float | None, script: str,
        scenes: list[dict[str, Any]], *, visuals_mode: str = "motion",
        series_id: int | None = None, pace_to_narration: bool = False,
        style_preset: str = "auto", framing_mode: str = "auto",
        captions_enabled: bool = True, media_provider: str = "auto",
        sfx_enabled: bool = True, multi_voice_enabled: bool = True,
        caption_style: str = "cinematic", music_style: str = "auto",
        render_engine: str = "media", explainer_spec: str | None = None,
    ) -> int:
        now = utcnow()
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "INSERT INTO productions(title, brief, status, aspect_ratio,"
                    " resolution, fps, language, voice, target_duration_seconds,"
                    " created_at, updated_at, visuals_mode, series_id, pace_to_narration,"
                    " style_preset, framing_mode, captions_enabled, media_provider,"
                    " sfx_enabled, multi_voice_enabled, caption_style, music_style,"
                    " render_engine, explainer_spec)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        title, brief, "draft", aspect_ratio, resolution, fps,
                        language, voice, target_duration_seconds, now, now, visuals_mode,
                        series_id, int(pace_to_narration), style_preset, framing_mode,
                        int(captions_enabled), media_provider,
                        int(sfx_enabled), int(multi_voice_enabled),
                        caption_style, music_style, render_engine, explainer_spec,
                    ),
                )
                production_id = int(cur.lastrowid)
                conn.execute(
                    "INSERT INTO production_scripts(production_id, version, content,"
                    " status, created_at) VALUES(?,?,?,?,?)",
                    (production_id, 1, script, "draft", now),
                )
                conn.executemany(
                    "INSERT INTO production_scenes(production_id, scene_index, title,"
                    " narration, visual_prompt, negative_prompt, duration_seconds,"
                    " transition, status, created_at, updated_at, character_reference_ids)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    [
                        (
                            production_id, index, scene.get("title"),
                            scene.get("narration"), scene["visual_prompt"],
                            scene.get("negative_prompt"), scene["duration_seconds"],
                            scene.get("transition", "cut"), "draft", now, now,
                            json.dumps(scene.get("character_reference_ids", [])),
                        )
                        for index, scene in enumerate(scenes)
                    ],
                )
                conn.execute(
                    "INSERT INTO production_events(production_id, timestamp, event_type,"
                    " metadata) VALUES(?,?,?,?)",
                    (production_id, now, "created", json.dumps({"scenes": len(scenes)})),
                )
                conn.commit()
                return production_id
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def get_production(self, production_id: int) -> dict | None:
        return self._query_one("SELECT * FROM productions WHERE id=?", (production_id,))

    def list_productions(
        self, limit: int = 100, offset: int = 0, *, series_id: int | None = None,
    ) -> list[dict]:
        series_filter = " WHERE p.series_id=?" if series_id is not None else ""
        return self._query(
            "SELECT p.*, COUNT(s.id) AS scene_count,"
            " COALESCE(SUM(s.duration_seconds), 0) AS planned_duration_seconds"
            " FROM productions p LEFT JOIN production_scenes s ON s.production_id=p.id"
            + series_filter + " GROUP BY p.id ORDER BY p.id DESC LIMIT ? OFFSET ?",
            (series_id, limit, offset) if series_id is not None else (limit, offset),
        )

    def list_series(self) -> list[dict]:
        return self._query(
            "SELECT s.id, s.name, s.description, COUNT(p.id) AS episode_count"
            " FROM studio_series s LEFT JOIN productions p ON p.series_id=s.id"
            " GROUP BY s.id ORDER BY s.name",
        )

    def get_series(self, series_id: int) -> dict | None:
        series = self._query_one("SELECT * FROM studio_series WHERE id=?", (series_id,))
        if series:
            series["character_ids"] = json.loads(series["character_ids"])
        return series

    def create_series(self, name: str, description: str) -> int:
        try:
            return self._run(
                "INSERT INTO studio_series(name, description) VALUES(?,?)", (name, description),
            ).lastrowid
        except sqlite3.IntegrityError as exc:
            raise ValueError("A series with that name already exists.") from exc

    def set_series_cast(self, series_id: int, ids: list[int]) -> None:
        self._run(
            "UPDATE studio_series SET character_ids=? WHERE id=?", (json.dumps(ids), series_id),
        )

    def set_production_series(self, production_id: int, series_id: int | None) -> None:
        self._run(
            "UPDATE productions SET series_id=?, updated_at=? WHERE id=?",
            (series_id, utcnow(), production_id),
        )

    def set_voice_direction(self, production_id: int, direction: str, *, voice: str | None = None) -> bool:
        return bool(self._run(
            "UPDATE productions SET voice_direction=?,"
            " voice=CASE WHEN ? IS NULL THEN voice ELSE NULLIF(?, '') END, updated_at=? WHERE id=?"
            " AND status IN ('draft','generating','ready_to_assemble')",
            (direction, voice, voice, utcnow(), production_id),
        ).rowcount)

    def set_recorded_voice(
        self, production_id: int, scene_id: int, source: str, cleaned: str,
    ) -> bool:
        return bool(self._run(
            "UPDATE production_scenes SET voice_source_path=?, narration_audio_path=?, updated_at=?"
            " WHERE id=? AND production_id=? AND EXISTS (SELECT 1 FROM productions"
            " WHERE id=? AND status IN ('draft','generating','ready_to_assemble'))",
            (source, cleaned, utcnow(), scene_id, production_id, production_id),
        ).rowcount)

    def count_productions(self) -> int:
        row = self._query_one("SELECT COUNT(*) AS n FROM productions")
        return int(row["n"]) if row else 0

    def production_scenes(self, production_id: int) -> list[dict]:
        scenes = self._query(
            "SELECT s.*, j.provider AS generation_provider, j.error_type AS generation_error_type,"
            " j.attempts AS generation_attempts FROM production_scenes s"
            " LEFT JOIN jobs j ON j.id=s.generation_job_id"
            " WHERE s.production_id=? ORDER BY s.scene_index",
            (production_id,),
        )
        for scene in scenes:
            scene["character_reference_ids"] = json.loads(scene["character_reference_ids"])
        return scenes

    def production_script(self, production_id: int) -> dict | None:
        return self._query_one(
            "SELECT * FROM production_scripts WHERE production_id=?"
            " ORDER BY version DESC LIMIT 1",
            (production_id,),
        )

    def production_events(self, production_id: int, limit: int = 100) -> list[dict]:
        return self._query(
            "SELECT * FROM production_events WHERE production_id=?"
            " ORDER BY id DESC LIMIT ?",
            (production_id, limit),
        )

    def set_production_auto_run(self, production_id: int, enabled: bool = True) -> None:
        now = utcnow()
        self._run(
            "UPDATE productions SET auto_run=?, updated_at=? WHERE id=?",
            (1 if enabled else 0, now, production_id),
        )
        self._run(
            "INSERT INTO production_events(production_id, timestamp, event_type, metadata)"
            " VALUES(?,?,?,?)",
            (
                production_id, now, "automation_enabled" if enabled else "automation_disabled",
                json.dumps({"auto_run": enabled}),
            ),
        )

    def automatic_productions(self) -> list[dict]:
        return self._query(
            "SELECT * FROM productions WHERE auto_run=1"
            " AND status IN ('generating','ready_to_assemble') ORDER BY id",
        )

    def approve_production_script(self, production_id: int) -> None:
        now = utcnow()
        with self._lock:
            conn = self._connect()
            try:
                production = conn.execute(
                    "SELECT status FROM productions WHERE id=?", (production_id,),
                ).fetchone()
                if not production:
                    raise ValueError("production not found")
                if production["status"] != "draft":
                    raise ValueError("only draft productions can approve a script")
                conn.execute(
                    "UPDATE production_scripts SET status='approved', approved_at=?"
                    " WHERE id=(SELECT id FROM production_scripts WHERE production_id=?"
                    " ORDER BY version DESC LIMIT 1)",
                    (now, production_id),
                )
                conn.execute(
                    "INSERT INTO production_events(production_id, timestamp, event_type,"
                    " metadata) VALUES(?,?,?,?)",
                    (production_id, now, "script_approved", "{}"),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def start_production_generation(
        self, production_id: int, batch_id: int, job_ids: list[int],
    ) -> None:
        now = utcnow()
        with self._lock:
            conn = self._connect()
            try:
                scenes = conn.execute(
                    "SELECT id FROM production_scenes WHERE production_id=?"
                    " ORDER BY scene_index",
                    (production_id,),
                ).fetchall()
                if len(scenes) != len(job_ids):
                    raise ValueError("scene/job count mismatch")
                conn.execute(
                    "UPDATE productions SET status='generating', generation_batch_id=?,"
                    " error_message=NULL, updated_at=? WHERE id=? AND status='draft'",
                    (batch_id, now, production_id),
                )
                if conn.total_changes == 0:
                    raise ValueError("production is not in draft status")
                for scene, job_id in zip(scenes, job_ids, strict=True):
                    conn.execute(
                        "UPDATE production_scenes SET status='generating',"
                        " generation_job_id=?, updated_at=? WHERE id=?",
                        (job_id, now, scene["id"]),
                    )
                conn.execute("UPDATE batches SET status='running' WHERE id=?", (batch_id,))
                conn.execute(
                    "INSERT INTO production_events(production_id, timestamp, event_type,"
                    " metadata) VALUES(?,?,?,?)",
                    (
                        production_id, now, "generation_started",
                        json.dumps({"batch_id": batch_id}),
                    ),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def replace_failed_scene_generation(
        self, production_id: int, batch_id: int,
        scene_ids: list[int], job_ids: list[int],
    ) -> None:
        """Route failed scenes to a new batch without duplicating completed work."""
        if not scene_ids or len(scene_ids) != len(job_ids):
            raise ValueError("scene/job count mismatch")
        now = utcnow()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                production = conn.execute(
                    "SELECT status FROM productions WHERE id=?", (production_id,),
                ).fetchone()
                if not production:
                    raise ValueError("production not found")
                if production["status"] != "needs_attention":
                    raise ValueError("production does not need a visual fallback")
                placeholders = ",".join("?" for _ in scene_ids)
                rows = conn.execute(
                    f"SELECT s.id, j.status FROM production_scenes s"
                    f" JOIN jobs j ON j.id=s.generation_job_id WHERE s.production_id=?"
                    f" AND s.id IN ({placeholders}) ORDER BY s.scene_index",
                    (production_id, *scene_ids),
                ).fetchall()
                if len(rows) != len(scene_ids) or any(row["status"] != "failed" for row in rows):
                    raise ValueError("the failed scene jobs changed before fallback could start")
                conn.execute(
                    "UPDATE productions SET status='generating', generation_batch_id=?,"
                    " error_message=NULL, auto_run=1, updated_at=? WHERE id=?",
                    (batch_id, now, production_id),
                )
                for scene_id, job_id in zip(scene_ids, job_ids, strict=True):
                    conn.execute(
                        "UPDATE production_scenes SET status='generating',"
                        " generation_job_id=?, visual_asset_path=NULL, error_message=NULL, updated_at=?"
                        " WHERE id=? AND production_id=?",
                        (job_id, now, scene_id, production_id),
                    )
                conn.execute("UPDATE batches SET status='running' WHERE id=?", (batch_id,))
                conn.execute(
                    "INSERT INTO production_events(production_id, timestamp, event_type,"
                    " metadata) VALUES(?,?,?,?)",
                    (
                        production_id, now, "image_fallback_started",
                        json.dumps({"batch_id": batch_id, "scenes": len(scene_ids)}),
                    ),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def mark_production_ready_to_assemble(self, production_id: int) -> None:
        """Mark procedural-engine scenes completed so narration/assembly start immediately."""
        now = utcnow()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute("SELECT id FROM productions WHERE id=?", (production_id,)).fetchone()
                if not row:
                    raise ValueError("production not found")
                conn.execute(
                    "UPDATE production_scenes SET status='completed', updated_at=? WHERE production_id=?",
                    (now, production_id),
                )
                conn.execute(
                    "UPDATE productions SET status='ready_to_assemble', error_message=NULL,"
                    " updated_at=? WHERE id=?",
                    (now, production_id),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def sync_production_generation(self, production_id: int) -> dict | None:
        production = self.get_production(production_id)
        if not production or not production.get("generation_batch_id"):
            return production
        if production.get("final_output_path"):
            assembly = self._query_one(
                "SELECT status FROM production_tasks WHERE production_id=?"
                " AND task_type='assemble' ORDER BY id DESC LIMIT 1",
                (production_id,),
            )
            if assembly and assembly["status"] == "completed":
                if production["status"] != "completed":
                    self._run(
                        "UPDATE productions SET status='completed', updated_at=? WHERE id=?",
                        (utcnow(), production_id),
                    )
                return self.get_production(production_id)
        now = utcnow()
        self._run(
            "UPDATE production_scenes SET"
            " status=COALESCE((SELECT status FROM jobs WHERE jobs.id=generation_job_id), status),"
            " visual_asset_path=COALESCE((SELECT local_output_path FROM jobs"
            " WHERE jobs.id=generation_job_id), visual_asset_path),"
            " error_message=(SELECT CASE WHEN jobs.status='failed' THEN jobs.error_message END"
            " FROM jobs WHERE jobs.id=generation_job_id), updated_at=?"
            " WHERE production_id=? AND generation_job_id IS NOT NULL",
            (now, production_id),
        )
        counts = self._query_one(
            "SELECT COUNT(*) AS total,"
            " SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) AS done,"
            " SUM(CASE WHEN status IN ('failed','cancelled') THEN 1 ELSE 0 END) AS failed"
            " FROM production_scenes WHERE production_id=?",
            (production_id,),
        )
        total = int(counts["total"] or 0)
        done = int(counts["done"] or 0)
        failed = int(counts["failed"] or 0)
        if total and done == total:
            failed_task = self._query_one(
                "SELECT error_message FROM production_tasks"
                " WHERE production_id=? AND status='failed' ORDER BY id LIMIT 1",
                (production_id,),
            )
            if failed_task:
                self._run(
                    "UPDATE productions SET status='needs_attention', error_message=?, updated_at=?"
                    " WHERE id=? AND status!='completed' AND status!='needs_attention'",
                    (failed_task["error_message"], now, production_id),
                )
                return self.get_production(production_id)
            self._run(
                "UPDATE productions SET status='ready_to_assemble', error_message=NULL, updated_at=?"
                " WHERE id=? AND status IN ('generating','needs_attention')",
                (now, production_id),
            )
        elif failed:
            self._run(
                "UPDATE productions SET status='needs_attention', updated_at=?"
                " WHERE id=? AND status='generating'",
                (now, production_id),
            )
        elif total:
            self._run(
                "UPDATE productions SET status='generating', error_message=NULL, updated_at=?"
                " WHERE id=? AND status='needs_attention'",
                (now, production_id),
            )
        return self.get_production(production_id)

    def enqueue_production_pipeline(
        self, production_id: int, *, retry_failed: bool = False,
    ) -> list[dict]:
        production = self.sync_production_generation(production_id)
        if not production:
            raise ValueError("production not found")
        scenes = self.production_scenes(production_id)
        if not scenes or any(scene["status"] != "completed" for scene in scenes):
            raise ValueError("production scenes are not ready to assemble")
        now = utcnow()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                current = conn.execute(
                    "SELECT status FROM productions WHERE id=?", (production_id,),
                ).fetchone()["status"]
                if current in ("narrating", "assembling", "completed"):
                    return [dict(row) for row in conn.execute(
                        "SELECT * FROM production_tasks WHERE production_id=? ORDER BY id",
                        (production_id,),
                    )]
                if current == "needs_attention" and retry_failed:
                    changed = conn.execute(
                        "UPDATE production_tasks SET status='pending', attempts=0,"
                        " error_message=NULL, lease_owner=NULL, lease_until=NULL,"
                        " started_at=NULL, completed_at=NULL, updated_at=?"
                        " WHERE production_id=? AND status='failed'",
                        (now, production_id),
                    )
                    if not changed.rowcount:
                        raise ValueError("no failed production tasks to retry")
                elif current != "ready_to_assemble":
                    raise ValueError("production is not ready to assemble")
                narration_count = 0
                # Re-read locked voice assets so an upload completed during the preflight is reused.
                voice_scenes = conn.execute(
                    "SELECT id,narration,narration_audio_path FROM production_scenes WHERE production_id=?",
                    (production_id,),
                )
                for scene in voice_scenes:
                    if (scene["narration"] or "").strip() and not scene["narration_audio_path"]:
                        narration_count += 1
                        conn.execute(
                            "INSERT OR IGNORE INTO production_tasks"
                            "(production_id, scene_id, task_key, task_type, status,"
                            " max_attempts, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
                            (
                                production_id, scene["id"], f"narrate:{scene['id']}",
                                "narrate", "pending", 4, now, now,
                            ),
                        )
                conn.execute(
                    "INSERT OR IGNORE INTO production_tasks"
                    "(production_id, scene_id, task_key, task_type, status,"
                    " created_at, updated_at) VALUES(?,?,?,?,?,?,?)",
                    (production_id, None, "assemble", "assemble", "pending", now, now),
                )
                voice_pending = conn.execute(
                    "SELECT 1 FROM production_tasks WHERE production_id=?"
                    " AND task_type='narrate' AND status!='completed' LIMIT 1",
                    (production_id,),
                ).fetchone()
                status = "narrating" if voice_pending else "assembling"
                conn.execute(
                    "UPDATE productions SET status=?, error_message=NULL, updated_at=?"
                    " WHERE id=?",
                    (status, now, production_id),
                )
                conn.execute(
                    "INSERT INTO production_events(production_id, timestamp, event_type,"
                    " metadata) VALUES(?,?,?,?)",
                    (
                        production_id, now, "assembly_queued",
                        json.dumps({"narration_tasks": narration_count}),
                    ),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        return self.production_tasks(production_id)

    def production_tasks(self, production_id: int) -> list[dict]:
        return self._query(
            "SELECT * FROM production_tasks WHERE production_id=? ORDER BY id",
            (production_id,),
        )

    def set_production_background_music(
        self, production_id: int, relative_path: str, volume: float,
    ) -> None:
        now = utcnow()
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT status FROM productions WHERE id=?", (production_id,),
                ).fetchone()
                if not row:
                    raise ValueError("production not found")
                if row["status"] in ("narrating", "assembling", "completed"):
                    raise ValueError("background music is locked after assembly begins")
                conn.execute(
                    "UPDATE productions SET background_music_path=?,"
                    " background_music_volume=?, updated_at=? WHERE id=?",
                    (relative_path, volume, now, production_id),
                )
                conn.execute(
                    "INSERT INTO production_events(production_id, timestamp, event_type,"
                    " metadata) VALUES(?,?,?,?)",
                    (
                        production_id, now, "background_music_updated",
                        json.dumps({"volume": volume}),
                    ),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def claim_production_task(
        self, owner: str, lease_until: str, now_iso: str | None = None,
    ) -> dict | None:
        now_iso = now_iso or utcnow()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                row = conn.execute(
                    "SELECT t.* FROM production_tasks t"
                    " WHERE t.status='pending'"
                    " AND (t.lease_until IS NULL OR t.lease_until <= ?)"
                    " AND (t.task_type != 'assemble' OR NOT EXISTS ("
                    "   SELECT 1 FROM production_tasks d"
                    "   WHERE d.production_id=t.production_id"
                    "   AND d.task_type='narrate' AND d.status!='completed'"
                    " ))"
                    " ORDER BY CASE t.task_type WHEN 'narrate' THEN 0 ELSE 1 END, t.id"
                    " LIMIT 1",
                    (now_iso,),
                ).fetchone()
                if not row:
                    conn.commit()
                    return None
                changed = conn.execute(
                    "UPDATE production_tasks SET status='processing', attempts=attempts+1,"
                    " lease_owner=?, lease_until=?, started_at=COALESCE(started_at, ?),"
                    " updated_at=? WHERE id=? AND status='pending'",
                    (owner, lease_until, now_iso, now_iso, row["id"]),
                )
                if changed.rowcount != 1:
                    conn.rollback()
                    return None
                claimed = conn.execute(
                    "SELECT * FROM production_tasks WHERE id=?", (row["id"],),
                ).fetchone()
                conn.commit()
                return dict(claimed)
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def complete_production_task(self, task_id: int, output_path: str | None) -> None:
        self._run(
            "UPDATE production_tasks SET status='completed', output_path=?,"
            " error_message=NULL, lease_owner=NULL, lease_until=NULL, completed_at=?,"
            " updated_at=? WHERE id=?",
            (output_path, utcnow(), utcnow(), task_id),
        )

    def fail_production_task(
        self, task_id: int, error_message: str, *, retry_delay_seconds: float = 0.0,
    ) -> None:
        task = self._query_one("SELECT * FROM production_tasks WHERE id=?", (task_id,))
        if not task:
            return
        retry = int(task["attempts"]) < int(task["max_attempts"])
        status = "pending" if retry else "failed"
        now = utcnow()
        lease_until = None
        if retry and retry_delay_seconds > 0:
            from datetime import timedelta

            lease_until = (
                datetime.now(UTC) + timedelta(seconds=retry_delay_seconds)
            ).isoformat(timespec="seconds")
        self._run(
            "UPDATE production_tasks SET status=?, error_message=?, lease_owner=NULL,"
            " lease_until=?, updated_at=?, completed_at=? WHERE id=?",
            (
                status, error_message[:3000], lease_until, now,
                None if retry else now, task_id,
            ),
        )
        if not retry:
            self._run(
                "UPDATE productions SET status='needs_attention', error_message=?,"
                " updated_at=? WHERE id=?",
                (error_message[:3000], now, task["production_id"]),
            )

    def set_scene_narration_audio(self, scene_id: int, path: str) -> None:
        self._run(
            "UPDATE production_scenes SET narration_audio_path=?, updated_at=? WHERE id=?",
            (path, utcnow(), scene_id),
        )

    def set_production_assembling(self, production_id: int) -> None:
        self._run(
            "UPDATE productions SET status='assembling', updated_at=? WHERE id=?",
            (utcnow(), production_id),
        )

    def complete_production_render(self, production_id: int, path: str) -> None:
        now = utcnow()
        self._run(
            "UPDATE productions SET status='completed', final_output_path=?,"
            " error_message=NULL, updated_at=? WHERE id=?",
            (path, now, production_id),
        )
        self._run(
            "INSERT INTO production_events(production_id, timestamp, event_type, metadata)"
            " VALUES(?,?,?,?)",
            (production_id, now, "completed", json.dumps({"output_path": path})),
        )

    def reconcile_production_tasks(self) -> int:
        cur = self._run(
            "UPDATE production_tasks SET status='pending', lease_owner=NULL,"
            " lease_until=NULL, updated_at=? WHERE status='processing'",
            (utcnow(),),
        )
        return cur.rowcount

    # -- provider metadata --------------------------------------------
    def seed_provider_metadata(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            existing = self._query_one(
                "SELECT id FROM provider_metadata WHERE provider=? AND model=?",
                (row["provider"], row["model"]),
            )
            if existing:
                self._run(
                    "UPDATE provider_metadata SET pricing_status=?, doc_label=?, "
                    "enabled=?, expected_price=?, notes=? WHERE id=?",
                    (
                        row.get("pricing_status", "free"),
                        row.get("doc_label", ""),
                        1 if row.get("enabled", True) else 0,
                        row.get("expected_price", ""),
                        row.get("notes", ""),
                        existing["id"],
                    ),
                )
            else:
                self._run(
                    "INSERT INTO provider_metadata"
                    "(provider, model, pricing_status, last_verified, doc_label,"
                    " enabled, expected_price, notes) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        row["provider"],
                        row["model"],
                        row.get("pricing_status", "free"),
                        utcnow(),
                        row.get("doc_label", ""),
                        1 if row.get("enabled", True) else 0,
                        row.get("expected_price", ""),
                        row.get("notes", ""),
                    ),
                )

    def provider_metadata(self) -> list[sqlite3.Row]:
        return self._query("SELECT * FROM provider_metadata ORDER BY provider, model")

    def touch_provider_verified(self, provider: str, model: str) -> None:
        self._run(
            "UPDATE provider_metadata SET last_verified=? WHERE provider=? AND model=?",
            (utcnow(), provider, model),
        )

    # -- batches --------------------------------------------------------
    def create_batch(
        self,
        name: str,
        media_type: str,
        fallback_provider: str | None,
        pricing_acknowledged: bool = False,
        paused: bool = False,
    ) -> int:
        now = utcnow()
        cur = self._run(
            "INSERT INTO batches(name, media_type, status, total_jobs,"
            " completed_jobs, failed_jobs, pricing_acknowledged,"
            " fallback_provider, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                name,
                media_type,
                "paused" if paused else "running",
                0,
                0,
                0,
                1 if pricing_acknowledged else 0,
                fallback_provider,
                now,
                now,
            ),
        )
        return cur.lastrowid

    def get_batch(self, batch_id: int) -> sqlite3.Row | None:
        return self._query_one("SELECT * FROM batches WHERE id=?", (batch_id,))

    def list_batches(self, limit: int = 200, offset: int = 0) -> list[sqlite3.Row]:
        return self._query(
            "SELECT * FROM batches ORDER BY id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        )

    def count_batches(self) -> int:
        row = self._query_one("SELECT COUNT(*) AS n FROM batches")
        return int(row["n"]) if row else 0

    def update_batch_status(self, batch_id: int, status: str) -> None:
        self._run(
            "UPDATE batches SET status=?, updated_at=? WHERE id=?",
            (status, utcnow(), batch_id),
        )

    def set_batch_acknowledged(self, batch_id: int) -> None:
        self._run(
            "UPDATE batches SET pricing_acknowledged=1, updated_at=? WHERE id=?",
            (utcnow(), batch_id),
        )

    def refresh_batch_counts(self, batch_id: int) -> None:
        self._run(
            "UPDATE batches SET completed_jobs = "
            "(SELECT COUNT(*) FROM jobs WHERE batch_id=? AND status='completed'),"
            " failed_jobs = "
            "(SELECT COUNT(*) FROM jobs WHERE batch_id=? AND status='failed'),"
            " updated_at=? WHERE id=?",
            (batch_id, batch_id, utcnow(), batch_id),
        )

    def batch_counts(self, batch_id: int) -> tuple[int, int]:
        row = self._query_one(
            "SELECT "
            " (SELECT COUNT(*) FROM jobs WHERE batch_id=? AND status='completed') AS done,"
            " (SELECT COUNT(*) FROM jobs WHERE batch_id=? AND status='failed') AS failed",
            (batch_id, batch_id),
        )
        if not row:
            return 0, 0
        return int(row["done"]), int(row["failed"])

    # -- jobs ----------------------------------------------------------
    def create_jobs(self, batch_id: int, jobs: list[dict[str, Any]]) -> None:
        rows = []
        for job in jobs:
            rows.append(
                (
                    batch_id,
                    int(job["job_index"]),
                    job["type"],
                    job["prompt"],
                    job.get("negative_prompt") or None,
                    job["provider"],
                    job.get("model"),
                    job.get("fallback_provider"),
                    json.dumps(job.get("requested_settings") or {}, ensure_ascii=False),
                    None,
                    "pending",
                    0,
                    int(job.get("max_attempts", 3)),
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    utcnow(),
                    None,
                    None,
                    utcnow(),
                )
            )
        self._run_many(
            "INSERT INTO jobs(batch_id, job_index, type, prompt, negative_prompt,"
            " provider, model, fallback_provider, requested_settings, actual_settings,"
            " status, attempts, max_attempts, remote_task_id, remote_video_id,"
            " remote_output_url, local_output_path, error_type, error_message,"
            " retry_at, created_at, started_at, completed_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        self._run(
            "UPDATE batches SET total_jobs = "
            "(SELECT COUNT(*) FROM jobs WHERE batch_id=?), updated_at=? WHERE id=?",
            (batch_id, utcnow(), batch_id),
        )

    def get_job(self, job_id: int) -> sqlite3.Row | None:
        return self._query_one("SELECT * FROM jobs WHERE id=?", (job_id,))

    def list_jobs(
        self, batch_id: int, limit: int = 100, offset: int = 0,
        status: str | None = None,
    ) -> list[sqlite3.Row]:
        if status:
            return self._query(
                "SELECT * FROM jobs WHERE batch_id=? AND status=? "
                "ORDER BY job_index LIMIT ? OFFSET ?",
                (batch_id, status, limit, offset),
            )
        return self._query(
            "SELECT * FROM jobs WHERE batch_id=? ORDER BY job_index LIMIT ? OFFSET ?",
            (batch_id, limit, offset),
        )

    def count_jobs(self, batch_id: int) -> int:
        row = self._query_one(
            "SELECT COUNT(*) AS n FROM jobs WHERE batch_id=?", (batch_id,)
        )
        return int(row["n"]) if row else 0

    def count_jobs_by_status(self, batch_id: int, status: str) -> int:
        row = self._query_one(
            "SELECT COUNT(*) AS n FROM jobs WHERE batch_id=? AND status=?",
            (batch_id, status),
        )
        return int(row["n"]) if row else 0

    def job_counts_all(self) -> dict[str, int]:
        rows = self._query("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status")
        return {r["status"]: int(r["n"]) for r in rows}

    # -- job transitions (used by the queue manager) -------------------
    def claim_job(self, job_id: int) -> bool:
        """Atomically claim a pending job. Returns False if already claimed."""
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "UPDATE jobs SET status='processing', attempts=attempts+1,"
                    " started_at=?, updated_at=? WHERE id=? AND status='pending'",
                    (utcnow(), utcnow(), job_id),
                )
                conn.commit()
                return cur.rowcount == 1
            finally:
                conn.close()

    def schedule_retry(
        self, job_id: int, retry_at: str, error_type: str, error_message: str,
    ) -> None:
        self._run(
            "UPDATE jobs SET status='pending', retry_at=?, error_type=?,"
            " error_message=?, updated_at=? WHERE id=?",
            (retry_at, error_type, error_message[:2000], utcnow(), job_id),
        )

    def fail_job(self, job_id: int, error_type: str, error_message: str) -> None:
        self._run(
            "UPDATE jobs SET status='failed', error_type=?, error_message=?,"
            " completed_at=?, updated_at=? WHERE id=?",
            (error_type, error_message[:2000], utcnow(), utcnow(), job_id),
        )

    def set_job_submitted_remote(
        self, job_id: int, remote_task_id: str | None, remote_video_id: str | None,
        actual_settings: dict | None = None, model: str | None = None,
    ) -> None:
        self._run(
            "UPDATE jobs SET status='queued_remote', remote_task_id=?,"
            " remote_video_id=?, actual_settings=?, model=COALESCE(?, model),"
            " error_type=NULL, error_message=NULL, updated_at=?"
            " WHERE id=?",
            (
                remote_task_id, remote_video_id,
                json.dumps(actual_settings or {}, ensure_ascii=False),
                model, utcnow(), job_id,
            ),
        )

    def set_job_polling(self, job_id: int, progress: int | None = None) -> None:
        self._run(
            "UPDATE jobs SET status='polling', updated_at=? WHERE id=?",
            (utcnow(), job_id),
        )

    def update_polling_actual(
        self, job_id: int, status: str, actual_settings: dict | None,
        progress: int | None = None,
    ) -> None:
        self._run(
            "UPDATE jobs SET status=?, actual_settings=?, updated_at=? WHERE id=?",
            (status, json.dumps(actual_settings or {}, ensure_ascii=False),
             utcnow(), job_id),
        )

    def set_job_progress(self, job_id: int, progress: int | None) -> None:
        if progress is None:
            return
        self._run(
            "UPDATE jobs SET actual_settings=COALESCE(actual_settings,'{}'),"
            " updated_at=? WHERE id=?",
            (utcnow(), job_id),
        )

    def finalize_job(
        self, job_id: int, local_path: str, actual_settings: dict,
        remote_output_url: str | None, model: str | None,
    ) -> None:
        self._run(
            "UPDATE jobs SET status='completed', local_output_path=?,"
            " actual_settings=?, remote_output_url=?, model=?,"
            " error_type=NULL, error_message=NULL, completed_at=?, updated_at=?"
            " WHERE id=?",
            (
                local_path,
                json.dumps(actual_settings, ensure_ascii=False),
                remote_output_url,
                model,
                utcnow(),
                utcnow(),
                job_id,
            ),
        )

    def cancel_job(self, job_id: int) -> None:
        self._run(
            "UPDATE jobs SET status='cancelled', error_message=?,"
            " completed_at=?, updated_at=? WHERE id=?",
            ("cancelled locally; remote computation may still finish",
             utcnow(), utcnow(), job_id),
        )

    def reset_job_to_pending(self, job_id: int) -> None:
        """Return a claimed job to pending (e.g. batch paused mid-claim)."""
        self._run(
            "UPDATE jobs SET status='pending', updated_at=? WHERE id=?",
            (utcnow(), job_id),
        )

    def reset_job_for_retry(self, job_id: int) -> None:
        self._run(
            "UPDATE jobs SET status='pending', attempts=0, remote_task_id=NULL,"
            " remote_video_id=NULL, remote_output_url=NULL, local_output_path=NULL,"
            " error_type=NULL, error_message=NULL, retry_at=NULL, completed_at=NULL,"
            " updated_at=? WHERE id=?",
            (utcnow(), job_id),
        )

    def switch_fallback(
        self,
        job_id: int,
        provider: str,
        model: str | None,
        *,
        next_fallback: str | None = None,
        remaining_chain: list[str] | None = None,
    ) -> None:
        """Switch a job to its next fallback provider without loops."""
        job = self.get_job(job_id)
        if not job:
            return
        req = json.loads(job["requested_settings"] or "{}")
        tried = list(req.get("_tried_providers") or [])
        if job["provider"] not in tried:
            tried.append(job["provider"])
        req["_tried_providers"] = tried
        if remaining_chain is not None:
            req["_fallback_chain"] = list(remaining_chain)
            req["_fallback_used"] = not bool(next_fallback or remaining_chain)
        else:
            req["_fallback_used"] = True
        self._run(
            "UPDATE jobs SET provider=?, model=?, fallback_provider=?, attempts=0,"
            " status='pending', retry_at=NULL, error_type=NULL, error_message=NULL,"
            " requested_settings=?, updated_at=? WHERE id=?",
            (
                provider, model, next_fallback,
                json.dumps(req, ensure_ascii=False), utcnow(), job_id,
            ),
        )

    def mark_batch_cancelled_jobs(self, batch_id: int) -> list[sqlite3.Row]:
        """Cancel all non-terminal jobs of a batch and return the affected rows."""
        rows = self._query(
            "SELECT * FROM jobs WHERE batch_id=? AND status IN"
            " ('pending','processing','queued_remote','polling')",
            (batch_id,),
        )
        self._run(
            "UPDATE jobs SET status='cancelled', completed_at=?, updated_at=?"
            " WHERE batch_id=? AND status IN"
            " ('pending','processing','queued_remote','polling')",
            (utcnow(), utcnow(), batch_id),
        )
        return rows

    def retry_failed_jobs(self, batch_id: int) -> int:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "UPDATE jobs SET status='pending', attempts=0,"
                    " error_type=NULL, error_message=NULL, retry_at=NULL,"
                    " completed_at=NULL, started_at=NULL, updated_at=? WHERE batch_id=?"
                    " AND status='failed'",
                    (utcnow(), batch_id),
                )
                if cur.rowcount:
                    conn.execute(
                        "UPDATE productions SET status='generating', error_message=NULL, updated_at=?"
                        " WHERE generation_batch_id=? AND status='needs_attention'",
                        (utcnow(), batch_id),
                    )
                conn.commit()
                return cur.rowcount
            finally:
                conn.close()

    def duplicate_batch(self, batch_id: int) -> int:
        """Deep-copy a batch and its jobs into a fresh batch."""
        src = self.get_batch(batch_id)
        if not src:
            raise ValueError("batch not found")
        new_id = self.create_batch(
            name=src["name"] + " (copy)",
            media_type=src["media_type"],
            fallback_provider=src["fallback_provider"],
            pricing_acknowledged=bool(src["pricing_acknowledged"]),
        )
        jobs = self._query("SELECT * FROM jobs WHERE batch_id=?", (batch_id,))
        new_jobs = []
        for job in jobs:
            new_jobs.append(
                {
                    "job_index": job["job_index"],
                    "type": job["type"],
                    "prompt": job["prompt"],
                    "negative_prompt": job["negative_prompt"],
                    "provider": job["provider"],
                    "model": job["model"],
                    "fallback_provider": job["fallback_provider"],
                    "requested_settings": json.loads(job["requested_settings"] or "{}"),
                    "max_attempts": job["max_attempts"],
                }
            )
        self.create_jobs(new_id, new_jobs)
        return new_id

    # -- queue scans -----------------------------------------------------
    def pick_next_pending_job(self, now_iso: str) -> sqlite3.Row | None:
        return self._query_one(
            "SELECT j.* FROM jobs j JOIN batches b ON b.id=j.batch_id"
            " WHERE j.status='pending' AND b.status='running'"
            " AND (j.retry_at IS NULL OR j.retry_at <= ?)"
            " ORDER BY b.id, j.job_index LIMIT 1",
            (now_iso,),
        )

    def pick_remote_jobs(self, now_iso: str | None = None) -> list[sqlite3.Row]:
        now_iso = now_iso or utcnow()
        return self._query(
            "SELECT j.* FROM jobs j JOIN batches b ON b.id=j.batch_id"
            " WHERE j.status IN ('queued_remote','polling') AND b.status='running'"
            " AND (j.poll_lease_until IS NULL OR j.poll_lease_until <= ?)"
            " ORDER BY b.id, j.job_index",
            (now_iso,),
        )

    def claim_remote_poll(
        self, job_id: int, owner: str, lease_until: str, now_iso: str | None = None,
    ) -> bool:
        """Atomically lease a remote job so only one poller contacts its provider."""
        now_iso = now_iso or utcnow()
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "UPDATE jobs SET poll_lease_owner=?, poll_lease_until=?, updated_at=?"
                    " WHERE id=? AND status IN ('queued_remote','polling')"
                    " AND (poll_lease_until IS NULL OR poll_lease_until <= ?)",
                    (owner, lease_until, now_iso, job_id, now_iso),
                )
                conn.commit()
                return cur.rowcount == 1
            finally:
                conn.close()

    def release_remote_poll(self, job_id: int, owner: str) -> None:
        self._run(
            "UPDATE jobs SET poll_lease_owner=NULL, poll_lease_until=NULL"
            " WHERE id=? AND poll_lease_owner=?",
            (job_id, owner),
        )

    # -- provider events -------------------------------------------------
    def log_event(
        self, job_id: int | None, provider: str, event_type: str,
        metadata: dict | None = None,
    ) -> None:
        self._run(
            "INSERT INTO provider_events(job_id, timestamp, provider, event_type,"
            " metadata) VALUES(?,?,?,?,?)",
            (job_id, utcnow(), provider, event_type,
             json.dumps(metadata or {}, ensure_ascii=False, default=str)[:4000]),
        )

    def recent_events(self, limit: int = 200) -> list[sqlite3.Row]:
        return self._query(
            "SELECT * FROM provider_events ORDER BY id DESC LIMIT ?", (limit,)
        )

    def events_for_job(self, job_id: int, limit: int = 100) -> list[sqlite3.Row]:
        return self._query(
            "SELECT * FROM provider_events WHERE job_id=? ORDER BY id DESC LIMIT ?",
            (job_id, limit),
        )

    def reconcile_stale_processing(self) -> int:
        """On startup: move stale local processing states back to pending.

        Returns the number of jobs reconciled. Remote jobs (queued_remote /
        polling) are left alone so polling resumes after restart.
        """
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "UPDATE jobs SET status='pending', retry_at=NULL, updated_at=?"
                    " WHERE status='processing'",
                    (utcnow(),),
                )
                conn.commit()
                return cur.rowcount
            finally:
                conn.close()

    def reset_stuck_polling_to_queued(self) -> int:
        """Move polling jobs back to queued_remote so the poller re-polls."""
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "UPDATE jobs SET status='queued_remote', poll_lease_owner=NULL,"
                    " poll_lease_until=NULL, updated_at=? "
                    "WHERE status='polling'",
                    (utcnow(),),
                )
                conn.commit()
                return cur.rowcount
            finally:
                conn.close()

    def find_part_files(self, output_dir: Path) -> list[Path]:
        parts = []
        for path in output_dir.rglob("*.part"):
            parts.append(path)
        return parts
