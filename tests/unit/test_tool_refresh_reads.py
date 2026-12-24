"""Exact tool reads are shared only inside one refresh's read transaction."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from gridcase.market_alarm import shared_reads
from gridcase.store.db import connect
from gridcase.store.reads import read_rows
from gridcase.tools.base import ToolCtx, rows_hash
from tests.polymarket_synth import AS_OF, add_trades
from tests.unit.test_refresh_reads import Noting


def test_shared_tool_rows_keep_each_receipts_actual_sql_and_hash(tmp_path: Path) -> None:
    conn = connect(tmp_path / "reads.duckdb")
    seen: list[str] = []
    noted = Noting(conn, seen)
    sql = "SELECT usd FROM trades_as_of(?) ORDER BY trade_id"
    add_trades(conn, [{"ts": AS_OF - timedelta(hours=1), "wallet": "w", "usd": 123}])
    try:
        conn.execute("BEGIN TRANSACTION")
        with shared_reads():
            first, second = ToolCtx(noted, AS_OF), ToolCtx(noted, AS_OF)  # type: ignore[arg-type]
            assert first.raw(sql, [AS_OF]) == second.raw(sql, [AS_OF]) == [(123.0,)]
        conn.execute("COMMIT")
        assert seen.count(sql) == 1
        assert first.sql_log == second.sql_log == [{"sql": sql, "rows_hash": rows_hash([(123.0,)])}]
    finally:
        conn.close()


def test_shared_tool_metadata_reads_once_per_snapshot(tmp_path: Path) -> None:
    conn = connect(tmp_path / "metadata.duckdb")
    seen: list[str] = []
    noted = Noting(conn, seen)
    try:
        with shared_reads():
            for _ in range(3):
                ctx = ToolCtx(noted, AS_OF)  # type: ignore[arg-type]
                assert ctx.record_start() is None
                assert ctx.data_version() is None
                assert not ctx.gap_overlaps(AS_OF - timedelta(hours=1), AS_OF)
        assert max(seen.count(sql) for sql in set(seen)) == 1
    finally:
        conn.close()


def test_different_cursors_and_as_ofs_cannot_share_tool_rows(tmp_path: Path) -> None:
    conn = connect(tmp_path / "snapshots.duckdb")
    old = conn.cursor()
    sql = "SELECT count(*) FROM trades_as_of(?)"
    try:
        old.execute("BEGIN TRANSACTION")
        assert old.execute("SELECT count(*) FROM trades").fetchone() == (0,)
        add_trades(conn, [{"ts": AS_OF - timedelta(hours=1), "wallet": "w", "usd": 123}])
        with shared_reads():
            assert ToolCtx(old, AS_OF).raw(sql, [AS_OF]) == [(0,)]
            assert ToolCtx(conn, AS_OF).raw(sql, [AS_OF]) == [(1,)]
            assert ToolCtx(conn, AS_OF).raw(sql, [AS_OF - timedelta(days=1)]) == [(0,)]
        old.execute("ROLLBACK")
        # Neither a new refresh nor a request outside a refresh may use old memo entries.
        assert ToolCtx(old, AS_OF).raw(sql, [AS_OF]) == [(1,)]
        with shared_reads():
            assert ToolCtx(old, AS_OF).raw(sql, [AS_OF]) == [(1,)]
    finally:
        old.close()
        conn.close()


def test_parameters_keep_sql_binding_types_and_float_signs(tmp_path: Path) -> None:
    conn = connect(tmp_path / "bindings.duckdb")
    try:
        with shared_reads():
            assert read_rows(conn, "SELECT typeof(?)", [True]) == [("BOOLEAN",)]
            assert read_rows(conn, "SELECT typeof(?)", [1]) == [("INTEGER",)]
            assert read_rows(conn, "SELECT typeof(?)", [1.0]) == [("DOUBLE",)]
            assert read_rows(conn, "SELECT signbit(?)", [-0.0]) == [(True,)]
            assert read_rows(conn, "SELECT signbit(?)", [0.0]) == [(False,)]
            assert read_rows(conn, "SELECT list_sum(?)", [[1, 2]]) == [(3,)]
    finally:
        conn.close()


def test_scope_restores_after_nested_scope_and_exception(tmp_path: Path) -> None:
    conn = connect(tmp_path / "scope.duckdb")
    seen: list[str] = []
    noted = Noting(conn, seen)
    sql = "SELECT 123"
    try:
        with pytest.raises(RuntimeError, match="stop"), shared_reads():
            rows = read_rows(noted, sql)  # type: ignore[arg-type]
            rows.clear()
            with shared_reads():
                assert read_rows(noted, sql) == [(123,)]  # type: ignore[arg-type]
            assert read_rows(noted, sql) == [(123,)]  # type: ignore[arg-type]
            assert seen.count(sql) == 2
            raise RuntimeError("stop")
        assert read_rows(noted, sql) == [(123,)]  # type: ignore[arg-type]
        assert seen.count(sql) == 3
    finally:
        conn.close()
