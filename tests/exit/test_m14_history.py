"""History and future investigations must use the same evidence and cutoffs."""

from datetime import timedelta
from pathlib import Path

import pytest

from gridcase.explain.verifier import verify
from gridcase.history import apply_history, prepare
from gridcase.investigate import investigate, recheck
from gridcase.memory.cases import CaseRecord, get_case, save_case
from gridcase.memory.reexplain import original_receipts
from gridcase.memory.retractions import retract_case
from gridcase.planner.llm import FakeLLM
from gridcase.store.db import connect
from tests.polymarket_synth import AS_OF, WINDOW_START, add_trades, one_market_tripled


def test_closed_case_replay_is_guarded_and_idempotent(market_store: Path, tmp_path: Path) -> None:
    with connect(market_store) as c:
        add_trades(c, one_market_tripled())
        case = investigate(c, FakeLLM(), "volume_usd", AS_OF)
        assert prepare(c, case.case_id) is None
        add_trades(
            c,
            [
                dict(
                    ts=WINDOW_START + timedelta(days=1, hours=h, minutes=3),
                    wallet="a",
                    usd=21,
                    condition_id="m1",
                )
                for h in range(7)
            ],
        )
        recheck(c, case.case_id, AS_OF + timedelta(days=1))
        old = get_case(c, case.case_id)
        assert old.conclusion and old.recheck
        old.conclusion.claims = []
        old.recheck.pop("follow_up")
        old.recheck["old_receipts"] = [
            r.receipt_id for r in original_receipts(old) if not r.tool.startswith("investigation.")
        ]
        c.execute("DELETE FROM ledger WHERE tool LIKE 'investigation.%'")
        save_case(c, old)
        old = get_case(c, case.case_id)
        prior = c.execute("SELECT * FROM learned_priors ORDER BY ALL").fetchall()
        item = prepare(c, case.case_id)
        assert item and get_case(c, case.case_id) == old
        path = tmp_path / "backup.jsonl"
        apply_history(c, [item], path)
        assert CaseRecord.model_validate_json(path.read_text()) == old
        new = get_case(c, case.case_id)
        assert new.conclusion and new.conclusion.claims[0].section == "verdict"
        assert new.recheck and "126" in new.recheck["follow_up"]["text"]
        assert new.receipts[: len(old.receipts)] == old.receipts
        assert not verify(new.conclusion, {r.receipt_id: r for r in original_receipts(new)}, True)[
            1
        ]
        assert new.llm_usage == old.llm_usage and new.plan == old.plan
        assert c.execute("SELECT * FROM learned_priors ORDER BY ALL").fetchall() == prior
        assert prepare(c, case.case_id) is None
        with pytest.raises(ValueError, match="changed"):
            apply_history(c, [item], tmp_path / "again")
        assert get_case(c, case.case_id) == new


@pytest.mark.parametrize("metric", ["volume_usd", "returning_share"])
def test_incomplete_window_is_not_a_trading_signal(
    market_store: Path, tmp_path: Path, metric: str
) -> None:
    with connect(market_store) as c:
        case = investigate(c, FakeLLM(), metric, AS_OF + timedelta(days=1))
        assert case.conclusion and case.conclusion.claims[0].section == "verdict"
        assert "incomplete" in case.conclusion.claims[0].text
        assert case.conclusion.top_hypothesis == "D0_DATA_PROBLEM"
        recheck(c, case.case_id, AS_OF + timedelta(days=2))
        old = get_case(c, case.case_id)
        assert old.conclusion
        old.conclusion.claims = []
        assert old.recheck
        old.top_hypothesis = old.conclusion.top_hypothesis = "D6_BROAD_BASED"
        old.recheck["new_top"] = old.top_hypothesis
        old.verdicts["D6_BROAD_BASED"] = "confirmed"
        old.recheck["verdicts"]["D6_BROAD_BASED"] = "confirmed"
        old.recheck["diffs"]["D6_BROAD_BASED"]["after"] = "confirmed"
        save_case(c, old)
        item = prepare(c, case.case_id)
        assert (
            item
            and item.after.conclusion
            and item.after.conclusion.top_hypothesis == "D0_DATA_PROBLEM"
        )
        assert item.after.top_hypothesis == "D0_DATA_PROBLEM"
        assert item.after.recheck and item.after.recheck["new_top"] == "D0_DATA_PROBLEM"
        assert item.after.verdicts["D6_BROAD_BASED"] == "open"
        assert item.after.recheck["diffs"]["D6_BROAD_BASED"]["after"] == "open"
        with pytest.raises(ValueError, match="Duplicate"):
            apply_history(c, [item, item], tmp_path / "duplicate")
        retract_case(c, case.case_id, "withdrawn")
        assert prepare(c, case.case_id) is None
        with pytest.raises(ValueError, match="changed"):
            apply_history(c, [item], tmp_path / "retracted")
        assert get_case(c, case.case_id) == old


@pytest.mark.parametrize("paid_limit", [0, 10])
def test_hourly_investigations_and_rewrites_keep_evidence(
    market_store: Path, paid_limit: int
) -> None:
    from gridcase.market_alarm import WatchedSeries
    from gridcase.market_watch import watch_markets
    from gridcase.memory.reexplain import reexplain_case
    from tests.unit.test_reexplain import RewriteLLM

    with connect(market_store) as c:
        add_trades(c, one_market_tripled())
        series = WatchedSeries(kpi="volume_usd", filters={"category": "Sports"})
        (cid,) = watch_markets(c, AS_OF, FakeLLM, FakeLLM, paid_limit, watched=[series])
        old = get_case(c, cid)
        assert old.conclusion and old.conclusion.claims[0].section == "verdict"
        assert any(r.tool == "investigation.detail" for r in old.receipts)
        recheck(c, cid, AS_OF + timedelta(days=1))
        reexplain_case(c, RewriteLLM(), cid)
        new = get_case(c, cid)
        assert new.conclusion and new.conclusion.claims[0] == old.conclusion.claims[0]
        assert {v.section for v in new.conclusion.claims} == {
            "verdict",
            "evidence",
            "alternatives",
            "recommendation",
        }
        assert not verify(new.conclusion, {r.receipt_id: r for r in original_receipts(new)}, True)[
            1
        ]


def test_new_wallet_count_cannot_explain_itself(market_store: Path) -> None:
    with connect(market_store) as c:
        add_trades(
            c,
            [
                dict(ts=WINDOW_START, wallet=f"entrant{i}", usd=10, condition_id="m1")
                for i in range(40)
            ],
        )
        case = investigate(c, FakeLLM(), "new_traders", AS_OF)
        assert case.conclusion
        assert not any(
            v.id == "D3_NEW_TRADERS" and v.status == "supported" for v in case.conclusion.ranked
        )
        assert "England vs Czechia" in case.conclusion.claims[0].text
        recheck(c, case.case_id, AS_OF + timedelta(days=1))
        assert get_case(c, case.case_id).verdicts.get("D3_NEW_TRADERS") != "confirmed"


def test_legacy_wallet_driver_and_recheck_precedence(market_store: Path) -> None:
    from gridcase.memory.reexplain import rebuild_ranking

    with connect(market_store) as c:
        add_trades(
            c,
            [dict(ts=WINDOW_START, wallet=f"new{i}", usd=10, condition_id="m1") for i in range(40)],
        )
        case = investigate(c, FakeLLM(), "new_traders", AS_OF)
        recheck(c, case.case_id, AS_OF + timedelta(days=1))
        c.execute("DELETE FROM ledger WHERE tool LIKE 'investigation.%'")
        old = get_case(c, case.case_id)
        assert old.conclusion and old.recheck
        old.conclusion.claims = []
        driver = next(v for v in old.conclusion.ranked if v.id == "D3_NEW_TRADERS")
        driver.status = "supported"
        old.top_hypothesis = "D3_NEW_TRADERS"
        old.verdicts.update(
            D0_DATA_PROBLEM="refuted", D3_NEW_TRADERS="confirmed", D1_ONE_MARKET="superseded"
        )
        save_case(c, old)
        revision = prepare(c, old.case_id)
        assert revision and revision.after.top_hypothesis == "D1_ONE_MARKET"
        assert revision.after.verdicts["D1_ONE_MARKET"] == "confirmed"
        assert revision.after.recheck
        assert revision.after.recheck["diffs"]["D1_ONE_MARKET"]["after"] == "confirmed"
        old.verdicts["D0_DATA_PROBLEM"] = "confirmed"
        save_case(c, old)
        corrected = prepare(c, old.case_id)
        assert corrected and corrected.after.top_hypothesis == "D0_DATA_PROBLEM"
        assert all(
            v.status == "open"
            for v in rebuild_ranking(old, original_receipts(old), {})
            if v.id == driver.id
        )


def test_replay_rejects_changed_leader_from_shorter_history(market_store: Path) -> None:
    import json

    with connect(market_store) as c:
        add_trades(c, one_market_tripled())
        case = investigate(c, FakeLLM(), "volume_usd", AS_OF)
        recheck(c, case.case_id, AS_OF + timedelta(days=1))
        c.execute("DELETE FROM ledger WHERE tool LIKE 'investigation.%'")
        old = get_case(c, case.case_id)
        assert old.conclusion and old.conclusion.top_hypothesis == "D1_ONE_MARKET"
        old.conclusion.claims = []
        save_case(c, old)
        r = next(r for r in original_receipts(old) if r.tool == "by.market")
        r.inputs["baseline_days"] = 3
        r.output["top_share"] = 0.01
        c.execute(
            "UPDATE ledger SET receipt_json=? WHERE receipt_id=?",
            [json.dumps(r.model_dump(mode="json")), r.receipt_id],
        )
        with pytest.raises(ValueError, match="Changed driver evidence"):
            prepare(c, old.case_id)
