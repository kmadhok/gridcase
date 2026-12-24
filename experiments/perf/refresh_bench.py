"""Offline output pin and timing harness for the three refresh_pages builders.

Run from the repository root; see docs/perf/refresh-loop-2026-12-06.md.
Only receipt runtime timers are fixed. Real wall/CPU clocks measure each stage.
"""

# ruff: noqa: E402

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

# config imports must never load a .env, including when this is run outside pytest.
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, os.environ.get("REFRESH_BENCH_SOURCE", str(ROOT)))

import duckdb  # noqa: E402
from fastapi.encoders import jsonable_encoder  # noqa: E402

from gridcase.ask.context import now_context  # noqa: E402
from gridcase.catalog import catalog  # noqa: E402
from gridcase.catalog import clear_value_cache as clear_value_cache
from gridcase.ledger.schema import Receipt  # noqa: E402
from gridcase.ledger.schema import canonical_json as canonical_json
from gridcase.market_alarm import clear_cache as clear_cache  # noqa: E402
from gridcase.market_alarm import load_watch, shared_reads
from gridcase.memory.cases import CaseRecord, save_case  # noqa: E402
from gridcase.server.app import now_payload  # noqa: E402
from gridcase.store.db import MEMORY_LIMIT, evidence_generation  # noqa: E402
from gridcase.store.db import connect as connect
from tests.polymarket_synth import add_market  # noqa: E402

START = datetime(2026, 10, 1)
TIMES = [
    datetime(2026, 10, 13, 14, 20),
    datetime(2026, 10, 13, 14, 25),
    datetime(2026, 10, 13, 15, 1),
    datetime(2026, 10, 14, 14, 20),
]
GOLDEN = ROOT / "experiments/perf/refresh_golden.json"
SEED = 20261206
CATEGORIES = [
    "Sports",
    "Politics",
    "Crypto",
    "Culture",
    "Economy & Finance",
    "Tech & Science",
    "Weather",
    "Other",
]


def build_store(path: Path, trades: int) -> None:
    """Set-based integer PRNG: fixed seed, no Python row-by-row insertion overhead."""
    conn = connect(path)
    try:
        for i in range(512):
            add_market(conn, f"m{i}", CATEGORIES[i % 8], f"Event {i}", f"Question {i}?")
        conn.execute(
            """INSERT INTO trades
            WITH source AS (
                SELECT i, ((i * 1103515245 + ?) % 2147483647) AS n,
                       TIMESTAMP '2026-10-01' +
                           (i * 1209600 // ?) * INTERVAL 1 SECOND AS t
                FROM range(?) r(i)
            ), vals AS (
                SELECT *, 'm' || (n % 512) AS market,
                       list_extract([0.05, 0.40, 0.60, 0.97], 1 + ((n // 512) % 4)) AS p,
                       CAST(25 + n % 300000 AS DOUBLE) / 100 AS dollars
                FROM source
            )
            SELECT 't' || i, t,
                   'w' || CASE WHEN n % 5 = 0 THEN (n % 20000) + (i // 100000) * 20000
                               ELSE n % 20000 END,
                   CASE WHEN n % 2 = 0 THEN 'BUY' ELSE 'SELL' END,
                   dollars / p, p, dollars, market || '-yes', market,
                   'slug', 'event', 'Yes', 'Question?', 'tx' || i,
                   t + CASE WHEN n % 97 = 0 THEN INTERVAL 2 DAY ELSE INTERVAL 2 MINUTE END
            FROM vals ORDER BY i""",
            [SEED, trades, trades],
        )
        # A known outage and coverage marks exercise exclusions, not just happy-path history.
        conn.execute(
            "INSERT INTO collector_gaps VALUES (?, ?, ?)",
            [
                START + timedelta(days=3, hours=8),
                START + timedelta(days=3, hours=9),
                START + timedelta(days=3, hours=10),
            ],
        )
        for at in TIMES:
            conn.execute(
                "INSERT INTO collector_marks VALUES (?, ?)",
                [at - timedelta(minutes=3), at - timedelta(minutes=1)],
            )
        for i in range(3):
            at = TIMES[0] - timedelta(hours=i + 1)
            save_case(
                conn,
                CaseRecord(
                    case_id=f"synthetic-{i}",
                    entity="category=Sports",
                    metric="volume_usd",
                    opened_at=at,
                    as_of=at,
                    state="concluded",
                    season="fall",
                    top_hypothesis="D1_ONE_MARKET",
                ),
            )
        conn.execute("CHECKPOINT")
    finally:
        conn.close()
    if path.stat().st_size >= 1_000_000_000:
        raise RuntimeError("synthetic store exceeds 1 GB")


def refresh(conn: duckdb.DuckDBPyConnection, at: datetime) -> tuple[dict[str, Any], Any]:
    stages: dict[str, dict[str, float]] = {}
    result: dict[str, Any] = {}
    emitted: list[dict[str, Any]] = []
    build = Receipt.build

    def record_receipt(*args: Any, **kwargs: Any) -> Receipt:
        receipt = build(*args, **kwargs)
        emitted.append(receipt.model_dump(mode="json"))
        return receipt

    begin_wall, begin_cpu = time.perf_counter(), time.process_time()
    conn.execute("BEGIN TRANSACTION")
    try:
        evidence_generation(conn)
        with shared_reads(), patch.object(Receipt, "build", side_effect=record_receipt):
            for name, fn in [
                ("now", now_payload),
                ("catalog", catalog),
                ("ask_context", now_context),
            ]:
                wall, cpu = time.perf_counter(), time.process_time()
                value = fn(conn, at)
                if name == "ask_context":
                    context, receipts = value
                    result[name] = context
                    result["receipts"] = {k: v.model_dump(mode="json") for k, v in receipts.items()}
                else:
                    result[name] = jsonable_encoder(value)
                stages[name] = {
                    "wall_ms": (time.perf_counter() - wall) * 1000,
                    "cpu_s": time.process_time() - cpu,
                }
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    stages["total"] = {
        "wall_ms": (time.perf_counter() - begin_wall) * 1000,
        "cpu_s": time.process_time() - begin_cpu,
    }
    result["emitted_receipts"] = emitted
    assert result["ask_context"]["recent_investigations"]
    assert len(result["now"]["series"]) == len(load_watch()[0])
    assert all(s["value"] is not None for s in result["ask_context"]["series"])
    return result, stages


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", action="store_true", help="create pin; refuses overwrite")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--trades", type=int, default=3_000_000)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--negative-control", action="store_true")
    args = parser.parse_args()
    if args.runs < 1 or args.trades < 1:
        parser.error("--runs and --trades must be positive")
    scratch = ROOT / ".perf-tmp"
    scratch.mkdir(exist_ok=True)
    pinned: dict[str, Any] = {}
    samples: dict[str, Any] = {}
    cold_samples: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="refresh-", dir=scratch) as directory:
        path = Path(directory) / "synthetic.duckdb"
        build_store(path, args.trades)
        size = path.stat().st_size
        print(f"store_bytes={size} trades={args.trades}", flush=True)
        conn = connect(path, read_only=True)
        # Replace module clock references, never the actual time module or measuring clocks.
        clock = SimpleNamespace(perf_counter=lambda: 0.0)
        try:
            with (
                patch("gridcase.tools.base.time", clock),
                patch("gridcase.market_alarm.time", clock),
            ):
                for at in TIMES:
                    clear_cache()
                    clear_value_cache()
                    # Existing settled-hour caching can change last-bit row hashes between
                    # cold full-history and warm tail queries. Pin BOTH states separately.
                    cold, cold_timing = refresh(conn, at)
                    expected, _ = refresh(conn, at)
                    timings = []
                    for _ in range(args.runs):
                        result, stages = refresh(conn, at)
                        if canonical_json(result) != canonical_json(expected):
                            raise AssertionError(
                                f"unstable outputs at {at}: {first_difference(expected, result)}"
                            )
                        timings.append(stages)
                    key = at.isoformat()
                    pinned[key] = {"cold": cold, "warm": expected}
                    samples[key] = timings
                    cold_samples[key] = cold_timing
                    print(key, json.dumps(medians(timings)), flush=True)
        finally:
            conn.close()
            clear_cache()
            clear_value_cache()
    if args.negative_control:
        pinned[TIMES[0].isoformat()]["warm"]["ask_context"]["series"][0]["value"] += 1
    payload = (canonical_json(pinned) + "\n").encode()
    if args.record:
        with GOLDEN.open("xb") as f:
            f.write(payload)
    elif payload != GOLDEN.read_bytes():
        raise AssertionError("GOLDEN MISMATCH: page, context or full receipt bytes changed")
    report = {
        "seed": SEED,
        "trades": args.trades,
        "markets": 512,
        "store_bytes": size,
        "memory_limit": MEMORY_LIMIT,
        "duckdb": duckdb.__version__,
        "python": platform.python_version(),
        "runs": args.runs,
        "cache_mode": "separate cold and warm pins; timings are five warm repeats",
        "golden_sha256": hashlib.sha256(payload).hexdigest(),
        "samples": samples,
        "cold_samples": cold_samples,
        "medians": medians([s for runs in samples.values() for s in runs]),
    }
    if args.report:
        args.report.write_text(json.dumps(report, indent=2) + "\n")
    print("GOLDEN", "recorded" if args.record else "identical", report["golden_sha256"], flush=True)
    print("ALL", json.dumps(report["medians"]), flush=True)


def medians(samples: list[Any]) -> dict[str, Any]:
    return {
        stage: {
            unit: statistics.median(s[stage][unit] for s in samples) for unit in samples[0][stage]
        }
        for stage in samples[0]
    }


def first_difference(before: Any, after: Any, path: str = "$") -> str:
    """A short diagnostic; golden comparison itself always compares every byte."""
    if isinstance(before, dict) and isinstance(after, dict) and before.keys() == after.keys():
        for key in before:
            if canonical_json(before[key]) != canonical_json(after[key]):
                return first_difference(before[key], after[key], f"{path}.{key}")
    if isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        for index, (left, right) in enumerate(zip(before, after, strict=True)):
            if canonical_json(left) != canonical_json(right):
                return first_difference(left, right, f"{path}[{index}]")
    return f"{path}: {str(before)[:160]!r} != {str(after)[:160]!r}"


if __name__ == "__main__":
    main()
