from __future__ import annotations

import os
import re
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
MAX_BODY = 8000

SCHEMA = """
CREATE TABLE IF NOT EXISTS peers (
  name TEXT PRIMARY KEY,
  charter TEXT NOT NULL DEFAULT '',
  doing TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'dsh',
  session_id TEXT NOT NULL DEFAULT '',
  worker INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  last_seen REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY,
  from_peer TEXT NOT NULL,
  to_peer TEXT NOT NULL,
  body TEXT NOT NULL,
  reply_to TEXT,
  status TEXT NOT NULL DEFAULT 'pending',
  created_at REAL NOT NULL,
  delivered_at REAL,
  acked_at REAL,
  superseded_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_messages_inbox
  ON messages(to_peer, status, created_at);
CREATE INDEX IF NOT EXISTS idx_messages_open
  ON messages(from_peer, to_peer, status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_reply_unique
  ON messages(reply_to) WHERE reply_to IS NOT NULL;
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  message_id TEXT NOT NULL UNIQUE,
  owner TEXT NOT NULL,
  worker TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued',
  error_code TEXT,
  error_detail TEXT,
  result_id TEXT,
  reply_message_id TEXT,
  created_at REAL NOT NULL,
  started_at REAL,
  finished_at REAL,
  cancel_requested_at REAL
);
CREATE TABLE IF NOT EXISTS results (
  id TEXT PRIMARY KEY,
  body TEXT NOT NULL,
  created_at REAL NOT NULL
);
"""


def _iso(ts: float | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


class BridgeError(ValueError):
    """A user-facing bridge error."""


class BridgeStore:
    def __init__(self, path: str | Path | None = None) -> None:
        env = os.environ.get("DSH_BRIDGE_DB")
        self.path = Path(
            path or env or (Path.home() / ".dsh" / "bridge" / "bridge.db")
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(
            str(self.path), timeout=10, check_same_thread=False
        )
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA busy_timeout=10000")
        self._db.commit()
        self._migrate()
        self.recovered_jobs = self._recover_jobs()

    def _migrate(self) -> None:
        peer_columns = {
            row["name"]
            for row in self._db.execute("PRAGMA table_info(peers)")
        }
        if "worker" not in peer_columns:
            self._db.execute(
                "ALTER TABLE peers ADD COLUMN worker INTEGER NOT NULL DEFAULT 0"
            )
        job_columns = {
            row["name"]
            for row in self._db.execute("PRAGMA table_info(jobs)")
        }
        if "cancel_requested_at" not in job_columns:
            self._db.execute(
                "ALTER TABLE jobs ADD COLUMN cancel_requested_at REAL"
            )
        self._db.commit()

    def _recover_jobs(self) -> int:
        """A restarted sidecar cannot prove a non-terminal job's outcome."""
        now = self._now()
        cur = self._db.execute(
            """
            UPDATE jobs
            SET status='unknown', error_code='interrupted',
                error_detail='sidecar restarted before a terminal state',
                finished_at=?
            WHERE status IN ('queued','running')
            """,
            (now,),
        )
        self._db.commit()
        return cur.rowcount

    def close(self) -> None:
        self._db.close()

    def _now(self) -> float:
        return time.time()

    def _peer(self, name: str) -> sqlite3.Row:
        row = self._db.execute(
            "SELECT * FROM peers WHERE name=?", (name,)
        ).fetchone()
        if not row:
            raise BridgeError(f"unknown peer: {name}")
        return row

    def _touch(self, name: str) -> None:
        self._db.execute(
            "UPDATE peers SET last_seen=? WHERE name=?", (self._now(), name)
        )

    def _peer_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        active = (self._now() - row["last_seen"]) < 300
        return {
            "name": row["name"],
            "charter": row["charter"],
            "doing": row["doing"],
            "kind": row["kind"],
            "session_id": row["session_id"],
            "worker": bool(row["worker"]),
            "last_seen": _iso(row["last_seen"]),
            "active": active,
        }

    def register(
        self,
        name: str,
        charter: str = "",
        doing: str = "",
        kind: str = "dsh",
        session_id: str = "",
        worker: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise BridgeError(
                "name must match ^[a-z][a-z0-9_-]{1,31}$ (lowercase, 2-32 chars)"
            )
        if len(charter) > 500 or len(doing) > 200:
            raise BridgeError("charter/doing too long")
        if len(session_id) > 200:
            raise BridgeError("session_id too long")
        now = self._now()
        self._db.execute(
            """
            INSERT INTO peers(name, charter, doing, kind, session_id, worker,
                              created_at, last_seen)
            VALUES(?,?,?,?,?,?,?,?)
            ON CONFLICT(name) DO UPDATE SET
              charter=excluded.charter,
              doing=excluded.doing,
              kind=excluded.kind,
              session_id=excluded.session_id,
              worker=excluded.worker,
              last_seen=excluded.last_seen
            """,
            (name, charter, doing, kind, session_id, int(worker), now, now),
        )
        self._db.commit()
        return self._peer_dict(self._peer(name))

    def peers(self) -> list[dict[str, Any]]:
        rows = self._db.execute(
            "SELECT * FROM peers ORDER BY name"
        ).fetchall()
        return [self._peer_dict(r) for r in rows]

    def _msg_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "from": row["from_peer"],
            "to": row["to_peer"],
            "body": row["body"],
            "reply_to": row["reply_to"],
            "status": row["status"],
            "created_at": _iso(row["created_at"]),
            "delivered_at": _iso(row["delivered_at"]),
            "acked_at": _iso(row["acked_at"]),
        }

    def _open_message(
        self, from_peer: str, to_peer: str
    ) -> sqlite3.Row | None:
        return self._db.execute(
            """
            SELECT * FROM messages
            WHERE from_peer=? AND to_peer=?
              AND status IN ('pending','delivered')
            ORDER BY created_at DESC LIMIT 1
            """,
            (from_peer, to_peer),
        ).fetchone()

    def send(
        self,
        from_peer: str,
        to_peer: str,
        body: str,
        replace: bool = False,
        job_owner: str | None = None,
        job_worker: str | None = None,
    ) -> dict[str, Any]:
        self._peer(from_peer)
        self._peer(to_peer)
        body = body.strip()
        if not body:
            raise BridgeError("body is empty")
        if len(body) > MAX_BODY:
            raise BridgeError(f"body too long (max {MAX_BODY})")
        if from_peer == to_peer:
            raise BridgeError("cannot send to self")
        if bool(job_owner) != bool(job_worker):
            raise BridgeError("job_owner and job_worker must be provided together")
        if job_owner is not None and (
            job_owner != from_peer or job_worker != to_peer
        ):
            raise BridgeError("job owner/worker must match sender/recipient")

        old = self._open_message(from_peer, to_peer)
        new_id = uuid.uuid4().hex[:12]
        job_id: str | None = None
        now = self._now()
        if old and not replace:
            return {
                "ok": False,
                "error": "pending_exists",
                "pending": self._msg_dict(old),
                "hint": (
                    "ack the pending message, or call bridge_send with "
                    "replace=true to supersede it"
                ),
            }
        if old:
            job = self._job_for_message(old["id"])
            if job and job["status"] in ("queued", "running"):
                return {
                    "ok": False,
                    "error": "job_running",
                    "job": self._job_dict(job),
                    "pending": self._msg_dict(old),
                    "hint": "wait for the job to finish or cancel it",
                }
            self._db.execute(
                "UPDATE messages SET status='superseded', superseded_by=? "
                "WHERE id=?",
                (new_id, old["id"]),
            )
        self._db.execute(
            """
            INSERT INTO messages(id, from_peer, to_peer, body, reply_to,
                                 status, created_at)
            VALUES(?,?,?,?,?, 'pending', ?)
            """,
            (new_id, from_peer, to_peer, body, None, now),
        )
        if job_owner is not None:
            job_id = "job_" + uuid.uuid4().hex[:12]
            self._db.execute(
                """
                INSERT INTO jobs(id, message_id, owner, worker, status,
                                 created_at)
                VALUES(?,?,?,?, 'queued', ?)
                """,
                (job_id, new_id, job_owner, job_worker, now),
            )
        self._touch(from_peer)
        self._db.commit()
        row = self._db.execute(
            "SELECT * FROM messages WHERE id=?", (new_id,)
        ).fetchone()
        result: dict[str, Any] = {"ok": True, "message": self._msg_dict(row)}
        if job_id:
            result["job"] = self._job_dict(self._job(job_id))
        return result

    def _job(self, job_id: str) -> sqlite3.Row:
        row = self._db.execute(
            "SELECT * FROM jobs WHERE id=?", (job_id,)
        ).fetchone()
        if not row:
            raise BridgeError(f"unknown job: {job_id}")
        return row

    def _job_for_message(self, message_id: str) -> sqlite3.Row | None:
        return self._db.execute(
            "SELECT * FROM jobs WHERE message_id=?", (message_id,)
        ).fetchone()

    def _job_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "message_id": row["message_id"],
            "owner": row["owner"],
            "worker": row["worker"],
            "status": row["status"],
            "error_code": row["error_code"],
            "error_detail": row["error_detail"],
            "result_id": row["result_id"],
            "reply_message_id": row["reply_message_id"],
            "created_at": _iso(row["created_at"]),
            "started_at": _iso(row["started_at"]),
            "finished_at": _iso(row["finished_at"]),
            "cancel_requested_at": _iso(row["cancel_requested_at"]),
        }

    def get_job(self, job_id: str) -> dict[str, Any]:
        return self._job_dict(self._job(job_id))

    def request_cancel(self, job_id: str) -> dict[str, Any]:
        job = self._job(job_id)
        if job["status"] in (
            "succeeded",
            "failed",
            "timed_out",
            "cancelled",
            "unknown",
        ):
            return {"ok": True, "job": self._job_dict(job)}
        self._db.execute(
            "UPDATE jobs SET cancel_requested_at=? WHERE id=?",
            (self._now(), job_id),
        )
        self._db.commit()
        return {"ok": True, "job": self._job_dict(self._job(job_id))}

    def cancel_job(
        self, job_id: str, detail: str = "cancelled"
    ) -> dict[str, Any]:
        job = self._job(job_id)
        if job["status"] in (
            "succeeded",
            "failed",
            "timed_out",
            "cancelled",
            "unknown",
        ):
            return {"ok": True, "job": self._job_dict(job)}
        now = self._now()
        with self._db:
            self._db.execute(
                """
                UPDATE jobs
                SET status='cancelled', error_code='cancelled',
                    error_detail=?, finished_at=?
                WHERE id=?
                """,
                (detail[-2000:], now, job_id),
            )
            self._db.execute(
                "UPDATE messages SET status='acked', acked_at=? "
                "WHERE id=? AND status IN ('pending','delivered')",
                (now, job["message_id"]),
            )
        return {"ok": True, "job": self._job_dict(self._job(job_id))}

    def get_message(self, message_id: str) -> dict[str, Any]:
        row = self._db.execute(
            "SELECT * FROM messages WHERE id=?", (message_id,)
        ).fetchone()
        if not row:
            raise BridgeError(f"unknown message: {message_id}")
        return self._msg_dict(row)

    def start_job(self, job_id: str) -> dict[str, Any]:
        row = self._job(job_id)
        if row["status"] != "queued":
            return {
                "ok": False,
                "error": "job_not_queued",
                "job": self._job_dict(row),
            }
        if row["cancel_requested_at"]:
            cancelled = self.cancel_job(job_id)
            return {
                "ok": False,
                "error": "job_cancelled",
                "job": cancelled["job"],
            }
        self._db.execute(
            "UPDATE jobs SET status='running', started_at=? "
            "WHERE id=? AND status='queued'",
            (self._now(), job_id),
        )
        self._db.commit()
        return {"ok": True, "job": self._job_dict(self._job(job_id))}

    def finish_job(
        self,
        job_id: str,
        reply_body: str,
        result_id: str | None = None,
    ) -> dict[str, Any]:
        job = self._job(job_id)
        if job["status"] == "succeeded":
            existing = self._db.execute(
                "SELECT * FROM messages WHERE reply_to=?",
                (job["message_id"],),
            ).fetchone()
            return {
                "ok": True,
                "idempotent": True,
                "job": self._job_dict(job),
                "message": self._msg_dict(existing) if existing else None,
            }
        if job["cancel_requested_at"] and job["status"] in (
            "queued",
            "running",
        ):
            cancelled = self.cancel_job(job_id)
            return {"ok": True, "cancelled": True, **cancelled}
        if job["status"] not in ("queued", "running"):
            return {
                "ok": False,
                "error": "job_not_executable",
                "job": self._job_dict(job),
            }
        body = reply_body.strip()
        if not body:
            raise BridgeError("reply body is empty")
        if len(body) > MAX_BODY:
            raise BridgeError(f"reply body too long (max {MAX_BODY})")
        new_id = uuid.uuid4().hex[:12]
        now = self._now()
        try:
            with self._db:
                self._db.execute(
                    """
                    INSERT INTO messages(id, from_peer, to_peer, body,
                                         reply_to, status, created_at)
                    VALUES(?,?,?,?,?, 'pending', ?)
                    """,
                    (
                        new_id,
                        job["worker"],
                        job["owner"],
                        body,
                        job["message_id"],
                        now,
                    ),
                )
                self._db.execute(
                    "UPDATE messages SET status='acked', acked_at=? "
                    "WHERE id=?",
                    (now, job["message_id"]),
                )
                self._db.execute(
                    """
                    UPDATE jobs
                    SET status='succeeded', finished_at=?, reply_message_id=?,
                        result_id=?
                    WHERE id=?
                    """,
                    (now, new_id, result_id, job_id),
                )
        except sqlite3.IntegrityError:
            existing = self._db.execute(
                "SELECT * FROM messages WHERE reply_to=?",
                (job["message_id"],),
            ).fetchone()
            return {
                "ok": True,
                "idempotent": True,
                "job": self._job_dict(self._job(job_id)),
                "message": self._msg_dict(existing) if existing else None,
            }
        self._touch(job["worker"])
        self._db.commit()
        new_row = self._db.execute(
            "SELECT * FROM messages WHERE id=?", (new_id,)
        ).fetchone()
        return {
            "ok": True,
            "job": self._job_dict(self._job(job_id)),
            "message": self._msg_dict(new_row),
        }

    def fail_job(
        self,
        job_id: str,
        status: str,
        error_code: str,
        error_detail: str = "",
    ) -> dict[str, Any]:
        if status not in ("failed", "timed_out", "unknown"):
            raise BridgeError("invalid job failure status")
        job = self._job(job_id)
        if job["status"] in (
            "succeeded",
            "failed",
            "timed_out",
            "cancelled",
            "unknown",
        ):
            return {"ok": True, "job": self._job_dict(job)}
        if job["cancel_requested_at"]:
            return self.cancel_job(job_id)
        self._db.execute(
            """
            UPDATE jobs
            SET status=?, error_code=?, error_detail=?, finished_at=?
            WHERE id=?
            """,
            (status, error_code, error_detail[-2000:], self._now(), job_id),
        )
        self._db.commit()
        return {"ok": True, "job": self._job_dict(self._job(job_id))}

    def jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 100))
        rows = self._db.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [self._job_dict(r) for r in rows]

    def active_jobs(self) -> int:
        row = self._db.execute(
            "SELECT COUNT(*) AS n FROM jobs "
            "WHERE status IN ('queued','running')"
        ).fetchone()
        return int(row["n"])

    def save_result(self, body: str) -> str:
        result_id = "res_" + uuid.uuid4().hex[:12]
        self._db.execute(
            "INSERT INTO results(id, body, created_at) VALUES(?,?,?)",
            (result_id, body, self._now()),
        )
        self._db.commit()
        return result_id

    def get_result(self, result_id: str) -> dict[str, Any]:
        row = self._db.execute(
            "SELECT * FROM results WHERE id=?", (result_id,)
        ).fetchone()
        if not row:
            raise BridgeError(f"unknown result: {result_id}")
        return {
            "id": row["id"],
            "body": row["body"],
            "created_at": _iso(row["created_at"]),
        }

    def inbox(
        self, peer: str, include_acked: bool = False
    ) -> list[dict[str, Any]]:
        self._peer(peer)
        now = self._now()
        self._db.execute(
            "UPDATE messages SET status='delivered', delivered_at=? "
            "WHERE to_peer=? AND status='pending'",
            (now, peer),
        )
        self._touch(peer)
        self._db.commit()
        statuses = (
            ("pending", "delivered", "acked")
            if include_acked
            else ("pending", "delivered")
        )
        placeholders = ",".join("?" for _ in statuses)
        rows = self._db.execute(
            f"""
            SELECT * FROM messages
            WHERE to_peer=? AND status IN ({placeholders})
            ORDER BY created_at ASC
            """,
            (peer, *statuses),
        ).fetchall()
        return [self._msg_dict(r) for r in rows]

    def ack(self, peer: str, message_id: str) -> dict[str, Any]:
        row = self._db.execute(
            "SELECT * FROM messages WHERE id=?", (message_id,)
        ).fetchone()
        if not row:
            raise BridgeError("unknown message")
        if row["to_peer"] != peer:
            raise BridgeError("only the recipient can ack")
        self._db.execute(
            "UPDATE messages SET status='acked', acked_at=? WHERE id=?",
            (self._now(), message_id),
        )
        self._touch(peer)
        self._db.commit()
        return {"ok": True, "message_id": message_id, "status": "acked"}

    def reply(
        self, peer: str, message_id: str, body: str
    ) -> dict[str, Any]:
        row = self._db.execute(
            "SELECT * FROM messages WHERE id=?", (message_id,)
        ).fetchone()
        if not row:
            raise BridgeError("unknown message")
        if row["to_peer"] != peer:
            raise BridgeError("only the recipient can reply")
        existing = self._db.execute(
            "SELECT * FROM messages WHERE reply_to=? ORDER BY created_at LIMIT 1",
            (message_id,),
        ).fetchone()
        now = self._now()
        if existing:
            self._db.execute(
                "UPDATE messages SET status='acked', acked_at=COALESCE(acked_at, ?) "
                "WHERE id=?",
                (now, message_id),
            )
            self._touch(peer)
            self._db.commit()
            return {
                "ok": True,
                "idempotent": True,
                "message": self._msg_dict(existing),
            }
        body = body.strip()
        if not body:
            raise BridgeError("body is empty")
        if len(body) > MAX_BODY:
            raise BridgeError(f"body too long (max {MAX_BODY})")

        new_id = uuid.uuid4().hex[:12]
        try:
            with self._db:
                self._db.execute(
                    """
                    INSERT INTO messages(id, from_peer, to_peer, body,
                                         reply_to, status, created_at)
                    VALUES(?,?,?,?,?, 'pending', ?)
                    """,
                    (new_id, peer, row["from_peer"], body, message_id, now),
                )
                self._db.execute(
                    "UPDATE messages SET status='acked', acked_at=? WHERE id=?",
                    (now, message_id),
                )
        except sqlite3.IntegrityError:
            existing = self._db.execute(
                "SELECT * FROM messages WHERE reply_to=?",
                (message_id,),
            ).fetchone()
            return {
                "ok": True,
                "idempotent": True,
                "message": self._msg_dict(existing) if existing else None,
            }
        self._touch(peer)
        self._db.commit()
        new_row = self._db.execute(
            "SELECT * FROM messages WHERE id=?", (new_id,)
        ).fetchone()
        return {"ok": True, "message": self._msg_dict(new_row)}

    def status(self) -> dict[str, Any]:
        counts = {
            row["status"]: row["n"]
            for row in self._db.execute(
                "SELECT status, COUNT(*) AS n FROM messages GROUP BY status"
            )
        }
        job_counts = {
            row["status"]: row["n"]
            for row in self._db.execute(
                "SELECT status, COUNT(*) AS n FROM jobs GROUP BY status"
            )
        }
        return {
            "db": str(self.path),
            "peers": len(self.peers()),
            "messages": counts,
            "jobs": job_counts,
            "recovered_jobs": self.recovered_jobs,
        }
