"""Bounded, read-only checks selected after the planned breakdowns have run."""

from __future__ import annotations

from datetime import datetime
from statistics import mean
from time import monotonic
from typing import Any

import duckdb

from gridcase.ledger.schema import Receipt
from gridcase.semantic.kpis import KpiQuery
from gridcase.tools.base import ToolCtx, ToolError
from gridcase.tools.compare import kpi_compare, kpi_total
from gridcase.tools.registry import KpiWindow, Window


def covered(conn: duckdb.DuckDBPyConnection, end: datetime, as_of: datetime) -> bool:
    """An active collector can still be catching up. Mirror the alarm's upper bound."""
    mark = conn.execute(
        "SELECT complete_to FROM collector_marks WHERE loaded_at <= ? "
        "ORDER BY loaded_at DESC LIMIT 1",
        [as_of],
    ).fetchone()
    if mark and mark[0] < end:
        return False
    return bool(
        conn.execute("SELECT 1 FROM trades_as_of(?) WHERE ts >= ? LIMIT 1", [as_of, end]).fetchone()
    )


def _receipt(
    ctx: ToolCtx, name: str, inputs: KpiWindow, out: dict[str, Any], start: float
) -> Receipt:
    return Receipt.build(
        tool="investigation." + name,
        inputs=inputs.model_dump(mode="json"),
        as_of=ctx.as_of,
        output=out,
        data_version=ctx.data_version(),
        effect_size=None,
        runtime_ms=int(1000 * (monotonic() - start)),
        sql=ctx.sql_log,
    )


def matchups(conn: duckdb.DuckDBPyConnection, compare: Receipt) -> Receipt:
    start = monotonic()
    ctx = ToolCtx(conn, compare.as_of)
    q = KpiWindow.model_validate(compare.inputs)
    q.filters["category"] = "Sports"
    q.kpi = "trades"

    def count(w: Window) -> int:
        rows = ctx.kpi(
            KpiQuery(
                kpi=q.kpi,
                grain="total",
                filters=q.filters,
                group_by="matchup",
                window=w,
                as_of=ctx.as_of,
                limits=q.limits,
            )
        )
        return sum(1 for key, _ in rows if key)

    past = [count(w) for w in ctx.baseline_windows(q.window, q.baseline_days)]
    if not past or not any(past):
        raise ToolError("No comparable dated matchups")
    out = {
        "now": count(q.window),
        "expected": mean(past),
        "baseline_days_used": len(past),
        "lowest_past": min(past),
        "highest_past": max(past),
        "filters": q.filters,
    }
    return _receipt(ctx, "matchups", q, out, start)


def detail(conn: duckdb.DuckDBPyConnection, compare: Receipt, leader: Receipt | None) -> Receipt:
    """Does activity in the implicated segment support the proposed explanation?"""
    start = monotonic()
    ctx = ToolCtx(conn, compare.as_of)
    q = KpiWindow.model_validate(compare.inputs)
    if leader is not None:
        dim, seg = leader.output["dimension"], leader.output["top_segment"]
        if dim not in q.filters and seg:
            q.filters[dim] = seg
    # For turnover, distinguish fill count from average ticket. For a wallet move,
    # measure participation or frequency. For price moves ask how broad trading was.
    primary = q.kpi
    q.kpi = {
        "trades": "active_traders",
        "active_traders": "trades",
        "new_traders": "active_traders",
        "markets_traded": "trades",
        "volume_usd": "trades",
        "avg_trade_usd": "trades",
        "trades_per_trader": "active_traders",
        "returning_share": "active_traders",
    }.get(q.kpi, "volume_usd")
    out, _ = kpi_compare(ctx, q)
    if out["insufficient"] and leader is not None:
        # A newly listed event may have no history. Compare broader activity in the
        # original population, labelled with its own scope, rather than imputing zero.
        return detail(conn, compare, None)
    if out["insufficient"]:
        raise ToolError("No comparable activity")
    if primary in ("volume_usd", "trades", "active_traders", "new_traders", "markets_traded"):
        # Compare the original KPI in the same population. Counts are distinct within
        # this scope, never a sum across markets or an estimate from group weights.
        within, _ = kpi_compare(ctx, q.model_copy(update={"kpi": primary}))
        if within["expected"] is not None:
            out.update(
                primary=primary, primary_now=within["now"], primary_expected=within["expected"]
            )
    return _receipt(ctx, "detail", q, out, start)


def observed(conn: duckdb.DuckDBPyConnection, q: KpiWindow, as_of: datetime) -> Receipt:
    """Measure just the later window. Never impute a missing ratio as zero."""
    start = monotonic()
    ctx = ToolCtx(conn, as_of)
    value = kpi_total(ctx, q.kpi, q.filters, q.window, q.limits)
    if value is None:
        raise ToolError("No later observation")
    return _receipt(ctx, "follow_up", q, {"kpi": q.kpi, "now": value, "filters": q.filters}, start)
