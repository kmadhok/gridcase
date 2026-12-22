"""dbt warehouse models stay in UTC regardless of the host's local timezone."""

from __future__ import annotations

import gzip
import json
import os
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb
import pytest
from dbt.cli.main import dbtRunner

from gridcase.config import ROOT
from gridcase.ingest.export import export_markets
from gridcase.ingest.polymarket_load import load_raw
from gridcase.store.db import connect

DBT_DIR = ROOT / "dbt"


def test_dbt_warehouse_preserves_utc_day_and_hour_under_non_utc_tz(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = tmp_path / "raw"
    trades = [
        # 2026-10-01 23:10 UTC ($100) and 2026-10-02 01:10 UTC ($200).
        # Under America/New_York (UTC-4 in October), 01:10 UTC shifts to Oct 1 21:10 if
        # DuckDB's session TimeZone is not pinned to UTC.
        (datetime(2026, 10, 1, 23, 10), "w1", 200.0, 0.5, "tx1"),
        (datetime(2026, 10, 2, 1, 10), "w2", 400.0, 0.5, "tx2"),
    ]
    for ts, wallet, size, price, tx in trades:
        hour_file = raw / "trades" / f"{ts:%Y/%m/%d/%H}.jsonl.gz"
        hour_file.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(hour_file, "wt") as f:
            f.write(
                json.dumps(
                    {
                        "proxyWallet": wallet,
                        "side": "BUY",
                        "asset": "a1",
                        "conditionId": "c1",
                        "size": size,
                        "price": price,
                        "timestamp": int(ts.replace(tzinfo=UTC).timestamp()),
                        "title": "Match",
                        "slug": "match",
                        "eventSlug": "ev",
                        "outcome": "Yes",
                        "transactionHash": tx,
                        "collected_at": (ts + timedelta(minutes=1)).replace(tzinfo=UTC).isoformat(),
                    }
                )
                + "\n"
            )

    app = connect(tmp_path / "app.duckdb")
    load_raw(app, raw)
    app.execute(
        "INSERT INTO markets VALUES ('c1', 'Match', 'ev', 'Event', 'Sports', 'sports', ?)",
        [datetime(2026, 10, 2, 2, 0)],
    )
    export_markets(app, tmp_path / "exports" / "markets.parquet")
    app_days = app.execute(
        "SELECT CAST(ts AS DATE), sum(usd), count(*) FROM trades GROUP BY 1 ORDER BY 1"
    ).fetchall()
    app_hours = app.execute(
        "SELECT date_trunc('hour', ts), sum(usd) FROM trades GROUP BY 1 ORDER BY 1"
    ).fetchall()
    app.close()

    warehouse = tmp_path / "warehouse.duckdb"
    monkeypatch.setenv("MARKETCASE_RAW", str(raw))
    monkeypatch.setenv("MARKETCASE_EXPORTS", str(tmp_path / "exports"))
    monkeypatch.setenv("MARKETCASE_WAREHOUSE", str(warehouse))

    prev_tz = os.environ.get("TZ")
    monkeypatch.setenv("TZ", "America/New_York")
    if hasattr(time, "tzset"):
        time.tzset()
    try:
        res = dbtRunner().invoke(
            ["build", "--project-dir", str(DBT_DIR), "--profiles-dir", str(DBT_DIR), "--quiet"]
        )
        assert res.success, res.exception or res.result
    finally:
        if prev_tz is None:
            monkeypatch.delenv("TZ", raising=False)
        else:
            monkeypatch.setenv("TZ", prev_tz)
        if hasattr(time, "tzset"):
            time.tzset()

    wh = duckdb.connect(str(warehouse))
    try:
        dbt_days = wh.execute(
            "SELECT day, volume_usd, trades FROM main_marts.metrics_daily ORDER BY day"
        ).fetchall()
        dbt_hours = wh.execute(
            "SELECT hour, volume_usd FROM main_marts.metrics_hourly_by_category ORDER BY hour"
        ).fetchall()
    finally:
        wh.close()

    assert dbt_days == app_days == [(date(2026, 10, 1), 100.0, 1), (date(2026, 10, 2), 200.0, 1)]
    assert (
        dbt_hours
        == app_hours
        == [
            (datetime(2026, 10, 1, 23, 0), 100.0),
            (datetime(2026, 10, 2, 1, 0), 200.0),
        ]
    )
