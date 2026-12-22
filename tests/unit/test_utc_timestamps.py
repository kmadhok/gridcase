"""UTC timestamp normalization across MCP tools, server, CLI, and semantic compiler."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from mcp import Client

from gridcase.cli import _parse_date
from gridcase.planner.llm import FakeLLM
from gridcase.semantic.kpis import KpiQuery, compile_kpi
from gridcase.server.app import _parse, create_app
from gridcase.store.db import connect
from tests.polymarket_synth import add_trades


def test_server_parse_converts_negative_offsets_and_lowercase_z_to_naive_utc() -> None:
    expected = datetime(2026, 10, 5, 19, 0)
    for raw in (
        "2026-10-05T14:00:00-05:00",
        "2026-10-05 14:00:00-05:00",
        "2026-10-05T21:00:00+02:00",
        "2026-10-05T19:00:00Z",
        "2026-10-05T19:00:00z",
        "2026-10-05T19:00:00",
    ):
        parsed = _parse(raw)
        assert parsed == expected, raw
        assert parsed.tzinfo is None, raw


def test_cli_parse_date_keeps_naive_utc_and_converts_offsets(monkeypatch: Any) -> None:
    # Even when the host is in a non-UTC zone, naive ISO input means UTC and offsets convert.
    import os
    import time

    prev_tz = os.environ.get("TZ")
    monkeypatch.setenv("TZ", "America/New_York")
    if hasattr(time, "tzset"):
        time.tzset()
    try:
        assert _parse_date("2026-10-05T14:00:00") == datetime(2026, 10, 5, 14, 0)
        assert _parse_date("2026-10-05T14:00:00").tzinfo is None
        assert _parse_date("2026-10-05T14:00:00-05:00") == datetime(2026, 10, 5, 19, 0)
        assert _parse_date("2026-10-05 14:00:00-05:00") == datetime(2026, 10, 5, 19, 0)
        assert _parse_date("2026-10-05T19:00:00Z") == datetime(2026, 10, 5, 19, 0)
        assert _parse_date("2026-10-05") == datetime(2026, 10, 5, 0, 0)
    finally:
        if prev_tz is None:
            monkeypatch.delenv("TZ", raising=False)
        else:
            monkeypatch.setenv("TZ", prev_tz)
        if hasattr(time, "tzset"):
            time.tzset()


def test_compile_kpi_converts_aware_datetimes_to_utc() -> None:
    edt = timezone(timedelta(hours=-4))
    q = KpiQuery(
        kpi="volume_usd",
        grain="total",
        window=(datetime(2026, 10, 5, 10, 0, tzinfo=edt), datetime(2026, 10, 5, 11, 0, tzinfo=edt)),
        as_of=datetime(2026, 10, 5, 12, 0, tzinfo=edt),
    )
    sql = compile_kpi(q).sql
    assert "TIMESTAMP '2026-10-05 14:00:00'" in sql
    assert "TIMESTAMP '2026-10-05 15:00:00'" in sql
    assert "TIMESTAMP '2026-10-05 16:00:00'" in sql


def test_mcp_tools_accept_iso_z_and_offset_timestamps_in_window_and_as_of(tmp_path: Path) -> None:
    db_path = tmp_path / "tz.duckdb"
    conn = connect(db_path)
    add_trades(
        conn,
        [
            {
                "ts": datetime(2026, 10, 5, 14, 15),
                "wallet": "w1",
                "usd": 250.0,
                "collected_at": datetime(2026, 10, 5, 14, 16),
            }
        ],
    )
    conn.close()

    app = create_app(db_path=db_path, token="t", llm_factory=FakeLLM, drain_interval_s=None)
    try:

        async def drive() -> tuple[dict[str, Any], dict[str, Any]]:
            async with Client(app.state.mcp) as client:
                cmp_res = await client.call_tool(
                    "tool_kpi_compare",
                    {
                        "inputs": {
                            "kpi": "volume_usd",
                            "window": ["2026-10-05T14:00:00Z", "2026-10-05T15:00:00Z"],
                        },
                        "as_of": "2026-10-05T11:00:00-05:00",
                    },
                )
                assert not cmp_res.is_error, cmp_res.content
                cov_res = await client.call_tool(
                    "tool_data_coverage",
                    {
                        "inputs": {
                            "window": ["2026-10-05T10:00:00-04:00", "2026-10-05T11:00:00-04:00"],
                        },
                        "as_of": "2026-10-05T16:00:00Z",
                    },
                )
                assert not cov_res.is_error, cov_res.content
                return dict(cmp_res.structured_content or {}), dict(
                    cov_res.structured_content or {}
                )

        cmp_out, cov_out = asyncio.run(drive())
        assert cmp_out["output"]["now"] == 250.0
        assert cmp_out["as_of"] == "2026-10-05T16:00:00"
        assert cov_out["output"]["empty_hours"] == 0
    finally:
        app.state.conn.close()
