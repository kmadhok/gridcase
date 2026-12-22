"""Semantic layer edge cases: zero-division NaN, non-finite limits, and zero-numerator shares."""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import duckdb
import pytest
from pydantic import ValidationError

from gridcase.catalog import catalog, clear_value_cache
from gridcase.planner.llm_schema import LimitIn
from gridcase.semantic.expr import parse_expr, to_sql
from gridcase.semantic.kpis import KpiError, KpiQuery, Limit, compile_kpi, run_kpi
from gridcase.store.db import connect
from tests.polymarket_synth import add_market

H = datetime(2026, 10, 1, 10)
AS_OF = datetime(2026, 10, 1, 16)


def _insert_trade(
    conn: duckdb.DuckDBPyConnection,
    trade_id: str,
    ts: datetime,
    *,
    condition_id: str = "c_sports",
    wallet: str = "w1",
    size: float = 10.0,
    price: float = 0.5,
    usd: float | None = None,
    side: str = "BUY",
) -> None:
    amount = size * price if usd is None else usd
    conn.execute(
        "INSERT INTO trades VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            trade_id,
            ts,
            wallet,
            side,
            size,
            price,
            amount,
            "a1",
            condition_id,
            "slug",
            "event",
            "Yes",
            "Game",
            f"0x{trade_id}",
            ts + timedelta(minutes=1),
        ],
    )


@pytest.fixture()
def store(tmp_path: Path) -> Iterator[duckdb.DuckDBPyConnection]:
    clear_value_cache()
    conn = connect(tmp_path / "edge.duckdb")
    add_market(conn, "c_sports", "Sports", "Match A")
    add_market(conn, "c_weather", "Weather", "Rain B")
    yield conn
    clear_value_cache()
    conn.close()


def test_derived_kpis_return_none_instead_of_nan_on_zero_denominator(
    store: duckdb.DuckDBPyConnection,
) -> None:
    # Hour 10: a zero-price fill gives trades=1 and volume_usd=0.0.
    _insert_trade(store, "t0", H + timedelta(minutes=5), size=10.0, price=0.0, usd=0.0)
    win_zero_usd = (H, H + timedelta(hours=1))
    for kpi in ("whale_share", "sure_thing_share", "buy_share", "recurring_share"):
        rows = run_kpi(store, KpiQuery(kpi=kpi, grain="total", window=win_zero_usd, as_of=AS_OF))
        assert rows == [(None,)], f"{kpi} returned {rows!r}"

    # Hour 11: completely empty window gives trades=0 and active_traders=0.
    win_empty = (H + timedelta(hours=1), H + timedelta(hours=2))
    for kpi in ("avg_trade_usd", "returning_share", "trades_per_trader", "longshot_share"):
        rows = run_kpi(store, KpiQuery(kpi=kpi, grain="total", window=win_empty, as_of=AS_OF))
        assert rows == [(None,)], f"{kpi} returned {rows!r}"


def test_catalog_is_strict_json_serializable_with_empty_or_zero_usd_hour(
    store: duckdb.DuckDBPyConnection,
) -> None:
    # Latest settled hour at 11:30 UTC is 10:00-11:00 (empty here).
    empty_cat = catalog(store, datetime(2026, 10, 1, 11, 30))
    json.dumps(empty_cat, allow_nan=False)
    for row in empty_cat["kpis"]:
        assert row["value"] is None or math.isfinite(row["value"]), row

    # Add a zero-USD trade in 10:00-11:00 and re-check at a new as_of.
    _insert_trade(store, "t0", H + timedelta(minutes=10), size=5.0, price=0.0, usd=0.0)
    zero_cat = catalog(store, datetime(2026, 10, 1, 11, 35))
    json.dumps(zero_cat, allow_nan=False)
    for row in zero_cat["kpis"]:
        assert row["value"] is None or math.isfinite(row["value"]), row


def test_expr_division_guards_denominator_with_nullif() -> None:
    sql = to_sql(parse_expr("a / (b - c)"), lambda n: n)
    assert "nullif((b - c), 0)" in sql


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_limits_are_rejected_before_sql(bad: float) -> None:
    with pytest.raises(ValidationError):
        Limit(field="price", op="<", value=bad)
    with pytest.raises(ValidationError):
        LimitIn(field="price", op="<", value=bad)

    # Defense in depth if a Limit bypasses Pydantic validation.
    raw_lim = Limit.model_construct(field="price", op="<", value=bad)
    q = KpiQuery.model_construct(
        kpi="volume_usd",
        grain="total",
        window=(H, H + timedelta(hours=1)),
        as_of=AS_OF,
        filters={},
        limits=[raw_lim],
        group_by=None,
    )
    with pytest.raises(KpiError, match="finite"):
        compile_kpi(q)


def test_share_keeps_zero_numerator_buckets_and_preserves_none_on_zero_denominator(
    store: duckdb.DuckDBPyConnection,
) -> None:
    # Hour 10: $50 Sports, $0 Weather -> Weather share is 0.0.
    _insert_trade(store, "t1", H + timedelta(minutes=5), condition_id="c_sports", usd=50.0)
    # Hour 11: $50 Sports, $10 Weather -> Weather share is 10/60.
    _insert_trade(
        store, "t2", H + timedelta(hours=1, minutes=5), condition_id="c_sports", usd=50.0
    )
    _insert_trade(
        store, "t3", H + timedelta(hours=1, minutes=10), condition_id="c_weather", usd=10.0
    )
    # Hour 12: $0 Sports (zero-price trade) -> denominator is 0, share is None.
    _insert_trade(
        store,
        "t4",
        H + timedelta(hours=2, minutes=5),
        condition_id="c_sports",
        price=0.0,
        usd=0.0,
    )
    # Hour 13: no trades at all -> omitted from hourly series.

    hourly = run_kpi(
        store,
        KpiQuery(
            kpi="volume_share",
            grain="hour",
            window=(H, H + timedelta(hours=4)),
            as_of=AS_OF,
            filters={"category": "Weather"},
        ),
    )
    assert len(hourly) == 3
    assert hourly[0] == (H, pytest.approx(0.0))
    assert hourly[1] == (H + timedelta(hours=1), pytest.approx(10.0 / 60.0))
    assert hourly[2] == (H + timedelta(hours=2), None)

    # Total grain with positive denominator and zero matching slice -> 0.0.
    tot_zero = run_kpi(
        store,
        KpiQuery(
            kpi="volume_share",
            grain="total",
            window=(H, H + timedelta(hours=1)),
            as_of=AS_OF,
            filters={"category": "Weather"},
        ),
    )
    assert tot_zero == [(pytest.approx(0.0),)]

    # Total grain with zero denominator -> None.
    tot_zero_den = run_kpi(
        store,
        KpiQuery(
            kpi="volume_share",
            grain="total",
            window=(H + timedelta(hours=2), H + timedelta(hours=3)),
            as_of=AS_OF,
            filters={"category": "Weather"},
        ),
    )
    assert tot_zero_den == [(None,)]

    # Total grain on empty window -> None.
    tot_empty = run_kpi(
        store,
        KpiQuery(
            kpi="volume_share",
            grain="total",
            window=(H + timedelta(hours=3), H + timedelta(hours=4)),
            as_of=AS_OF,
            filters={"category": "Weather"},
        ),
    )
    assert tot_empty == [(None,)]


def test_share_with_group_by_never_emits_null_segment(
    store: duckdb.DuckDBPyConnection,
) -> None:
    # Hour 10 has only a SELL trade; filtering to BUY matches nothing in hour 10.
    _insert_trade(
        store, "t1", H + timedelta(minutes=5), condition_id="c_sports", usd=50.0, side="SELL"
    )
    _insert_trade(
        store,
        "t2",
        H + timedelta(hours=1, minutes=5),
        condition_id="c_sports",
        usd=40.0,
        side="BUY",
    )
    _insert_trade(
        store,
        "t3",
        H + timedelta(hours=1, minutes=10),
        condition_id="c_weather",
        usd=10.0,
        side="BUY",
    )

    hourly = run_kpi(
        store,
        KpiQuery(
            kpi="volume_share",
            grain="hour",
            window=(H, H + timedelta(hours=2)),
            as_of=AS_OF,
            filters={"side": "buy"},
            group_by="category",
        ),
    )
    assert hourly == [
        (H + timedelta(hours=1), "Sports", pytest.approx(0.8)),
        (H + timedelta(hours=1), "Weather", pytest.approx(0.2)),
    ]

    total_empty_slice = run_kpi(
        store,
        KpiQuery(
            kpi="volume_share",
            grain="total",
            window=(H, H + timedelta(hours=1)),
            as_of=AS_OF,
            filters={"side": "buy"},
            group_by="category",
        ),
    )
    assert total_empty_slice == []
