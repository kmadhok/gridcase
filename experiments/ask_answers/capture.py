"""Opt-in real asker capture on a synthetic store; never imported by tests.

OPENROUTER_API_KEY is read from ~/.env without printing it. The persistent budget
counts every HTTP attempt across before/after runs (no SDK retries), capped at 25.
Run: burst run --local -- uv run python -m experiments.ask_answers.capture before
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from dotenv import load_dotenv

QUESTIONS = [
    "How does overall volume compare with its usual level?",
    "What's moving the most right now and why?",
    "Is sports volume unusual compared with its normal level?",
    "Which category has the most trading volume today?",
    "Are there more new traders than usual?",
    "How many times its usual level is Sports volume?",
    "What percentage of trading volume is in Sports?",
    "How much did overall trading volume change in percent?",
]
DEST = Path("tests/fixtures/ask_answers")
BUDGET = Path("experiments/ask_answers/budget.local.json")


def main() -> None:
    load_dotenv(Path.home() / ".env")
    os.environ["GRIDCASE_LLM_ROUTE"] = "openrouter"
    from gridcase.ask.context import now_context
    from gridcase.ask.engine import answer_question, checker_at, resolve_citations
    from gridcase.ask.llm import AnthropicAsker
    from gridcase.explain.schema import Conclusion
    from gridcase.explain.verifier import verify
    from gridcase.store.db import connect
    from tests.polymarket_synth import (
        AS_OF,
        add_trades,
        build_market_store,
        one_market_tripled,
        window_hours,
    )

    phase = sys.argv[1]
    assert phase in ("before", "before_extra", "after", "after_final", "after_sports")
    dest = DEST / f"{phase}.json"
    assert not dest.exists(), "Capture is immutable; choose deliberately before overwriting"
    budget = json.loads(BUDGET.read_text()) if BUDGET.exists() else {"calls": 0}
    rows: list[dict[str, Any]] = []
    with TemporaryDirectory(prefix="ask-capture-", dir="experiments/ask_answers") as tmp:
        conn = connect(Path(tmp) / "fixture.duckdb")
        conn.execute("BEGIN")
        build_market_store(conn)
        add_trades(conn, one_market_tripled())
        add_trades(
            conn,
            [
                {
                    "ts": h,
                    "wallet": f"new-{i}-{h.hour}",
                    "usd": 137.0,
                    "condition_id": "m1",
                    "trade_id": f"new-{i}-{h.hour}",
                }
                for h in window_hours()
                for i in range(3)
            ],
        )
        conn.execute("COMMIT")
        context, receipts = now_context(conn, AS_OF)
        questions = (
            QUESTIONS
            if phase == "before"
            else (
                [
                    QUESTIONS[2],
                    "By what percent is Sports volume above its usual level?",
                    "What share of the six-hour total trading volume belongs to Sports?",
                ]
                if phase == "before_extra"
                else QUESTIONS[:5]
            )
        )
        if phase == "after_sports":
            questions = QUESTIONS[2:3]
        for q in questions:
            asker = AnthropicAsker()
            asker.client = asker.client.with_options(max_retries=0, timeout=65)
            create = asker.client.messages.create

            def counted(create: Any = create, **kwargs: Any) -> Any:
                if budget["calls"] >= 25:
                    raise RuntimeError("25-call capture budget exhausted")
                budget["calls"] += 1
                BUDGET.write_text(json.dumps(budget))
                return create(**kwargs)

            attempts: list[dict[str, Any]] = []
            ask = asker.ask

            def recorded(
                *args: Any, ask: Any = ask, attempts: Any = attempts, **kwargs: Any
            ) -> Any:
                answer, usage = ask(*args, **kwargs)
                attempts.append(
                    {
                        "answer": answer.model_dump(mode="json") if answer else None,
                        "usage": usage.model_dump(mode="json"),
                    }
                )
                return answer, usage

            calls_before = budget["calls"]
            with (
                patch.object(asker.client.messages, "create", counted),
                patch.object(asker, "ask", recorded),
            ):
                result = answer_question(
                    asker,
                    q,
                    context=context,
                    receipts=receipts,
                    run_check=checker_at(conn, AS_OF) if q in QUESTIONS[:5] else None,
                )
            pool = {**receipts, **{r.receipt_id: r for r in result.new_receipts}}
            diagnostics = []
            for attempt in attempts:
                if not attempt["answer"]:
                    continue
                from gridcase.ask.schema import Answer

                sentences = resolve_citations(
                    Answer.model_validate(attempt["answer"]).sentences, pool
                )
                for sentence in sentences:
                    _, reasons = verify(
                        Conclusion(
                            case_id="ask", top_hypothesis=None, ranked=[], claims=[sentence]
                        ),
                        pool,
                        drop_uncited_numbers=True,
                        allow_derivations=phase.startswith("after"),
                    )
                    diagnostics.append(
                        {"sentence": sentence.model_dump(mode="json"), "reasons": reasons}
                    )
            rows.append(
                {
                    "question": q,
                    "attempts": attempts,
                    "diagnostics": diagnostics,
                    "receipts": [
                        r.model_dump(mode="json", exclude={"sql", "runtime_ms"})
                        | {"sql": [], "runtime_ms": 0}
                        for r in pool.values()
                    ],
                    "kept": len(result.sentences),
                    "dropped": result.dropped,
                    "calls": budget["calls"] - calls_before,
                }
            )
            dest.write_text(json.dumps({"context": context, "rows": rows}, indent=2) + "\n")
            print(
                json.dumps(
                    {
                        "phase": phase,
                        "question": q,
                        "kept": len(result.sentences),
                        "dropped": result.dropped,
                        "calls_total": budget["calls"],
                    }
                ),
                flush=True,
            )
        conn.close()


if __name__ == "__main__":
    main()
