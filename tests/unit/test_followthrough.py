"""End-to-end checks for the second round, including the later comparison."""

from datetime import timedelta
from pathlib import Path

from gridcase.explain.verifier import verify
from gridcase.investigate import investigate, recheck
from gridcase.memory.cases import get_case
from gridcase.planner.llm import FakeLLM
from gridcase.store.db import connect
from tests.polymarket_synth import AS_OF, WINDOW_START, add_market, add_trades, one_market_tripled


def test_event_mix_and_real_followup(market_store: Path) -> None:
    c = connect(market_store)
    add_trades(
        c,
        [
            dict(
                ts=WINDOW_START - timedelta(days=1),
                wallet="w0",
                usd=1.0,
                condition_id="m1",
                event_slug="nba-abc-xyz-2026-10-09",
            )
        ],
    )
    add_market(c, "fight", "Sports", "Boxing final")
    add_trades(
        c,
        [
            dict(
                ts=WINDOW_START,
                wallet=f"fan{i}",
                usd=25.0,
                condition_id="fight",
                event_slug="boxing-abc-def-2026-10-10" + ("-props" if i % 2 else ""),
            )
            for i in range(60)
        ],
    )
    add_trades(
        c,
        [
            dict(
                ts=WINDOW_START,
                wallet="late",
                usd=10.0,
                condition_id="fight",
                event_slug="nba-x-y-2026-10-10",
                collected_at=AS_OF + timedelta(hours=1),
            )
        ],
    )
    case = investigate(c, FakeLLM(), "returning_share", AS_OF)
    assert case.conclusion
    assert case.top_hypothesis == "D3_NEW_TRADERS"
    assert "Boxing final" in case.conclusion.claims[0].text
    assert {x.section for x in case.conclusion.claims} == {
        "verdict",
        "evidence",
        "alternatives",
        "recommendation",
    }
    assert not verify(case.conclusion, {r.receipt_id: r for r in case.receipts}, True)[1]
    assert next(r for r in case.receipts if r.tool == "investigation.matchups").output["now"] == 1
    assert (
        next(r for r in case.receipts if r.tool == "investigation.wallet_mix").output["market_new"]
        == 60
    )
    add_trades(
        c,
        [
            dict(
                ts=WINDOW_START + timedelta(days=1, hours=h, minutes=3),
                wallet="w0",
                usd=15.0,
                condition_id="m1",
            )
            for h in range(7)
        ],
    )
    recheck(c, case.case_id, AS_OF + timedelta(days=1))
    after = get_case(c, case.case_id)
    assert after.conclusion == case.conclusion
    assert after.recheck and "100" in after.recheck["follow_up"]["text"]
    assert after.verdicts["D3_NEW_TRADERS"] == "confirmed"
    c.close()


def test_volume_drills_down(market_store: Path) -> None:
    c = connect(market_store)
    add_trades(c, one_market_tripled())
    case = investigate(c, FakeLLM(), "volume_usd", AS_OF)
    assert case.conclusion and case.conclusion.claims[0].section == "verdict"
    assert any(r.tool == "investigation.detail" for r in case.receipts)
    assert "England vs Czechia" in case.conclusion.claims[0].text
    recheck(c, case.case_id, AS_OF + timedelta(days=1))
    assert "follow_up" not in (get_case(c, case.case_id).recheck or {})
    c.close()


def test_replay_preserves_priors_and_original_cutoff(market_store: Path, tmp_path: Path) -> None:
    from gridcase.memory.cases import CaseRecord
    from gridcase.replay_case import replay

    c = connect(market_store)
    add_trades(
        c, [dict(ts=WINDOW_START, wallet=f"x{i}", usd=10.0, condition_id="m1") for i in range(40)]
    )
    case = investigate(c, FakeLLM(), "returning_share", AS_OF)
    add_trades(
        c,
        [
            dict(
                ts=WINDOW_START + timedelta(days=1, hours=h, minutes=3),
                wallet="w0",
                usd=10.0,
                condition_id="m1",
            )
            for h in range(7)
        ],
    )
    recheck(c, case.case_id, AS_OF + timedelta(days=1))
    # Simulate a historical ledger containing only the original planned checks.
    c.execute("DELETE FROM ledger WHERE tool LIKE 'investigation.%'")
    prior = c.execute("SELECT * FROM learned_priors ORDER BY ALL").fetchall()
    older = get_case(c, case.case_id)
    preview = replay(c, case.case_id)
    assert get_case(c, case.case_id) == older
    path = tmp_path / "previous.json"
    saved = replay(c, case.case_id, path)
    assert CaseRecord.model_validate_json(path.read_text()) == older
    assert saved.conclusion == preview.conclusion == get_case(c, case.case_id).conclusion
    assert c.execute("SELECT * FROM learned_priors ORDER BY ALL").fetchall() == prior
    assert saved.recheck and saved.conclusion
    assert all(
        rid in saved.recheck["old_receipts"]
        for claim in saved.conclusion.claims
        for rid in claim.receipt_ids
    )
    c.close()
