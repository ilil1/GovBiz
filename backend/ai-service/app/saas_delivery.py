"""Per-destination SQLite spool. Only background workers perform network I/O."""
import hashlib
import json
import logging
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.error import HTTPError

logger = logging.getLogger(__name__)
CAPACITY = 4096
RETENTION = 24 * 60 * 60


def destination(sdk):
    # Bind a pending event to the original credential, even across config changes.
    return hashlib.sha256(f"{sdk._url}\0{sdk._key}".encode()).hexdigest()


@contextmanager
def database():
    root = Path(os.getenv("GOVBIZ_SAAS_STATE_DIR") or ".data/saas")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(root / "delivery.sqlite3", timeout=1)) as db:
        db.execute("PRAGMA secure_delete=ON")
        with db:
            yield db


def initialize():
    with database() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS pending (
              target TEXT NOT NULL, id TEXT NOT NULL, payload TEXT NOT NULL,
              created REAL NOT NULL, due REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
              PRIMARY KEY (target,id));
            CREATE INDEX IF NOT EXISTS ready ON pending(target,due);
            CREATE TABLE IF NOT EXISTS daily (
              target TEXT PRIMARY KEY, day TEXT NOT NULL, due REAL NOT NULL, attempts INTEGER NOT NULL);
        """)
        expired = db.execute("DELETE FROM pending WHERE created<=?", (time.time() - RETENTION,)).rowcount
        if expired:
            logger.warning("llmops_saas_dropped expired=%s", expired)


def enqueue(target, event):
    now = time.time()
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT count(*) FROM pending WHERE target=?", (target,)).fetchone()[0] >= CAPACITY:
            logger.warning("llmops_saas_dropped queue_full")
            return
        db.execute("INSERT INTO pending(target,id,payload,created,due) VALUES(?,?,?,?,?)",
                   (target, event["event_id"], json.dumps(event, allow_nan=False), now, now))


def deliver(sdk, target, capture):
    now = time.time()
    with database() as db:
        # Claim briefly so concurrent clients cannot send the same row together.
        if not db.execute("SELECT 1 FROM pending WHERE target=? AND due<=?", (target, now)).fetchone():
            return False
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT id,payload,attempts,created FROM pending WHERE target=? AND due<=? ORDER BY due LIMIT 1",
                         (target, now)).fetchone()
        if not row:
            return False
        key, payload, attempts, created = row
        db.execute("UPDATE pending SET due=? WHERE target=? AND id=?", (now + 60, target, key))
    event = json.loads(payload)
    blocked_excerpt = any("excerpt" in check for check in event.get("security", []))
    has_content = (
        "content" in event
        or blocked_excerpt
        or {"source", "evidence", "member"}.intersection(event.get("details", {}))
    )
    allow_excerpt = os.getenv("GOVBIZ_SAAS_CAPTURE_SECURITY_EXCERPTS", "").lower() == "true"
    if now - created >= RETENTION or (not capture and has_content) or (blocked_excerpt and not allow_excerpt):
        logger.warning("llmops_saas_dropped expired_or_consent_removed")
    else:
        try:
            result = sdk.trace(**event)
            if result.get("event_id") != key:
                raise ValueError("unexpected receipt")
        except Exception as exc:
            retry = True
            if isinstance(exc, HTTPError):
                retry = exc.code in (408, 425, 429) or exc.code >= 500
                exc.close()
            logger.warning("llmops_saas_delivery_failed error=%s retry=%s", type(exc).__name__, retry)
            if retry:
                delay = min(3600, 2 ** min(attempts + 1, 12))
                with database() as db:
                    db.execute("UPDATE pending SET attempts=attempts+1,due=? WHERE target=? AND id=?",
                               (min(created + RETENTION, time.time() + delay), target, key))
                return True
    with database() as db:
        db.execute("DELETE FROM pending WHERE target=? AND id=?", (target, key))
    return True
