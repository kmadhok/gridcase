"""Now questions reuse the page refresh's evidence and its point in time."""

from __future__ import annotations

import gzip
import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from gridcase.ask.context import now_context
from gridcase.ask.llm import FakeAsker
from gridcase.ask.schema import Answer
from gridcase.explain.schema import Claim
from gridcase.ingest.polymarket_load import load_raw
from gridcase.market_alarm import clear_cache, forget_from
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
    assert "checks_enabled=True" in timing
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


def _late_raw(root: Path, at: datetime = WINDOW_START) -> None:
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
                    "timestamp": int(at.replace(tzinfo=UTC).timestamp()),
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


def _late_load(app: Any, root: Path) -> None:
    _late_raw(root)
    c = app.state.conn.cursor()
    try:
        c.execute("SET TimeZone = 'UTC'")
        assert load_raw(c, root).new == 1
    finally:
        c.close()


@pytest.mark.parametrize("entry", ["ask", "refresh", "page"])
def test_old_snapshot_cannot_repopulate_hour_cache_after_late_load(
    market_store: Path, tmp_path: Path, entry: str
) -> None:
    from gridcase.server.app import now_payload

    app = _app(
        market_store,
        snapshot_pages=True,
        asker_factory=lambda: FakeAsker(answer=lambda _: Answer(sentences=[])),
    )
    clear_cache()

    def ingest() -> None:
        _late_load(app, tmp_path / "raw")
        # The production refresher invalidates after committing its late load.
        forget_from(WINDOW_START)

    def old_context(c: Any, at: Any) -> Any:
        ingest()  # api_ask has already pinned its generation-0 read transaction
        return now_context(c, at)  # check_series fills the invalidated cache from generation 0

    def old_page(c: Any, at: Any) -> Any:
        ingest()  # refresh_pages has already pinned its generation-0 read transaction
        return now_payload(c, at)

    try:
        with TestClient(app) as client:
            if entry == "ask":
                with patch("gridcase.server.app.now_context", side_effect=old_context):
                    response = client.post("/api/ask", json={"page": "now", "question": "Volume?"})
                    assert response.status_code == 200
            else:
                with patch("gridcase.server.app.now_payload", side_effect=old_page):
                    if entry == "page":
                        assert client.get("/api/now").status_code == 200
                    else:
                        app.state.refresh_pages()

            # No cache clear: the next generation must ignore values the old reader wrote.
            app.state.refresh_pages()
            body = client.get("/api/now").json()
            series = next(s for s in body["series"] if s["series"] == "volume_usd")
            point = next(p for p in series["points"] if p["t"] == WINDOW_START.isoformat())
            expected = app.state.conn.execute(
                "SELECT sum(usd) FROM trades_as_of(?) WHERE ts >= ? AND ts < ?",
                [AS_OF, WINDOW_START, WINDOW_START + timedelta(hours=1)],
            ).fetchone()[0]
            assert expected == 1_003_420
            assert point["value"] == expected
    finally:
        app.state.conn.close()
        clear_cache()


def test_late_loaded_trade_disables_checks_on_cached_evidence(
    market_store: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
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
    with TestClient(app) as client, caplog.at_level(logging.INFO, logger="gridcase"):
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
        assert "checks_enabled=False" in caplog.text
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


def test_queued_cold_page_reuses_the_refresh_it_waited_for(market_store: Path) -> None:
    from gridcase.server.app import now_payload

    entered, release, queued = (threading.Event() for _ in range(3))

    class ObservedLock:
        def __init__(self) -> None:
            self.lock = threading.Lock()

        def __enter__(self) -> None:
            if self.lock.locked():
                queued.set()
            self.lock.acquire()

        def __exit__(self, *args: Any) -> None:
            self.lock.release()

    with patch(
        "gridcase.server.app.threading",
        SimpleNamespace(Lock=ObservedLock, Event=threading.Event),
    ):
        app = _app(market_store, snapshot_pages=True)

    def slow(c: Any, at: Any) -> Any:
        entered.set()
        assert release.wait(10)
        return now_payload(c, at)

    try:
        with (
            TestClient(app) as client,
            patch("gridcase.server.app.now_payload", side_effect=slow) as build,
        ):
            with ThreadPoolExecutor(2) as pool:
                first = pool.submit(client.get, "/api/now")
                try:
                    assert entered.wait(10)
                    second = pool.submit(client.get, "/api/catalog")
                    assert queued.wait(10)  # both requests passed the empty-page check
                finally:
                    release.set()
                assert first.result(timeout=10).status_code == 200
                assert second.result(timeout=10).status_code == 200
            assert build.call_count == 1
    finally:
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


def test_old_snapshot_cannot_read_new_generation_hour_cache(
    market_store: Path, tmp_path: Path
) -> None:
    from gridcase.market_alarm import WatchedSeries, WatchParams, hourly
    from gridcase.store.db import evidence_generation

    clear_cache()
    app = _app(market_store)
    old = app.state.conn.cursor()
    try:
        old.execute("BEGIN TRANSACTION")
        assert evidence_generation(old) == 0
        _late_load(app, tmp_path / "raw")
        series = WatchedSeries(kpi="volume_usd")
        new = hourly(app.state.conn, series, AS_OF, WatchParams(), 6)
        assert dict(new.raw)[WINDOW_START] == 1_003_420
        previous = hourly(old, series, AS_OF, WatchParams(), 6)
        assert dict(previous.raw)[WINDOW_START] == 3_420
    finally:
        old.close()
        app.state.conn.close()
        clear_cache()


def test_autocommit_crossing_ingestion_does_not_cache_new_rows_as_old_generation(
    market_store: Path, tmp_path: Path
) -> None:
    from gridcase import market_alarm as alarm
    from gridcase.semantic.kpis import KpiQuery
    from gridcase.store.db import evidence_generation

    clear_cache()
    app = _app(market_store)
    old = app.state.conn.cursor()
    query = KpiQuery(
        kpi="volume_usd",
        grain="hour",
        window=(WINDOW_START, WINDOW_START + timedelta(hours=1)),
        as_of=AS_OF,
    )
    series = alarm.WatchedSeries(kpi="volume_usd")
    rows = alarm._rows

    def ingest_before_query(*args: Any, **kwargs: Any) -> Any:
        _late_load(app, tmp_path / "raw")
        return rows(*args, **kwargs)

    try:
        old.execute("BEGIN TRANSACTION")
        assert evidence_generation(old) == 0
        with patch("gridcase.market_alarm._rows", side_effect=ingest_before_query):
            fresh = alarm._hour_values(app.state.conn, query, series, AS_OF, lambda _: True)
        assert fresh[WINDOW_START] == 1_003_420
        previous = alarm._hour_values(old, query, series, AS_OF, lambda _: True)
        assert previous[WINDOW_START] == 3_420
    finally:
        old.close()
        app.state.conn.close()
        clear_cache()


@pytest.mark.parametrize("mutation", ["no-op", "unrelated", "ordinary-load"])
def test_hour_cache_reuses_settled_hours_across_generation_bumps(
    market_store: Path, tmp_path: Path, mutation: str
) -> None:
    import httpx

    from gridcase import market_alarm as alarm
    from gridcase.ingest import polymarket_load as loader
    from gridcase.semantic.kpis import compile_kpi
    from gridcase.store.db import write_evidence

    clear_cache()
    app = _app(market_store)
    series = alarm.WatchedSeries(kpi="volume_usd")
    try:
        first = alarm.hourly(app.state.conn, series, AS_OF, alarm.WatchParams(), 6)
        # Warm twice, then advance the store revision without invalidating any hours.
        alarm.hourly(app.state.conn, series, AS_OF, alarm.WatchParams(), 6)
        if mutation == "no-op":
            write_evidence(app.state.conn, "DELETE FROM trades WHERE false")
        elif mutation == "unrelated":
            write_evidence(
                app.state.conn,
                "INSERT INTO collector_marks VALUES (?, ?)",
                [AS_OF, AS_OF],
            )
        else:
            _late_raw(tmp_path / "raw", at=AS_OF - timedelta(minutes=5))
            with httpx.Client(
                transport=httpx.MockTransport(lambda _: httpx.Response(200, json=[]))
            ) as client:
                loader.refresh(app.state.conn, tmp_path / "raw", client)
        with patch("gridcase.market_alarm.compile_kpi", wraps=compile_kpi) as compile_query:
            after = alarm.hourly(app.state.conn, series, AS_OF, alarm.WatchParams(), 6)
        assert after.raw == first.raw
        assert compile_query.call_count == 2  # audit query, then only the unsettled tail
        assert compile_query.call_args.args[0].window == (
            AS_OF.replace(minute=0) - timedelta(hours=1),
            AS_OF.replace(minute=0),
        )
    finally:
        app.state.conn.close()
        clear_cache()


def test_new_reader_in_commit_to_forget_window_cannot_reuse_old_hour(
    market_store: Path, tmp_path: Path
) -> None:
    import httpx

    from gridcase import market_alarm as alarm
    from gridcase.ingest import polymarket_load as loader
    from gridcase.semantic.kpis import KpiQuery
    from gridcase.store.db import evidence_generation

    clear_cache()
    app = _app(market_store)
    old = app.state.conn.cursor()
    query = KpiQuery(
        kpi="volume_usd",
        grain="hour",
        window=(WINDOW_START, WINDOW_START + timedelta(hours=1)),
        as_of=AS_OF,
    )
    series = alarm.WatchedSeries(kpi="volume_usd")
    original_load = loader.load_raw
    observed: list[float] = []

    def committed_but_not_forgotten(*args: Any, **kwargs: Any) -> Any:
        loaded = original_load(*args, **kwargs)
        assert evidence_generation(app.state.conn) == 1
        assert dict(old_hour())[WINDOW_START] == 3_420
        # The transaction was pinned before ingestion, but its query finishes after COMMIT.
        # No post-load forget_from has run yet, including for this new autocommit reader.
        observed.append(old_hour(app.state.conn)[WINDOW_START])
        return loaded

    def old_hour(conn: Any = old) -> Any:
        return alarm._hour_values(conn, query, series, AS_OF, lambda _: True)

    try:
        old.execute("BEGIN TRANSACTION")
        assert evidence_generation(old) == 0
        assert old_hour()[WINDOW_START] == 3_420  # inserted before the invalidating commit
        _late_raw(tmp_path / "raw")
        with (
            patch.object(loader, "load_raw", side_effect=committed_but_not_forgotten),
            patch.object(loader, "_enrich", return_value=(0, False)),
            httpx.Client(
                transport=httpx.MockTransport(lambda _: httpx.Response(200, json=[]))
            ) as client,
        ):
            loader.refresh(app.state.conn, tmp_path / "raw", client)
        assert observed == [1_003_420]
    finally:
        old.close()
        app.state.conn.close()
        clear_cache()


def test_hour_cache_and_watermarks_stay_bounded_without_reviving_old_readers(
    market_store: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gridcase import market_alarm as alarm
    from gridcase.semantic.kpis import KpiQuery
    from gridcase.store.db import evidence_generation, write_evidence

    clear_cache()
    app = _app(market_store)
    old = app.state.conn.cursor()
    query = KpiQuery(
        kpi="volume_usd",
        grain="hour",
        window=(WINDOW_START, WINDOW_START + timedelta(hours=1)),
        as_of=AS_OF,
    )
    series = alarm.WatchedSeries(kpi="volume_usd")
    monkeypatch.setattr(alarm, "_MAX_CACHED", 2)
    monkeypatch.setattr(alarm, "_MAX_WATERMARKS", 2, raising=False)
    try:
        old.execute("BEGIN TRANSACTION")
        assert evidence_generation(old) == 0
        alarm._hour_values(old, query, series, AS_OF, lambda _: True)
        _late_load(app, tmp_path / "raw")
        for offset in range(1, 5):
            write_evidence(
                app.state.conn,
                "DELETE FROM trades WHERE false",
                invalidate_from=WINDOW_START + timedelta(hours=offset),
            )
        alarm.hourly(app.state.conn, series, AS_OF, alarm.WatchParams(), 6)
        assert len(alarm._cache) <= 2
        assert sum(map(len, alarm._watermarks.values())) <= 2
        with patch("gridcase.market_alarm._rows", wraps=alarm._rows) as rows:
            assert (
                alarm._hour_values(old, query, series, AS_OF, lambda _: True)[WINDOW_START] == 3_420
            )
        assert rows.call_count == 1  # old snapshot must query, never consume invalidated cache
        assert all(generation > 0 for generation, _ in alarm._cache.values())
        assert (
            alarm._hour_values(app.state.conn, query, series, AS_OF, lambda _: True)[WINDOW_START]
            == 1_003_420
        )
        assert all(generation > 0 for generation, _ in alarm._cache.values())
    finally:
        old.close()
        app.state.conn.close()
        clear_cache()


def test_untracked_store_stays_uncached_after_watermark_compaction_frees_space(
    market_store: Path,
    market_store_template: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil

    from gridcase import market_alarm as alarm
    from gridcase.semantic.kpis import KpiQuery
    from gridcase.store.db import evidence_generation, write_evidence

    clear_cache()
    monkeypatch.setattr(alarm, "_MAX_WATERMARKS", 2)
    other_path = tmp_path / "other.duckdb"
    shutil.copy(market_store_template, other_path)
    app, other = _app(market_store), _app(other_path)
    old = other.state.conn.cursor()
    query = KpiQuery(
        kpi="volume_usd",
        grain="hour",
        window=(WINDOW_START, WINDOW_START + timedelta(hours=1)),
        as_of=AS_OF,
    )
    series = alarm.WatchedSeries(kpi="volume_usd")

    def value(conn: Any) -> float:
        return alarm._hour_values(conn, query, series, AS_OF, lambda _: True)[WINDOW_START]

    try:
        value(app.state.conn)
        write_evidence(
            app.state.conn, "DELETE FROM trades WHERE false", invalidate_from=WINDOW_START
        )
        assert sum(map(len, alarm._watermarks.values())) == 2
        old.execute("BEGIN TRANSACTION")
        assert evidence_generation(old) == 0
        assert value(old) == 3_420  # no slot: this store is untracked
        _late_load(other, tmp_path / "raw")  # invalidation cannot be recorded while full
        write_evidence(
            app.state.conn, "DELETE FROM trades WHERE false", invalidate_from=datetime.min
        )
        assert sum(map(len, alarm._watermarks.values())) == 1  # compaction frees a slot
        assert value(old) == 3_420
        assert value(other.state.conn) == 1_003_420  # must not consume the old snapshot's value
        assert len(alarm._watermarks) == 1  # skipped invalidations prohibit later registration
    finally:
        old.close()
        app.state.conn.close()
        other.state.conn.close()
        clear_cache()
