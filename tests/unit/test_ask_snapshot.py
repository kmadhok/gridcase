"""Now questions reuse the page refresh's evidence and its point in time."""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from gridcase.ask.context import now_context
from gridcase.ask.llm import FakeAsker
from gridcase.ask.schema import Answer
from gridcase.explain.schema import Claim
from gridcase.server.app import create_app
from tests.polymarket_synth import AS_OF, WINDOW_START, add_trades


def _app(store: Path, **kwargs: Any) -> Any:
    return create_app(
        db_path=store, token="test", drain_interval_s=None, clock=lambda: AS_OF, **kwargs
    )


def test_warm_ask_reuses_context_and_pins_checks_to_snapshot(market_store: Path) -> None:
    clock = [AS_OF]
    contexts: list[dict[str, Any]] = []

    def answer(ran: list[Any]) -> Answer:
        rec = ran[0]
        assert rec.as_of == AS_OF and rec.output["now"] < 1_000_000
        cached_evidence = contexts[-1]["evidence"][0]
        return Answer(
            sentences=[
                Claim(
                    text=f"Snapshot volume was ${cached_evidence['output']['now']:,.0f}.",
                    receipt_ids=[cached_evidence["cite_as"]],
                    tier="governed",
                ),
                Claim(
                    text=f"Volume was ${rec.output['now']:,.0f}.",
                    receipt_ids=[rec.receipt_id[:8]],
                    tier="governed",
                ),
                Claim(text="Volume was $987,654,321.", receipt_ids=[rec.receipt_id]),
            ]
        )

    class RecordingAsker(FakeAsker):
        def ask(self, question: str, context: dict[str, Any], *args: Any) -> Any:
            contexts.append(context)
            return super().ask(question, context, *args)

    asker = RecordingAsker(
        checks=[
            (
                "kpi.compare",
                {
                    "kpi": "volume_usd",
                    "window": {
                        "start": WINDOW_START.isoformat(),
                        "end": (AS_OF + timedelta(hours=1)).isoformat(),
                    },
                },
            )
        ],
        answer=answer,
    )
    app = create_app(
        db_path=market_store,
        token="test",
        drain_interval_s=None,
        clock=lambda: clock[0],
        asker_factory=lambda: asker,
        snapshot_pages=True,
    )
    with TestClient(app) as client:
        with patch("gridcase.server.app.now_context", wraps=now_context) as build:
            app.state.refresh_pages()
            assert build.call_count == 1
            cached = build.call_args.args[1]
        clock[0] += timedelta(minutes=5)
        add_trades(
            app.state.conn,
            [{"ts": WINDOW_START, "wallet": "late", "usd": 1_000_000, "collected_at": clock[0]}],
        )
        with patch("gridcase.server.app.now_context", side_effect=AssertionError("live build")):
            for _ in range(2):
                response = client.post("/api/ask", json={"page": "now", "question": "Volume?"})
                assert response.status_code == 200
                body = response.json()
                assert body["dropped"] == 1 and len(body["sentences"]) == 2
                assert len(body["new_receipts"]) == 1
                assert body["new_receipts"][0]["as_of"] == AS_OF.isoformat()
        assert cached == AS_OF
        assert all(ctx["point_in_time"] == AS_OF.isoformat() for ctx in contexts)
        assert client.get("/api/now").json()["as_of"] == AS_OF.isoformat()
        app.state.refresh_pages()
        assert client.get("/api/now").json()["as_of"] == clock[0].isoformat()
    app.state.conn.close()


@pytest.mark.parametrize("snapshots", [False, True])
def test_cold_ask_builds_live_context(market_store: Path, snapshots: bool) -> None:
    asker = FakeAsker(answer=lambda _: Answer(sentences=[]))
    app = _app(market_store, snapshot_pages=snapshots, asker_factory=lambda: asker)
    with TestClient(app) as client:
        with patch("gridcase.server.app.now_context", wraps=now_context) as build:
            response = client.post("/api/ask", json={"page": "now", "question": "Volume?"})
        assert response.status_code == 200
        build.assert_called_once()
        assert build.call_args.args[1] == AS_OF
    app.state.conn.close()


def test_ask_logs_stage_times_without_question(
    market_store: Path, caplog: pytest.LogCaptureFixture
) -> None:
    asker = FakeAsker(answer=lambda _: Answer(sentences=[]))
    app = _app(market_store, asker_factory=lambda: asker)
    question = "private question text"
    with TestClient(app) as client, caplog.at_level(logging.INFO, logger="gridcase"):
        response = client.post("/api/ask", json={"page": "now", "question": question})
    assert response.status_code == 200
    timing = next(r.message for r in caplog.records if "ask timing" in r.message)
    for name in ("context_ms", "model_ms", "verify_ms", "total_ms"):
        assert f"{name}=" in timing
    assert f"question_len={len(question)}" in timing and question not in caplog.text
    app.state.conn.close()


def test_failed_refresh_keeps_previous_page_and_ask_together(market_store: Path) -> None:
    clock = [AS_OF]
    seen: list[str] = []

    class RecordingAsker(FakeAsker):
        def ask(self, question: str, context: dict[str, Any], *args: Any) -> Any:
            seen.append(context["point_in_time"])
            return super().ask(question, context, *args)

    asker = RecordingAsker(answer=lambda _: Answer(sentences=[]))
    app = create_app(
        db_path=market_store,
        token="test",
        drain_interval_s=None,
        clock=lambda: clock[0],
        snapshot_pages=True,
        asker_factory=lambda: asker,
    )
    with TestClient(app) as client:
        app.state.refresh_pages()
        before = client.get("/api/now").json()
        clock[0] += timedelta(minutes=5)
        with patch("gridcase.server.app.now_context", side_effect=RuntimeError("refresh failed")):
            with pytest.raises(RuntimeError, match="refresh failed"):
                app.state.refresh_pages()
            assert (
                client.post("/api/ask", json={"page": "now", "question": "Volume?"}).status_code
                == 200
            )
        assert seen == [AS_OF.isoformat()]
        assert client.get("/api/now").json() == before
        app.state.refresh_pages()
        assert (
            client.post("/api/ask", json={"page": "now", "question": "Volume?"}).status_code == 200
        )
        assert seen[-1] == clock[0].isoformat()
        assert client.get("/api/now").json()["as_of"] == seen[-1]
    app.state.conn.close()


def test_stage_timings_separate_model_checks_and_verifier(monkeypatch: pytest.MonkeyPatch) -> None:
    from gridcase.ask.engine import AskTimings, answer_question
    from gridcase.explain.verifier import verify
    from gridcase.ledger.schema import Receipt

    clock = [0.0]
    monkeypatch.setattr("gridcase.ask.engine.time.perf_counter", lambda: clock[0])

    def check(tool: str, raw: dict[str, Any]) -> Receipt:
        clock[0] += 0.2
        return Receipt.build(tool, raw, AS_OF, {"now": 100}, None, None, 200, [])

    class TimedAsker(FakeAsker):
        def ask(self, *args: Any, **kwargs: Any) -> Any:
            clock[0] += 0.02
            result = super().ask(*args, **kwargs)
            clock[0] += 0.03
            return result

    def checked(*args: Any, **kwargs: Any) -> Any:
        clock[0] += 0.03
        return verify(*args, **kwargs)

    asker = TimedAsker(checks=[("kpi.compare", {})], answer=lambda _: Answer(sentences=[]))
    timings = AskTimings()
    with patch("gridcase.ask.engine.verify", side_effect=checked):
        answer_question(asker, "Volume?", context={}, receipts={}, run_check=check, timings=timings)
    assert timings.model_ms == pytest.approx(50)
    assert timings.checks_ms == pytest.approx(200)
    assert timings.verify_ms == pytest.approx(30)
