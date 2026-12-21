"""Small durable SQLite queue. Remote IDs survive crashes and worker restarts."""

import hashlib
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def task_id(kind, payload):
    return hashlib.sha256(canonical({"kind": kind, "payload": payload}).encode()).hexdigest()


class State:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / "acquisition.sqlite", timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS tasks (
          id TEXT PRIMARY KEY, lane TEXT NOT NULL, kind TEXT NOT NULL,
          priority INTEGER NOT NULL, payload TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
          next_attempt REAL NOT NULL DEFAULT 0, remote_job TEXT, submitting_at TEXT,
          result TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS task_queue ON tasks(lane,status,priority);
        CREATE TABLE IF NOT EXISTS reservations(lane TEXT PRIMARY KEY, bytes INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS cooldowns(provider TEXT PRIMARY KEY, until REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS inputs(
          target TEXT NOT NULL, source TEXT NOT NULL, PRIMARY KEY(target,source)
        );
        CREATE TABLE IF NOT EXISTS events(
          sequence INTEGER PRIMARY KEY, at TEXT NOT NULL, task_id TEXT, event TEXT NOT NULL, detail TEXT
        );
        """)
        self.db.commit()

    def add(self, lane, kind, priority, payload):
        ident = task_id(kind, payload)
        self.db.execute(
            "INSERT OR IGNORE INTO tasks(id,lane,kind,priority,payload,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (ident, lane, kind, priority, canonical(payload), utcnow(), utcnow()),
        )
        self.db.commit()
        return ident

    def inputs(self, ident):
        """Verified upstream tasks that supply a local crop or mosaic."""
        rows = self.db.execute(
            """
            SELECT t.* FROM inputs i LEFT JOIN tasks t ON i.source=t.id
            WHERE target=? ORDER BY i.source
        """,
            (ident,),
        ).fetchall()
        if any(row["status"] != "done" for row in rows):
            raise ValueError("Incomplete source dependency")
        return [
            dict(dict(r), payload=json.loads(r["payload"]), result=json.loads(r["result"]))
            for r in rows
        ]

    def cooldown(self, provider, seconds):
        with self.db:
            self.db.execute(
                """INSERT INTO cooldowns(provider,until) VALUES(?,?)
                ON CONFLICT(provider) DO UPDATE SET until=MAX(until,excluded.until)""",
                (provider, time.time() + seconds),
            )

    def remaining(self, provider):
        row = self.db.execute(
            "SELECT until FROM cooldowns WHERE provider=?", (provider,)
        ).fetchone()
        return max(0, row[0] - time.time()) if row else 0

    def recover(self, lane):
        # Called only while holding that lane's process lock.
        self.db.execute(
            "UPDATE tasks SET status='pending',updated_at=? WHERE lane=? AND status='running'",
            (utcnow(), lane),
        )
        self.db.execute("DELETE FROM reservations WHERE lane=?", (lane,))
        self.db.commit()

    def next(self, lane):
        if lane in ("era5", "cams"):
            remote = self.db.execute(
                "SELECT * FROM tasks WHERE lane=? AND status='pending' AND (remote_job IS NOT NULL OR submitting_at IS NOT NULL) ORDER BY priority,id LIMIT 1",
                (lane,),
            ).fetchone()
            if remote is not None:
                if remote["next_attempt"] > time.time():
                    return None
                result = dict(remote)
                result["payload"] = json.loads(result["payload"])
                return result
        row = self.db.execute(
            """SELECT * FROM tasks WHERE lane=? AND status='pending' AND next_attempt<=?
            AND NOT EXISTS (SELECT 1 FROM inputs i LEFT JOIN tasks t ON t.id=i.source
                WHERE i.target=tasks.id AND t.status IS NOT 'done')
            ORDER BY priority,id LIMIT 1""",
            (lane, time.time()),
        ).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["payload"] = json.loads(result["payload"])
        return result

    def retry(self, ident, new_request=False):
        clear = ",remote_job=NULL,submitting_at=NULL" if new_request else ""
        with self.db:
            previous = self.db.execute(
                "SELECT remote_job,submitting_at FROM tasks WHERE id=? AND status IN ('blocked','quarantined')",
                (ident,),
            ).fetchone()
            row = self.db.execute(
                f"UPDATE tasks SET status='pending',attempts=0,next_attempt=0,error=NULL,updated_at=?{clear} WHERE id=? AND status IN ('blocked','quarantined')",
                (utcnow(), ident),
            )
            if row.rowcount != 1:
                raise ValueError("Only an existing blocked task can be retried")
            self.event(
                ident, "explicit_retry", dict(new_request=new_request, previous=dict(previous))
            )

    def update(self, ident, **values):
        allowed = {
            "status",
            "attempts",
            "next_attempt",
            "remote_job",
            "submitting_at",
            "result",
            "error",
        }
        if not set(values) <= allowed:
            raise ValueError("Unknown task field")
        values["updated_at"] = utcnow()
        columns = ",".join(f"{key}=?" for key in values)
        self.db.execute(f"UPDATE tasks SET {columns} WHERE id=?", (*values.values(), ident))
        self.db.commit()

    def event(self, ident, event, detail=None):
        self.db.execute(
            "INSERT INTO events(at,task_id,event,detail) VALUES (?,?,?,?)",
            (utcnow(), ident, event, canonical(detail) if detail is not None else None),
        )
        self.db.commit()

    def counts(self, lane=None):
        where, params = ("WHERE lane=?", (lane,)) if lane else ("", ())
        return [
            dict(row)
            for row in self.db.execute(
                f"SELECT lane,kind,status,json_extract(payload,'$.region.name') AS region,COUNT(*) AS count FROM tasks {where} GROUP BY lane,kind,status,region",
                params,
            )
        ]
