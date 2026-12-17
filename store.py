# -*- coding: utf-8 -*-
"""
Persistencia en SQLite: trabajos y consumo mensual.

Vive en DATA_DIR (por defecto ./data). No guarda audios: solo metadatos del
trabajo y, por unas horas, el texto resultante.
"""

import json
import os
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    _TZ = ZoneInfo("America/Santiago")
except Exception:  # pragma: no cover - sin base de zonas horarias
    _TZ = None

APP_DIR = Path(__file__).parent.resolve()

_local = threading.local()
_init_lock = threading.Lock()
_initialized_for = None

FINAL_STATUSES = ("done", "error", "expired")


def data_dir():
    d = Path(os.environ.get("DATA_DIR") or (APP_DIR / "data"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def tmp_dir():
    d = data_dir() / "tmp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def db_path():
    return str(data_dir() / "transcriptor.sqlite3")


SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    code_label TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    stage TEXT,
    part INTEGER DEFAULT 0,
    parts INTEGER DEFAULT 0,
    filename TEXT,
    params TEXT,
    tmp_path TEXT,
    text TEXT,
    error TEXT,
    note TEXT,
    seconds REAL DEFAULT 0,
    usage_id INTEGER,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    finished_at REAL
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, created_at);
CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code_label TEXT NOT NULL,
    month TEXT NOT NULL,
    seconds REAL NOT NULL,
    kind TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS usage_month ON usage(month, code_label);
"""


def conn():
    """Una conexión por hilo (y por ruta de base de datos)."""
    global _initialized_for
    path = db_path()
    c = getattr(_local, "conn", None)
    if c is None or getattr(_local, "path", None) != path:
        c = sqlite3.connect(path, timeout=30, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=30000")
        _local.conn = c
        _local.path = path
    with _init_lock:
        if _initialized_for != path:
            c.executescript(SCHEMA)
            _initialized_for = path
    return c


def reset_for_tests():
    global _initialized_for
    c = getattr(_local, "conn", None)
    if c is not None:
        c.close()
    _local.conn = None
    _local.path = None
    _initialized_for = None


def current_month(ts=None):
    ts = time.time() if ts is None else ts
    if _TZ is not None:
        return datetime.fromtimestamp(ts, _TZ).strftime("%Y-%m")
    return time.strftime("%Y-%m", time.gmtime(ts))


# ── Trabajos ──

def create_job(job_id, code_label, kind, filename, params, tmp_path=None, status="queued", stage="queued"):
    now = time.time()
    conn().execute(
        "INSERT INTO jobs (id, code_label, kind, status, stage, filename, params, tmp_path, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (job_id, code_label, kind, status, stage, filename, json.dumps(params or {}), tmp_path, now, now),
    )


def update_job(job_id, **fields):
    if not fields:
        return
    fields["updated_at"] = time.time()
    if fields.get("status") in FINAL_STATUSES and "finished_at" not in fields:
        fields["finished_at"] = fields["updated_at"]
    cols = ", ".join("%s=?" % k for k in fields)
    conn().execute("UPDATE jobs SET %s WHERE id=?" % cols, list(fields.values()) + [job_id])


def get_job(job_id):
    row = conn().execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    try:
        d["params"] = json.loads(d.get("params") or "{}")
    except Exception:
        d["params"] = {}
    return d


def claim_next_job():
    """
    Toma el próximo trabajo en cola de forma justa: primero el de la comunidad
    (código) que tiene menos trabajos en proceso; a igualdad, el más antiguo.
    """
    c = conn()
    c.execute("BEGIN IMMEDIATE")
    try:
        row = c.execute(
            """
            SELECT j.id FROM jobs j
            WHERE j.status='queued'
            ORDER BY (SELECT COUNT(*) FROM jobs r WHERE r.status='processing' AND r.code_label=j.code_label),
                     j.created_at
            LIMIT 1
            """
        ).fetchone()
        if not row:
            c.execute("COMMIT")
            return None
        now = time.time()
        c.execute(
            "UPDATE jobs SET status='processing', stage='preparing', updated_at=? WHERE id=?",
            (now, row["id"]),
        )
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise
    return get_job(row["id"])


def queue_position(job_id):
    """Cuántos trabajos en cola hay antes de éste (0 = es el siguiente)."""
    job = get_job(job_id)
    if not job or job["status"] != "queued":
        return 0
    row = conn().execute(
        "SELECT COUNT(*) AS n FROM jobs WHERE status='queued' AND created_at < ?",
        (job["created_at"],),
    ).fetchone()
    return row["n"]


def count_active():
    row = conn().execute(
        "SELECT SUM(status='queued') AS q, SUM(status='processing') AS p FROM jobs"
    ).fetchone()
    return {"queued": row["q"] or 0, "processing": row["p"] or 0}


def interrupted_jobs():
    return [dict(r) for r in conn().execute(
        "SELECT * FROM jobs WHERE status IN ('queued','processing')"
    ).fetchall()]


def expire_texts(retention_seconds, purge_seconds=7 * 86400):
    """Borra textos y nombres de archivo de trabajos terminados hace más de retention_seconds."""
    now = time.time()
    c = conn()
    cur = c.execute(
        "UPDATE jobs SET text=NULL, filename=NULL, params='{}', status=CASE WHEN status='done' THEN 'expired' ELSE status END,"
        " updated_at=? WHERE finished_at IS NOT NULL AND finished_at < ? AND (text IS NOT NULL OR filename IS NOT NULL)",
        (now, now - retention_seconds),
    )
    c.execute("DELETE FROM jobs WHERE finished_at IS NOT NULL AND finished_at < ?", (now - purge_seconds,))
    return cur.rowcount


# ── Consumo ──

def add_usage(code_label, seconds, kind, ts=None):
    ts = time.time() if ts is None else ts
    cur = conn().execute(
        "INSERT INTO usage (code_label, month, seconds, kind, created_at) VALUES (?,?,?,?,?)",
        (code_label, current_month(ts), float(seconds), kind, ts),
    )
    return cur.lastrowid


def set_usage(usage_id, seconds):
    conn().execute("UPDATE usage SET seconds=? WHERE id=?", (float(seconds), usage_id))


def delete_usage(usage_id):
    conn().execute("DELETE FROM usage WHERE id=?", (usage_id,))


def used_seconds(month=None, code_label=None):
    month = month or current_month()
    if code_label is None:
        row = conn().execute("SELECT COALESCE(SUM(seconds),0) AS s FROM usage WHERE month=?", (month,)).fetchone()
    else:
        row = conn().execute(
            "SELECT COALESCE(SUM(seconds),0) AS s FROM usage WHERE month=? AND code_label=?",
            (month, code_label),
        ).fetchone()
    return float(row["s"])


def usage_report(month=None):
    month = month or current_month()
    rows = conn().execute(
        "SELECT code_label, kind, SUM(seconds) AS s, COUNT(*) AS n FROM usage WHERE month=? GROUP BY code_label, kind",
        (month,),
    ).fetchall()
    return [dict(r) for r in rows]
