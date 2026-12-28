"""Numeric drilldown for `returning_share` investigations (`investigation.wallet_mix`).

Decomposes a single-UTC-day `kpi.compare` receipt on `returning_share` into:
- actual vs expected active, new and returning wallet counts over the same complete prior
  windows as `kpi.compare`;
- counterfactual shares holding new or returning wallets at their typical level;
- the leading event (`market`) by new wallets in the current window, its active and new wallet
  counts, its typical new wallets on the same prior windows, and the returning share excluding
  every wallet that traded in that event (with no double-counting across markets).

Every database read goes through `ToolCtx.kpi` (compiled semantic-layer SQL at `compare.as_of`);
no handwritten SQL is executed.
"""

from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta
from typing import Any

import duckdb
from pydantic import ValidationError

from gridcase.ledger.schema import Receipt
from gridcase.semantic.kpis import FilterValue, KpiError, KpiQuery, Limit
from gridcase.tools.base import ToolCtx, ToolError, _round
from gridcase.tools.registry import KpiWindow

TOOL_NAME = "investigation.wallet_mix"
DAY = timedelta(days=1)
MAX_BATCH_SPAN = timedelta(days=7)
Window = tuple[datetime, datetime]


def _naive_utc(t: datetime) -> datetime:
    return t.astimezone(UTC).replace(tzinfo=None) if t.tzinfo else t


def _whole_utc_hours(lo: datetime, hi: datetime) -> list[str] | None:
    if lo.minute or lo.second or lo.microsecond or hi.minute or hi.second or hi.microsecond:
        return None
    end_hour = 24 if hi.date() > lo.date() else hi.hour
    return [f"{h:02d}" for h in range(lo.hour, end_hour)]


def _merge_utc_hours(
    filters: dict[str, FilterValue], hours: list[str]
) -> dict[str, FilterValue] | None:
    if "utc_hour" not in filters:
        if len(hours) == 24:
            return dict(filters)
        return {**filters, "utc_hour": hours[0] if len(hours) == 1 else hours}
    existing = filters["utc_hour"]
    allowed = {existing} if isinstance(existing, str) else set(existing)
    merged = [h for h in hours if h in allowed]
    if not merged:
        return None
    return {**filters, "utc_hour": merged[0] if len(merged) == 1 else merged}


def _batch_windows(
    windows: list[Window], max_span: timedelta = MAX_BATCH_SPAN
) -> list[list[Window]]:
    batches: list[list[Window]] = []
    for w in sorted(windows):
        if batches and w[1] - batches[-1][0][0] <= max_span:
            batches[-1].append(w)
        else:
            batches.append([w])
    return batches


def _row_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raise ToolError(f"unexpected day bucket value: {value!r}")


def _trader_counts(
    ctx: ToolCtx,
    filters: dict[str, FilterValue],
    limits: list[Limit],
    window: Window,
) -> tuple[int, int]:
    """Return `(new_wallets, returning_wallets)` for one single-UTC-day window."""
    rows = ctx.kpi(
        KpiQuery(
            kpi="active_traders",
            grain="total",
            window=window,
            as_of=ctx.as_of,
            filters=filters,
            limits=limits,
            group_by="trader_type",
        )
    )
    new_n = 0
    ret_n = 0
    for seg, val in rows:
        count = int(val or 0)
        if seg == "new":
            new_n = count
        elif seg == "returning":
            ret_n = count
    return new_n, ret_n


def _prior_trader_counts(
    ctx: ToolCtx,
    filters: dict[str, FilterValue],
    limits: list[Limit],
    windows: list[Window],
    hours: list[str] | None,
) -> tuple[dict[date, int], dict[date, int]]:
    """Return `(new_by_day, returning_by_day)` across all complete prior windows."""
    new_by_day: dict[date, int] = {w[0].date(): 0 for w in windows}
    ret_by_day: dict[date, int] = {w[0].date(): 0 for w in windows}
    batches = _batch_windows(windows) if hours is not None else [[w] for w in sorted(windows)]

    for batch in batches:
        if len(batch) == 1 or hours is None:
            for w in batch:
                n_w, r_w = _trader_counts(ctx, filters, limits, w)
                d = w[0].date()
                new_by_day[d] = n_w
                ret_by_day[d] = r_w
            continue

        batch_filters = _merge_utc_hours(filters, hours)
        if batch_filters is None:
            continue
        span = (batch[0][0], batch[-1][1])
        valid_dates = {w[0].date() for w in batch}
        rows = ctx.kpi(
            KpiQuery(
                kpi="active_traders",
                grain="day",
                window=span,
                as_of=ctx.as_of,
                filters=batch_filters,
                limits=limits,
                group_by="trader_type",
            )
        )
        for t, seg, val in rows:
            d = _row_date(t)
            if d not in valid_dates:
                continue
            count = int(val or 0)
            if seg == "new":
                new_by_day[d] = count
            elif seg == "returning":
                ret_by_day[d] = count

    return new_by_day, ret_by_day


def _top_new_market(
    ctx: ToolCtx,
    filters: dict[str, FilterValue],
    limits: list[Limit],
    window: Window,
) -> tuple[str, int] | None:
    """Event title with the largest number of new wallets in `window` (ties broken by title)."""
    rows = ctx.kpi(
        KpiQuery(
            kpi="new_traders",
            grain="total",
            window=window,
            as_of=ctx.as_of,
            filters=filters,
            limits=limits,
            group_by="market",
        )
    )
    candidates = [
        (str(seg), int(val))
        for seg, val in rows
        if seg is not None and val is not None and int(val) > 0
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda item: (-item[1], item[0]))
    return candidates[0]


def _prior_market_new(
    ctx: ToolCtx,
    filters: dict[str, FilterValue],
    limits: list[Limit],
    windows: list[Window],
    hours: list[str] | None,
    market: str,
) -> dict[date, int]:
    """New wallet count for `market` on each complete prior window."""
    by_day: dict[date, int] = {w[0].date(): 0 for w in windows}
    market_filters: dict[str, FilterValue] = {**filters, "market": market}
    batches = _batch_windows(windows) if hours is not None else [[w] for w in sorted(windows)]

    for batch in batches:
        if len(batch) == 1 or hours is None:
            for w in batch:
                rows = ctx.kpi(
                    KpiQuery(
                        kpi="new_traders",
                        grain="total",
                        window=w,
                        as_of=ctx.as_of,
                        filters=market_filters,
                        limits=limits,
                    )
                )
                by_day[w[0].date()] = int(rows[0][-1] or 0) if rows else 0
            continue

        batch_filters = _merge_utc_hours(market_filters, hours)
        if batch_filters is None:
            continue
        span = (batch[0][0], batch[-1][1])
        valid_dates = {w[0].date() for w in batch}
        rows = ctx.kpi(
            KpiQuery(
                kpi="new_traders",
                grain="day",
                window=span,
                as_of=ctx.as_of,
                filters=batch_filters,
                limits=limits,
            )
        )
        for t, val in rows:
            d = _row_date(t)
            if d in valid_dates:
                by_day[d] = int(val or 0)

    return by_day


def wallet_mix(conn: duckdb.DuckDBPyConnection, compare: Receipt) -> Receipt:
    """Decompose a single-UTC-day `kpi.compare` receipt on `returning_share`.

    Raises `ToolError` when:
    - `compare.tool != "kpi.compare"` or `compare.inputs` is not a valid `KpiWindow`;
    - `kpi != "returning_share"`;
    - `filters` includes `trader_type` or an invalid dimension/segment/limit;
    - `window` is empty, inverted, or crosses a UTC midnight boundary (end at midnight allowed);
    - no complete prior baseline windows exist (same rules as `kpi.compare`);
    - current window has 0 active wallets (`active == 0`, no denominator);
    - all complete prior windows have 0 active wallets (`expected_active == 0`, no baseline).

    Optional fields may be `None` without raising:
    - `share_typical_new` when `returning + expected_new == 0`;
    - `share_typical_returning` when `expected_returning + new == 0`;
    - `market`, `market_active`, `market_new`, `market_expected_new`, `without_market_share`,
      `without_market_active`, `outside_new`, `expected_outside_new` when `new == 0` (or no
      non-null event title has new wallets);
    - `without_market_share` when every active wallet in the window traded in `market`
      (`active - market_active == 0`).
    """
    t0 = time.perf_counter()
    if compare.tool != "kpi.compare":
        raise ToolError(f"{TOOL_NAME} requires a kpi.compare receipt, got {compare.tool!r}")
    try:
        parsed = KpiWindow.model_validate(compare.inputs)
    except ValidationError as e:
        raise ToolError(f"{TOOL_NAME}: invalid compare inputs: {e.errors()[0]['msg']}") from e
    if parsed.kpi != "returning_share":
        raise ToolError(f"{TOOL_NAME} only supports returning_share, got {parsed.kpi!r}")
    if "trader_type" in parsed.filters:
        raise ToolError(f"{TOOL_NAME} cannot run when filters restrict trader_type")

    lo, hi = _naive_utc(parsed.window[0]), _naive_utc(parsed.window[1])
    if hi <= lo:
        raise ToolError(f"{TOOL_NAME}: window must end after it starts")
    day_start = lo.replace(hour=0, minute=0, second=0, microsecond=0)
    if hi > day_start + DAY:
        raise ToolError(f"{TOOL_NAME} requires a single UTC day window (end at midnight allowed)")

    window: Window = (lo, hi)
    as_of = _naive_utc(compare.as_of)
    ctx = ToolCtx(conn=conn, as_of=as_of)
    windows = ctx.baseline_windows(window, parsed.baseline_days)
    if not windows:
        raise ToolError(f"{TOOL_NAME}: no complete prior baseline windows")

    hours = _whole_utc_hours(lo, hi)

    try:
        new_n, ret_n = _trader_counts(ctx, parsed.filters, parsed.limits, window)
        active_n = new_n + ret_n
        if active_n <= 0:
            raise ToolError(f"{TOOL_NAME}: no active wallets in current window")

        prior_new, prior_ret = _prior_trader_counts(
            ctx, parsed.filters, parsed.limits, windows, hours
        )
        # kpi.compare omits undefined shares (no active wallets in that slice).
        windows = [w for w in windows if prior_new[w[0].date()] + prior_ret[w[0].date()] > 0]
        if not windows:
            raise ToolError(f"{TOOL_NAME}: no baseline active wallets in prior windows")
        n_days = len(windows)
        expected_new = sum(prior_new.values()) / n_days
        expected_ret = sum(prior_ret.values()) / n_days
        expected_active = expected_new + expected_ret

        share = ret_n / active_n
        denom_typ_new = ret_n + expected_new
        share_typical_new = ret_n / denom_typ_new if denom_typ_new > 0 else None
        denom_typ_ret = expected_ret + new_n
        share_typical_returning = expected_ret / denom_typ_ret if denom_typ_ret > 0 else None

        top: tuple[str, int] | None = (
            _top_new_market(ctx, parsed.filters, parsed.limits, window) if new_n > 0 else None
        )

        market: str | None = None
        market_active: int | None = None
        market_new: int | None = None
        market_expected_new: float | None = None
        without_market_active: int | None = None
        without_market_share: float | None = None
        outside_new: int | None = None
        expected_outside_new: float | None = None

        market_sports = False
        if top is not None:
            market, market_new = top
            market_filters: dict[str, FilterValue] = {**parsed.filters, "market": market}
            categories = ctx.kpi(
                KpiQuery(
                    kpi="trades",
                    grain="total",
                    window=window,
                    as_of=ctx.as_of,
                    filters=market_filters,
                    limits=parsed.limits,
                    group_by="category",
                )
            )
            market_sports = any(name == "Sports" and count > 0 for name, count in categories)
            ma_rows = ctx.kpi(
                KpiQuery(
                    kpi="active_traders",
                    grain="total",
                    window=window,
                    as_of=ctx.as_of,
                    filters=market_filters,
                    limits=parsed.limits,
                )
            )
            market_active = int(ma_rows[0][-1] or 0) if ma_rows else 0
            prior_m_new = _prior_market_new(
                ctx, parsed.filters, parsed.limits, windows, hours, market
            )
            market_expected_new = sum(prior_m_new.values()) / n_days

            # Single UTC day: every wallet in `market` is a subset of `active`, and every new
            # wallet in `market` is a subset of `new`, so set subtraction excludes all wallets
            # that traded in `market` from both counts with no double counting.
            without_market_active = active_n - market_active
            outside_new = new_n - market_new
            expected_outside_new = expected_new - market_expected_new
            if without_market_active > 0:
                without_market_share = (without_market_active - outside_new) / without_market_active
    except KpiError as e:
        raise ToolError(f"{TOOL_NAME}: {e}") from e

    output: dict[str, Any] = {
        "active": active_n,
        "new": new_n,
        "returning": ret_n,
        "expected_active": expected_active,
        "expected_new": expected_new,
        "expected_returning": expected_ret,
        "share": share,
        "share_typical_new": share_typical_new,
        "share_typical_returning": share_typical_returning,
        "market": market,
        "market_active": market_active,
        "market_sports": market_sports,
        "market_new": market_new,
        "market_expected_new": market_expected_new,
        "without_market_share": without_market_share,
        "without_market_active": without_market_active,
        "outside_new": outside_new,
        "expected_outside_new": expected_outside_new,
        "baseline_days_used": n_days,
    }
    runtime_ms = int((time.perf_counter() - t0) * 1000)
    return Receipt.build(
        tool=TOOL_NAME,
        inputs=dict(compare.inputs),
        as_of=compare.as_of,
        output=_round(output),
        data_version=ctx.data_version(),
        effect_size=None,
        runtime_ms=runtime_ms,
        sql=ctx.sql_log,
    )
