"""Offline regressions for captured Now answers and receipt-only verification."""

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


def check(text: str, receipts: list[Receipt]) -> tuple[Conclusion, list[str]]:
    claim = Claim(text=text, receipt_ids=[r.receipt_id for r in receipts], tier="derived")
    return verify(
        Conclusion(case_id="ask", top_hypothesis=None, ranked=[], claims=[claim]),
        {r.receipt_id: r for r in receipts},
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
def test_uncomputed_comparisons_are_dropped(text: str) -> None:
    kept, dropped = check(text, [rec({"now": 8732, "expected": 3700})])
    assert kept.claims == [] and len(dropped) == 1


@pytest.mark.parametrize("text", ["Volume is 2.36 times usual.", "Volume rose by 136%."])
def test_precomputed_comparisons_are_citable(text: str) -> None:
    r = rec(
        {
            "now": 8732,
            "expected": 3700,
            "ratio_to_usual": 8732 / 3700,
            "pct_change": (8732 / 3700 - 1) * 100,
        }
    )
    kept, dropped = check(text, [r])
    assert len(kept.claims) == 1 and dropped == []


def test_uncomputed_shares_and_totals_are_dropped() -> None:
    r = rec({"segments": [{"now": 8732}, {"now": 3700}, {"now": 2300}]})
    assert check("Sports has about 59% of volume.", [r])[1]
    assert check("Combined total volume is $14.7k.", [r])[1]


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
    )
    assert len(dropped) == 1
    assert check("Volume is 3.5 times usual.", [rec({"baseline_days": 7, "n": 2})])[1]
    assert check("Volume is 8.7 times usual.", [rec({"now": 8732, "expected": 0})])[1]


def test_investigation_verification_does_not_change() -> None:
    assert check("Volume is 2.4 times usual.", [rec({"now": 8732, "expected": 3700})])[1]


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
    assert "unknown_receipt" in caplog.text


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


REPLAY_COUNTS: dict[str, list[tuple[int, int] | None]] = {
    "before": [(2, 1), (4, 1), None, (2, 0), (2, 0), (2, 0), (1, 2), (2, 0)],
    "before_extra": [(2, 1), (0, 2), (1, 1)],
    "after_final": [(4, 0), (5, 0), (3, 0), (2, 0), (4, 0)],
    "after_sports": [(4, 0)],
    "round2": [(3, 0), (5, 0), (4, 0), (2, 0), (3, 0)],
}


@pytest.mark.parametrize("phase", list(REPLAY_COUNTS))
def test_captured_answers_replay_without_network(phase: str) -> None:
    fixture = Path(__file__).parents[1] / "fixtures" / "ask_answers"
    rows = json.loads((fixture / f"{phase}.json").read_text())["rows"]
    assert len(rows) == len(REPLAY_COUNTS[phase])
    for row, expected in zip(rows, REPLAY_COUNTS[phase], strict=True):
        raw_answer = row["attempts"][0]["answer"]
        if expected is None:
            assert raw_answer is None  # The captured baseline Sports timeout.
            continue
        answer = Answer.model_validate(raw_answer)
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
        assert (len(result.sentences), result.dropped) == expected, row["question"]
        assert all(rid in pool for c in result.sentences for rid in c.receipt_ids)


def test_uncomputed_category_share_and_wrong_hourly_citations_are_dropped() -> None:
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
    assert result.dropped == 1 and len(result.sentences) == 1
    assert answer.sentences[0].text not in [s.text for s in result.sentences]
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


@pytest.mark.parametrize(
    "text,output",
    [
        ("Volume is up 50% above usual.", {"now": 2000, "expected": 1000}),
        ("Volume is 2.36 times usual.", {"now": 3700, "expected": 8732}),
        (
            "Sports rose 50% above usual.",
            {
                "segments": [
                    {"segment": "Sports", "now": 8732, "expected": 3700},
                    {"segment": "Crypto", "now": 8732, "expected": 8000},
                ]
            },
        ),
        (
            "Sports volume is 4.000 times usual.",
            {
                "segments": [
                    {"segment": "Sports", "now": 8732, "expected": 3700},
                    {"segment": "Crypto", "now": 12000, "expected": 3000},
                ]
            },
        ),
    ],
    ids=["reversed-percent", "reversed-ratio", "share-as-change", "wrong-series"],
)
def test_review_counterexamples_are_dropped(text: str, output: dict[str, Any]) -> None:
    kept, dropped = check(text, [rec(output)])
    assert kept.claims == [] and len(dropped) == 1


@pytest.mark.parametrize("kpi", ["active_traders", "new_traders", "markets_traded"])
@pytest.mark.parametrize("figure", ["Combined total is 200", "Sports accounts for 50%"])
def test_non_additive_totals_and_shares_are_dropped(kpi: str, figure: str) -> None:
    # The same 100 distinct wallets/markets appear in both categories.
    r = Receipt.build(
        "by.category",
        {"kpi": kpi},
        AS_OF,
        {
            "kpi": kpi,
            "segments": [
                {"segment": "Sports", "now": 100},
                {"segment": "Crypto", "now": 100},
            ],
        },
        None,
        None,
        0,
        [],
    )
    kept, dropped = check(f"{figure} {kpi.replace('_', ' ')}.", [r])
    assert kept.claims == [] and len(dropped) == 1


def test_rejection_logs_contain_only_codes_and_counts(caplog: pytest.LogCaptureFixture) -> None:
    canary = "PRIVATE_QUESTION_CANARY_582ca"
    citation = "MODEL_CITATION_CANARY_481ad"
    r = rec({"now": 8732})
    answer = Answer(
        sentences=[
            Claim(text=f"{canary}: Volume was $987,654,321.", receipt_ids=[citation]),
            Claim(text=f"{canary}: Volume was $987,654,321.", receipt_ids=[r.receipt_id]),
            Claim(text=f"{canary}: Volume was $987,654,321."),
        ]
    )
    with caplog.at_level(logging.INFO, logger="gridcase"):
        result = answer_question(
            SequenceAsker([answer, answer]),
            canary,
            context={},
            receipts={r.receipt_id: r},
            run_check=None,
        )
    assert result.sentences == [] and result.dropped == 3
    assert len(caplog.records) == 2
    for record in caplog.records:
        assert record.__dict__["rejection_counts"] == {
            "unknown_receipt": 1,
            "unsupported_number": 1,
            "uncited_number": 1,
        }
        assert record.__dict__["dropped"] == 3
        assert canary not in str(record.__dict__)
        assert citation not in str(record.__dict__)
        assert "987" not in str(record.__dict__)
