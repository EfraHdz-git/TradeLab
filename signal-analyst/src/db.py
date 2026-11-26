"""Thin pyodbc wrapper for the TradeLab SQL Server DB.

Kept minimal on purpose — tools call into this module for reads against tables
TradeLab-Backend already maintains (candles, trades, trade_snapshots, etc.) and
writes analyst_reviews rows back.

Connections are created on demand and closed after each call. For the review
workload (15-25/day, a few reads per review) this is ample. Swap to a pool if
latency becomes a concern.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Any, Iterable

try:
    import pyodbc  # type: ignore
except ImportError:  # Allow the module to load even without the ODBC driver installed.
    pyodbc = None  # type: ignore

from .config import get_settings

log = logging.getLogger(__name__)


class DbUnavailable(RuntimeError):
    """Raised when the DB is not reachable — callers should handle gracefully."""


@contextmanager
def _connect():
    if pyodbc is None:
        raise DbUnavailable("pyodbc is not installed — run `pip install pyodbc`")
    settings = get_settings()
    try:
        conn = pyodbc.connect(settings.db_connection_string(), timeout=5)
    except Exception as e:  # pragma: no cover
        raise DbUnavailable(f"Could not connect to {settings.db_server}/{settings.db_name}: {e}") from e
    try:
        yield conn
    finally:
        conn.close()


def ping() -> bool:
    """Return True if the DB answers a trivial query, else False."""
    try:
        with _connect() as conn:
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.fetchone()
            return True
    except Exception:
        return False


def fetchall(sql: str, params: tuple | None = None) -> list[dict[str, Any]]:
    """Run a SELECT and return rows as list of dicts."""
    with _connect() as conn:
        cur = conn.cursor()
        cur.execute(sql, params or ())
        cols = [c[0] for c in cur.description or []]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


def fetchone(sql: str, params: tuple | None = None) -> dict[str, Any] | None:
    with _connect() as conn:
        cur = conn.cursor()
        cur.execute(sql, params or ())
        row = cur.fetchone()
        if row is None:
            return None
        cols = [c[0] for c in cur.description or []]
        return dict(zip(cols, row))


def execute(sql: str, params: tuple | None = None) -> int:
    with _connect() as conn:
        cur = conn.cursor()
        cur.execute(sql, params or ())
        conn.commit()
        return cur.rowcount


def executemany(sql: str, seq_of_params: Iterable[tuple]) -> int:
    with _connect() as conn:
        cur = conn.cursor()
        cur.executemany(sql, list(seq_of_params))
        conn.commit()
        return cur.rowcount
