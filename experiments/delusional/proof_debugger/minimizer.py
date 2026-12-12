"""Zeller Delta-Debugging (ddmin) Structural Minimizer for Governed GridCase Bundles (10000x).

Given any CaseBundle and a boolean distinguishing predicate P(case) -> bool, shrinks the case
across four orthogonal axes while preserving:
  1. P(minimized) == True
  2. D0_DATA_PROBLEM present and first in plan.hypotheses (Hard Rule 4)
  3. validate_plan(minimized.plan) == [] (valid DAG, >=2 hypotheses, every hypothesis falsifiable)
  4. 100% valid SHA-256 Receipt.compute_id hashes on every receipt
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .core import (
    CaseBundle,
    Claim,
    Conclusion,
    InvestigationPlan,
    Receipt,
    ToolStep,
    evaluate_and_rank,
    validate_plan,
)
from .counterfactual import rebuild_receipts_from_hours


@dataclass(frozen=True)
class MinimizationStats:
    hours_before: int
    hours_after: int
    segments_before: int
    segments_after: int
    hypotheses_before: int
    hypotheses_after: int
    receipts_before: int
    receipts_after: int
    claims_before: int
    claims_after: int
    bytes_before: int
    bytes_after: int
    compression_ratio: float
    predicate_evals: int
    one_minimal_hours: bool
    one_minimal_hypotheses: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "hours_before": self.hours_before,
            "hours_after": self.hours_after,
            "segments_before": self.segments_before,
            "segments_after": self.segments_after,
            "hypotheses_before": self.hypotheses_before,
            "hypotheses_after": self.hypotheses_after,
            "receipts_before": self.receipts_before,
            "receipts_after": self.receipts_after,
            "claims_before": self.claims_before,
            "claims_after": self.claims_after,
            "bytes_before": self.bytes_before,
            "bytes_after": self.bytes_after,
            "compression_ratio": round(self.compression_ratio, 4),
            "predicate_evals": self.predicate_evals,
            "one_minimal_hours": self.one_minimal_hours,
            "one_minimal_hypotheses": self.one_minimal_hypotheses,
        }


@dataclass(frozen=True)
class MinimizationResult:
    original_case_id: str
    minimized: CaseBundle
    stats: MinimizationStats

    def to_dict(self) -> dict[str, Any]:
        return {
            "original_case_id": self.original_case_id,
            "minimized": self.minimized.to_dict(),
            "stats": self.stats.to_dict(),
        }


def _ddmin(items: list[Any], test: Callable[[list[Any]], bool], *, min_len: int = 1) -> list[Any]:
    """Classic Zeller ddmin returning a 1-minimal sublist satisfying `test`."""
    cur = list(items)
    n = 2
    while len(cur) > min_len:
        chunk_size = max(1, len(cur) // n)
        chunks = [cur[i : i + chunk_size] for i in range(0, len(cur), chunk_size)]
        reduced = False
        # 1. Try individual chunks first (fast coarse reduction)
        if n > 1:
            for ch in chunks:
                if len(ch) >= min_len and test(ch):
                    cur = ch
                    n = 2
                    reduced = True
                    break
        if reduced:
            continue
        # 2. Try complements (removing one chunk at a time)
        for idx in range(len(chunks)):
            comp = [x for j, ch in enumerate(chunks) if j != idx for x in ch]
            if len(comp) >= min_len and test(comp):
                cur = comp
                n = max(n - 1, 2)
                reduced = True
                break
        if reduced:
            continue
        if n >= len(cur):
            break
        n = min(len(cur), n * 2)
    return cur


def _count_unique_segments(slices: list[dict[str, Any]]) -> int:
    seen: set[tuple[str, str]] = set()
    for sl in slices:
        for dim, dmap in sl.get("dimensions", {}).items():
            for seg in dmap:
                seen.add((dim, seg))
    return len(seen)


def _rebuild_from_slices(bundle: CaseBundle, slices: list[dict[str, Any]]) -> CaseBundle:
    """Rebuild content-hashed receipts, fresh claims, and ranked conclusion from new hourly slices."""
    if not slices:
        raise ValueError("empty slices")
    rebuilt_recs, old_to_new = rebuild_receipts_from_hours(bundle, slices)
    new_step_map = {
        sid: old_to_new.get(rid, rid) for sid, rid in bundle.step_receipt_ids.items()
    }
    by_tool = {r.tool: r for r in rebuilt_recs}
    new_claims: list[Claim] = []
    if bundle.conclusion is not None:
        # Regenerate grounded numeric claims if they cited kpi.compare or by.market, else remap IDs
        for c in bundle.conclusion.claims:
            remapped_ids = [old_to_new.get(rid, rid) for rid in c.receipt_ids]
            cited_tools = {
                r.tool for r in rebuilt_recs if r.receipt_id in set(remapped_ids)
            }
            if cited_tools == {"kpi.compare"} and "kpi.compare" in by_tool:
                co = by_tool["kpi.compare"].output
                if co.get("pct_change") is not None:
                    text = (
                        f"Volume moved {co['pct_change']:.0f}% to ${co['now']:,.0f} "
                        f"versus ${co['expected']:,.0f} expected."
                    )
                    new_claims.append(Claim(text=text, receipt_ids=remapped_ids, tier=c.tier))
                    continue
            if cited_tools == {"by.market"} and "by.market" in by_tool:
                mo = by_tool["by.market"].output
                if mo.get("top_segment") and mo.get("top_share") is not None:
                    text = (
                        f"{mo['top_segment']} drove {mo['top_share'] * 100:.0f}% "
                        f"of the ${abs(mo['total_change']):,.0f} change."
                    )
                    new_claims.append(Claim(text=text, receipt_ids=remapped_ids, tier=c.tier))
                    continue
            new_claims.append(Claim(text=c.text, receipt_ids=remapped_ids, tier=c.tier))

    ev = (
        evaluate_and_rank(bundle.plan, {r.receipt_id: r for r in rebuilt_recs}, new_step_map)
        if bundle.plan is not None
        else None
    )
    new_conc = (
        Conclusion(
            case_id=bundle.case_id,
            top_hypothesis=ev.top_hypothesis if ev else bundle.conclusion.top_hypothesis,
            ranked=ev.ranked if ev else bundle.conclusion.ranked,
            claims=new_claims,
            caveats=bundle.conclusion.caveats,
        )
        if bundle.conclusion is not None
        else None
    )
    return CaseBundle(
        case_id=bundle.case_id,
        entity=bundle.entity,
        metric=bundle.metric,
        as_of=bundle.as_of,
        plan=bundle.plan,
        conclusion=new_conc,
        receipts=rebuilt_recs,
        step_receipt_ids=new_step_map,
        hourly_slices=slices,
        meta=bundle.meta,
    )


def _prune_segments(
    bundle: CaseBundle, dim: str, keep_segments: set[str]
) -> CaseBundle:
    """Keep only `keep_segments` in dimension `dim` across all hourly slices (rescaling totals if market)."""
    new_slices = copy.deepcopy(bundle.hourly_slices)
    for sl in new_slices:
        dims = sl.get("dimensions", {})
        if dim in dims:
            dims[dim] = {k: v for k, v in dims[dim].items() if k in keep_segments}
            if dim == "market":
                sl["now"] = round(sum(float(v["now"]) for v in dims[dim].values()), 4)
                sl["expected"] = round(sum(float(v["expected"]) for v in dims[dim].values()), 4)
    return _rebuild_from_slices(bundle, new_slices)


def _prune_hypotheses(bundle: CaseBundle, keep_hyps: list[str]) -> CaseBundle | None:
    """Restrict plan.hypotheses to `keep_hyps` (always keeping D0 first) and drop unused steps/receipts."""
    if bundle.plan is None:
        return None
    if not keep_hyps or keep_hyps[0] != "D0_DATA_PROBLEM" or len(keep_hyps) < 2:
        return None
    keep_set = set(keep_hyps)
    cited_rids: set[str] = set()
    if bundle.conclusion is not None:
        for c in bundle.conclusion.claims:
            cited_rids.update(c.receipt_ids)

    new_steps: list[ToolStep] = []
    for s in bundle.plan.steps:
        kept_h = [h for h in s.hypothesis_ids if h in keep_set]
        rid = bundle.step_receipt_ids.get(s.step_id)
        # Keep step if it tests a kept hypothesis OR its receipt is cited by a claim OR it is data.coverage
        if kept_h or (rid is not None and rid in cited_rids) or s.tool == "data.coverage":
            new_steps.append(
                ToolStep(
                    step_id=s.step_id,
                    tool=s.tool,
                    inputs=s.inputs,
                    hypothesis_ids=kept_h,
                    depends_on=[d for d in s.depends_on],
                )
            )
    valid_step_ids = {s.step_id for s in new_steps}
    new_steps = [
        ToolStep(
            step_id=s.step_id,
            tool=s.tool,
            inputs=s.inputs,
            hypothesis_ids=s.hypothesis_ids,
            depends_on=[d for d in s.depends_on if d in valid_step_ids],
        )
        for s in new_steps
    ]
    new_plan = InvestigationPlan(
        case_id=bundle.plan.case_id,
        as_of=bundle.plan.as_of,
        hypotheses=list(keep_hyps),
        steps=new_steps,
        budget_steps=bundle.plan.budget_steps,
        source=bundle.plan.source,
    )
    if validate_plan(new_plan):
        return None

    used_rids = {
        bundle.step_receipt_ids[s.step_id]
        for s in new_steps
        if s.step_id in bundle.step_receipt_ids
    } | cited_rids
    new_receipts = [r for r in bundle.receipts if r.receipt_id in used_rids]
    new_step_map = {
        s.step_id: bundle.step_receipt_ids[s.step_id]
        for s in new_steps
        if s.step_id in bundle.step_receipt_ids
    }
    ev = evaluate_and_rank(new_plan, {r.receipt_id: r for r in new_receipts}, new_step_map)
    new_conc = (
        Conclusion(
            case_id=bundle.case_id,
            top_hypothesis=ev.top_hypothesis,
            ranked=ev.ranked,
            claims=bundle.conclusion.claims,
            caveats=bundle.conclusion.caveats,
        )
        if bundle.conclusion is not None
        else None
    )
    return CaseBundle(
        case_id=bundle.case_id,
        entity=bundle.entity,
        metric=bundle.metric,
        as_of=bundle.as_of,
        plan=new_plan,
        conclusion=new_conc,
        receipts=new_receipts,
        step_receipt_ids=new_step_map,
        hourly_slices=bundle.hourly_slices,
        meta=bundle.meta,
    )


def _prune_claims(bundle: CaseBundle, keep_claims: list[Claim]) -> CaseBundle:
    if bundle.conclusion is None:
        return bundle
    return CaseBundle(
        case_id=bundle.case_id,
        entity=bundle.entity,
        metric=bundle.metric,
        as_of=bundle.as_of,
        plan=bundle.plan,
        conclusion=Conclusion(
            case_id=bundle.case_id,
            top_hypothesis=bundle.conclusion.top_hypothesis,
            ranked=bundle.conclusion.ranked,
            claims=keep_claims,
            caveats=bundle.conclusion.caveats,
        ),
        receipts=bundle.receipts,
        step_receipt_ids=bundle.step_receipt_ids,
        hourly_slices=bundle.hourly_slices,
        meta=bundle.meta,
    )


def minimize_case(
    bundle: CaseBundle,
    predicate: Callable[[CaseBundle], bool],
    *,
    min_hours: int = 1,
    min_claims: int = 1,
) -> MinimizationResult:
    """Delta-debug a governed CaseBundle to a 1-minimal distinguishing witness."""
    evals = 0

    def check(cand: CaseBundle) -> bool:
        nonlocal evals
        evals += 1
        if cand.plan is not None and validate_plan(cand.plan):
            return False
        if not all(r.hash_valid() for r in cand.receipts):
            return False
        return predicate(cand)

    if not check(bundle):
        raise ValueError("Input CaseBundle does not satisfy the distinguishing predicate")

    bytes_before = len(json.dumps(bundle.to_dict(), sort_keys=True))
    hours_before = len(bundle.hourly_slices)
    segs_before = _count_unique_segments(bundle.hourly_slices)
    hyps_before = len(bundle.plan.hypotheses) if bundle.plan else 0
    recs_before = len(bundle.receipts)
    claims_before = len(bundle.conclusion.claims) if bundle.conclusion else 0

    cur = bundle

    # Axis 1: ddmin over hourly slices
    if len(cur.hourly_slices) > min_hours:
        def test_hours(sub_slices: list[dict[str, Any]]) -> bool:
            try:
                cand = _rebuild_from_slices(cur, sub_slices)
            except Exception:
                return False
            return check(cand)

        best_slices = _ddmin(cur.hourly_slices, test_hours, min_len=min_hours)
        if len(best_slices) < len(cur.hourly_slices):
            cur = _rebuild_from_slices(cur, best_slices)

    # Axis 2: ddmin over segments per dimension (market last or first so totals stay consistent)
    if cur.hourly_slices:
        dims_present = sorted(
            {d for sl in cur.hourly_slices for d in sl.get("dimensions", {})}
        )
        # Minimize non-market dimensions first, then market (which updates slice totals)
        ordered_dims = [d for d in dims_present if d != "market"] + (
            ["market"] if "market" in dims_present else []
        )
        for dim in ordered_dims:
            segs = sorted(
                {s for sl in cur.hourly_slices for s in sl.get("dimensions", {}).get(dim, {})}
            )
            if len(segs) <= 1:
                continue

            def test_segs(sub_segs: list[str], _dim: str = dim) -> bool:
                try:
                    cand = _prune_segments(cur, _dim, set(sub_segs))
                except Exception:
                    return False
                return check(cand)

            best_segs = _ddmin(segs, test_segs, min_len=1)
            if len(best_segs) < len(segs):
                cur = _prune_segments(cur, dim, set(best_segs))

    # Axis 3: prune non-essential claims first (frees up unused receipts!)
    if cur.conclusion is not None and len(cur.conclusion.claims) > min_claims:
        def test_claims(sub_claims: list[Claim]) -> bool:
            cand = _prune_claims(cur, sub_claims)
            return check(cand)

        best_claims = _ddmin(cur.conclusion.claims, test_claims, min_len=min_claims)
        if len(best_claims) < len(cur.conclusion.claims):
            cur = _prune_claims(cur, best_claims)

    # Axis 4: prune non-essential hypotheses (NEVER drop D0_DATA_PROBLEM; keep D0 first!)
    if cur.plan is not None and len(cur.plan.hypotheses) > 2:
        non_d0 = [h for h in cur.plan.hypotheses if h != "D0_DATA_PROBLEM"]

        def test_hyps(sub_non_d0: list[str]) -> bool:
            cand = _prune_hypotheses(cur, ["D0_DATA_PROBLEM", *sub_non_d0])
            return cand is not None and check(cand)

        best_non_d0 = _ddmin(non_d0, test_hyps, min_len=1)
        if len(best_non_d0) < len(non_d0):
            pruned = _prune_hypotheses(cur, ["D0_DATA_PROBLEM", *best_non_d0])
            if pruned is not None:
                cur = pruned

    # Re-prune unused dimensions from hourly_slices whose tool is no longer in receipts
    active_tools = {r.tool for r in cur.receipts}
    tool_for_dim = {
        "market": "by.market",
        "category": "by.category",
        "size_band": "by.size",
        "trader_type": "by.trader",
        "odds_band": "by.odds",
        "market_kind": "by.kind",
    }
    if cur.hourly_slices:
        trimmed_slices = copy.deepcopy(cur.hourly_slices)
        for sl in trimmed_slices:
            dims = sl.get("dimensions", {})
            for d in list(dims):
                if tool_for_dim.get(d) not in active_tools and d != "market":
                    del dims[d]
        cand = CaseBundle(
            case_id=f"{cur.case_id}-min",
            entity=cur.entity,
            metric=cur.metric,
            as_of=cur.as_of,
            plan=cur.plan,
            conclusion=cur.conclusion,
            receipts=cur.receipts,
            step_receipt_ids=cur.step_receipt_ids,
            hourly_slices=trimmed_slices,
            meta={**cur.meta, "minimized_from": bundle.case_id},
        )
        if check(cand):
            cur = cand

    # Certify 1-minimality on hours and hypotheses
    one_min_hours = True
    if len(cur.hourly_slices) > min_hours:
        for i in range(len(cur.hourly_slices)):
            sub_s = [s for j, s in enumerate(cur.hourly_slices) if j != i]
            try:
                if check(_rebuild_from_slices(cur, sub_s)):
                    one_min_hours = False
                    break
            except Exception:
                pass

    one_min_hyps = True
    if cur.plan is not None and len(cur.plan.hypotheses) > 2:
        non_d0 = [h for h in cur.plan.hypotheses if h != "D0_DATA_PROBLEM"]
        for i in range(len(non_d0)):
            sub_h = ["D0_DATA_PROBLEM", *[h for j, h in enumerate(non_d0) if j != i]]
            cand_h = _prune_hypotheses(cur, sub_h)
            if cand_h is not None and check(cand_h):
                one_min_hyps = False
                break

    bytes_after = len(json.dumps(cur.to_dict(), sort_keys=True))
    stats = MinimizationStats(
        hours_before=hours_before,
        hours_after=len(cur.hourly_slices),
        segments_before=segs_before,
        segments_after=_count_unique_segments(cur.hourly_slices),
        hypotheses_before=hyps_before,
        hypotheses_after=len(cur.plan.hypotheses) if cur.plan else 0,
        receipts_before=recs_before,
        receipts_after=len(cur.receipts),
        claims_before=claims_before,
        claims_after=len(cur.conclusion.claims) if cur.conclusion else 0,
        bytes_before=bytes_before,
        bytes_after=bytes_after,
        compression_ratio=(bytes_after / bytes_before) if bytes_before else 1.0,
        predicate_evals=evals,
        one_minimal_hours=one_min_hours,
        one_minimal_hypotheses=one_min_hyps,
    )
    return MinimizationResult(original_case_id=bundle.case_id, minimized=cur, stats=stats)
