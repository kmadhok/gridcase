"""Evidence writes and their revision commit together; read snapshots stay consistent."""

import json
from pathlib import Path

import duckdb
import httpx
import pytest

from gridcase.ingest.polymarket_load import enrich_markets, load_raw
from gridcase.store.db import connect, evidence_generation, write_evidence
from tests.polymarket_synth import AS_OF, add_trades


def test_evidence_generation_is_atomic_persistent_and_snapshot_visible(tmp_path: Path) -> None:
    path = tmp_path / "test.duckdb"
    conn = connect(path)
    reader = conn.cursor()
    try:
        before = evidence_generation(conn)
        reader.execute("BEGIN TRANSACTION")
        assert evidence_generation(reader) == before
        write_evidence(conn, "INSERT INTO collector_gaps VALUES ('2026-10-01', '2026-10-02', NULL)")
        assert evidence_generation(conn) == before + 1
        assert evidence_generation(reader) == before
        assert reader.execute("SELECT count(*) FROM collector_gaps").fetchone() == (0,)
        reader.execute("COMMIT")
        assert evidence_generation(reader) == before + 1
        with pytest.raises(duckdb.Error):
            write_evidence(conn, "INSERT INTO collector_gaps VALUES (NULL, NULL, 'invalid date')")
        assert evidence_generation(conn) == before + 1
        assert conn.execute("SELECT count(*) FROM collector_gaps").fetchone() == (1,)
    finally:
        reader.close()
        conn.close()
    reopened = connect(path)
    try:
        assert evidence_generation(reopened) == before + 1
    finally:
        reopened.close()


def test_gap_mark_and_metadata_ingestion_advance_generation(tmp_path: Path) -> None:
    conn = connect(tmp_path / "test.duckdb")
    try:
        gap = {"from_ts": 1_790_000_000, "to_ts": 1_790_003_600}
        (tmp_path / "gaps.jsonl").write_text(json.dumps(gap) + "\n")
        (tmp_path / "collector_state.json").write_text(json.dumps({"complete_to": gap["to_ts"]}))
        before = evidence_generation(conn)
        load_raw(conn, tmp_path, now=AS_OF)
        assert evidence_generation(conn) == before + 2  # gap and completeness mark
        (tmp_path / "gaps_filled.jsonl").write_text(json.dumps(gap) + "\n")
        load_raw(conn, tmp_path, now=AS_OF)
        assert evidence_generation(conn) == before + 3  # removing a gap changes tool evidence
        assert conn.execute("SELECT count(*) FROM collector_gaps").fetchone() == (0,)
        # Historical filled gaps must not cause another write on every refresh.
        load_raw(conn, tmp_path, now=AS_OF)
        assert evidence_generation(conn) == before + 3
        add_trades(conn, [{"ts": AS_OF, "wallet": "test", "usd": 100}])
        with httpx.Client(
            base_url="https://metadata.test",
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=[])),
        ) as client:
            assert enrich_markets(conn, client) == 1
        assert evidence_generation(conn) == before + 4
    finally:
        conn.close()


def test_hundred_historical_filled_gaps_do_not_write_again(tmp_path: Path) -> None:
    conn = connect(tmp_path / "test.duckdb")
    try:
        gaps = [
            {"from_ts": 1_790_000_000 + i * 7200, "to_ts": 1_790_003_600 + i * 7200}
            for i in range(100)
        ]
        lines = "".join(json.dumps(g) + "\n" for g in gaps)
        (tmp_path / "gaps.jsonl").write_text(lines)
        load_raw(conn, tmp_path, now=AS_OF)
        assert conn.execute("SELECT count(*) FROM collector_gaps").fetchone() == (100,)
        (tmp_path / "gaps_filled.jsonl").write_text(lines)
        load_raw(conn, tmp_path, now=AS_OF)
        assert conn.execute("SELECT count(*) FROM collector_gaps").fetchone() == (0,)
        generation = evidence_generation(conn)
        for _ in range(2):
            assert load_raw(conn, tmp_path, now=AS_OF).gaps == 0
            assert evidence_generation(conn) == generation
    finally:
        conn.close()
