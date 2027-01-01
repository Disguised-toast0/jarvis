from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any, Iterable

from src.models import (
    ALLOWED_TRANSITIONS,
    Draft,
    Job,
    ScoreResult,
    Status,
    fingerprint,
    utc_now_iso,
)

ROOT = Path(__file__).resolve().parents[1]

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    url TEXT NOT NULL UNIQUE,
    apply_url TEXT,
    company_url TEXT,
    company TEXT NOT NULL,
    company_tier TEXT NOT NULL DEFAULT 'other',
    company_rating REAL,
    title TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    remote INTEGER,
    salary TEXT,
    posted_at TEXT,
    applied_at TEXT,
    description TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',
    reject_reason TEXT,
    score INTEGER,
    priority_score INTEGER NOT NULL DEFAULT 0,
    score_json TEXT,
    UNIQUE(source, source_id)
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_hash ON jobs(content_hash);

CREATE TABLE IF NOT EXISTS drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    cover_note TEXT NOT NULL DEFAULT '',
    answers_json TEXT NOT NULL DEFAULT '{}',
    needs_user_json TEXT NOT NULL DEFAULT '[]',
    prompt_version TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    submitted_at TEXT NOT NULL,
    screenshot_path TEXT,
    dry_run INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'submitted',
    adapter TEXT NOT NULL DEFAULT '',
    details_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER,
    purpose TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS processed_emails (
    email_hash TEXT PRIMARY KEY,
    mailbox TEXT NOT NULL,
    uid TEXT,
    subject TEXT,
    sender TEXT,
    job_count INTEGER NOT NULL DEFAULT 0,
    processed_at TEXT NOT NULL
);
"""


def resolve_db_path(path: str | Path | None = None) -> Path:
    if path:
        resolved = Path(path).expanduser()
        return resolved if resolved.is_absolute() else ROOT / resolved
    override = os.getenv("JOB_APPLIER_DB", "").strip()
    if override:
        resolved = Path(override).expanduser()
        return resolved if resolved.is_absolute() else ROOT / resolved
    return ROOT / "data" / "jobs.db"


def default_db_path() -> Path:
    return resolve_db_path()


class _TursoRow(dict):
    """Dict-like row compatible with sqlite3.Row indexing by name or position."""

    def __init__(self, columns: list[str], values: Iterable[Any]) -> None:
        items = list(values)
        super().__init__(zip(columns, items))
        self._values = items

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


class _TursoCursor:
    def __init__(self, result_set: Any) -> None:
        columns = list(getattr(result_set, "columns", ()) or ())
        rows = getattr(result_set, "rows", ()) or ()
        self._rows = [_TursoRow(columns, row) for row in rows]
        self.lastrowid = getattr(result_set, "last_insert_rowid", None)
        self.rowcount = getattr(result_set, "rows_affected", -1)

    def fetchone(self) -> _TursoRow | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[_TursoRow]:
        return list(self._rows)


class TursoConnection:
    """Thin synchronous wrapper around libsql-client with automatic reconnect/retry."""

    def __init__(self, url: str, auth_token: str | None = None) -> None:
        import libsql_client  # type: ignore[import-not-found]

        self._url = url
        self._auth_token = auth_token
        self._libsql = libsql_client
        self._client = libsql_client.create_client_sync(url=url, auth_token=auth_token)

    def _reconnect(self) -> None:
        try:
            self._client.close()
        except Exception:
            pass
        self._client = self._libsql.create_client_sync(
            url=self._url, auth_token=self._auth_token
        )

    def execute(self, sql: str, params: Iterable[Any] | None = None) -> _TursoCursor:
        import time

        args = list(params) if params is not None else []
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                return _TursoCursor(self._client.execute(sql, args))
            except Exception as exc:
                last_exc = exc
                name = type(exc).__name__
                msg = str(exc).lower()
                transient = name in {
                    "ServerDisconnectedError",
                    "ClientConnectorError",
                    "ClientOSError",
                    "TimeoutError",
                    "ConnectionResetError",
                } or "server disconnected" in msg or "connection reset" in msg
                if not transient or attempt == 2:
                    raise
                time.sleep(0.5 * (attempt + 1))
                self._reconnect()
        raise last_exc  # pragma: no cover

    def batch(self, statements: list[tuple[str, list[Any]]]) -> None:
        import time

        if not statements:
            return
        chunk_size = 50
        for i in range(0, len(statements), chunk_size):
            chunk = statements[i : i + chunk_size]
            last_exc: Exception | None = None
            for attempt in range(3):
                try:
                    self._client.batch(chunk)
                    break
                except Exception as exc:
                    last_exc = exc
                    name = type(exc).__name__
                    msg = str(exc).lower()
                    transient = name in {
                        "ServerDisconnectedError",
                        "ClientConnectorError",
                        "ClientOSError",
                        "TimeoutError",
                        "ConnectionResetError",
                    } or "server disconnected" in msg or "connection reset" in msg
                    if not transient or attempt == 2:
                        raise
                    time.sleep(0.5 * (attempt + 1))
                    self._reconnect()
            else:
                if last_exc:
                    raise last_exc

    def executescript(self, script: str) -> None:
        for statement in script.split(";"):
            cleaned = statement.strip()
            if cleaned:
                self.execute(cleaned)

    def commit(self) -> None:
        return None

    def close(self) -> None:
        self._client.close()


def _turso_config() -> tuple[str, str | None] | None:
    url = os.getenv("TURSO_DATABASE_URL", "").strip()
    if not url:
        return None
    if url.startswith("libsql://"):
        url = "https://" + url[len("libsql://") :]
    token = os.getenv("TURSO_AUTH_TOKEN", "").strip() or None
    return url, token


def using_turso() -> bool:
    return _turso_config() is not None


def _migrate(conn: Any) -> None:
    job_columns = {
        "apply_url": "TEXT",
        "company_url": "TEXT",
        "company_tier": "TEXT NOT NULL DEFAULT 'other'",
        "company_rating": "REAL",
        "applied_at": "TEXT",
        "priority_score": "INTEGER NOT NULL DEFAULT 0",
    }
    existing_jobs = {
        row["name"] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()
    }
    for name, declaration in job_columns.items():
        if name not in existing_jobs:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {declaration}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_priority ON jobs(priority_score)")

    application_columns = {
        "status": "TEXT NOT NULL DEFAULT 'submitted'",
        "adapter": "TEXT NOT NULL DEFAULT ''",
        "details_json": "TEXT NOT NULL DEFAULT '{}'",
    }
    existing_apps = {
        row["name"] for row in conn.execute("PRAGMA table_info(applications)").fetchall()
    }
    for name, declaration in application_columns.items():
        if name not in existing_apps:
            conn.execute(f"ALTER TABLE applications ADD COLUMN {name} {declaration}")


def get_conn(path: str | Path | None = None, *, check_same_thread: bool = True) -> Any:
    if path is None and not os.getenv("JOB_APPLIER_DB", "").strip():
        turso = _turso_config()
        if turso is not None:
            url, token = turso
            conn = TursoConnection(url, token)
            conn.executescript(SCHEMA)
            _migrate(conn)
            return conn
    db_path = resolve_db_path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()
    return conn


def _exec_batch(conn: Any, statements: list[tuple[str, list[Any]]]) -> None:
    if not statements:
        return
    if isinstance(conn, TursoConnection):
        conn.batch(statements)
    else:
        for sql, params in statements:
            conn.execute(sql, params)
        conn.commit()


def load_existing_keys(conn: Any) -> tuple[set[str], set[str], set[str]]:
    """Fetch all existing dedupe keys in a single query."""
    rows = conn.execute("SELECT source, source_id, url, content_hash FROM jobs").fetchall()
    source_keys: set[str] = set()
    urls: set[str] = set()
    hashes: set[str] = set()
    for row in rows:
        source_keys.add(f"{row['source']}:{row['source_id']}")
        urls.add(str(row["url"]))
        hashes.add(str(row["content_hash"]))
    return source_keys, urls, hashes


def bulk_insert_jobs(conn: Any, jobs: Iterable[Job]) -> tuple[int, int]:
    """Insert new jobs in bulk using a single key fetch + batched inserts."""
    source_keys, urls, hashes = load_existing_keys(conn)
    sql = """
        INSERT OR IGNORE INTO jobs (
            source, source_id, url, apply_url, company_url, company, company_tier,
            company_rating, title, location, remote, salary, posted_at, applied_at,
            description, content_hash, fetched_at, status, priority_score
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    statements: list[tuple[str, list[Any]]] = []
    duplicates = 0
    for job in jobs:
        if not job.content_hash:
            job.content_hash = fingerprint(job.company, job.title, job.location)
        skey = f"{job.source}:{job.source_id}"
        if skey in source_keys or job.url in urls or job.content_hash in hashes:
            duplicates += 1
            continue
        source_keys.add(skey)
        urls.add(job.url)
        hashes.add(job.content_hash)
        statements.append(
            (
                sql,
                [
                    job.source,
                    job.source_id,
                    job.url,
                    job.apply_url,
                    job.company_url,
                    job.company,
                    job.company_tier or "other",
                    job.company_rating,
                    job.title,
                    job.location or "",
                    None if job.remote is None else int(bool(job.remote)),
                    job.salary,
                    job.posted_at,
                    job.applied_at,
                    job.description or "",
                    job.content_hash,
                    job.fetched_at or utc_now_iso(),
                    Status.NEW.value,
                    int(job.priority_score or 0),
                ],
            )
        )
    _exec_batch(conn, statements)
    return len(statements), duplicates


def bulk_set_filtered(conn: Any, updates: list[tuple[int, str]]) -> None:
    statements = [
        (
            "UPDATE jobs SET status = ?, reject_reason = ? WHERE id = ?",
            [Status.FILTERED.value, reason, int(job_id)],
        )
        for job_id, reason in updates
    ]
    _exec_batch(conn, statements)


def bulk_update_rankings(conn: Any, updates: list[tuple[int, str, int]]) -> None:
    statements = [
        (
            "UPDATE jobs SET company_tier = ?, priority_score = ? WHERE id = ?",
            [tier, int(priority), int(job_id)],
        )
        for job_id, tier, priority in updates
    ]
    _exec_batch(conn, statements)


def bulk_save_scores(conn: Any, updates: list[tuple[int, int, str]]) -> None:
    statements = [
        (
            "UPDATE jobs SET score = ?, score_json = ?, status = ?, reject_reason = NULL WHERE id = ?",
            [int(score), score_json, Status.SCORED.value, int(job_id)],
        )
        for job_id, score, score_json in updates
    ]
    _exec_batch(conn, statements)


def prune_filtered_jobs(conn: Any) -> int:
    """Delete auto-filtered rows so they don't bloat Total jobs or repeat across runs."""
    row = conn.execute("SELECT COUNT(*) AS c FROM jobs WHERE status = ?", (Status.FILTERED.value,)).fetchone()
    count = int(row["c"]) if row else 0
    if count:
        conn.execute("DELETE FROM jobs WHERE status = ?", (Status.FILTERED.value,))
        conn.commit()
    return count


def load_seen_email_hashes(conn: Any) -> set[str]:
    rows = conn.execute("SELECT email_hash FROM processed_emails").fetchall()
    return {str(row["email_hash"]) for row in rows}


def reset_db(conn: Any) -> None:
    """Delete all stored jobs, processed email markers, drafts, and LLM logs."""
    statements = [
        ("DELETE FROM drafts", []),
        ("DELETE FROM applications", []),
        ("DELETE FROM llm_calls", []),
        ("DELETE FROM processed_emails", []),
        ("DELETE FROM jobs", []),
        ("DELETE FROM meta", []),
    ]
    _exec_batch(conn, statements)


def insert_job(conn: Any, job: Job) -> bool:
    if not job.content_hash:
        job.content_hash = fingerprint(job.company, job.title, job.location)
    exists = conn.execute(
        """
        SELECT 1 FROM jobs
        WHERE (source = ? AND source_id = ?) OR url = ? OR content_hash = ?
        LIMIT 1
        """,
        (job.source, job.source_id, job.url, job.content_hash),
    ).fetchone()
    if exists:
        return False
    conn.execute(
        """
        INSERT INTO jobs (
            source, source_id, url, apply_url, company_url, company, company_tier,
            company_rating, title, location, remote, salary, posted_at, applied_at,
            description, content_hash, fetched_at, status, priority_score
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            job.source,
            job.source_id,
            job.url,
            job.apply_url,
            job.company_url,
            job.company,
            job.company_tier or "other",
            job.company_rating,
            job.title,
            job.location or "",
            None if job.remote is None else int(bool(job.remote)),
            job.salary,
            job.posted_at,
            job.applied_at,
            job.description or "",
            job.content_hash,
            job.fetched_at or utc_now_iso(),
            Status.NEW.value,
            int(job.priority_score or 0),
        ),
    )
    conn.commit()
    return True


def row_to_job(row: sqlite3.Row) -> Job:
    return Job(**dict(row))


def get_job(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def list_jobs(
    conn: Any,
    *,
    status: str | Status | None = None,
    statuses: Iterable[str | Status] | None = None,
    min_score: int | None = None,
    location: str | None = None,
    source: str | None = None,
    company_tier: str | None = None,
    sort_by: str = "priority",
    limit: int | None = None,
) -> list[Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if status is not None:
        clauses.append("status = ?")
        params.append(Status(status).value)
    if statuses is not None:
        values = [Status(s).value for s in statuses]
        if values:
            clauses.append(f"status IN ({', '.join('?' for _ in values)})")
            params.extend(values)
    if min_score is not None:
        clauses.append("score >= ?")
        params.append(int(min_score))
    if location:
        clauses.append("LOWER(location) LIKE ?")
        params.append(f"%{location.strip().lower()}%")
    if source:
        clauses.append("LOWER(source) = ?")
        params.append(source.strip().lower())
    if company_tier:
        clauses.append("LOWER(company_tier) = ?")
        params.append(company_tier.strip().lower())
    sql = "SELECT * FROM jobs"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    order_map = {
        "priority": "priority_score DESC, (score IS NULL) ASC, score DESC, id DESC",
        "score": "(score IS NULL) ASC, score DESC, priority_score DESC, id DESC",
        "newest": "(posted_at IS NULL) ASC, posted_at DESC, id DESC",
        "rating": "(company_rating IS NULL) ASC, company_rating DESC, priority_score DESC, id DESC",
        "applied": "(applied_at IS NULL) ASC, applied_at DESC, id DESC",
    }
    sql += " ORDER BY " + order_map.get(sort_by, order_map["priority"])
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    return conn.execute(sql, params).fetchall()


def mark_applied(conn: Any, job_id: int) -> str:
    """Mark a job as manually applied and record the exact applied_at UTC timestamp."""
    row = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise ValueError(f"job #{job_id} not found")
    timestamp = utc_now_iso()
    conn.execute(
        """
        UPDATE jobs
        SET status = ?, applied_at = ?, reject_reason = NULL
        WHERE id = ?
        """,
        (Status.APPLIED.value, timestamp, job_id),
    )
    conn.commit()
    return timestamp


def update_job_ranking(
    conn: Any,
    job_id: int,
    *,
    company_tier: str,
    priority_score: int,
) -> None:
    conn.execute(
        "UPDATE jobs SET company_tier = ?, priority_score = ? WHERE id = ?",
        (company_tier, int(priority_score), job_id),
    )
    conn.commit()


def status_counts(conn: sqlite3.Connection) -> dict[str, int]:
    rows = conn.execute("SELECT status, COUNT(*) AS c FROM jobs GROUP BY status").fetchall()
    return {row["status"]: int(row["c"]) for row in rows}


def set_status(
    conn: sqlite3.Connection,
    job_id: int,
    new_status: str | Status,
    *,
    reject_reason: str | None = None,
) -> Status:
    row = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise ValueError(f"job #{job_id} not found")
    current = Status(row["status"])
    target = Status(new_status)
    if target != current and target not in ALLOWED_TRANSITIONS.get(current, set()):
        raise ValueError(f"invalid status transition: {current.value} -> {target.value}")
    updates = ["status = ?"]
    params: list[Any] = [target.value]
    if reject_reason is not None:
        updates.append("reject_reason = ?")
        params.append(reject_reason)
    elif target in {
        Status.NEW,
        Status.SCORED,
        Status.DRAFTED,
        Status.APPROVED,
        Status.APPLIED,
    }:
        updates.append("reject_reason = NULL")
    params.append(job_id)
    conn.execute(f"UPDATE jobs SET {', '.join(updates)} WHERE id = ?", params)
    conn.commit()
    return target


def save_score(conn: sqlite3.Connection, job_id: int, result: ScoreResult) -> None:
    row = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise ValueError(f"job #{job_id} not found")
    if row["status"] not in (Status.NEW.value, Status.SCORED.value):
        raise ValueError(f"job #{job_id} cannot be scored from status {row['status']}")
    conn.execute(
        """
        UPDATE jobs
        SET score = ?, score_json = ?, status = ?, reject_reason = NULL
        WHERE id = ?
        """,
        (int(result.score), result.model_dump_json(), Status.SCORED.value, job_id),
    )
    conn.commit()


def log_llm_call(
    conn: sqlite3.Connection,
    *,
    job_id: int | None,
    purpose: str,
    model: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
) -> None:
    conn.execute(
        """
        INSERT INTO llm_calls (job_id, purpose, model, prompt_tokens, completion_tokens, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (job_id, purpose, model, int(prompt_tokens), int(completion_tokens), utc_now_iso()),
    )
    conn.commit()


def llm_usage_totals(conn: sqlite3.Connection) -> dict[str, int]:
    row = conn.execute(
        """
        SELECT COUNT(*) AS calls,
               COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
               COALESCE(SUM(completion_tokens), 0) AS completion_tokens
        FROM llm_calls
        """
    ).fetchone()
    return {
        "calls": int(row["calls"]),
        "prompt_tokens": int(row["prompt_tokens"]),
        "completion_tokens": int(row["completion_tokens"]),
    }


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()


def email_seen(conn: Any, email_hash: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM processed_emails WHERE email_hash = ?",
        (email_hash,),
    ).fetchone()
    return row is not None


def mark_email_processed(
    conn: sqlite3.Connection,
    *,
    email_hash: str,
    mailbox: str,
    uid: str = "",
    subject: str = "",
    sender: str = "",
    job_count: int = 0,
) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO processed_emails
            (email_hash, mailbox, uid, subject, sender, job_count, processed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (email_hash, mailbox, uid, subject, sender, int(job_count), utc_now_iso()),
    )
    conn.commit()


def email_processing_stats(conn: sqlite3.Connection) -> dict[str, int]:
    row = conn.execute(
        """
        SELECT COUNT(*) AS emails,
               COALESCE(SUM(job_count), 0) AS jobs
        FROM processed_emails
        """
    ).fetchone()
    return {"emails": int(row["emails"]), "jobs": int(row["jobs"])}


def save_draft(conn: Any, draft: Draft | dict[str, Any]) -> int:
    item = draft if isinstance(draft, Draft) else Draft(**draft)
    cursor = conn.execute(
        """
        INSERT INTO drafts (
            job_id, cover_note, answers_json, needs_user_json,
            prompt_version, model, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            item.job_id,
            item.cover_note,
            item.answers_json,
            item.needs_user_json,
            item.prompt_version,
            item.model,
            item.created_at or utc_now_iso(),
        ),
    )
    conn.commit()
    return int(cursor.lastrowid)
