"""Offline ask profiling: synthetic store only, fake model, real verifier and SQL.

Run with ``uv run python -m experiments.ask_fast.profile``. No live store or APIs.
"""

from __future__ import annotations

import json
import logging
import tempfile
import time
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient

from gridcase.ask.context import now_context
from gridcase.ask.engine import answer_question, checker_at
from gridcase.ask.llm import FakeAsker
from gridcase.ask.schema import Answer
from gridcase.explain.schema import Claim
from gridcase.explain.verifier import verify
from gridcase.market_alarm import check_series, clear_cache, shared_reads
from gridcase.server.app import create_app, now_payload
from gridcase.store.db import connect
from gridcase.tools.base import run_tool
from tests.polymarket_synth import AS_OF, build_market_store


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="ask-profile-") as tmp:
        conn = connect(Path(tmp) / "synthetic.duckdb")
        try:
            conn.execute("BEGIN")
            build_market_store(conn)
            conn.execute("COMMIT")
            print(json.dumps({"trades": conn.execute("SELECT count(*) FROM trades").fetchone()[0]}))
            for sample in range(3):
                clear_cache()
                for mode in ("cold", "warm", "after_page"):
                    elapsed: dict[str, float] = defaultdict(float)
                    counts: dict[str, int] = defaultdict(int)

                    def timed(
                        name: str,
                        fn: Callable[..., Any],
                        elapsed: dict[str, float] = elapsed,
                        counts: dict[str, int] = counts,
                    ) -> Callable[..., Any]:
                        def call(*args: Any, **kwargs: Any) -> Any:
                            start = time.perf_counter()
                            try:
                                return fn(*args, **kwargs)
                            finally:
                                elapsed[name] += (time.perf_counter() - start) * 1000
                                counts[name] += 1

                        return call

                    asker = FakeAsker(answer=lambda _: Answer(sentences=[]))
                    with shared_reads():
                        if mode == "after_page":
                            now_payload(conn, AS_OF)
                        with (
                            patch("gridcase.tools.base.run_tool", timed("tools_ms", run_tool)),
                            patch(
                                "gridcase.market_alarm.check_series",
                                timed("series_ms", check_series),
                            ),
                        ):
                            start = time.perf_counter()
                            ctx, receipts = now_context(conn, AS_OF)
                            elapsed["context_ms"] = (time.perf_counter() - start) * 1000
                    # A real cited numerical sentence goes through the actual verifier.
                    rec = next(r for r in receipts.values() if r.tool == "kpi.compare")
                    asker.answer_fn = lambda _, r=rec: Answer(
                        sentences=[
                            Claim(
                                text=f"Trading volume was ${r.output['now']:,.0f}.",
                                receipt_ids=[r.receipt_id[:8]],
                                tier="governed",
                            )
                        ]
                    )
                    with (
                        patch.object(asker, "ask", timed("model_ms", asker.ask)),
                        patch("gridcase.ask.engine.verify", timed("verify_ms", verify)),
                    ):
                        result = answer_question(
                            asker,
                            "Volume?",
                            context=ctx,
                            receipts=receipts,
                            run_check=checker_at(conn, AS_OF),
                        )
                    assert len(result.sentences) == 1 and result.dropped == 0
                    print(
                        json.dumps(
                            {
                                "sample": sample + 1,
                                "mode": mode,
                                "ms": {k: round(v, 3) for k, v in elapsed.items()},
                                "calls": dict(counts),
                            }
                        )
                    )
            # In-process HTTP, with the same synthetic store and fake model.
            app = create_app(
                db_path=Path(tmp) / "synthetic.duckdb",
                token="test",
                drain_interval_s=None,
                clock=lambda: AS_OF,
                snapshot_pages=True,
                asker_factory=FakeAsker,
            )
            logging.basicConfig(level=logging.INFO)
            with TestClient(app) as client:
                app.state.refresh_pages()
                for _ in range(3):
                    assert (
                        client.post(
                            "/api/ask", json={"page": "now", "question": "Volume?"}
                        ).status_code
                        == 200
                    )
            app.state.conn.close()
        finally:
            conn.close()


if __name__ == "__main__":
    main()
