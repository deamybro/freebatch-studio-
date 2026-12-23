"""Inventory and permanently remove media owned by Studio records."""

from __future__ import annotations

import ipaddress
import shutil
import stat
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from app.config import BASE_DIR

if TYPE_CHECKING:
    from fastapi import Request
    from app.app_state import AppState


class StorageError(ValueError):
    pass


def owner_storage_enabled(request: Request, configured_token: str) -> bool:
    # Hosted access goes through the existing Studio sign-in middleware.
    if configured_token:
        return True
    if not request.client or request.url.hostname not in {"localhost", "127.0.0.1", "::1"}:
        return False
    try:
        return ipaddress.ip_address(request.client.host).is_loopback
    except ValueError:
        return False


def _entry_size(root: Path, path: Path) -> int:
    if root not in path.parents or path.resolve() != path:
        raise StorageError("Path outside managed media storage.")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return 0
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise StorageError("Linked files or folders are protected.")
    if stat.S_ISREG(info.st_mode):
        return info.st_size
    if stat.S_ISDIR(info.st_mode):
        return sum(_entry_size(root, child) for child in path.iterdir())
    raise StorageError("Unsupported file type in media storage.")


@dataclass
class StorageItem:
    kind: str
    id: int
    title: str
    root: Path
    paths: tuple[Path, ...]
    size: int = 0
    blocked: str = ""
    requires: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.id}"

    def public(self) -> dict:
        return {"key": self.key, "kind": self.kind, "id": self.id, "title": self.title,
                "bytes": self.size, "blocked": self.blocked, "requires": self.requires}


def _inventory(state: AppState, conn) -> list[StorageItem]:
    output = state.runtime.output_dir_path().resolve()
    production = state.settings.production_output_dir_path().resolve()
    editor = state.settings.editor_upload_dir_path().resolve()
    pending = {Path(row["path"]) for row in conn.execute("SELECT path FROM storage_cleanup")}
    protected = {output, production, editor, state.db.db_path.resolve(),
                 state.settings.logs_dir_path().resolve(), BASE_DIR / ".env"}
    roots = (output, production, editor)

    def measure(item: StorageItem) -> StorageItem:
        try:
            if roots.count(item.root) > 1:
                raise StorageError("Media roots overlap.")
            for path in item.paths:
                if path in pending:
                    raise StorageError("This item has a pending cleanup.")
                if any(path == keep or path in keep.parents for keep in protected):
                    raise StorageError("This item overlaps protected storage.")
            item.size = sum(_entry_size(item.root, path) for path in item.paths)
        except (OSError, StorageError):
            item.blocked = "Storage overlap, linked path, or unavailable files."
        return item

    active_batches = {row[0] for row in conn.execute(
        "SELECT DISTINCT batch_id FROM jobs WHERE status NOT IN ('completed','failed','cancelled')"
        " OR poll_lease_owner IS NOT NULL"
    )}
    active_projects = {row[0] for row in conn.execute(
        "SELECT DISTINCT production_id FROM production_tasks WHERE status IN ('pending','processing')"
    )}
    batch_projects: dict[int, set[int]] = {}
    for row in conn.execute(
        "SELECT id AS project_id, generation_batch_id AS batch_id FROM productions"
        " WHERE generation_batch_id IS NOT NULL UNION"
        " SELECT s.production_id, j.batch_id FROM production_scenes s JOIN jobs j ON s.generation_job_id=j.id"
    ):
        batch_projects.setdefault(row["batch_id"], set()).add(row["project_id"])
        if row["batch_id"] in active_batches:
            active_projects.add(row["project_id"])

    items = []
    for row in conn.execute("SELECT id, title, status FROM productions ORDER BY id DESC"):
        ident, title, status = row
        folder = production / str(ident)
        busy = ident in active_projects or status in {"narrating", "assembling", "quality_check"}
        reason = "Production has unfinished work." if busy else ""
        items.append(measure(StorageItem("production", ident, title, production, (folder,), blocked=reason)))
        if status == "completed" and not busy:
            cache = measure(StorageItem("cache", ident, title, production, (folder / "work",)))
            if cache.size:
                items.append(cache)

    for row in conn.execute("SELECT id, name FROM batches ORDER BY id DESC"):
        ident, title = row
        requires = tuple(f"production:{project}" for project in sorted(batch_projects.get(ident, ())))
        reason = "Batch has unfinished jobs." if ident in active_batches else ""
        items.append(measure(StorageItem("batch", ident, title, output, (output / str(ident),),
                                         blocked=reason, requires=requires)))

    for row in conn.execute("SELECT id, title, status, source_path, output_path FROM edit_projects ORDER BY id DESC"):
        ident, title, status, source, rendered = row
        paths = tuple(dict.fromkeys(Path(path) if Path(path).is_absolute() else editor / path
                                    for path in (source, rendered) if path))
        reason = "Editor project is processing." if status in {"processing", "rendering"} else ""
        items.append(measure(StorageItem("editor", ident, title, editor, paths, blocked=reason)))
    return items


def inventory(state: AppState) -> dict:
    with closing(state.db._connect()) as conn:
        conn.execute("BEGIN")
        items = _inventory(state, conn)
        pending = conn.execute("SELECT COUNT(*) FROM storage_cleanup").fetchone()[0]
    volumes = {}
    for root in (state.settings.data_dir_path(), state.runtime.output_dir_path(),
                 state.settings.production_output_dir_path(), state.settings.editor_upload_dir_path()):
        try:
            volumes.setdefault(root.stat().st_dev, shutil.disk_usage(root).free)
        except OSError:
            continue
    return {"items": [item.public() for item in items], "pending": pending,
            "tracked_bytes": sum(item.size for item in items if item.kind != "cache"),
            "free_bytes": list(volumes.values())}


def schedule_removal(state: AppState, keys: list[str]) -> int:
    """Record the exact paths to remove and delete their rows in one transaction."""
    with state.db._lock, closing(state.db._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        items = {item.key: item for item in _inventory(state, conn)}
        selected = set(keys)
        if not selected <= items.keys():
            raise StorageError("The selection changed. Refresh storage and review it again.")
        for key in selected:
            item = items[key]
            if item.blocked:
                raise StorageError("A selected item is protected or still working. Refresh storage and review the selection.")
            if not selected.issuperset(item.requires):
                raise StorageError("A selected batch is used by a production you are keeping. Uncheck the batch to continue.")

        tables = {"production": "productions", "batch": "batches", "editor": "edit_projects"}
        for kind in ("production", "cache", "batch", "editor"):
            for key in selected:
                item = items[key]
                if item.kind != kind or kind == "cache" and f"production:{item.id}" in selected:
                    continue
                for path in item.paths:
                    conn.execute("INSERT OR IGNORE INTO storage_cleanup VALUES(?, ?)", (str(path), str(item.root)))
                if kind in tables:
                    conn.execute(f"DELETE FROM {tables[kind]} WHERE id=?", (item.id,))
    return len(selected)


def finish_removal(state: AppState) -> dict:
    freed = 0
    for entry in state.db._query("SELECT path, root FROM storage_cleanup"):
        path, root = Path(entry["path"]), Path(entry["root"])
        try:
            size = _entry_size(root, path)
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
        except (OSError, StorageError):
            continue
        state.db._run("DELETE FROM storage_cleanup WHERE path=?", (entry["path"],))
        freed += size
    return {"removed_bytes": freed,
            "pending": state.db._query_one("SELECT COUNT(*) AS n FROM storage_cleanup")["n"]}
