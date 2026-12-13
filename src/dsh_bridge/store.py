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
            INSERT INTO peers(name, charter, doing, kind, session_id,
                              created_at, last_seen)
            VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(name) DO UPDATE SET
              charter=excluded.charter,
              doing=excluded.doing,
              kind=excluded.kind,
              session_id=excluded.session_id,
              last_seen=excluded.last_seen
            """,
            (name, charter, doing, kind, session_id, now, now),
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

        old = self._open_message(from_peer, to_peer)
        new_id = uuid.uuid4().hex[:12]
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
        self._touch(from_peer)
        self._db.commit()
        row = self._db.execute(
            "SELECT * FROM messages WHERE id=?", (new_id,)
        ).fetchone()
        return {"ok": True, "message": self._msg_dict(row)}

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
        body = body.strip()
        if not body:
            raise BridgeError("body is empty")
        if len(body) > MAX_BODY:
            raise BridgeError(f"body too long (max {MAX_BODY})")

        new_id = uuid.uuid4().hex[:12]
        now = self._now()
        self._db.execute(
            """
            INSERT INTO messages(id, from_peer, to_peer, body, reply_to,
                                 status, created_at)
            VALUES(?,?,?,?,?, 'pending', ?)
            """,
            (new_id, peer, row["from_peer"], body, message_id, now),
        )
        self._db.execute(
            "UPDATE messages SET status='acked', acked_at=? WHERE id=?",
            (now, message_id),
        )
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
        return {
            "db": str(self.path),
            "peers": len(self.peers()),
            "messages": counts,
        }
