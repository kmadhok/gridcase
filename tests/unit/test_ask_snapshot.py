"""Now questions reuse the page refresh's evidence and its point in time."""

from __future__ import annotations

import gzip
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from gridcase.ask.context import now_context
from gridcase.ask.llm import FakeAsker
from gridcase.ask.schema import Answer
from gridcase.explain.schema import Claim
from gridcase.ingest.polymarket_load import load_raw
from gridcase.server.app import create_app
from tests.polymarket_synth import AS_OF, WINDOW_START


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


def test_context_failure_publishes_pages_and_clears_ask_cache(
    market_store: Path, caplog: pytest.LogCaptureFixture
) -> None:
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
        clock[0] += timedelta(minutes=5)
        with patch("gridcase.server.app.now_context", side_effect=RuntimeError("refresh failed")):
            app.state.refresh_pages()
        assert "ask context refresh failed" in caplog.text
        assert client.get("/api/now").json()["as_of"] == clock[0].isoformat()
        assert client.get("/api/catalog").json()["as_of"] == clock[0].isoformat()
        assert app.state.conn.execute("SELECT DISTINCT as_of FROM page_snapshots").fetchall() == [
            (clock[0],)
        ]
        with patch("gridcase.server.app.now_context", wraps=now_context) as build:
            assert (
                client.post("/api/ask", json={"page": "now", "question": "Volume?"}).status_code
                == 200
            )
            build.assert_called_once()
        assert seen == [clock[0].isoformat()]
        app.state.refresh_pages()
        assert (
            client.post("/api/ask", json={"page": "now", "question": "Volume?"}).status_code == 200
        )
        assert seen[-1] == clock[0].isoformat()
        assert client.get("/api/now").json()["as_of"] == seen[-1]
    app.state.conn.close()


def _late_load(app: Any, root: Path) -> None:
    path = root / "trades" / "late.jsonl.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt") as f:
        f.write(
            json.dumps(
                {
                    "proxyWallet": "late",
                    "side": "BUY",
                    "asset": "m1-yes",
                    "conditionId": "m1",
                    "size": 2_000_000,
                    "price": 0.5,
                    "timestamp": int(WINDOW_START.replace(tzinfo=UTC).timestamp()),
                    "title": "A late trade",
                    "slug": "slug",
                    "eventSlug": "ev",
                    "outcome": "Yes",
                    "transactionHash": "late",
                    "collected_at": (AS_OF - timedelta(minutes=1)).isoformat() + "+00:00",
                }
            )
            + "\n"
        )
    c = app.state.conn.cursor()
    try:
        c.execute("SET TimeZone = 'UTC'")
        assert load_raw(c, root).new == 1
    finally:
        c.close()


def test_late_loaded_trade_disables_checks_on_cached_evidence(
    market_store: Path, tmp_path: Path
) -> None:
    contexts: list[dict[str, Any]] = []
    enabled: list[bool] = []

    class RecordingAsker(FakeAsker):
        def ask(
            self, question: str, context: dict[str, Any], run_check: Any, checks_enabled: bool
        ) -> Any:
            contexts.append(context)
            enabled.append(checks_enabled)
            return super().ask(question, context, run_check, checks_enabled)

    def answer(ran: list[Any]) -> Answer:
        rec = contexts[-1]["evidence"][0]
        claims = [
            Claim(text=f"Volume was ${rec['output']['now']:,.0f}.", receipt_ids=[rec["cite_as"]])
        ]
        claims.extend(
            Claim(text=f"Volume was ${r.output['now']:,.0f}.", receipt_ids=[r.receipt_id])
            for r in ran
        )
        return Answer(sentences=claims)

    asker = RecordingAsker(
        checks=[
            (
                "kpi.compare",
                {
                    "kpi": "volume_usd",
                    "window": {
                        "start": WINDOW_START.isoformat(),
                        "end": AS_OF.replace(minute=0).isoformat(),
                    },
                },
            )
        ],
        answer=answer,
    )
    app = _app(market_store, snapshot_pages=True, asker_factory=lambda: asker)
    with TestClient(app) as client:
        app.state.refresh_pages()
        _late_load(app, tmp_path / "raw")
        assert (
            app.state.conn.execute(
                "SELECT sum(usd) FROM trades_as_of(?) WHERE ts >= ?", [AS_OF, WINDOW_START]
            ).fetchone()[0]
            > 1_000_000
        )
        with patch("gridcase.server.app.now_context", side_effect=AssertionError("live build")):
            body = client.post("/api/ask", json={"page": "now", "question": "Volume?"}).json()
        assert enabled == [False]
        assert body["dropped"] == 0 and len(body["sentences"]) == 1
        assert "$20,520" in body["sentences"][0]["text"]
        assert body["new_receipts"] == []
        app.state.refresh_pages()
        body = client.post("/api/ask", json={"page": "now", "question": "Volume?"}).json()
        assert enabled == [False, True]
        assert body["dropped"] == 0 and len(body["new_receipts"]) == 1
        assert len(body["sentences"]) == 2
        assert all("$1,020,520" in sentence["text"] for sentence in body["sentences"])
    app.state.conn.close()


def test_ingestion_during_question_cannot_change_its_check_snapshot(
    market_store: Path, tmp_path: Path
) -> None:
    def answer(ran: list[Any]) -> Answer:
        rec = ran[0]
        assert rec.output["now"] == 20_520
        return Answer(sentences=[Claim(text="Volume was $20,520.", receipt_ids=[rec.receipt_id])])

    class IngestingAsker(FakeAsker):
        def ask(
            self, question: str, context: dict[str, Any], run_check: Any, checks_enabled: bool
        ) -> Any:
            assert checks_enabled
            _late_load(app, tmp_path / "raw")
            return super().ask(question, context, run_check, checks_enabled)

    asker = IngestingAsker(
        checks=[
            (
                "kpi.compare",
                {
                    "kpi": "volume_usd",
                    "window": {
                        "start": WINDOW_START.isoformat(),
                        "end": AS_OF.replace(minute=0).isoformat(),
                    },
                },
            )
        ],
        answer=answer,
    )
    app = _app(market_store, snapshot_pages=True, asker_factory=lambda: asker)
    with TestClient(app) as client:
        app.state.refresh_pages()
        body = client.post("/api/ask", json={"page": "now", "question": "Volume?"}).json()
        assert body["dropped"] == 0 and len(body["new_receipts"]) == 1
        assert body["sentences"][0]["text"] == "Volume was $20,520."
    app.state.conn.close()


@pytest.mark.parametrize("age_s, live", [(900, False), (901, True)])
def test_ask_snapshot_expires_after_fifteen_minutes(
    market_store: Path, age_s: int, live: bool
) -> None:
    clock = [AS_OF]
    app = create_app(
        db_path=market_store,
        token="test",
        drain_interval_s=None,
        clock=lambda: clock[0],
        snapshot_pages=True,
        asker_factory=lambda: FakeAsker(answer=lambda _: Answer(sentences=[])),
    )
    with TestClient(app) as client:
        app.state.refresh_pages()
        clock[0] += timedelta(seconds=age_s)
        with patch("gridcase.server.app.now_context", wraps=now_context) as build:
            assert (
                client.post("/api/ask", json={"page": "now", "question": "Volume?"}).status_code
                == 200
            )
        assert build.call_count == int(live)
    app.state.conn.close()


def test_refreshes_serialize_and_publish_forward(market_store: Path) -> None:
    from gridcase.server.app import now_payload

    clock = [AS_OF]
    seen: list[str] = []

    class RecordingAsker(FakeAsker):
        def ask(self, question: str, context: dict[str, Any], *args: Any) -> Any:
            seen.append(context["point_in_time"])
            return super().ask(question, context, *args)

    entered, release, second_started, newer_entered = (threading.Event() for _ in range(4))
    app = create_app(
        db_path=market_store,
        token="test",
        drain_interval_s=None,
        clock=lambda: clock[0],
        snapshot_pages=True,
        asker_factory=lambda: RecordingAsker(answer=lambda _: Answer(sentences=[])),
    )

    def slow(c: Any, at: Any) -> Any:
        if at == AS_OF:
            entered.set()
            assert release.wait(10)
        else:
            newer_entered.set()
        return now_payload(c, at)

    def second() -> None:
        second_started.set()
        app.state.refresh_pages()

    with TestClient(app) as client, patch("gridcase.server.app.now_payload", side_effect=slow):
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(app.state.refresh_pages)
            assert entered.wait(10)
            clock[0] += timedelta(minutes=5)
            later = pool.submit(second)
            try:
                assert second_started.wait(10)
                assert not newer_entered.wait(0.2)
            finally:
                release.set()
            first.result(timeout=10)
            later.result(timeout=10)
        assert client.get("/api/now").json()["as_of"] == clock[0].isoformat()
        with patch("gridcase.server.app.now_context", side_effect=AssertionError("live build")):
            assert (
                client.post("/api/ask", json={"page": "now", "question": "Volume?"}).status_code
                == 200
            )
        assert seen == [clock[0].isoformat()]
        assert (
            app.state.conn.execute(
                "SELECT as_of FROM page_snapshots WHERE name = 'now'"
            ).fetchone()[0]
            == clock[0]
        )
    app.state.conn.close()


def test_refresh_logs_page_and_context_times(
    market_store: Path, caplog: pytest.LogCaptureFixture
) -> None:
    app = _app(market_store, snapshot_pages=True)
    with TestClient(app), caplog.at_level(logging.INFO, logger="gridcase"):
        app.state.refresh_pages()
    timing = next(r.message for r in caplog.records if "refresh_pages timing" in r.message)
    assert all(f"{key}=" in timing for key in ("pages_ms", "ask_context_ms", "total_ms"))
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
