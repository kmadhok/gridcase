"""Regression tests ensuring close_case and investigate/recheck use the same learned_priors key."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from gridcase.investigate import PRIOR_SEASON, investigate, recheck
from gridcase.memory.cases import close_case, effective_prior, new_case
from gridcase.planner.context import PlanContext
from gridcase.planner.llm import FakeLLM, LLMUsage
from gridcase.planner.schema import InvestigationPlan
from gridcase.store.db import connect
from tests.polymarket_synth import AS_OF, add_trades, one_market_tripled


def test_close_case_updates_learned_priors_under_metric_and_all_season(tmp_path: Path) -> None:
    conn = connect(tmp_path / "priors.duckdb")
    try:
        before_d1 = effective_prior(conn, "D1_ONE_MARKET", "volume_usd", PRIOR_SEASON)
        before_d0 = effective_prior(conn, "D0_DATA_PROBLEM", "volume_usd", PRIOR_SEASON)
        before_other_kpi = effective_prior(conn, "D1_ONE_MARKET", "active_traders", PRIOR_SEASON)

        case = new_case(
            conn,
            entity="category=Sports",
            metric="volume_usd",
            as_of=datetime(2026, 10, 5, 14),
            state="concluded",
        )
        close_case(
            conn,
            case.case_id,
            {"D1_ONE_MARKET": "confirmed", "D0_DATA_PROBLEM": "refuted", "D4_WHALES": "open"},
        )

        after_d1 = effective_prior(conn, "D1_ONE_MARKET", "volume_usd", PRIOR_SEASON)
        after_d0 = effective_prior(conn, "D0_DATA_PROBLEM", "volume_usd", PRIOR_SEASON)
        assert after_d1.a == before_d1.a + 1 and after_d1.b == before_d1.b
        assert after_d0.a == before_d0.a and after_d0.b == before_d0.b + 1
        assert (
            effective_prior(conn, "D1_ONE_MARKET", "active_traders", PRIOR_SEASON)
            == before_other_kpi
        )

        keys = conn.execute(
            "SELECT template_id, ba, season FROM learned_priors ORDER BY template_id"
        ).fetchall()
        assert keys == [
            ("D0_DATA_PROBLEM", "volume_usd", PRIOR_SEASON),
            ("D1_ONE_MARKET", "volume_usd", PRIOR_SEASON),
        ]
    finally:
        conn.close()


class _RecordingLLM(FakeLLM):
    def __init__(self) -> None:
        super().__init__()
        self.seen_priors: list[dict[str, float]] = []

    def plan(
        self, ctx: PlanContext, feedback: list[str]
    ) -> tuple[InvestigationPlan | None, LLMUsage]:
        self.seen_priors.append(dict(ctx.priors))
        return super().plan(ctx, feedback)


def test_recheck_closed_case_teaches_priors_seen_by_next_investigation(
    market_store: Path,
) -> None:
    conn = connect(market_store)
    try:
        add_trades(conn, one_market_tripled())
        before = effective_prior(conn, "D1_ONE_MARKET", "volume_usd", PRIOR_SEASON)
        llm1 = _RecordingLLM()
        case = investigate(conn, llm1, "volume_usd", AS_OF, filters={"category": "Sports"})
        rec = recheck(conn, case.case_id, AS_OF + timedelta(minutes=10))
        assert rec.verdicts["D1_ONE_MARKET"] == "confirmed"
        assert rec.verdicts["D0_DATA_PROBLEM"] == "refuted"

        after = effective_prior(conn, "D1_ONE_MARKET", "volume_usd", PRIOR_SEASON)
        assert after.a == before.a + 1 and after.b == before.b

        llm2 = _RecordingLLM()
        investigate(
            conn, llm2, "volume_usd", AS_OF + timedelta(minutes=20), filters={"category": "Sports"}
        )
        assert llm2.seen_priors[0]["D1_ONE_MARKET"] == pytest.approx(after.mean())
        assert llm2.seen_priors[0]["D1_ONE_MARKET"] > llm1.seen_priors[0]["D1_ONE_MARKET"]
    finally:
        conn.close()
