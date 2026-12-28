"""Reassess closed investigations without reopening them or charging for model calls.

Prepare in memory on a read-only store snapshot. While the server is stopped,
apply the same objects to the store after checking each source case is unchanged.
The backup contains the entire previous case including its original ledger.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import duckdb

from gridcase.explain.brief import assemble
from gridcase.explain.verifier import verify
from gridcase.followthrough import (
    DATA,
    LEADS,
    NEW,
    can_drill,
    coverage_only,
    drill,
    follow_up,
    independent_drivers,
    limited_opening,
    segment,
)
from gridcase.investigate import within_usual_range
from gridcase.ledger.store import write_receipt
from gridcase.memory.cases import CaseRecord, get_case, save_case
from gridcase.memory.reexplain import original_receipts
from gridcase.memory.retractions import get_retraction
from gridcase.replay_case import replay
from gridcase.semantic.kpis import segment_label
from gridcase.tools.base import run_tool


@dataclass(frozen=True)
class Revision:
    before: CaseRecord
    after: CaseRecord


def prepare(conn: duckdb.DuckDBPyConnection, case_id: str) -> Revision | None:
    """Only the original investigation may supply evidence for the headline."""
    old = get_case(conn, case_id)
    if (
        old.state != "closed"
        or not old.plan
        or not old.conclusion
        or not old.recheck
        or old.step_errors
        or get_retraction(conn, case_id)
        or any(c.section for c in old.conclusion.claims)
        or any(r.tool.startswith("investigation.") for r in old.receipts)
    ):
        return None
    before = original_receipts(old)
    compare = next((r for r in before if r.tool == "kpi.compare" and r.as_of == old.as_of), None)
    if (
        not compare
        or compare.inputs["kpi"] != old.metric
        or segment_label(compare.inputs.get("filters", {})) != old.entity
        or not any(
            r.tool == "data.coverage"
            and r.as_of == old.as_of
            and r.inputs["window"] == compare.inputs["window"]
            for r in before
        )
    ):
        raise ValueError(f"Missing original scope for {case_id}")
    if old.metric == "returning_share" and can_drill(conn, compare, before):
        return Revision(old, replay(conn, case_id))
    ranked = independent_drivers(old.conclusion.ranked, old.metric)
    # Older model headlines sometimes overruled the stored ranking.
    top = next((v.id for v in ranked if v.status == "supported"), None)
    # Early plans sometimes chose a shorter history for the leading breakdown.
    tool = LEADS.get(top or "")
    extra = []
    if tool and not segment(before, compare, tool) and can_drill(conn, compare, before):
        aligned = run_tool(conn, tool, compare.inputs, compare.as_of)
        # An early 3-day plan and 7-day comparison can have the same 3 available
        # days. Never transfer a saved ranking to a different breakdown.
        if not segment([aligned], compare, tool) or not any(
            r.tool == tool and r.as_of == compare.as_of and r.output == aligned.output
            for r in before
        ):
            raise ValueError(f"Changed driver evidence for {case_id}")
        extra.append(aligned)
    extra.extend(drill(conn, compare, before + extra, ranked))
    usual = within_usual_range(compare.output)
    base = old.conclusion.model_copy(
        update={
            "claims": [],
            "caveats": [usual] if usual else [],
            "top_hypothesis": top,
            "ranked": ranked,
        }
    )
    answer, errors = assemble(base, compare, before + extra, extra)
    if errors or not answer.claims or answer.claims[0].section != "verdict":
        raise ValueError(f"Unverified historical verdict for {case_id}: {errors}")
    case = old.model_copy(deep=True)
    case.conclusion = answer
    case.receipts.extend(extra)
    assert case.recheck
    case.recheck["old_receipts"] = [r.receipt_id for r in before + extra]
    for v in answer.ranked:
        if v.id in case.recheck["diffs"]:
            case.recheck["diffs"][v.id]["before"] = v.status
    if old.metric == "new_traders" and NEW in case.verdicts:
        case.verdicts[NEW] = "open"
        if case.verdicts.get(DATA) in {"confirmed", "superseded"}:
            case.top_hypothesis = DATA
            case.verdicts[DATA] = "confirmed"
        elif case.top_hypothesis == NEW:
            # A superseded driver passed its test and lost the headline only to NEW.
            restored = next(
                (key for key, status in case.verdicts.items() if status == "superseded"), None
            )
            if restored:
                case.verdicts[restored] = "confirmed"
            case.top_hypothesis = restored or next(
                (v.id for v in ranked if case.verdicts.get(v.id) == "confirmed"), None
            )
    at = datetime.fromisoformat(case.recheck["as_of"])
    if limited_opening(answer):
        case.top_hypothesis = coverage_only(conn, compare, at, old.receipts, case.verdicts)
    if old.metric == "new_traders" or limited_opening(answer):
        case.recheck.update(new_top=case.top_hypothesis, verdicts=case.verdicts)
        for key, diff in case.recheck["diffs"].items():
            diff["after"] = case.verdicts.get(key, "open")
    later = follow_up(conn, compare, at, answer)
    if later:
        claim, observations = later
        case.receipts.extend(observations)
        case.recheck["follow_up"] = claim.model_dump(mode="json")
        case.recheck["new_receipts"].extend(r.receipt_id for r in observations)
    return Revision(old, case)


def apply_history(conn: duckdb.DuckDBPyConnection, changes: list[Revision], backup: Path) -> None:
    """Commit the complete batch or nothing. Never ingest external case files."""
    if not changes:
        return
    if len({x.before.case_id for x in changes}) != len(changes):
        raise ValueError("Duplicate case in replay batch")
    conn.execute("BEGIN TRANSACTION")
    try:
        with backup.open("x", encoding="utf-8") as dest:
            for change in changes:
                old, case = change.before, change.after
                if (
                    get_retraction(conn, old.case_id)
                    or get_case(conn, old.case_id) != old
                    or case.case_id != old.case_id
                    or case.receipts[: len(old.receipts)] != old.receipts
                ):
                    raise ValueError(f"Case changed since preparation: {old.case_id}")
                if (
                    not case.conclusion
                    or not case.conclusion.claims
                    or verify(
                        case.conclusion, {r.receipt_id: r for r in original_receipts(case)}, True
                    )[1]
                ):
                    raise ValueError(f"Invalid original evidence for {old.case_id}")
                dest.write(old.model_dump_json() + "\n")
            dest.flush()
            os.fsync(dest.fileno())
        for change in changes:
            for receipt in change.after.receipts[len(change.before.receipts) :]:
                write_receipt(conn, change.before.case_id, receipt)
            save_case(conn, change.after)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
