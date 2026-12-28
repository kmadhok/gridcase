"""Case orchestration: compare -> plan -> execute -> explain -> act, and the later re-check.

Two LLM calls at most per case in the happy path (plan, explain); up to two plan retries.
The re-check is fully deterministic: every step re-runs at the new as_of and falsifiers are
re-applied; no model call.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import duckdb

from gridcase.actions.publish import publish_case
from gridcase.explain.brief import assemble
from gridcase.explain.explainer import explain, rank_hypotheses
from gridcase.explain.schema import Conclusion
from gridcase.followthrough import (
    NEW,
    coverage_only,
    drill,
    independent_drivers,
    limited_opening,
    rerank,
    save_follow_up,
)
from gridcase.ledger.schema import Receipt
from gridcase.ledger.store import write_receipt
from gridcase.memory.cases import (
    PRIOR_SEASON as PRIOR_SEASON,
)
from gridcase.memory.cases import (
    CaseRecord,
    advance,
    close_case,
    effective_prior,
    get_case,
    new_case,
    save_case,
    similar_cases,
)
from gridcase.planner.context import BASELINE_DAYS, build_context, case_window
from gridcase.planner.executor import ExecutionResult, evaluate_hypotheses, execute_plan
from gridcase.planner.hypotheses import load_templates
from gridcase.planner.llm import LLM, LLMUsage
from gridcase.planner.planner import make_plan
from gridcase.planner.schema import InvestigationPlan
from gridcase.semantic.kpis import Filters, segment_label
from gridcase.tools.base import ToolError, run_tool
from gridcase.trace import Tracer, active_tracer

log = logging.getLogger("gridcase")


def investigate(
    conn: duckdb.DuckDBPyConnection,
    llm: LLM,
    kpi: str,
    as_of: datetime,
    filters: Filters | None = None,
    trigger: Receipt | None = None,
    dry_run: bool = True,
    window: tuple[datetime, datetime] | None = None,
    on_open: Callable[[str], None] | None = None,
) -> CaseRecord:
    """Why did `kpi` (in the segment `filters`) move? The window is the alarm's run of hours,
    the hours a person picked (`window`, from the Explore page), or else the last complete
    hours before as_of. `on_open` hears the case id as soon as the case exists, so a page can
    follow its progress."""
    filters = dict(filters or {})
    case = new_case(conn, entity=segment_label(filters), metric=kpi, as_of=as_of)
    tracer = Tracer()
    token = active_tracer.set(tracer)
    try:
        if on_open is not None:
            on_open(case.case_id)
        if trigger is not None:  # the alarm that opened this case is its first piece of evidence
            write_receipt(conn, case.case_id, trigger)
        window = window or case_window(as_of, trigger.output if trigger is not None else None)
        with tracer.span("stage", "compare"):
            compare = run_tool(
                conn,
                "kpi.compare",
                {"kpi": kpi, "filters": filters, "window": window, "baseline_days": BASELINE_DAYS},
                as_of,
                case_id=case.case_id,
            )

        priors = {t.id: effective_prior(conn, t.id, kpi, PRIOR_SEASON) for t in load_templates()}
        similar = [
            {"case_id": c.case_id, "as_of": c.as_of.isoformat(), "top_hypothesis": c.top_hypothesis}
            for c in similar_cases(conn, case.entity, kpi, case.season)
        ]
        ctx = build_context(
            conn,
            case.case_id,
            kpi,
            filters,
            as_of,
            window,
            compare.output,
            priors={h: p.mean() for h, p in priors.items()},
            trigger=trigger.output if trigger is not None else None,
            similar_cases=similar,
        )
        with tracer.span("llm", "plan") as detail:
            plan, attempts, usage = make_plan(llm, ctx)
            detail.update(usage.model_dump(), attempts=attempts)
        case.plan, case.plan_attempts = plan, attempts
        case.llm_usage = case.llm_usage + usage
        case.llm_calls += attempts
        save_case(conn, case)
        advance(conn, case.case_id, "planned")

        advance(conn, case.case_id, "executing")
        with tracer.span("stage", "execute"):
            execute_seq = len(tracer.spans) - 1
            result = execute_plan(conn, plan, case.case_id)
            executed = [sid for sid in result.order if result.step_status[sid] != "skipped"]
            checks = [s for s in tracer.spans if s.parent_seq == execute_seq]
            # One run_tool per step that ran; if that ever changes, leave the rows unlabelled.
            if len(checks) == len(executed):
                for span, sid in zip(checks, executed, strict=True):
                    span.detail["step_id"] = sid
        case = get_case(conn, case.case_id)
        case.plan, case.plan_attempts = plan, attempts

        ranked = rank_hypotheses(result, priors, change_size(compare.output))
        ranked = independent_drivers(ranked, kpi)
        extra: list[Receipt] = []
        if not result.errors or kpi == "returning_share":
            with tracer.span("stage", "drill"):
                extra = drill(conn, compare, case.receipts, ranked)
                for r in extra:
                    write_receipt(conn, case.case_id, r)
                case.receipts.extend(extra)
        mix = next((r for r in extra if r.tool == "investigation.wallet_mix"), None)
        ranked = rerank(ranked, compare, mix)
        with tracer.span("llm", "explain") as detail:
            if kpi == "returning_share" and not any(
                v.id == "D0_DATA_PROBLEM" and v.status == "supported" for v in ranked
            ):
                # The count comparison has an exact answer. No model round trip needed.
                conclusion = Conclusion(
                    case_id=case.case_id, ranked=ranked, top_hypothesis=None, claims=[]
                )
                dropped: list[str] = []
                u2, overruled = LLMUsage(), None
            else:
                conclusion, dropped, u2, overruled = explain(
                    llm, case.case_id, ranked, case.receipts, ctx.model_dump(mode="json")
                )
            conclusion, rejected = assemble(conclusion, compare, case.receipts, extra)
            dropped.extend(rejected)
            detail.update(u2.model_dump())
            if overruled is not None:  # the ranker's pick stands; keep what the model said
                detail.update(
                    model_top_hypothesis=overruled,
                    top_hypothesis=conclusion.top_hypothesis,
                )
        # explain already verified the claims; record only its returned counts here.
        with tracer.span("stage", "verify") as detail:
            detail.update(
                kept=len(conclusion.claims),
                dropped=len(dropped),
                interpretation=sum(c.tier == "inferred" for c in conclusion.claims),
            )
        case.step_errors = dict(result.errors)
        conclusion = explanation_caveats(conclusion, compare.output, plan, case.step_errors)
        case.conclusion = conclusion
        case.top_hypothesis = conclusion.top_hypothesis
        case.llm_usage = case.llm_usage + u2
        case.llm_calls = llm.calls
        case.recheck = None
        save_case(conn, case)
        advance(conn, case.case_id, "concluded")

        with tracer.span("stage", "publish"):
            case = get_case(conn, case.case_id)
            case.action = publish_case(conn, case, dry_run=dry_run) | {"dropped_claims": dropped}
            save_case(conn, case)
            advance(conn, case.case_id, "action_taken")
            return get_case(conn, case.case_id)
    except Exception:
        try:
            # Lifecycle writes may be newer than this in-memory copy. Keep that state
            # while preserving usage accumulated since the last successful save.
            case.state = get_case(conn, case.case_id).state
            save_case(conn, case)
        except Exception:
            log.exception("could not save usage for case %s", case.case_id)
        try:
            if get_case(conn, case.case_id).state in ("detected", "planned", "executing"):
                advance(conn, case.case_id, "failed")
        except Exception:
            log.exception("could not mark case %s failed", case.case_id)
        raise
    finally:
        active_tracer.reset(token)
        try:  # a trace must never break, or hide the error of, the investigation it observes
            tracer.save(conn, case.case_id)
        except Exception:
            log.exception("could not save the trace of case %s", case.case_id)


def explanation_caveats(
    conclusion: Conclusion,
    compare_output: dict[str, Any],
    plan: InvestigationPlan,
    step_errors: dict[str, str],
) -> Conclusion:
    """Evidence limitations applied to both initial and rewritten explanations."""
    notes = list(conclusion.caveats)
    usual = within_usual_range(compare_output)
    if usual and not limited_opening(conclusion):
        notes.append(usual)
    if step_errors:
        failed = ", ".join(
            f"{sid} ({next((s.tool for s in plan.steps if s.step_id == sid), '?')}): {msg[:80]}"
            for sid, msg in step_errors.items()
        )
        notes.append(
            f"{len(step_errors)} of {len(plan.steps)} planned steps failed and produced no "
            f"evidence: {failed}"
        )
    return conclusion.model_copy(update={"caveats": notes})


def within_usual_range(o: dict[str, Any]) -> str | None:
    """A note when the KPI sits inside the range of the same hours on previous days: there may
    be nothing to explain (a person can ask about any window, not only alarmed ones)."""
    lo, hi, now = o.get("lowest_past"), o.get("highest_past"), o.get("now")
    if o.get("insufficient") or lo is None or hi is None or now is None or not lo <= now <= hi:
        return None
    return (
        f"These hours are within the usual range: the same hours on each of the previous "
        f"{o['baseline_days_used']} days ranged from {lo:,.2f} to {hi:,.2f}, and now it is "
        f"{now:,.2f}. There may be nothing unusual to explain."
    )


def change_size(compare_output: dict[str, Any]) -> float:
    """How big the change was (what the drivers' `explains` fields are divided by)."""
    return abs(float(compare_output.get("change") or 0.0))


@dataclass
class RecheckResult:
    verdicts: dict[str, str]
    diffs: dict[str, dict[str, Any]] = field(default_factory=dict)
    result: ExecutionResult | None = None


def recheck(conn: duckdb.DuckDBPyConnection, case_id: str, as_of: datetime) -> RecheckResult:
    case = get_case(conn, case_id)
    if case.state in ("failed", "closed"):
        log.info("skipping recheck of %s case %s", case.state, case_id)
        return RecheckResult(verdicts={})
    if case.plan is None or case.conclusion is None:
        raise ValueError("case has no plan/conclusion to re-check")
    if case.state in ("action_taken", "concluded"):
        if case.state == "concluded":
            advance(conn, case_id, "action_taken")
        advance(conn, case_id, "rechecking")
    plan = case.plan.model_copy(update={"as_of": as_of})
    result = ExecutionResult()
    old_by_step = {}
    old_receipts = {r.receipt_id: r for r in case.receipts}
    for step in plan.steps:
        try:
            r = run_tool(conn, step.tool, step.inputs, as_of, case_id=case_id)
        except ToolError as e:
            result.step_status[step.step_id] = "failed"
            result.errors[step.step_id] = str(e)
            continue
        result.receipts.append(r)
        result.step_status[step.step_id] = "ran"
        result.step_outputs[step.step_id] = r.output
        result.outputs[step.tool] = r.output
        old_by_step[step.step_id] = r
    for h in plan.hypotheses:
        result.hypothesis_status[h] = "open"
    evaluate_hypotheses(plan, result)

    priors = {
        t.id: effective_prior(conn, t.id, case.metric, PRIOR_SEASON) for t in load_templates()
    }
    first = next((r for r in case.receipts if r.tool == "kpi.compare"), None)
    ranked = rank_hypotheses(result, priors, change_size(first.output) if first else 0.0)
    if case.metric == "new_traders" and NEW in result.hypothesis_status:
        ranked = independent_drivers(ranked, case.metric)
        result.evaluation[NEW] = None
        result.hypothesis_status[NEW] = "open"
    if first and case.metric == "returning_share":
        updated = next(
            (r for r in result.receipts if r.tool == "kpi.compare" and r.inputs == first.inputs),
            None,
        )
        try:
            if updated is None:
                updated = run_tool(conn, "kpi.compare", first.inputs, as_of, case_id=case_id)
                result.receipts.append(updated)
            extra = drill(conn, updated, result.receipts, ranked)
        except ToolError as exc:
            result.errors["wallet_mix"] = str(exc)
            extra = []
        for r in extra:
            write_receipt(conn, case_id, r)
        result.receipts.extend(extra)
        ranked = rerank(
            ranked,
            updated or first,
            next((r for r in extra if r.tool == "investigation.wallet_mix"), None),
        )
        for v in ranked:
            result.evaluation[v.id] = {"supported": False, "refuted": True}.get(v.status)
            result.hypothesis_status[v.id] = v.status
    new_top = next(
        (
            v.id
            for v in ranked
            if v.status == "supported"
            or (case.metric not in ("returning_share", "new_traders") and v.status == "open")
        ),
        None,
    )
    verdicts: dict[str, str] = {}
    for h in plan.hypotheses:
        truth = result.evaluation.get(h)
        if truth is True:
            verdicts[h] = "refuted"
        elif truth is False:
            verdicts[h] = (
                "superseded" if (h == case.top_hypothesis and new_top != h) else "confirmed"
            )
        else:
            verdicts[h] = "open"
    if first and limited_opening(case.conclusion):
        new_top = coverage_only(conn, first, as_of, result.receipts, verdicts)
    diffs = {
        h: {
            "before": next((v.status for v in case.conclusion.ranked if v.id == h), None),
            "after": verdicts[h],
        }
        for h in plan.hypotheses
    }
    later = save_follow_up(conn, first, as_of, case.conclusion) if first else {}
    case = get_case(conn, case_id)
    case.recheck = {
        **later,
        "as_of": as_of.isoformat(),
        "verdicts": verdicts,
        "diffs": diffs,
        "new_top": new_top,
        "old_receipts": sorted(old_receipts),
        "new_receipts": [r.receipt_id for r in result.receipts],
    }
    case.top_hypothesis = new_top
    save_case(conn, case)
    close_case(conn, case_id, verdicts)
    return RecheckResult(verdicts=verdicts, diffs=diffs, result=result)
