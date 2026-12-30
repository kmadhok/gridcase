"""Consistent zero-filling of covered empty baseline windows across kpi.compare and breakdowns."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import duckdb
import pytest

from gridcase.store.db import connect
from gridcase.tools.base import run_tool
from tests.polymarket_synth import add_market, add_trades


def _sparse_store(
    tmp_path: Path,
) -> tuple[duckdb.DuckDBPyConnection, tuple[datetime, datetime], datetime]:
    """Ten days of Sports activity so record_start covers all 7 baseline days; Weather trades on
    only 1 of the 7 baseline days ($700, 1 trade) and in the current hour ($100, 1 trade)."""
    conn = connect(tmp_path / "sparse.duckdb")
    add_market(conn, "c_sports", "Sports", "Main match")
    add_market(conn, "c_weather", "Weather", "Rain market")
    base = datetime(2026, 10, 1, 10, 0)
    rows = [
        {
            "ts": base + timedelta(days=d, minutes=5),
            "wallet": f"ws_{d}",
            "usd": 500.0,
            "condition_id": "c_sports",
        }
        for d in range(10)
    ]
    rows += [
        {
            "ts": base + timedelta(days=5, minutes=10),
            "wallet": "ww_5",
            "usd": 700.0,
            "condition_id": "c_weather",
        },
        {
            "ts": base + timedelta(days=9, minutes=10),
            "wallet": "ww_9",
            "usd": 100.0,
            "condition_id": "c_weather",
        },
    ]
    add_trades(conn, rows)
    window = (datetime(2026, 10, 10, 10, 0), datetime(2026, 10, 10, 11, 0))
    as_of = datetime(2026, 10, 10, 11, 30)
    return conn, window, as_of


def test_kpi_compare_zero_fills_covered_empty_days_for_volume_usd(tmp_path: Path) -> None:
    conn, window, as_of = _sparse_store(tmp_path)
    try:
        cmp_vol = run_tool(
            conn,
            "kpi.compare",
            {
                "kpi": "volume_usd",
                "filters": {"category": "Weather"},
                "window": window,
                "baseline_days": 7,
            },
            as_of,
        ).output
        by_cat = run_tool(
            conn,
            "by.category",
            {"kpi": "volume_usd", "window": window, "baseline_days": 7},
            as_of,
        ).output
        weather_seg = next(s for s in by_cat["segments"] if s["segment"] == "Weather")

        assert cmp_vol["baseline_days_used"] == 7
        assert cmp_vol["expected"] == pytest.approx(100.0)
        assert cmp_vol["lowest_past"] == pytest.approx(0.0)
        assert cmp_vol["highest_past"] == pytest.approx(700.0)
        assert cmp_vol["change"] == pytest.approx(0.0)
        assert cmp_vol["expected"] == pytest.approx(weather_seg["expected"])
    finally:
        conn.close()


def test_breakdown_does_not_zero_fill_undefined_derived_baselines(tmp_path: Path) -> None:
    conn, window, as_of = _sparse_store(tmp_path)
    try:
        cmp_avg = run_tool(
            conn,
            "kpi.compare",
            {
                "kpi": "avg_trade_usd",
                "filters": {"category": "Weather"},
                "window": window,
                "baseline_days": 7,
            },
            as_of,
        ).output
        by_mkt = run_tool(
            conn,
            "by.market",
            {
                "kpi": "avg_trade_usd",
                "filters": {"category": "Weather"},
                "window": window,
                "baseline_days": 7,
            },
            as_of,
        ).output

        assert cmp_avg["baseline_days_used"] == 1
        assert cmp_avg["expected"] == pytest.approx(700.0)
        assert cmp_avg["change"] == pytest.approx(-600.0)

        assert by_mkt["baseline_days_used"] == 1
        assert by_mkt["total_change"] == pytest.approx(-600.0)
        assert by_mkt["segments"][0]["expected"] == pytest.approx(700.0)
        assert by_mkt["segments"][0]["change"] == pytest.approx(-600.0)
        assert by_mkt["segments"][0]["share_of_change"] == pytest.approx(1.0)
    finally:
        conn.close()


def test_kpi_compare_zero_fills_all_empty_baseline_days_for_measure(tmp_path: Path) -> None:
    conn, window, as_of = _sparse_store(tmp_path)
    try:
        # Politics has zero trades on all 7 baseline days and in the current hour.
        cmp_pol = run_tool(
            conn,
            "kpi.compare",
            {
                "kpi": "volume_usd",
                "filters": {"category": "Politics"},
                "window": window,
                "baseline_days": 7,
            },
            as_of,
        ).output
        assert cmp_pol["baseline_days_used"] == 7
        assert cmp_pol["insufficient"] is False
        assert cmp_pol["expected"] == pytest.approx(0.0)
        assert cmp_pol["ratio"] is None
        assert cmp_pol["pct_change"] is None
    finally:
        conn.close()
