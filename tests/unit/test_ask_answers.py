"""Offline regressions for captured Now answers and bounded arithmetic verification."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from gridcase.ask.context import now_context
from gridcase.ask.engine import answer_question
from gridcase.ask.llm import FakeAsker
from gridcase.ask.schema import Answer
from gridcase.explain.schema import Claim, Conclusion
from gridcase.explain.verifier import verify
from gridcase.ledger.schema import Receipt
from gridcase.planner.llm import LLMUsage
from gridcase.store.db import connect
from gridcase.tools.base import ToolError
from tests.polymarket_synth import AS_OF


def rec(output: dict[str, Any]) -> Receipt:
    return Receipt.build("kpi.compare", {"kpi": "volume_usd"}, AS_OF, output, None, None, 0, [])


def check(
    text: str, receipts: list[Receipt], *, derived: bool = True
) -> tuple[Conclusion, list[str]]:
    claim = Claim(text=text, receipt_ids=[r.receipt_id for r in receipts], tier="derived")
    return verify(
        Conclusion(case_id="ask", top_hypothesis=None, ranked=[], claims=[claim]),
        {r.receipt_id: r for r in receipts},
        allow_derivations=derived,
    )


@pytest.mark.parametrize(
    "text",
    [
        "Volume is about 2.4 times usual.",
        "Volume is about 2.4 x usual.",
        "Volume is 136% higher than usual.",
        "Volume rose by $5,032.",
    ],
)
def test_comparison_arithmetic_and_precision(text: str) -> None:
    kept, dropped = check(text, [rec({"now": 8732, "expected": 3700})])
    assert len(kept.claims) == 1 and dropped == []


def test_share_uses_a_complete_sibling_column_and_totals_can_be_rounded() -> None:
    r = rec({"segments": [{"now": 8732}, {"now": 3700}, {"now": 2300}]})
    assert len(check("Sports has about 59% of volume.", [r])[0].claims) == 1
    assert len(check("Combined total volume is $14.7k.", [r])[0].claims) == 1


@pytest.mark.parametrize(
    "text",
    [
        "Volume is 9.8 times usual.",
        "Volume is $2.4.",  # a ratio is not a dollar value
        "Volume rose by 319%.",
        "Volume was $123,456.",
        "Sports has 83% of volume.",  # no arbitrary subset sums
    ],
)
def test_fabrications_still_fail(text: str) -> None:
    kept, dropped = check(text, [rec({"now": 8732, "expected": 3700})])
    assert kept.claims == [] and len(dropped) == 1


def test_uncited_operands_metadata_and_zero_denominators_are_not_arithmetic() -> None:
    a, b = rec({"now": 8732}), rec({"expected": 3700})
    claim = Claim(text="Volume is 2.4 times usual.", receipt_ids=[a.receipt_id])
    _, dropped = verify(
        Conclusion(case_id="ask", top_hypothesis=None, ranked=[], claims=[claim]),
        {r.receipt_id: r for r in [a, b]},
        allow_derivations=True,
    )
    assert len(dropped) == 1
    assert check("Volume is 3.5 times usual.", [rec({"baseline_days": 7, "n": 2})])[1]
    assert check("Volume is 8.7 times usual.", [rec({"now": 8732, "expected": 0})])[1]


def test_investigation_verification_does_not_change() -> None:
    assert check(
        "Volume is 2.4 times usual.", [rec({"now": 8732, "expected": 3700})], derived=False
    )[1]


class SequenceAsker(FakeAsker):
    def __init__(self, answers: list[Answer | None]) -> None:
        super().__init__()
        self.answers = answers
        self.contexts: list[dict[str, Any]] = []

    def ask(
        self, question: str, context: dict[str, Any], *args: Any
    ) -> tuple[Answer | None, LLMUsage]:
        self.contexts.append(context)
        self.calls += 1
        return self.answers.pop(0), LLMUsage(input_tokens=10, output_tokens=5, cost_usd=0.01)


def bad() -> Answer:
    return Answer(sentences=[Claim(text="Volume was $987,654,321.", receipt_ids=["missing"])])


@pytest.mark.parametrize("second", ["valid", "dropped", "missing", "refused"])
def test_empty_answer_retries_once_and_sums_cost(
    second: str, caplog: pytest.LogCaptureFixture
) -> None:
    r = rec({"now": 8732, "expected": 3700})
    valid = Answer(sentences=[Claim(text="Volume was $8,732.", receipt_ids=[r.receipt_id[:8]])])
    choices = {"valid": valid, "dropped": bad(), "missing": None, "refused": Answer(refused=True)}
    asker = SequenceAsker([bad(), choices[second]])
    with caplog.at_level(logging.INFO, logger="gridcase"):
        result = answer_question(
            asker,
            "PRIVATE QUESTION",
            context={"page": "now"},
            receipts={r.receipt_id: r},
            run_check=None,
        )
    assert asker.calls == 2 and result.usage.cost_usd == 0.02
    assert result.usage.input_tokens == 20 and result.usage.output_tokens == 10
    assert not result.refused
    if second == "valid":
        assert result.sentences[0].receipt_ids == [r.receipt_id] and result.dropped == 0
    else:
        assert result.sentences == [] and result.dropped == 1
    assert "unknown receipt" in str(asker.contexts[1]["verification_feedback"])
    assert "987,654,321" in str(asker.contexts[1]["verification_feedback"])
    assert "PRIVATE QUESTION" not in caplog.text and "ask verification" in caplog.text
    assert "unknown receipt" in caplog.text


@pytest.mark.parametrize(
    "answer",
    [Answer(refused=True), Answer(), Answer(sentences=[Claim(text="The record is still young.")])],
)
def test_refusals_and_non_dropped_answers_do_not_retry(answer: Answer) -> None:
    asker = SequenceAsker([answer])
    result = answer_question(asker, "q", context={}, receipts={}, run_check=None)
    assert asker.calls == 1 and result.dropped == 0


def test_expired_question_does_not_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [0.0]
    monkeypatch.setattr("gridcase.ask.engine.time.perf_counter", lambda: clock[0])

    class SlowAsker(SequenceAsker):
        def ask(self, *args: Any, **kwargs: Any) -> tuple[Answer | None, LLMUsage]:
            clock[0] += 89
            return super().ask(*args, **kwargs)

    asker = SlowAsker([bad()])
    result = answer_question(asker, "q", context={}, receipts={}, run_check=None, deadline=85)
    assert asker.calls == 1 and result.sentences == []


def test_every_now_series_has_citable_values_and_derived_comparisons(market_store: Path) -> None:
    conn = connect(market_store)
    try:
        ctx, pool = now_context(conn, AS_OF)
    finally:
        conn.close()
    for series in ctx["series"]:
        matches = [r for rid, r in pool.items() if rid.startswith(series["cite_as"])]
        assert len(matches) == 1
        r = matches[0]
        assert r.output["value"] == series["value"]
        assert r.output["expected"] == series["usual"]
        assert r.output["ratio_to_usual"] == series["ratio_to_usual"]
        assert r.output["pct_change"] == series["pct_change"]
        assert "worst_hour" in r.output


@pytest.mark.parametrize("phase", ["before", "after_final"])
def test_captured_answers_replay_without_network(phase: str) -> None:
    fixture = Path(__file__).parents[1] / "fixtures" / "ask_answers"
    rows = json.loads((fixture / f"{phase}.json").read_text())["rows"]
    extra = json.loads((fixture / "before_extra.json").read_text())["rows"]
    if phase == "after_final":
        rows[2] = json.loads((fixture / "after_sports.json").read_text())["rows"][0]
    if phase == "before":
        rows[2] = extra[0]  # original Sports request timed out; retain it in the capture
    for row in rows[:5]:
        answer = Answer.model_validate(row["attempts"][0]["answer"])
        pool = {r.receipt_id: r for r in map(Receipt.model_validate, row["receipts"])}

        def reply(_: list[Receipt], a: Answer = answer) -> Answer:
            return a

        result = answer_question(
            FakeAsker(answer=reply),
            row["question"],
            context={},
            receipts=pool,
            run_check=None,
        )
        assert any(c.receipt_ids for c in result.sentences), row["question"]
        assert all(rid in pool for c in result.sentences for rid in c.receipt_ids)


def test_real_summed_category_share_is_recovered_but_wrong_hourly_citations_are_not() -> None:
    fixture = Path(__file__).parents[1] / "fixtures" / "ask_answers"
    extra = json.loads((fixture / "before_extra.json").read_text())["rows"]
    row = extra[-1]
    answer = Answer.model_validate(row["attempts"][0]["answer"])
    pool = {r.receipt_id: r for r in map(Receipt.model_validate, row["receipts"])}
    result = answer_question(
        FakeAsker(answer=lambda _: answer),
        row["question"],
        context={},
        receipts=pool,
        run_check=None,
    )
    assert result.dropped == 0 and result.sentences[0].text == answer.sentences[0].text
    # The original overall answer cites a six-hour receipt for hourly values.
    row = json.loads((fixture / "before.json").read_text())["rows"][0]
    answer = Answer.model_validate(row["attempts"][0]["answer"])
    pool = {r.receipt_id: r for r in map(Receipt.model_validate, row["receipts"])}
    result = answer_question(
        FakeAsker(answer=lambda _: answer),
        row["question"],
        context={},
        receipts=pool,
        run_check=None,
    )
    assert answer.sentences[0].text not in [s.text for s in result.sentences]


def test_retry_uses_first_attempt_checks_without_mutating_context_or_running_more() -> None:
    r = rec({"now": 8732})
    context: dict[str, Any] = {"page": "now", "evidence": []}
    ran = []

    class CheckingAsker(SequenceAsker):
        def ask(
            self, question: str, context: dict[str, Any], run_check: Any, checks_enabled: bool
        ) -> tuple[Answer | None, LLMUsage]:
            if self.calls == 0:
                assert checks_enabled
                run_check("kpi.compare", {})
            else:
                assert not checks_enabled
                with pytest.raises(ToolError, match="repair answers cannot run further checks"):
                    run_check("kpi.compare", {})
                assert context["evidence"][0]["cite_as"] == r.receipt_id[:8]
            return super().ask(question, context, run_check, checks_enabled)

    def run_check(*args: Any) -> Receipt:
        ran.append(True)
        return r

    valid = Answer(sentences=[Claim(text="Volume was $8,732.", receipt_ids=[r.receipt_id[:8]])])
    asker = CheckingAsker([bad(), valid])
    result = answer_question(asker, "q", context=context, receipts={}, run_check=run_check)
    assert len(result.sentences) == 1 and len(result.new_receipts) == len(ran) == 1
    assert context == {"page": "now", "evidence": []}


def test_real_asker_shares_one_deadline_across_tool_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from gridcase.ask.llm import AnthropicAsker

    clock = [10.0]
    monkeypatch.setattr("gridcase.ask.llm.time.perf_counter", lambda: clock[0])
    timeouts = []

    def create(**kwargs: Any) -> Any:
        timeouts.append(kwargs["timeout"])
        if len(timeouts) == 1:
            return SimpleNamespace(
                usage=SimpleNamespace(input_tokens=10, output_tokens=5),
                content=[
                    SimpleNamespace(type="tool_use", name="check_kpi_compare", input={}, id="tool1")
                ],
            )
        return SimpleNamespace(
            usage=SimpleNamespace(input_tokens=10, output_tokens=5),
            content=[
                SimpleNamespace(type="tool_use", name="submit_answer", input={"sentences": []})
            ],
        )

    def run_check(*args: Any) -> Receipt:
        clock[0] += 20
        return rec({"now": 8732})

    asker = AnthropicAsker.__new__(AnthropicAsker)
    asker.calls, asker.deadline, asker.model = 0, 85.0, "test"
    asker.client = SimpleNamespace(messages=SimpleNamespace(create=create))
    _, usage = asker.ask("q", {}, run_check, True)
    assert timeouts == [75.0, 55.0] and asker.calls == 2 and usage.input_tokens == 20


def test_worded_multipliers_cannot_bypass_citation_checks() -> None:
    r = rec({"now": 8732, "expected": 3700})
    assert check("Volume is six times usual.", [r])[1]
    assert len(check("Volume is about two times usual.", [r])[0].claims) == 1
    asker = FakeAsker(answer=lambda _: Answer(sentences=[Claim(text="Volume is six times usual.")]))
    result = answer_question(asker, "q", context={}, receipts={}, run_check=None)
    assert result.sentences == [] and result.dropped == 1


def test_worded_numbers_are_parsed_as_a_whole() -> None:
    r = rec({"now": 11100, "expected": 3700})
    assert check("Volume is twenty-three times usual.", [r])[1]
    assert check("Volume is one million times usual.", [r])[1]
    assert check("Volume is ninety percent above usual.", [r])[1]


def test_now_answer_delivers_cited_snapshot_queries_without_counting_extra_checks(
    market_store: Path,
) -> None:
    from fastapi.testclient import TestClient

    from gridcase.server.app import create_app

    class SnapshotAsker(FakeAsker):
        def ask(
            self, question: str, context: dict[str, Any], *args: Any
        ) -> tuple[Answer, LLMUsage]:
            row = next(s for s in context["series"] if s["series"] == "volume_usd")
            return Answer(
                sentences=[
                    Claim(
                        text=f"Representative-hour volume was ${row['value']:,.0f}.",
                        receipt_ids=[row["cite_as"]],
                    )
                ]
            ), LLMUsage()

    app = create_app(
        db_path=market_store,
        token="test",
        drain_interval_s=None,
        clock=lambda: AS_OF,
        asker_factory=SnapshotAsker,
        snapshot_pages=True,
    )
    try:
        with TestClient(app) as client:
            app.state.refresh_pages()
            # Use the immutable cached receipts even while another refresh could replace them.
            body = client.post("/api/ask", json={"page": "now", "question": "Volume?"}).json()
        assert body["new_receipts"] == [] and len(body["cited_receipts"]) == 1
        receipt = body["cited_receipts"][0]
        assert receipt["receipt_id"] == body["sentences"][0]["receipt_ids"][0]
        assert receipt["tool"] == "kpi.alarm" and receipt["sql"]
    finally:
        app.state.conn.close()


@pytest.mark.parametrize(
    "text,alarms",
    [
        ("Sports volume was 5 times its usual level, while Crypto dipped.", True),
        ("Sports volume was 2,500 higher than usual in the hour starting 08:00.", True),
        ("Sports volume was 60% below its usual level over the six hours.", False),
        ("Sports volume was 2.6 times lower than usual.", False),
    ],
)
def test_never_mix_series_or_hours_for_arithmetic(text: str, alarms: bool) -> None:
    if alarms:
        receipts = [
            rec(
                {
                    "kpi": "volume_usd",
                    "filters": {"category": "Sports"},
                    "worst_hour": "2026-10-10T08:00:00",
                    "value": 3000,
                    "expected": 1000,
                }
            ),
            rec(
                {
                    "kpi": "volume_usd",
                    "filters": {"category": "Crypto"},
                    "worst_hour": "2026-10-10T12:00:00",
                    "value": 500,
                    "expected": 600,
                }
            ),
        ]
    else:
        receipts = [
            rec({"now": 20000, "expected": 10000}),
            rec({"filters": {"category": "Sports"}, "now": 4000, "expected": 3800}),
        ]
    assert check(text, receipts)[1]


def test_unicode_times_multiplier_uses_ratio_arithmetic() -> None:
    assert (
        len(check("Volume is 2.4× usual.", [rec({"now": 8732, "expected": 3700})])[0].claims) == 1
    )


@pytest.mark.parametrize(
    "text",
    [
        "Sports volume was 3.5 times its usual level.",
        "Sports volume was $16,866 higher than usual.",
    ],
)
def test_sibling_segments_cannot_be_used_as_each_others_baseline(text: str) -> None:
    r = rec(
        {
            "segments": [
                {"segment": "Sports", "now": 23706, "expected": 7251.4},
                {"segment": "Crypto", "now": 6840, "expected": 7251.4},
            ]
        }
    )
    assert check(text, [r])[1]


def test_limit_metadata_never_supplies_a_derived_column_total() -> None:
    assert check(
        "Combined total volume was $250.",
        [
            rec(
                {
                    "limits": [
                        {"value": 50},
                        {"value": 200},
                    ]
                }
            )
        ],
    )[1]
