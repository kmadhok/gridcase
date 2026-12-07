"""Exact reads shared within one refresh's read transaction, never between refreshes."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from struct import pack
from typing import Any

import duckdb

Rows = list[tuple[Any, ...]]
_shared: ContextVar[dict[tuple[Any, ...], Rows] | None] = ContextVar("refresh_reads", default=None)


def _parameter_key(value: Any) -> tuple[Any, ...]:
    # Python equality aliases SQL bindings such as True/1, 1/1.0 and -0.0/0.0.
    if type(value) in (type(None), str, int, bool, bytes):
        return type(value), value
    if type(value) is datetime:
        return datetime, value.isoformat(), value.fold
    if type(value) is float:
        return float, pack("!d", value)
    raise TypeError("parameter is not a supported scalar cache key")


@contextmanager
def shared_reads() -> Iterator[None]:
    """The caller must keep each connection on one read snapshot throughout this scope.

    Do not write, commit, switch databases or reuse a connection for another transaction
    inside it. A cursor has its own identity even when it opens the same database file.
    Nested scopes and exceptions restore the previous memo; ordinary reads stay fresh.
    """
    token = _shared.set({})
    try:
        yield
    finally:
        _shared.reset(token)


def read_rows(conn: duckdb.DuckDBPyConnection, sql: str, params: Sequence[Any] = ()) -> Rows:
    memo = _shared.get()
    if memo is None:
        return conn.execute(sql, list(params)).fetchall()
    try:
        key = (conn, sql, *(_parameter_key(p) for p in params))
        hash(key)
    except TypeError:
        # Complex SQL parameters remain supported without inventing an equality policy.
        return conn.execute(sql, list(params)).fetchall()
    if key not in memo:
        memo[key] = conn.execute(sql, list(params)).fetchall()
    # Callers may build/filter their own row lists without mutating another tool's evidence.
    return list(memo[key])
