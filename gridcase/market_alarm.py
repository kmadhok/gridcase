"""The MarketCase KPI alarm: plain statistics on each watched series (ontology/watch.yaml).

Each of the latest complete hours is compared with the same hour of the day on previous days
(log scale for volumes and counts). An alarm is `min_run` hours in a row beyond `k_sigma` on
the same side, or one hour beyond `single_hour_sigma`. Hours the collector missed are never
judged or used as history: recorded gaps, and hours past where the record is known complete (the
newest trade we hold, or the collector's mark if earlier: it was down, or is still catching up
newest-first, so an empty hour is unknown, not zero). With too little history the status is
"learning"; when the latest hours are all unknown, "stale". The result is a receipt (tool
"kpi.alarm") carrying the compiled KPI query, leak-free at its as_of.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cache
from typing import Any, Literal

import duckdb
import yaml
from pydantic import BaseModel, Field

from gridcase.config import ONTOLOGY_DIR
from gridcase.ledger.schema import Receipt
from gridcase.semantic.kpis import (
    FilterValue,
    KpiQuery,
    Measure,
    Nested,
    compile_kpi,
    load_kpis,
    segment_label,
)
from gridcase.store.db import evidence_generation
from gridcase.tools.base import rows_hash

HOUR = timedelta(hours=1)


class WatchedSeries(BaseModel):
    kpi: str
    filters: dict[str, FilterValue] = Field(default_factory=dict)
    group: Literal["team", "behaviour", "category"] | None = None  # where the Now page shows it

    @property
    def tile_group(self) -> str:
        return self.group or ("category" if "category" in self.filters else "team")

    @property
    def segment(self) -> str:
        """The case's `entity`: 'all' or 'category=Sports'."""
        return segment_label(self.filters)

    @property
    def label(self) -> str:
        return self.kpi if not self.filters else f"{self.kpi} · {self.segment}"


class WatchParams(BaseModel):
    lookback_days: int = 28
    min_history_days: int = 3
    recent_hours: int = 6
    settle_minutes: int = 15
    k_sigma: float = 3.0
    min_run: int = 2
    single_hour_sigma: float = 5.0
    log_scale: list[str] = Field(default_factory=list)
    min_sd: dict[str, float] = Field(default_factory=lambda: {"log": 0.05, "linear": 0.01})
    warmup_days: dict[str, int] = Field(default_factory=dict)


@cache
def load_watch() -> tuple[list[WatchedSeries], WatchParams]:
    doc = yaml.safe_load((ONTOLOGY_DIR / "watch.yaml").read_text())
    return [WatchedSeries(**w) for w in doc["watched"]], WatchParams(**doc["params"])


def _gap_hours(conn: duckdb.DuckDBPyConnection, lo: datetime, hi: datetime) -> set[datetime]:
    out: set[datetime] = set()
    for a, b in conn.execute(
        "SELECT gap_from, gap_to FROM collector_gaps WHERE gap_to > ? AND gap_from < ?", [lo, hi]
    ).fetchall():
        h = a.replace(minute=0, second=0, microsecond=0)
        while h < b:
            out.add(h)
            h += HOUR
    return out


# Settled hours never change: the collector sees a trade within ~15 minutes and the server
# loads every 5, so an hour that ended SETTLED_AFTER ago has all its trades, unless the collector
# was down then (it fills in later). So only hours our record covers are kept: before where it
# is known complete and outside recorded gaps. Values are kept per store and series, and only
# newer hours are queried. Entries carry their computing generation, while per-store range
# watermarks reject snapshots/entries older than an invalidating write. Ingestion records the
# watermark BEFORE COMMIT: no reader can reuse a stale hour in the commit-to-refresh gap.
SETTLED_AFTER = timedelta(hours=1)
_MAX_CACHED = 200_000
_MAX_WATERMARKS = 4096
_cache: dict[tuple[str, str, str, datetime], tuple[int, float | None]] = {}
_watermarks: dict[str, list[tuple[datetime, int]]] = {}
_watermarks_saturated = False
_cache_lock = threading.Lock()


def clear_cache() -> None:
    global _watermarks_saturated
    with _cache_lock:
        _cache.clear()
        _watermarks.clear()
        _watermarks_saturated = False


def _store_watermarks(store: str) -> list[tuple[datetime, int]] | None:
    """Called under _cache_lock. Untracked stores bypass caching when the registry is full."""
    global _watermarks_saturated
    if store not in _watermarks:
        if _watermarks_saturated or sum(map(len, _watermarks.values())) >= _MAX_WATERMARKS:
            # Compaction may free slots later, but this store's invalidations were missed.
            # Never admit an untracked store again until an explicit cache reset.
            _watermarks_saturated = True
            return None
        _watermarks[store] = [(datetime.min, 0)]
    return _watermarks[store]


def _required_generation(store: str, hour: datetime) -> int | None:
    marks = _store_watermarks(store)
    return max(g for t, g in marks if t <= hour) if marks is not None else None


def forget_from(
    t: datetime, *, conn: duckdb.DuckDBPyConnection | None = None, generation: int | None = None
) -> None:
    """Evict changed hours; ingestion also records its upcoming revision before committing.

    The legacy no-connection call evicts all stores after a load/failure. It must not erase
    revision watermarks: old read transactions may still be running, even after eviction.
    """
    store = _store(conn) if conn is not None else None
    with _cache_lock:
        if store is not None and generation is not None:
            marks = _store_watermarks(store)
            if marks is not None:
                # A newer invalidation of a wider range subsumes older marks in that range.
                updated = [(a, g) for a, g in marks if not (a >= t and g <= generation)]
                updated.append((t, generation))
                if (
                    sum(map(len, _watermarks.values())) - len(marks) + len(updated)
                    > _MAX_WATERMARKS
                ):
                    # Compact to a conservative store-wide floor, never forget an old reader.
                    updated = [(datetime.min, max(g for _, g in updated))]
                    t = datetime.min
                _watermarks[store] = updated
        for key in list(_cache):
            if (store is None or key[0] == store) and key[3] >= t:
                _cache.pop(key, None)


def _store(conn: duckdb.DuckDBPyConnection) -> str:
    row = conn.execute(
        "SELECT coalesce(path, database_name) FROM duckdb_databases() "
        "WHERE database_name = current_database()"
    ).fetchone()
    return str(row[0]) if row else ""


# One page refresh checks the same series several times at one as_of within a read transaction
# (the alarm, the Now chart, the catalog's status). Inside shared_reads() a query this thread
# has already run on that snapshot is answered from memory. Outside it every read is fresh.
_shared: ContextVar[dict[tuple[Any, ...], list[tuple[Any, ...]]] | None] = ContextVar(
    "shared_reads", default=None
)


@contextmanager
def shared_reads() -> Iterator[None]:
    token = _shared.set({})
    try:
        yield
    finally:
        _shared.reset(token)


def _rows(
    conn: duckdb.DuckDBPyConnection, sql: str, params: Sequence[Any] = ()
) -> list[tuple[Any, ...]]:
    memo = _shared.get()
    if memo is None:
        return conn.execute(sql, list(params)).fetchall()
    key = (_store(conn), sql, *params)
    if key not in memo:
        memo[key] = conn.execute(sql, list(params)).fetchall()
    return memo[key]


def _hour_values(
    conn: duckdb.DuckDBPyConnection,
    q: KpiQuery,
    series: WatchedSeries,
    as_of: datetime,
    covered: Callable[[datetime], bool],
) -> dict[datetime, float]:
    lo, hi = q.window
    key = (_store(conn), series.kpi, series.segment)
    generation = evidence_generation(conn)

    def settled(h: datetime) -> bool:
        return h + HOUR + SETTLED_AFTER <= as_of and covered(h)

    hours = [lo + i * HOUR for i in range(int((hi - lo) / HOUR))]
    with _cache_lock:

        def reusable(h: datetime) -> bool:
            required = _required_generation(key[0], h)
            entry = _cache.get((*key, h))
            return (
                settled(h)
                and required is not None
                and entry is not None
                and required <= entry[0] <= generation
            )

        first_missing = next((h for h in hours if not reusable(h)), hi)
        out = {h: _cache[(*key, h)][1] for h in hours if h < first_missing}
    if first_missing < hi:
        fresh_q = q.model_copy(update={"window": (first_missing, hi)})
        fresh = {t: v for t, v in _rows(conn, compile_kpi(fresh_q).sql)}
        # Explicit read transactions keep this generation pinned. Autocommit callers may
        # cross an ingestion commit between the generation read and SQL: do not cache that
        # query under the earlier generation. Never hold the cache lock while querying SQL.
        cacheable = evidence_generation(conn) == generation
        for h in hours:
            if h >= first_missing:
                v = fresh.get(h)
                out[h] = None if v is None else float(v)
        if cacheable:
            with _cache_lock:
                for h in hours:
                    required = _required_generation(key[0], h)
                    if (
                        h >= first_missing
                        and settled(h)
                        and required is not None
                        and generation >= required
                    ):
                        entry = _cache.get((*key, h))
                        if entry is not None and entry[0] > generation:
                            continue  # an older snapshot must not overwrite a newer value
                        if len(_cache) >= _MAX_CACHED:
                            _cache.clear()  # keep the watermarks through value-cache eviction
                        _cache[(*key, h)] = (generation, out[h])
    return {h: v for h, v in out.items() if v is not None}


@dataclass
class Hourly:
    """Each complete hour's value next to its usual level for that hour of the day."""

    rows: list[dict[str, Any]]  # t, v, expected, low, high, z (None when not judgeable)
    sql: str
    raw: list[tuple[Any, ...]]
    history_days: int
    gap_hours_skipped: int
    hours_after_data: int  # recent hours past where the record is known complete: not judged
    data_through: datetime | None  # where it is known complete
    judged_from: datetime
    judged_until: datetime
    log_scale: bool


def hourly(
    conn: duckdb.DuckDBPyConnection,
    series: WatchedSeries,
    as_of: datetime,
    p: WatchParams,
    hours: int,
) -> Hourly:
    kpis, _ = load_kpis()
    kpi = kpis[series.kpi]
    log_scale = series.kpi in p.log_scale
    # no trades in an hour means 0, not unknown
    zero_fill = isinstance(kpi, Measure) or (isinstance(kpi, Nested) and kpi.empty_is_zero)

    judged_until = (as_of - timedelta(minutes=p.settle_minutes)).replace(
        minute=0, second=0, microsecond=0
    )
    judged_from = judged_until - timedelta(hours=hours)
    span = _rows(conn, "SELECT min(ts), max(ts) FROM trades_as_of(?)", [as_of])
    first, through = span[0] if span else (None, None)
    mark = conn.execute(
        "SELECT complete_to FROM collector_marks WHERE loaded_at <= ? "
        "ORDER BY loaded_at DESC LIMIT 1",
        [as_of],
    ).fetchone()
    if mark and through is not None:  # no mark yet: a record from before the collector kept one
        through = min(through, mark[0])
    record_start = (
        (
            first
            if first == first.replace(minute=0, second=0, microsecond=0)
            else first.replace(minute=0, second=0, microsecond=0) + HOUR
        )
        if first is not None
        else judged_until
    )
    lo = max(record_start, judged_from - timedelta(days=p.lookback_days))
    hi = max(judged_until, lo + HOUR)
    q = KpiQuery(kpi=series.kpi, grain="hour", window=(lo, hi), as_of=as_of, filters=series.filters)
    compiled = compile_kpi(q)  # the audit query: re-running it reproduces every hour below
    gaps = _gap_hours(conn, lo, judged_until)

    def after_data(h: datetime) -> bool:
        """The record is not known complete past this hour's end: the collector is behind."""
        return through is None or through < h + HOUR

    def covered(h: datetime) -> bool:
        return h not in gaps and not after_data(h)

    values = _hour_values(conn, q, series, as_of, covered)
    raw = sorted(values.items())

    def value_at(h: datetime) -> float | None:
        if h < record_start or not covered(h):
            return None
        v = values.get(h)
        return 0.0 if v is None and zero_fill else v

    def scale(v: float) -> float:
        return math.log1p(max(v, 0.0)) if log_scale else v

    def unscale(x: float) -> float:
        return math.expm1(x) if log_scale else x

    floor = p.min_sd["log" if log_scale else "linear"]
    warm = (judged_until - record_start).days >= p.warmup_days.get(series.kpi, 0)
    rows: list[dict[str, Any]] = []
    history_days = 0
    skipped = 0
    unseen = 0
    h = judged_from
    while h < judged_until:
        v = value_at(h)
        if h in gaps:
            skipped += 1
        elif h >= record_start and after_data(h):
            unseen += 1
        past = [value_at(h - timedelta(days=d)) for d in range(1, p.lookback_days + 1)]
        hist = [scale(x) for x in past if x is not None]
        if h >= record_start:
            history_days = max(history_days, len(hist))
        row: dict[str, Any] = {
            "t": h,
            "v": v,
            "expected": None,
            "low": None,
            "high": None,
            "z": None,
        }
        if len(hist) >= p.min_history_days and warm:
            mean = sum(hist) / len(hist)
            sd = max(math.sqrt(sum((x - mean) ** 2 for x in hist) / len(hist)), floor)
            row["expected"] = unscale(mean)
            row["low"] = (
                max(unscale(mean - p.k_sigma * sd), 0.0) if log_scale else mean - p.k_sigma * sd
            )
            row["high"] = unscale(mean + p.k_sigma * sd)
            if v is not None:
                row["z"] = (scale(v) - mean) / sd
        rows.append(row)
        h += HOUR
    return Hourly(
        rows,
        compiled.sql,
        raw,
        history_days,
        skipped,
        unseen,
        through,
        judged_from,
        judged_until,
        log_scale,
    )


def check_series(
    conn: duckdb.DuckDBPyConnection,
    series: WatchedSeries,
    as_of: datetime,
    params: WatchParams | None = None,
) -> Receipt:
    t0 = time.perf_counter()
    p = params or load_watch()[1]
    hv = hourly(conn, series, as_of, p, p.recent_hours)
    judged = [r for r in hv.rows if r["z"] is not None]
    history_days, skipped = hv.history_days, hv.gap_hours_skipped
    judged_from, judged_until, log_scale = hv.judged_from, hv.judged_until, hv.log_scale
    compiled_sql, rows = hv.sql, hv.raw

    run: list[dict[str, Any]] = []
    best: list[dict[str, Any]] = []
    for j in judged:
        extreme = abs(j["z"]) > p.k_sigma
        continues = (
            run and extreme and j["t"] - run[-1]["t"] == HOUR and (j["z"] > 0) == (run[-1]["z"] > 0)
        )
        run = [*run, j] if continues else ([j] if extreme else [])
        if run and (len(run) >= p.min_run or any(abs(x["z"]) > p.single_hour_sigma for x in run)):
            best = list(run)
    if best:
        status = "alarm"
    elif judged:
        status = "normal"
    else:
        status = "stale" if hv.hours_after_data else "learning"
    focus = best or judged
    worst = max(focus, key=lambda j: abs(j["z"]), default=None)

    def r6(x: float | None) -> float | None:
        return None if x is None else round(float(x), 6)

    output: dict[str, Any] = {
        "series": series.label,
        "kpi": series.kpi,
        "filters": series.filters,
        "status": status,
        "direction": ("up" if best[0]["z"] > 0 else "down") if best else None,
        "run_start": best[0]["t"].isoformat() if best else None,
        "run_end": best[-1]["t"].isoformat() if best else None,
        "run_hours": len(best),
        "worst_hour": worst["t"].isoformat() if worst else None,
        "value": r6(worst["v"]) if worst else None,
        "expected": r6(worst["expected"]) if worst else None,
        "ratio": r6(worst["v"] / worst["expected"]) if worst and worst["expected"] else None,
        "z": r6(worst["z"]) if worst else None,
        "k_sigma": p.k_sigma,
        "history_days": history_days,
        "hours_judged": len(judged),
        "gap_hours_skipped": skipped,
        "hours_after_data": hv.hours_after_data,
        "data_through": hv.data_through.isoformat() if hv.data_through else None,
        "judged_from": judged_from.isoformat(),
        "judged_until": judged_until.isoformat(),
        "log_scale": log_scale,
    }
    return Receipt.build(
        tool="kpi.alarm",
        inputs={
            "kpi": series.kpi,
            "filters": series.filters,
            **p.model_dump(exclude={"log_scale", "warmup_days", "min_sd"}),
        },
        as_of=as_of,
        output=output,
        data_version=None,
        effect_size=output["z"],
        runtime_ms=int((time.perf_counter() - t0) * 1000),
        sql=[{"sql": compiled_sql, "rows_hash": rows_hash(rows)}],
    )


def series_view(
    conn: duckdb.DuckDBPyConnection, series: WatchedSeries, as_of: datetime, hours: int = 48
) -> dict[str, Any]:
    """What the Now page draws: the last `hours` complete hours against their usual band, and
    the alarm's verdict on the latest ones."""
    p = load_watch()[1]
    kpis, _ = load_kpis()
    verdict = check_series(conn, series, as_of, p).output
    hv = hourly(conn, series, as_of, p, hours)
    latest = next((r for r in reversed(hv.rows) if r["v"] is not None), None)
    return {
        "series": series.label,
        "kpi": series.kpi,
        "label": kpis[series.kpi].label,
        "unit": kpis[series.kpi].unit,
        "segment": series.segment,
        "group": series.tile_group,
        "filters": series.filters,
        "status": verdict["status"],
        "direction": verdict["direction"],
        "ratio": verdict["ratio"],
        "history_days": verdict["history_days"],
        "latest": None
        if latest is None
        else {"t": latest["t"].isoformat(), "value": latest["v"], "usual": latest["expected"]},
        "as_of": as_of.isoformat(),
        "sql": hv.sql,  # the audit query: re-running it reproduces every hour below
        "points": [
            {
                "t": r["t"].isoformat(),
                "value": r["v"],
                "usual": r["expected"],
                "low": r["low"],
                "high": r["high"],
            }
            for r in hv.rows
        ],
    }
