"""SQLite-backed durable task ledger shared by GTK and the transfer service.

The ledger is independent of GTK and transfer implementations. The service
records active ownership and checkpoints; GTK projects its queue without
regressing service-owned lifecycle state.
"""
from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA_VERSION = 3
TASK_STATES = {
    "Queued", "Scheduled", "Running", "Paused", "Interrupted",
    "Completed", "Failed", "Cancelled",
}
_MUTABLE_FIELDS = {
    "state", "output_path", "temporary_path", "final_path", "bytes_received",
    "expected_bytes", "engine", "process_pid", "process_started",
    "child_process_pid", "child_process_started",
    "error",
}


def default_database_path() -> Path:
    """Return the private per-user SQLite state location."""
    configured = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(configured).expanduser() if configured else Path.home() / ".local" / "state"
    if not base.is_absolute():
        base = Path.home() / ".local" / "state"
    return base / "mediagrab" / "tasks.sqlite3"


class TaskStore:
    """Transactional task registry shared by service and UI processes."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_database_path()
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            self.path.parent.chmod(0o700)
        except OSError:
            # A private database file still protects contents if the parent
            # directory cannot be tightened on an unusual filesystem.
            pass
        self._initialize()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=15.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 15000")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    source_url TEXT NOT NULL,
                    source_fingerprint TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('Queued','Scheduled','Running','Paused','Interrupted','Completed','Failed','Cancelled')),
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    output_path TEXT,
                    temporary_path TEXT,
                    final_path TEXT,
                    bytes_received INTEGER NOT NULL DEFAULT 0 CHECK(bytes_received >= 0),
                    expected_bytes INTEGER CHECK(expected_bytes IS NULL OR expected_bytes >= 0),
                    engine TEXT,
                    process_pid INTEGER,
                    process_started TEXT,
                    child_process_pid INTEGER,
                    child_process_started TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS task_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
                    event TEXT NOT NULL,
                    details_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(tasks)").fetchall()}
            if "child_process_pid" not in columns:
                db.execute("ALTER TABLE tasks ADD COLUMN child_process_pid INTEGER")
            if "child_process_started" not in columns:
                db.execute("ALTER TABLE tasks ADD COLUMN child_process_started TEXT")
            if "final_path" not in columns:
                db.execute("ALTER TABLE tasks ADD COLUMN final_path TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS tasks_state_updated ON tasks(state, updated_at)")
            db.execute("CREATE INDEX IF NOT EXISTS task_events_task_id ON task_events(task_id, event_id)")
            db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        try:
            self.path.chmod(0o600)
            self.path.with_name(self.path.name + "-wal").chmod(0o600)
            self.path.with_name(self.path.name + "-shm").chmod(0o600)
        except FileNotFoundError:
            pass

    @staticmethod
    def _fingerprint(source_url: str) -> str:
        import hashlib
        return hashlib.sha256(source_url.encode("utf-8")).hexdigest()

    def create_task(
        self, source_url: str, *, task_id: str | None = None,
        state: str = "Queued", payload: dict[str, Any] | None = None,
        output_path: str | None = None, engine: str | None = None,
    ) -> str:
        from urllib.parse import urlparse
        try:
            parsed = urlparse(source_url) if isinstance(source_url, str) else None
            valid_source = (
                parsed is not None
                and parsed.scheme in {"http", "https"}
                and bool(parsed.hostname)
                and parsed.username is None
                and parsed.password is None
            )
        except ValueError:
            valid_source = False
        if not valid_source:
            raise ValueError("task source must be a credential-free HTTP(S) URL")
        if not isinstance(state, str) or state not in TASK_STATES:
            raise ValueError(f"unsupported task state: {state}")
        identifier = task_id or str(uuid.uuid4())
        serialized = json.dumps(payload or {}, ensure_ascii=False, separators=(",", ":"))
        with self._connection() as db:
            db.execute("""
                INSERT INTO tasks(task_id, source_url, source_fingerprint, state,
                                  payload_json, output_path, engine)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (identifier, source_url, self._fingerprint(source_url), state,
                  serialized, output_path, engine))
            db.execute(
                "INSERT INTO task_events(task_id, event, details_json) VALUES (?, 'created', ?)",
                (identifier, json.dumps({"state": state})),
            )
        return identifier

    def import_legacy_queue(self, entries: list[dict[str, Any]]) -> list[str]:
        """Idempotently import queue.json records without deleting the source file.

        Stable IDs make retries safe. The legacy JSON remains untouched until a
        later release can verify migration and service recovery end-to-end.
        """
        import hashlib
        from urllib.parse import urlparse

        imported: list[str] = []
        with self._connection() as db:
            for index, entry in enumerate(entries):
                if not isinstance(entry, dict):
                    continue
                source_url = entry.get("url")
                try:
                    parsed = urlparse(source_url) if isinstance(source_url, str) else None
                    valid = (
                        parsed is not None
                        and parsed.scheme in {"http", "https"}
                        and bool(parsed.hostname)
                        and parsed.username is None
                        and parsed.password is None
                    )
                except ValueError:
                    valid = False
                if not valid:
                    continue
                seed = f"{index}\\0{source_url}".encode("utf-8")
                task_id = "legacy-" + hashlib.sha256(seed).hexdigest()[:32]
                state = entry.get("state")
                if state not in TASK_STATES:
                    state = "Interrupted"
                payload = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
                cursor = db.execute("""
                    INSERT OR IGNORE INTO tasks(
                        task_id, source_url, source_fingerprint, state, payload_json,
                        output_path
                    ) VALUES (?, ?, ?, ?, ?, ?)
                """, (
                    task_id, source_url, self._fingerprint(source_url), state,
                    payload, entry.get("destination"),
                ))
                if cursor.rowcount:
                    db.execute(
                        "INSERT INTO task_events(task_id, event, details_json) VALUES (?, 'legacy_imported', ?)",
                        (task_id, json.dumps({"queue_index": index})),
                    )
                imported.append(task_id)
        return imported

    def sync_queue_snapshot(self, entries: list[dict[str, Any]]) -> list[str]:
        """Mirror the current queue into SQLite without deleting completed history."""
        import hashlib
        from urllib.parse import urlparse

        synced: list[str] = []
        with self._connection() as db:
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                source_url = entry.get("url")
                try:
                    parsed = urlparse(source_url) if isinstance(source_url, str) else None
                    valid = (
                        parsed is not None and parsed.scheme in {"http", "https"}
                        and bool(parsed.hostname) and parsed.username is None
                        and parsed.password is None
                    )
                except ValueError:
                    valid = False
                if not valid or entry.get("candidate") is True:
                    continue
                state = entry.get("ledger_state", entry.get("state", "Interrupted"))
                if state not in TASK_STATES:
                    state = "Interrupted"
                filename = str(entry.get("ledger_filename") or entry.get("filename") or "")
                destination = str(entry.get("ledger_destination") or entry.get("destination") or "")
                identity = "\\0".join((source_url, destination, filename))
                fallback_id = "queue-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]
                supplied_id = entry.get("task_id")
                task_id = (
                    supplied_id
                    if isinstance(supplied_id, str)
                    and 1 <= len(supplied_id) <= 128
                    and all(char.isalnum() or char in "-_" for char in supplied_id)
                    else fallback_id
                )
                payload = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
                output_path = str(Path(destination) / filename) if destination and filename else None
                existing = db.execute(
                    "SELECT source_url, state, payload_json, output_path, process_pid FROM tasks WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
                if existing is not None and existing["source_url"] != source_url:
                    task_id = fallback_id
                    existing = db.execute(
                        "SELECT source_url, state, payload_json, output_path, process_pid FROM tasks WHERE task_id = ?",
                        (task_id,),
                    ).fetchone()
                received = entry.get("bytes_received", 0)
                if not isinstance(received, int) or isinstance(received, bool) or received < 0:
                    received = 0
                expected = entry.get("expected_bytes")
                if not isinstance(expected, int) or isinstance(expected, bool) or expected < 0:
                    expected = None
                if existing is None:
                    engine = "ffmpeg" if str(source_url).lower().split("?", 1)[0].endswith((".m3u8", ".mpd")) else "http"
                    db.execute("""
                        INSERT INTO tasks(
                            task_id, source_url, source_fingerprint, state,
                            payload_json, output_path, engine, bytes_received,
                            expected_bytes
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        task_id, source_url, self._fingerprint(source_url), state,
                        payload, output_path, engine, received, expected,
                    ))
                    db.execute(
                        "INSERT INTO task_events(task_id, event, details_json) VALUES (?, 'queue_snapshot_created', ?)",
                        (task_id, json.dumps({"state": state})),
                    )
                else:
                    # The transfer service is the lifecycle authority for a
                    # Running task with a recorded process owner. A GTK queue
                    # snapshot may contain an older Interrupted/Queued view
                    # while reconnecting; it must never overwrite live service
                    # ownership or regress that task's state.
                    if existing["state"] == "Running" and existing["process_pid"] is not None:
                        state = "Running"
                    elif (
                        existing["state"] in {"Completed", "Failed", "Cancelled", "Paused"}
                        and state in {"Queued", "Interrupted"}
                    ):
                        # A service may finish after GTK has exited. The old
                        # queue JSON must not overwrite its terminal result,
                        # final output path, or final byte counts.
                        synced.append(task_id)
                        continue
                    if (
                        existing["state"] != state
                        or existing["payload_json"] != payload
                        or existing["output_path"] != output_path
                    ):
                        db.execute("""
                            UPDATE tasks SET state = ?, payload_json = ?, output_path = ?,
                                bytes_received = ?, expected_bytes = ?,
                                updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
                            WHERE task_id = ?
                        """, (
                            state, payload, output_path,
                            received, expected, task_id,
                        ))
                    if existing["state"] != state:
                        db.execute(
                            "INSERT INTO task_events(task_id, event, details_json) VALUES (?, 'queue_snapshot_updated', ?)",
                            (task_id, json.dumps({"state": state})),
                        )
                synced.append(task_id)
        return synced

    def update_task(self, task_id: str, **changes: Any) -> None:
        unknown = set(changes) - _MUTABLE_FIELDS
        if unknown:
            raise ValueError(f"unsupported task fields: {', '.join(sorted(unknown))}")
        if not changes:
            return
        if "state" in changes and (
            not isinstance(changes["state"], str) or changes["state"] not in TASK_STATES
        ):
            raise ValueError(f"unsupported task state: {changes['state']}")
        for key in ("bytes_received", "expected_bytes", "process_pid", "child_process_pid"):
            value = changes.get(key)
            if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
                raise ValueError(f"{key} must be a non-negative integer or null")
        assignments = [f"{key} = ?" for key in changes]
        values = list(changes.values())
        assignments.append("updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')")
        with self._connection() as db:
            cursor = db.execute(
                f"UPDATE tasks SET {', '.join(assignments)} WHERE task_id = ?",
                (*values, task_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(task_id)
            db.execute(
                "INSERT INTO task_events(task_id, event, details_json) VALUES (?, 'updated', ?)",
                (task_id, json.dumps(changes, ensure_ascii=False, separators=(",", ":"))),
            )


    def transition_task(
        self, task_id: str, state: str, *, allowed_from: set[str],
        **changes: Any,
    ) -> None:
        """Atomically validate and record a lifecycle transition."""
        if not isinstance(state, str) or state not in TASK_STATES:
            raise ValueError(f"unsupported task state: {state}")
        if not isinstance(allowed_from, set) or not allowed_from or not allowed_from <= TASK_STATES:
            raise ValueError("allowed_from must be a non-empty set of task states")
        if "state" in changes:
            raise ValueError("state must be supplied as the transition target")
        unknown = set(changes) - _MUTABLE_FIELDS
        if unknown:
            raise ValueError(f"unsupported task fields: {', '.join(sorted(unknown))}")
        for key in ("bytes_received", "expected_bytes", "process_pid", "child_process_pid"):
            value = changes.get(key)
            if value is not None and (
                not isinstance(value, int) or isinstance(value, bool) or value < 0
            ):
                raise ValueError(f"{key} must be a non-negative integer or null")
        assignments = ["state = ?"] + [f"{key} = ?" for key in changes]
        values = [state, *changes.values()]
        assignments.append("updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')")
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT state FROM tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            if row is None:
                raise KeyError(task_id)
            previous = row["state"]
            if previous not in allowed_from:
                raise ValueError(
                    f"cannot transition task {task_id} from {previous} to {state}"
                )
            cursor = db.execute(
                f"UPDATE tasks SET {', '.join(assignments)} "
                "WHERE task_id = ? AND state = ?",
                (*values, task_id, previous),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("task state changed during transition")
            details = {"from": previous, "to": state, **changes}
            db.execute(
                "INSERT INTO task_events(task_id, event, details_json) "
                "VALUES (?, 'state_transition', ?)",
                (task_id, json.dumps(details, ensure_ascii=False, separators=(",", ":"))),
            )

    def checkpoint_task(
        self, task_id: str, *, bytes_received: int,
        expected_bytes: int | None = None,
        temporary_path: str | None = None,
        child_process_pid: int | None = None,
        child_process_started: str | None = None,
        final_path: str | None = None,
    ) -> None:
        """Persist transfer progress and recovery paths without noisy events."""
        for key, value in (
            ("bytes_received", bytes_received), ("expected_bytes", expected_bytes),
            ("child_process_pid", child_process_pid)
        ):
            if value is not None and (
                not isinstance(value, int) or isinstance(value, bool) or value < 0
            ):
                raise ValueError(f"{key} must be a non-negative integer or null")
        if child_process_started is not None and not isinstance(child_process_started, str):
            raise ValueError("child_process_started must be a string or null")
        if final_path is not None and not isinstance(final_path, str):
            raise ValueError("final_path must be a string or null")
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT state FROM tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            if row is None:
                raise KeyError(task_id)
            if row["state"] not in {"Running", "Paused"}:
                raise ValueError(
                    f"cannot checkpoint task in {row['state']} state"
                )
            if temporary_path is None:
                db.execute(
                    """
                    UPDATE tasks SET bytes_received = ?, expected_bytes = COALESCE(?, expected_bytes),
                        child_process_pid = COALESCE(?, child_process_pid),
                        child_process_started = COALESCE(?, child_process_started),
                        final_path = COALESCE(?, final_path),
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
                    WHERE task_id = ?
                    """,
                    (bytes_received, expected_bytes, child_process_pid, child_process_started, final_path, task_id),
                )
            else:
                db.execute(
                    """
                    UPDATE tasks SET bytes_received = ?, expected_bytes = COALESCE(?, expected_bytes),
                        temporary_path = ?,
                        child_process_pid = COALESCE(?, child_process_pid),
                        child_process_started = COALESCE(?, child_process_started),
                        final_path = COALESCE(?, final_path),
                        updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now')
                    WHERE task_id = ?
                    """,
                    (bytes_received, expected_bytes, temporary_path, child_process_pid, child_process_started, final_path, task_id),
                )

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._connection() as db:
            row = db.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        return self._decode(row) if row else None

    def list_tasks(self, states: set[str] | None = None) -> list[dict[str, Any]]:
        with self._connection() as db:
            if states is None:
                rows = db.execute("SELECT * FROM tasks ORDER BY created_at, task_id").fetchall()
            else:
                invalid = states - TASK_STATES
                if invalid:
                    raise ValueError(f"unsupported task states: {', '.join(sorted(invalid))}")
                if not states:
                    return []
                marks = ",".join("?" for _ in states)
                rows = db.execute(
                    f"SELECT * FROM tasks WHERE state IN ({marks}) ORDER BY created_at, task_id",
                    tuple(sorted(states)),
                ).fetchall()
        return [self._decode(row) for row in rows]

    def events(self, task_id: str) -> list[dict[str, Any]]:
        with self._connection() as db:
            rows = db.execute(
                "SELECT event, details_json, created_at FROM task_events WHERE task_id = ? ORDER BY event_id",
                (task_id,),
            ).fetchall()
        return [
            {"event": row["event"], "details": json.loads(row["details_json"]), "created_at": row["created_at"]}
            for row in rows
        ]

    @staticmethod
    def _decode(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result["payload"] = json.loads(result.pop("payload_json"))
        return result
