"""Reassess one closed returning-share case offline, without reopening or retraining it.

Run with the server stopped. Default to preview. An applied correction preserves the
old case locally and the original receipts, trace, schedule and learned priors in place.
"""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path

import duckdb

from gridcase.config import DB_PATH
from gridcase.explain.brief import assemble
from gridcase.followthrough import drill, follow_up, rerank
from gridcase.ledger.schema import Receipt
from gridcase.ledger.store import write_receipt
from gridcase.memory.cases import CaseRecord, get_case, save_case
from gridcase.memory.reexplain import original_receipts
from gridcase.memory.retractions import get_retraction
from gridcase.store.db import connect
from gridcase.tools.base import run_tool


def replay(conn: duckdb.DuckDBPyConnection, case_id: str, backup: Path | None = None) -> CaseRecord:
    case = get_case(conn, case_id)
    if (
        case.metric != "returning_share"
        or case.state != "closed"
        or not case.conclusion
        or not case.recheck
        or get_retraction(conn, case_id)
        or case.step_errors
    ):
        raise ValueError("Expected a complete, unretracted closed returning-share case")
    if any(r.tool.startswith("investigation.") for r in case.receipts):
        raise ValueError("This case already has second-round evidence")
    original = case.model_dump_json()
    before = original_receipts(case)
    compare = next(r for r in before if r.tool == "kpi.compare")
    extra = drill(conn, compare, before, case.conclusion.ranked)
    mix = next((r for r in extra if r.tool == "investigation.wallet_mix"), None)
    if not mix or abs(mix.output["share"] - compare.output["now"]) > 1e-6:
        raise ValueError("Cannot reproduce the original observation")
    ranked = rerank(case.conclusion.ranked, compare, mix)
    case.conclusion, errors = assemble(
        case.conclusion.model_copy(
            update={"ranked": ranked, "top_hypothesis": None, "caveats": []}
        ),
        compare,
        before,
        extra,
    )
    if errors or not case.conclusion.claims or case.conclusion.claims[0].section != "verdict":
        raise ValueError("Unverified replay")
    at = datetime.fromisoformat(case.recheck["as_of"])
    after = [r for r in case.receipts if r.as_of == at]
    updated = run_tool(conn, "kpi.compare", compare.inputs, at)
    second = drill(conn, updated, after, ranked)
    mix_after = next((r for r in second if r.tool == "investigation.wallet_mix"), None)
    later = follow_up(conn, compare, at, case.conclusion)
    if not mix_after:
        raise ValueError("Incomplete follow-up")
    observations: list[Receipt] = []
    if later:
        claim, observations = later
        case.recheck["follow_up"] = claim.model_dump(mode="json")
    checked = rerank(ranked, updated, mix_after)
    case.top_hypothesis = next((v.id for v in checked if v.status == "supported"), None)
    case.verdicts = {v.id: "confirmed" if v.status == "supported" else v.status for v in checked}
    new = [updated, *second, *observations]
    case.recheck.update(
        new_top=case.top_hypothesis,
        verdicts=case.verdicts,
        diffs={v.id: {"before": v.status, "after": case.verdicts[v.id]} for v in ranked},
        old_receipts=[r.receipt_id for r in before + extra],
        new_receipts=[r.receipt_id for r in after + new],
    )
    case.receipts.extend(extra + new)
    if backup:
        with backup.open("x") as f:
            f.write(original)
        conn.execute("BEGIN TRANSACTION")
        try:
            for r in extra + new:
                write_receipt(conn, case_id, r)
            save_case(conn, case)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return case


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case_id")
    parser.add_argument("--apply-with-backup", type=Path)
    args = parser.parse_args()
    with connect(DB_PATH, read_only=args.apply_with_backup is None) as db:
        result = replay(db, args.case_id, args.apply_with_backup)
        if result.conclusion and result.recheck:
            for item in result.conclusion.claims:
                print(item.text)
            if result.recheck.get("follow_up"):
                print(result.recheck["follow_up"]["text"])
