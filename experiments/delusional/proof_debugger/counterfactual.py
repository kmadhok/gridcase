"""Counterfactual Collapse & Ablation Engine (1000x).

Answers three concrete questions for any governed GridCase case:
1. Receipt ablation: If receipt R (or a pair of receipts) is removed, which claims collapse,
   which hypothesis verdicts flip, does D0_DATA_PROBLEM open, and what is the exact
   Minimum Witness Set of receipts?
2. Hour removal & outage injection: If hour H's trades are removed from the window, or if
   the collector suffered a 60-minute gap in hour H, which published claim numbers drift
   beyond +/-1%, does top_hypothesis flip, and does D0_DATA_PROBLEM preempt the case?
3. Analytic stability radius: What is the exact leaf-field delta required to cross each
   driver's falsifier threshold, and what is the case's overall fragility index?
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Any

from .core import (
    BREAKDOWNS,
    HYPOTHESIS_TEMPLATES,
    And,
    CaseBundle,
    Claim,
    Cmp,
    Conclusion,
    EvaluatedCase,
    Not,
    Or,
    Receipt,
    Rule,
    evaluate_and_rank,
    lookup_path,
    parse_falsifier,
    validate_plan,
)
from .trace import trace_case


@dataclass(frozen=True)
class HypothesisDelta:
    hypothesis_id: str
    old_status: str
    new_status: str
    old_confidence: float
    new_confidence: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "hypothesis_id": self.hypothesis_id,
            "old_status": self.old_status,
            "new_status": self.new_status,
            "old_confidence": round(self.old_confidence, 6),
            "new_confidence": round(self.new_confidence, 6),
        }


@dataclass(frozen=True)
class ClaimCollapse:
    claim_index: int
    text: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {"claim_index": self.claim_index, "text": self.text, "reason": self.reason}


@dataclass(frozen=True)
class ReceiptAblationOutcome:
    removed_receipt_ids: list[str]
    removed_tools: list[str]
    old_top_hypothesis: str | None
    new_top_hypothesis: str | None
    verdict_flipped: bool
    d0_status_after: str | None
    d0_compromised: bool
    claims_collapsed: list[ClaimCollapse]
    hypothesis_deltas: list[HypothesisDelta]
    role: str  # keystone | supporting | redundant

    def to_dict(self) -> dict[str, Any]:
        return {
            "removed_receipt_ids": list(self.removed_receipt_ids),
            "removed_tools": list(self.removed_tools),
            "old_top_hypothesis": self.old_top_hypothesis,
            "new_top_hypothesis": self.new_top_hypothesis,
            "verdict_flipped": self.verdict_flipped,
            "d0_status_after": self.d0_status_after,
            "d0_compromised": self.d0_compromised,
            "claims_collapsed": [c.to_dict() for c in self.claims_collapsed],
            "hypothesis_deltas": [h.to_dict() for h in self.hypothesis_deltas],
            "role": self.role,
        }


@dataclass(frozen=True)
class AnalyticBoundary:
    hypothesis_id: str
    path: str
    op: str
    threshold: float | str
    observed: Any
    delta_to_flip: float | None
    direction: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "hypothesis_id": self.hypothesis_id,
            "path": self.path,
            "op": self.op,
            "threshold": self.threshold,
            "observed": self.observed,
            "delta_to_flip": None if self.delta_to_flip is None else round(self.delta_to_flip, 6),
            "direction": self.direction,
        }


@dataclass(frozen=True)
class ReceiptAblationReport:
    case_id: str
    baseline_top_hypothesis: str | None
    baseline_grounded_claims: int
    single_ablations: list[ReceiptAblationOutcome]
    pair_emergent_collapses: list[ReceiptAblationOutcome]
    keystone_receipt_ids: list[str]
    redundant_receipt_ids: list[str]
    minimum_witness_receipt_ids: list[str]
    analytic_boundaries: list[AnalyticBoundary]
    fragility_score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "baseline_top_hypothesis": self.baseline_top_hypothesis,
            "baseline_grounded_claims": self.baseline_grounded_claims,
            "single_ablations": [o.to_dict() for o in self.single_ablations],
            "pair_emergent_collapses": [o.to_dict() for o in self.pair_emergent_collapses],
            "keystone_receipt_ids": list(self.keystone_receipt_ids),
            "redundant_receipt_ids": list(self.redundant_receipt_ids),
            "minimum_witness_receipt_ids": list(self.minimum_witness_receipt_ids),
            "analytic_boundaries": [b.to_dict() for b in self.analytic_boundaries],
            "fragility_score": round(self.fragility_score, 4),
        }


@dataclass(frozen=True)
class HourPerturbationOutcome:
    hour: str
    mode: str  # drop_trades | collector_outage
    old_top_hypothesis: str | None
    new_top_hypothesis: str | None
    verdict_flipped: bool
    d0_preempted: bool
    new_total_change: float | None
    new_top_market_share: float | None
    claims_collapsed: list[ClaimCollapse]
    hypothesis_deltas: list[HypothesisDelta]

    def to_dict(self) -> dict[str, Any]:
        return {
            "hour": self.hour,
            "mode": self.mode,
            "old_top_hypothesis": self.old_top_hypothesis,
            "new_top_hypothesis": self.new_top_hypothesis,
            "verdict_flipped": self.verdict_flipped,
            "d0_preempted": self.d0_preempted,
            "new_total_change": None if self.new_total_change is None else round(self.new_total_change, 4),
            "new_top_market_share": None if self.new_top_market_share is None else round(self.new_top_market_share, 6),
            "claims_collapsed": [c.to_dict() for c in self.claims_collapsed],
            "hypothesis_deltas": [h.to_dict() for h in self.hypothesis_deltas],
        }


@dataclass(frozen=True)
class HourCollapseReport:
    case_id: str
    hours_analyzed: int
    baseline_top_hypothesis: str | None
    drop_trade_outcomes: list[HourPerturbationOutcome]
    outage_outcomes: list[HourPerturbationOutcome]
    verdict_flip_hours: list[str]
    claim_collapse_hours: list[str]
    d0_preempt_hours: list[str]
    fragility_score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "hours_analyzed": self.hours_analyzed,
            "baseline_top_hypothesis": self.baseline_top_hypothesis,
            "drop_trade_outcomes": [o.to_dict() for o in self.drop_trade_outcomes],
            "outage_outcomes": [o.to_dict() for o in self.outage_outcomes],
            "verdict_flip_hours": list(self.verdict_flip_hours),
            "claim_collapse_hours": list(self.claim_collapse_hours),
            "d0_preempt_hours": list(self.d0_preempt_hours),
            "fragility_score": round(self.fragility_score, 4),
        }


# --------------------------------------------------------------------------- Analytic Stability Radius


def _collect_boundaries(hid: str, rule: Rule, outputs: dict[str, Any]) -> list[AnalyticBoundary]:
    if isinstance(rule, Cmp):
        obs = lookup_path(outputs, rule.path)
        if isinstance(rule.value, str) or obs is None or isinstance(obs, str | bool):
            return [
                AnalyticBoundary(
                    hypothesis_id=hid,
                    path=rule.path,
                    op=rule.op,
                    threshold=rule.value,
                    observed=obs,
                    delta_to_flip=None,
                    direction="categorical",
                )
            ]
        lv = float(obs)
        if rule.op == "==" and lv == rule.value:
            delta = -1.0 if rule.value == 1.0 else 1.0
        elif rule.op == "!=" and lv != rule.value:
            delta = rule.value - lv
        else:
            delta = rule.value - lv
        direction = "increase" if delta > 0 else "decrease" if delta < 0 else "at_boundary"
        return [
            AnalyticBoundary(
                hypothesis_id=hid,
                path=rule.path,
                op=rule.op,
                threshold=rule.value,
                observed=lv,
                delta_to_flip=delta,
                direction=direction,
            )
        ]
    if isinstance(rule, Not):
        return _collect_boundaries(hid, rule.operand, outputs)
    out: list[AnalyticBoundary] = []
    for p in rule.parts:
        out.extend(_collect_boundaries(hid, p, outputs))
    return out


def compute_analytic_boundaries(bundle: CaseBundle, ev: EvaluatedCase) -> list[AnalyticBoundary]:
    if bundle.plan is None:
        return []
    out: list[AnalyticBoundary] = []
    for h in bundle.plan.hypotheses:
        tmpl = HYPOTHESIS_TEMPLATES.get(h)
        if tmpl is None:
            continue
        rule = parse_falsifier(tmpl.falsifier)
        out.extend(_collect_boundaries(h, rule, ev.hypothesis_outputs.get(h, {})))
    return out


# --------------------------------------------------------------------------- Receipt Ablation


def _subset_bundle(bundle: CaseBundle, keep_ids: set[str]) -> CaseBundle:
    kept_receipts = [r for r in bundle.receipts if r.receipt_id in keep_ids]
    kept_step_map = {
        sid: rid for sid, rid in bundle.step_receipt_ids.items() if rid in keep_ids
    }
    return CaseBundle(
        case_id=bundle.case_id,
        entity=bundle.entity,
        metric=bundle.metric,
        as_of=bundle.as_of,
        plan=bundle.plan,
        conclusion=bundle.conclusion,
        receipts=kept_receipts,
        step_receipt_ids=kept_step_map,
        hourly_slices=bundle.hourly_slices,
        meta=bundle.meta,
    )


def _eval_ablation(
    bundle: CaseBundle,
    base_ev: EvaluatedCase | None,
    base_grounded: set[int],
    remove_ids: list[str],
    drop_uncited_numbers: bool,
) -> ReceiptAblationOutcome:
    all_map = bundle.receipt_map()
    keep_ids = set(all_map) - set(remove_ids)
    sub = _subset_bundle(bundle, keep_ids)
    sub_rep = trace_case(sub, drop_uncited_numbers=drop_uncited_numbers)
    sub_ev = (
        evaluate_and_rank(sub.plan, sub.receipt_map(), sub.step_receipt_ids)
        if sub.plan is not None
        else None
    )

    old_top = base_ev.top_hypothesis if base_ev else None
    new_top = sub_ev.top_hypothesis if sub_ev else None
    verdict_flipped = old_top != new_top

    d0_after = sub_ev.hypothesis_status.get("D0_DATA_PROBLEM") if sub_ev else None
    d0_before = base_ev.hypothesis_status.get("D0_DATA_PROBLEM") if base_ev else None
    d0_compromised = d0_before == "refuted" and d0_after != "refuted"

    collapsed: list[ClaimCollapse] = []
    for cp in sub_rep.claim_proofs:
        if cp.claim_index in base_grounded and cp.status != "grounded":
            collapsed.append(
                ClaimCollapse(
                    claim_index=cp.claim_index,
                    text=cp.text,
                    reason=cp.rejection_code or cp.status,
                )
            )

    h_deltas: list[HypothesisDelta] = []
    if base_ev is not None and sub_ev is not None:
        base_v = {v.id: v for v in base_ev.ranked}
        sub_v = {v.id: v for v in sub_ev.ranked}
        for hid, bv in base_v.items():
            sv = sub_v.get(hid)
            if sv is None:
                continue
            if bv.status != sv.status or abs(bv.confidence - sv.confidence) > 1e-4:
                h_deltas.append(
                    HypothesisDelta(
                        hypothesis_id=hid,
                        old_status=bv.status,
                        new_status=sv.status,
                        old_confidence=bv.confidence,
                        new_confidence=sv.confidence,
                    )
                )

    if verdict_flipped or d0_compromised or collapsed:
        role = "keystone"
    elif h_deltas:
        role = "supporting"
    else:
        role = "redundant"

    return ReceiptAblationOutcome(
        removed_receipt_ids=list(remove_ids),
        removed_tools=[all_map[rid].tool for rid in remove_ids if rid in all_map],
        old_top_hypothesis=old_top,
        new_top_hypothesis=new_top,
        verdict_flipped=verdict_flipped,
        d0_status_after=d0_after,
        d0_compromised=d0_compromised,
        claims_collapsed=collapsed,
        hypothesis_deltas=h_deltas,
        role=role,
    )


def _minimum_witness_set(
    bundle: CaseBundle,
    base_ev: EvaluatedCase | None,
    base_grounded: set[int],
    drop_uncited_numbers: bool,
) -> list[str]:
    """Find smallest receipt subset preserving D0 status, top_hypothesis, and grounded claims."""
    all_ids = [r.receipt_id for r in bundle.receipts]
    base_top = base_ev.top_hypothesis if base_ev else None
    base_d0 = base_ev.hypothesis_status.get("D0_DATA_PROBLEM") if base_ev else None

    def preserves(keep: set[str]) -> bool:
        sub = _subset_bundle(bundle, keep)
        rep = trace_case(sub, drop_uncited_numbers=drop_uncited_numbers)
        for cp in rep.claim_proofs:
            if cp.claim_index in base_grounded and cp.status != "grounded":
                return False
        if sub.plan is not None:
            ev = evaluate_and_rank(sub.plan, sub.receipt_map(), sub.step_receipt_ids)
            if ev.top_hypothesis != base_top:
                return False
            if base_d0 is not None and ev.hypothesis_status.get("D0_DATA_PROBLEM") != base_d0:
                return False
        return True

    if len(all_ids) <= 12:
        for k in range(1, len(all_ids) + 1):
            for combo in itertools.combinations(all_ids, k):
                if preserves(set(combo)):
                    return list(combo)
        return all_ids

    # Greedy backward elimination for larger receipt bundles
    kept = list(all_ids)
    for rid in list(all_ids):
        candidate = set(kept) - {rid}
        if candidate and preserves(candidate):
            kept.remove(rid)
    return kept


def ablate_receipts(
    bundle: CaseBundle,
    *,
    max_subset_size: int = 2,
    drop_uncited_numbers: bool = False,
) -> ReceiptAblationReport:
    if bundle.plan is not None:
        errs = validate_plan(bundle.plan)
        if errs:
            raise ValueError(
                "Refusing to ablate case with invalid plan: "
                + "; ".join(f"{e.code}: {e.message}" for e in errs)
            )
    base_rep = trace_case(bundle, drop_uncited_numbers=drop_uncited_numbers)
    base_ev = (
        evaluate_and_rank(bundle.plan, bundle.receipt_map(), bundle.step_receipt_ids)
        if bundle.plan is not None
        else None
    )
    base_grounded = {cp.claim_index for cp in base_rep.claim_proofs if cp.status == "grounded"}

    singles: list[ReceiptAblationOutcome] = []
    single_collapse_map: dict[str, set[int]] = {}
    for r in bundle.receipts:
        out = _eval_ablation(bundle, base_ev, base_grounded, [r.receipt_id], drop_uncited_numbers)
        singles.append(out)
        single_collapse_map[r.receipt_id] = {c.claim_index for c in out.claims_collapsed}

    emergent_pairs: list[ReceiptAblationOutcome] = []
    if max_subset_size >= 2 and len(bundle.receipts) >= 2:
        single_by_id = {o.removed_receipt_ids[0]: o for o in singles}
        for r1, r2 in itertools.combinations(bundle.receipts, 2):
            out = _eval_ablation(
                bundle, base_ev, base_grounded, [r1.receipt_id, r2.receipt_id], drop_uncited_numbers
            )
            o1 = single_by_id[r1.receipt_id]
            o2 = single_by_id[r2.receipt_id]
            # Flag as emergent if pair flips verdict when neither single did, or collapses a new claim
            union_claims = single_collapse_map[r1.receipt_id] | single_collapse_map[r2.receipt_id]
            pair_claims = {c.claim_index for c in out.claims_collapsed}
            new_flip = out.verdict_flipped and not (o1.verdict_flipped or o2.verdict_flipped)
            new_claim = bool(pair_claims - union_claims)
            if new_flip or new_claim:
                emergent_pairs.append(out)

    keystones = [o.removed_receipt_ids[0] for o in singles if o.role == "keystone"]
    redundants = [o.removed_receipt_ids[0] for o in singles if o.role == "redundant"]
    min_witness = _minimum_witness_set(bundle, base_ev, base_grounded, drop_uncited_numbers)
    boundaries = compute_analytic_boundaries(bundle, base_ev) if base_ev is not None else []

    fragility = len(keystones) / max(len(bundle.receipts), 1)
    return ReceiptAblationReport(
        case_id=bundle.case_id,
        baseline_top_hypothesis=base_ev.top_hypothesis if base_ev else None,
        baseline_grounded_claims=len(base_grounded),
        single_ablations=singles,
        pair_emergent_collapses=emergent_pairs,
        keystone_receipt_ids=keystones,
        redundant_receipt_ids=redundants,
        minimum_witness_receipt_ids=min_witness,
        analytic_boundaries=boundaries,
        fragility_score=fragility,
    )


# --------------------------------------------------------------------------- Hour-Removal & Outage Counterfactuals


def rebuild_receipts_from_hours(
    bundle: CaseBundle,
    slices: list[dict[str, Any]],
    *,
    injected_gap_hours: set[str] | None = None,
) -> tuple[list[Receipt], dict[str, str]]:
    """Deterministically re-aggregate governed tools from hourly slices and re-hash receipts."""
    gap_set = injected_gap_hours or set()
    active = [s for s in slices if s["hour"] not in gap_set and s.get("present", True)]
    gap_minutes = sum(float(s.get("gap_minutes", 0.0)) for s in slices) + 60.0 * len(gap_set)
    empty_hours = sum(1 for s in slices if (not s.get("present", True)) or s["hour"] in gap_set)
    freshness = 4.0
    for r in bundle.receipts:
        if r.tool == "data.coverage" and r.output.get("freshness_minutes") is not None:
            freshness = float(r.output["freshness_minutes"])
            break
    complete = 1 if (gap_minutes == 0.0 and empty_hours == 0 and freshness < 30.0) else 0

    now_total = sum(float(s.get("now", 0.0)) for s in active)
    exp_total = sum(float(s.get("expected", 0.0)) for s in active)
    total_change = now_total - exp_total if active else 0.0
    ratio = (now_total / exp_total) if exp_total else None
    pct_change = (100.0 * (ratio - 1.0)) if ratio is not None else None
    direction = None if total_change == 0 else ("up" if total_change > 0 else "down")

    # Build per-dimension aggregations using exact breakdown.py semantics
    dim_outputs: dict[str, dict[str, Any]] = {}
    for tool_name, dim_key in BREAKDOWNS.items():
        seg_now: dict[str, float] = {}
        seg_exp: dict[str, float] = {}
        for s in active:
            dims = s.get("dimensions", {})
            dmap = dims.get(dim_key, {})
            for seg_name, pair in dmap.items():
                seg_now[seg_name] = seg_now.get(seg_name, 0.0) + float(pair.get("now", 0.0))
                seg_exp[seg_name] = seg_exp.get(seg_name, 0.0) + float(pair.get("expected", 0.0))
        if not seg_now and not seg_exp:
            continue
        rows: list[dict[str, Any]] = []
        for seg_name in sorted(set(seg_now) | set(seg_exp)):
            nv = seg_now.get(seg_name, 0.0)
            ev = seg_exp.get(seg_name, 0.0)
            ch = nv - ev
            sh = (ch / total_change) if total_change else None
            rows.append(
                {
                    "segment": seg_name,
                    "now": round(nv, 4),
                    "expected": round(ev, 4),
                    "change": round(ch, 4),
                    "share_of_change": None if sh is None else round(sh, 6),
                }
            )
        rows.sort(
            key=lambda r: -(r["share_of_change"] or 0.0) if total_change else -abs(r["change"])
        )
        top = rows[0] if rows and total_change else None
        dim_outputs[tool_name] = {
            "kpi": bundle.metric,
            "dimension": dim_key,
            "filters": {},
            "total_change": round(total_change, 4),
            "direction": direction,
            "top_segment": top["segment"] if top else None,
            "top_share": top["share_of_change"] if top else None,
            "top_change": abs(top["change"]) if top else None,
            "second_share": rows[1]["share_of_change"] if top and len(rows) > 1 else None,
            "n_segments": len(rows),
            "segments": rows[:5],
            "baseline_days_used": 7,
            "insufficient": len(active) == 0,
        }

    rebuilt: list[Receipt] = []
    old_to_new_id: dict[str, str] = {}
    for orig in bundle.receipts:
        if orig.tool == "data.coverage":
            out = {
                "gap_minutes": round(gap_minutes, 1),
                "gaps": int(len(gap_set) + sum(1 for s in slices if float(s.get("gap_minutes", 0.0)) > 0)),
                "empty_hours": empty_hours,
                "hours_checked": len(slices),
                "freshness_minutes": freshness,
                "complete": complete,
                "before_record_start": 0,
            }
            eff: float | None = gap_minutes
        elif orig.tool == "kpi.compare":
            out = {
                "kpi": bundle.metric,
                "filters": orig.inputs.get("filters", {}),
                "now": round(now_total, 4),
                "expected": round(exp_total, 4),
                "change": round(total_change, 4),
                "abs_change": round(abs(total_change), 4),
                "ratio": None if ratio is None else round(ratio, 6),
                "pct_change": None if pct_change is None else round(pct_change, 4),
                "direction": direction,
                "typical_spread": orig.output.get("typical_spread", 1500.0),
                "baseline_days_used": int(orig.inputs.get("baseline_days", 7)),
                "lowest_past": orig.output.get("lowest_past"),
                "highest_past": orig.output.get("highest_past"),
                "insufficient": len(active) == 0,
            }
            eff = pct_change
        elif orig.tool in dim_outputs:
            out = dict(dim_outputs[orig.tool])
            out["filters"] = orig.inputs.get("filters", {})
            eff = out["top_share"]
        else:
            out = dict(orig.output)
            eff = orig.effect_size

        new_r = Receipt.build(
            tool=orig.tool,
            inputs=orig.inputs,
            as_of=bundle.as_of,
            data_version=orig.data_version,
            output=out,
            effect_size=eff,
            runtime_ms=orig.runtime_ms,
            sql=orig.sql,
        )
        rebuilt.append(new_r)
        old_to_new_id[orig.receipt_id] = new_r.receipt_id

    return rebuilt, old_to_new_id


def _remap_bundle(
    bundle: CaseBundle, new_receipts: list[Receipt], old_to_new: dict[str, str]
) -> CaseBundle:
    remapped_claims: list[Claim] = []
    if bundle.conclusion is not None:
        for c in bundle.conclusion.claims:
            remapped_claims.append(
                Claim(
                    text=c.text,
                    receipt_ids=[old_to_new.get(rid, rid) for rid in c.receipt_ids],
                    tier=c.tier,
                )
            )
    new_step_map = {
        sid: old_to_new.get(rid, rid) for sid, rid in bundle.step_receipt_ids.items()
    }
    new_conc = (
        Conclusion(
            case_id=bundle.case_id,
            top_hypothesis=bundle.conclusion.top_hypothesis,
            ranked=bundle.conclusion.ranked,
            claims=remapped_claims,
            caveats=bundle.conclusion.caveats,
        )
        if bundle.conclusion
        else None
    )
    return CaseBundle(
        case_id=bundle.case_id,
        entity=bundle.entity,
        metric=bundle.metric,
        as_of=bundle.as_of,
        plan=bundle.plan,
        conclusion=new_conc,
        receipts=new_receipts,
        step_receipt_ids=new_step_map,
        hourly_slices=bundle.hourly_slices,
        meta=bundle.meta,
    )


def analyze_hour_collapse(
    bundle: CaseBundle,
    *,
    drop_uncited_numbers: bool = False,
) -> HourCollapseReport:
    if not bundle.hourly_slices:
        raise ValueError("CaseBundle has no hourly_slices for hour-collapse analysis")
    if bundle.plan is not None:
        errs = validate_plan(bundle.plan)
        if errs:
            raise ValueError(
                "Refusing hour-collapse on invalid plan: "
                + "; ".join(f"{e.code}: {e.message}" for e in errs)
            )

    base_rep = trace_case(bundle, drop_uncited_numbers=drop_uncited_numbers)
    base_ev = (
        evaluate_and_rank(bundle.plan, bundle.receipt_map(), bundle.step_receipt_ids)
        if bundle.plan is not None
        else None
    )
    base_grounded = {cp.claim_index for cp in base_rep.claim_proofs if cp.status == "grounded"}
    base_top = base_ev.top_hypothesis if base_ev else None

    drop_outcomes: list[HourPerturbationOutcome] = []
    outage_outcomes: list[HourPerturbationOutcome] = []

    for sl in bundle.hourly_slices:
        hour = str(sl["hour"])
        for mode in ("drop_trades", "collector_outage"):
            if mode == "drop_trades":
                sub_slices = [s for s in bundle.hourly_slices if s["hour"] != hour]
                new_recs, id_map = rebuild_receipts_from_hours(bundle, sub_slices)
            else:
                new_recs, id_map = rebuild_receipts_from_hours(
                    bundle, bundle.hourly_slices, injected_gap_hours={hour}
                )
            sub_bundle = _remap_bundle(bundle, new_recs, id_map)
            sub_rep = trace_case(sub_bundle, drop_uncited_numbers=drop_uncited_numbers)
            sub_ev = (
                evaluate_and_rank(
                    sub_bundle.plan, sub_bundle.receipt_map(), sub_bundle.step_receipt_ids
                )
                if sub_bundle.plan is not None
                else None
            )

            new_top = sub_ev.top_hypothesis if sub_ev else None
            d0_preempted = new_top == "D0_DATA_PROBLEM" and base_top != "D0_DATA_PROBLEM"

            collapsed: list[ClaimCollapse] = []
            for cp in sub_rep.claim_proofs:
                if cp.claim_index in base_grounded and cp.status != "grounded":
                    collapsed.append(
                        ClaimCollapse(
                            claim_index=cp.claim_index,
                            text=cp.text,
                            reason=cp.rejection_code or cp.status,
                        )
                    )

            h_deltas: list[HypothesisDelta] = []
            if base_ev is not None and sub_ev is not None:
                bv_map = {v.id: v for v in base_ev.ranked}
                sv_map = {v.id: v for v in sub_ev.ranked}
                for hid, bv in bv_map.items():
                    sv = sv_map.get(hid)
                    if sv is not None and (
                        bv.status != sv.status or abs(bv.confidence - sv.confidence) > 1e-4
                    ):
                        h_deltas.append(
                            HypothesisDelta(
                                hypothesis_id=hid,
                                old_status=bv.status,
                                new_status=sv.status,
                                old_confidence=bv.confidence,
                                new_confidence=sv.confidence,
                            )
                        )

            by_tool = {r.tool: r for r in new_recs}
            tot_ch = (
                by_tool["kpi.compare"].output.get("change")
                if "kpi.compare" in by_tool
                else None
            )
            mkt_sh = (
                by_tool["by.market"].output.get("top_share")
                if "by.market" in by_tool
                else None
            )

            outcome = HourPerturbationOutcome(
                hour=hour,
                mode=mode,
                old_top_hypothesis=base_top,
                new_top_hypothesis=new_top,
                verdict_flipped=base_top != new_top,
                d0_preempted=d0_preempted,
                new_total_change=None if tot_ch is None else float(tot_ch),
                new_top_market_share=None if mkt_sh is None else float(mkt_sh),
                claims_collapsed=collapsed,
                hypothesis_deltas=h_deltas,
            )
            if mode == "drop_trades":
                drop_outcomes.append(outcome)
            else:
                outage_outcomes.append(outcome)

    verdict_flip_hours = [o.hour for o in drop_outcomes if o.verdict_flipped]
    claim_collapse_hours = [o.hour for o in drop_outcomes if o.claims_collapsed]
    d0_preempt_hours = [o.hour for o in outage_outcomes if o.d0_preempted]

    # Fragility = weighted mix of verdict-flipping hours and claim-collapsing hours
    n_h = max(len(bundle.hourly_slices), 1)
    fragility = min(1.0, (0.7 * len(verdict_flip_hours) + 0.3 * len(claim_collapse_hours)) / n_h)

    return HourCollapseReport(
        case_id=bundle.case_id,
        hours_analyzed=len(bundle.hourly_slices),
        baseline_top_hypothesis=base_top,
        drop_trade_outcomes=drop_outcomes,
        outage_outcomes=outage_outcomes,
        verdict_flip_hours=verdict_flip_hours,
        claim_collapse_hours=claim_collapse_hours,
        d0_preempt_hours=d0_preempt_hours,
        fragility_score=fragility,
    )


def format_ablation_report(rep: ReceiptAblationReport) -> str:
    lines = [
        f"=== RECEIPT ABLATION: {rep.case_id} | baseline={rep.baseline_top_hypothesis} "
        f"| fragility={rep.fragility_score:.2f} ===",
        f"Keystone receipts ({len(rep.keystone_receipt_ids)}): "
        + (", ".join(r[:8] for r in rep.keystone_receipt_ids) or "none"),
        f"Redundant receipts ({len(rep.redundant_receipt_ids)}): "
        + (", ".join(r[:8] for r in rep.redundant_receipt_ids) or "none"),
        f"Minimum Witness Set ({len(rep.minimum_witness_receipt_ids)} receipts): "
        + ", ".join(r[:8] for r in rep.minimum_witness_receipt_ids),
    ]
    for o in rep.single_ablations:
        rid = o.removed_receipt_ids[0][:8]
        tool = o.removed_tools[0]
        effects: list[str] = []
        if o.verdict_flipped:
            effects.append(f"verdict {o.old_top_hypothesis}->{o.new_top_hypothesis}")
        if o.d0_compromised:
            effects.append(f"D0->{o.d0_status_after}")
        if o.claims_collapsed:
            effects.append(f"{len(o.claims_collapsed)} claim(s) collapsed")
        if not effects:
            effects.append("no collapse")
        lines.append(f"  - drop {rid} ({tool:13s}) [{o.role:10s}]: " + "; ".join(effects))
    if rep.analytic_boundaries:
        lines.append("Analytic Stability Boundaries (delta to flip leaf):")
        for b in rep.analytic_boundaries:
            if b.delta_to_flip is not None:
                lines.append(
                    f"  - {b.hypothesis_id}: {b.path} obs={b.observed} {b.op} {b.threshold} "
                    f"(delta={b.delta_to_flip:+.4f})"
                )
    return "\n".join(lines)


def format_hour_collapse_report(rep: HourCollapseReport) -> str:
    lines = [
        f"=== HOUR COLLAPSE: {rep.case_id} | hours={rep.hours_analyzed} "
        f"| baseline={rep.baseline_top_hypothesis} | fragility={rep.fragility_score:.2f} ===",
        f"Trade-removal verdict flips ({len(rep.verdict_flip_hours)}): "
        + (", ".join(rep.verdict_flip_hours) or "none"),
        f"Trade-removal claim collapses ({len(rep.claim_collapse_hours)}): "
        + (", ".join(rep.claim_collapse_hours) or "none"),
        f"Collector-outage D0 preemptions ({len(rep.d0_preempt_hours)}/{rep.hours_analyzed}): "
        + ("all hours" if len(rep.d0_preempt_hours) == rep.hours_analyzed else ", ".join(rep.d0_preempt_hours)),
    ]
    for o in rep.drop_trade_outcomes:
        tag = "FLIP!" if o.verdict_flipped else ("CLAIM-DRIFT" if o.claims_collapsed else "stable")
        sh = "n/a" if o.new_top_market_share is None else f"{o.new_top_market_share:.3f}"
        lines.append(
            f"  - drop {o.hour} [{tag:11s}]: top={o.new_top_hypothesis} "
            f"top_mkt_share={sh} collapsed_claims={len(o.claims_collapsed)}"
        )
    return "\n".join(lines)
