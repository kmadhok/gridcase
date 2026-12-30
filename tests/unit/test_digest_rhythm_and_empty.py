"""digest.rhythm partial-hour/gap handling and digest guards for empty periods or failed cards."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from gridcase.digest import build_digest, headline
from gridcase.store.db import connect
from gridcase.tools.base import ToolError, run_tool
from tests.polymarket_synth import add_trades


def test_digest_rhythm_excludes_partial_first_hour_from_numerator_and_denominator(
    tmp_path: Path,
) -> None:
    conn = connect(tmp_path / "rhythm_partial.duckdb")
    try:
        # Record begins mid-hour on Thursday 2026-10-01 19:37 -> record_start is 20:00.
        # Full Thursday 19:00 a week later has $100; the partial hour had $500.
        add_trades(
            conn,
            [
                {"ts": datetime(2026, 10, 1, 19, 37), "wallet": "w1", "usd": 500.0},
                {"ts": datetime(2026, 10, 8, 19, 10), "wallet": "w1", "usd": 100.0},
            ],
        )
        r = run_tool(
            conn,
            "digest.rhythm",
            {"window": [datetime(2026, 10, 1, 0, 0), datetime(2026, 10, 9, 0, 0)]},
            datetime(2026, 10, 9, 1, 0),
        ).output
        thu_19 = r["grid"][3]["hours"][19]
        assert thu_19 == pytest.approx(100.0)
    finally:
        conn.close()


def test_digest_rhythm_excludes_collector_gaps_known_at_as_of(tmp_path: Path) -> None:
    conn = connect(tmp_path / "rhythm_gaps.duckdb")
    try:
        # Full record from Thu 2026-10-01 00:00 through Fri 2026-10-09 00:00.
        # Thu 10:00 on Oct 1 has $200; Thu 10:00 on Oct 8 has a collector gap (partial $20).
        # Fri 11:00 on Oct 2 has a gap, and it's the only covered Fri 11:00 -> must be None.
        add_trades(
            conn,
            [
                {"ts": datetime(2026, 10, 1, 0, 0), "wallet": "w0", "usd": 10.0},
                {"ts": datetime(2026, 10, 1, 10, 15), "wallet": "w1", "usd": 200.0},
                {"ts": datetime(2026, 10, 8, 10, 5), "wallet": "w1", "usd": 20.0},
            ],
        )
        conn.executemany(
            "INSERT INTO collector_gaps VALUES (?, ?, ?)",
            [
                (
                    datetime(2026, 10, 8, 10, 10),
                    datetime(2026, 10, 8, 10, 50),
                    datetime(2026, 10, 8, 11, 0),
                ),
                (
                    datetime(2026, 10, 2, 11, 0),
                    datetime(2026, 10, 2, 12, 0),
                    datetime(2026, 10, 2, 12, 5),
                ),
            ],
        )
        r = run_tool(
            conn,
            "digest.rhythm",
            {"window": [datetime(2026, 10, 1, 0, 0), datetime(2026, 10, 9, 0, 0)]},
            datetime(2026, 10, 9, 1, 0),
        ).output
        # Thu 10:00 averages only the 1 covered Thursday ($200), excluding the gapped Thu Oct 8.
        assert r["grid"][3]["hours"][10] == pytest.approx(200.0)
        # Fri 11:00 had only one slot (Oct 2) and it overlapped a gap -> unknown (None).
        assert r["grid"][4]["hours"][11] is None
    finally:
        conn.close()


def test_build_digest_handles_empty_periods_and_failed_cards_without_keyerror(
    tmp_path: Path,
) -> None:
    conn = connect(tmp_path / "empty_digest.duckdb")
    try:
        # One trade 6 days earlier so p=2 (current Oct 8-10, previous Oct 6-8), both empty.
        add_trades(conn, [{"ts": datetime(2026, 10, 4, 10, 0), "wallet": "w1", "usd": 50.0}])
        d = build_digest(conn, date(2026, 10, 10), datetime(2026, 10, 10, 0, 30))
        shift = next(c for c in d["cards"] if c["id"] == "share_shift")
        assert shift["sentence"]["text"]
        assert d["headline"] is not None

        # Simulate share_shift, movers, and odds_swings failing: headline falls back cleanly.
        fallback = {"text": "fallback", "receipt_ids": [], "tier": "inferred"}
        failed_cards: dict[str, dict[str, Any]] = {
            cid: {
                "id": cid,
                "data": {},
                "insufficient": True,
                "sentence": {"text": "failed", "receipt_ids": [], "tier": "inferred"},
            }
            for cid in ("share_shift", "movers", "odds_swings")
        }
        assert headline(failed_cards, "this week", fallback) == {**fallback, "card": "totals"}

        # End-to-end build_digest with share_shift raising ToolError.
        real_run_tool = run_tool

        def fail_share_shift(c: Any, name: str, *args: Any, **kwargs: Any) -> Any:
            if name == "digest.share_shift":
                raise ToolError("simulated failure")
            return real_run_tool(c, name, *args, **kwargs)

        with patch("gridcase.digest.run_tool", side_effect=fail_share_shift):
            d2 = build_digest(
                conn, date(2026, 10, 10), datetime(2026, 10, 10, 0, 30) + timedelta(minutes=1)
            )
        assert d2["headline"] is not None
    finally:
        conn.close()
