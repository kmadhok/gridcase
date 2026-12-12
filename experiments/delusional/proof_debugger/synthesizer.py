"""Autonomous Minimal Distinguishing Regression Case Synthesizer & Compiler (10000x).

Automatically constructs, verifies, delta-debugs, and compiles tiny governed GridCase
regression cases across four modes:
  1. boundary-pair: Minimal twin pair (Case A, Case B) flipping top_hypothesis H_a -> H_b
     across any governed driver pair in D0..D6 (strictly D0-first, valid SHA-256 receipts).
  2. policy-diff: Differential witness cases where two verifier or ranker policies disagree
     (verifier_legacy vs verifier_strict, ranker_current vs no_causal_deferral /
     no_d0_preemption / high_coverage_gate).
  3. hour-knife: Delta-debugs a multi-hour case into a 1-minimal hour-collapse fixture.
  4. export-suite: Compiles distinguishing witnesses into a standalone runnable Python
     unittest/pytest regression suite ready for kmadhok/gridcase/tests/unit/.
"""

from __future__ import annotations

import json
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .core import (
    HYPOTHESIS_TEMPLATES,
    CaseBundle,
    Claim,
    Conclusion,
    InvestigationPlan,
    Receipt,
    ToolStep,
    evaluate_and_rank,
    validate_plan,
)
from .counterfactual import analyze_hour_collapse
from .minimizer import MinimizationResult, minimize_case
from .trace import trace_case

AS_OF = "2026-10-10T14:20:00"
DATA_VER = "2026-10-10T14:16:00"
TINY_WINDOW = ["2026-10-10T12:00:00", "2026-10-10T14:00:00"]


@dataclass(frozen=True)
class DistinguishingWitness:
    witness_id: str
    kind: str  # boundary_pair | policy_diff | hour_knife
    description: str
    policy_a: str
    policy_b: str
    outcome_a: Any
    outcome_b: Any
    cases: list[CaseBundle]
    perturbation: str
    stats: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "witness_id": self.witness_id,
            "kind": self.kind,
            "description": self.description,
            "policy_a": self.policy_a,
            "policy_b": self.policy_b,
            "outcome_a": self.outcome_a,
            "outcome_b": self.outcome_b,
            "perturbation": self.perturbation,
            "stats": dict(self.stats),
            "cases": [c.to_dict() for c in self.cases],
        }


# --------------------------------------------------------------------------- Receipt & Case Builders


def _cov_receipt(complete: int = 1, gap_minutes: float = 0.0, empty_hours: int = 0) -> Receipt:
    return Receipt.build(
        tool="data.coverage",
        inputs={"window": TINY_WINDOW},
        as_of=AS_OF,
        data_version=DATA_VER,
        output={
            "gap_minutes": gap_minutes,
            "gaps": 0 if gap_minutes == 0.0 else 1,
            "empty_hours": empty_hours,
            "hours_checked": 2,
            "freshness_minutes": 4.0,
            "complete": complete,
            "before_record_start": 0,
        },
        effect_size=gap_minutes,
    )


def _cmp_receipt(now: float, expected: float) -> Receipt:
    change = now - expected
    pct = 100.0 * (change / expected) if expected else 0.0
    return Receipt.build(
        tool="kpi.compare",
        inputs={"kpi": "volume_usd", "filters": {}, "limits": [], "window": TINY_WINDOW, "baseline_days": 7},
        as_of=AS_OF,
        data_version=DATA_VER,
        output={
            "kpi": "volume_usd",
            "filters": {},
            "now": now,
            "expected": expected,
            "change": change,
            "abs_change": abs(change),
            "ratio": now / expected if expected else None,
            "pct_change": pct,
            "direction": "up" if change > 0 else "down" if change < 0 else "flat",
            "typical_spread": 500.0,
            "baseline_days_used": 7,
            "lowest_past": expected * 0.9,
            "highest_past": expected * 1.1,
            "insufficient": False,
        },
        effect_size=pct,
    )


def _breakdown_receipt(
    tool: str,
    dim: str,
    top_segment: str,
    top_share: float,
    total_change: float = 10000.0,
    second_segment: str = "Other",
) -> Receipt:
    top_change = round(total_change * top_share, 2)
    rem_share = round(1.0 - top_share, 4)
    rem_change = round(total_change - top_change, 2)
    return Receipt.build(
        tool=tool,
        inputs={"kpi": "volume_usd", "filters": {}, "limits": [], "window": TINY_WINDOW, "baseline_days": 7, "top_n": 5},
        as_of=AS_OF,
        data_version=DATA_VER,
        output={
            "kpi": "volume_usd",
            "dimension": dim,
            "filters": {},
            "total_change": total_change,
            "direction": "up" if total_change >= 0 else "down",
            "top_segment": top_segment,
            "top_share": top_share,
            "top_change": abs(top_change),
            "second_share": rem_share,
            "n_segments": 2,
            "segments": [
                {"segment": top_segment, "now": 5000.0 + top_change, "expected": 5000.0, "change": top_change, "share_of_change": top_share},
                {"segment": second_segment, "now": 5000.0 + rem_change, "expected": 5000.0, "change": rem_change, "share_of_change": rem_share},
            ],
            "baseline_days_used": 7,
            "insufficient": False,
        },
        effect_size=top_share,
    )


# Tool, dimension, supporting segment, refuting segment, threshold for each governed driver
_DRIVER_SPEC: dict[str, tuple[str, str, str, str, float]] = {
    "D1_ONE_MARKET": ("by.market", "market", "Synthetic Market Alpha", "Synthetic Market Beta", 0.5),
    "D2_ONE_CATEGORY": ("by.category", "category", "Sports", "Politics", 0.6),
    "D3_NEW_TRADERS": ("by.trader", "trader_type", "new", "returning", 0.5),
    "D4_WHALES": ("by.size", "size_band", "$1k+", "$100-1k", 0.5),
    "D5_LONGSHOTS": ("by.odds", "odds_band", "longshot", "toss-up", 0.5),
    "D6_BROAD_BASED": ("by.market", "market", "Synthetic Market Alpha", "Synthetic Market Beta", 0.5),
}


def _assemble_case(
    case_id: str,
    hyps: list[str],
    receipts: list[Receipt],
    claims: list[Claim],
) -> CaseBundle:
    assert hyps[0] == "D0_DATA_PROBLEM", "D0_DATA_PROBLEM must always be first"
    by_tool = {r.tool: r for r in receipts}
    steps: list[ToolStep] = []
    step_map: dict[str, str] = {}

    def add_step(sid: str, tool: str, hids: list[str], deps: list[str]) -> None:
        r = by_tool[tool]
        steps.append(ToolStep(sid, tool, r.inputs, hids, deps))
        step_map[sid] = r.receipt_id

    add_step("s0", "data.coverage", ["D0_DATA_PROBLEM"], [])
    if "kpi.compare" in by_tool:
        add_step("s_cmp", "kpi.compare", [], ["s0"])

    # Group non-D0 hypotheses by required tool
    tool_hyps: dict[str, list[str]] = {}
    for h in hyps[1:]:
        tname = HYPOTHESIS_TEMPLATES[h].default_tool
        tool_hyps.setdefault(tname, []).append(h)

    for idx, (tname, hids) in enumerate(tool_hyps.items(), start=1):
        add_step(f"s{idx}", tname, hids, ["s0"])

    plan = InvestigationPlan(case_id=case_id, as_of=AS_OF, hypotheses=hyps, steps=steps)
    errs = validate_plan(plan)
    if errs:
        raise ValueError("Synthesized invalid plan: " + "; ".join(f"{e.code}: {e.message}" for e in errs))
    ev = evaluate_and_rank(plan, {r.receipt_id: r for r in receipts}, step_map)
    return CaseBundle(
        case_id=case_id,
        entity="all",
        metric="volume_usd",
        as_of=AS_OF,
        plan=plan,
        conclusion=Conclusion(
            case_id=case_id,
            top_hypothesis=ev.top_hypothesis,
            ranked=ev.ranked,
            claims=claims,
        ),
        receipts=receipts,
        step_receipt_ids=step_map,
    )


def _driver_receipts_for_target(
    winner: str,
    other: str,
    *,
    epsilon: float = 0.02,
) -> tuple[list[Receipt], list[str], str]:
    """Construct minimal receipts + D0-first hypothesis list so `winner` is top_hypothesis."""
    hyps = ["D0_DATA_PROBLEM"]
    for h in (winner, other):
        if h not in hyps:
            hyps.append(h)

    if winner == "D0_DATA_PROBLEM":
        r_cov = _cov_receipt(complete=0, gap_minutes=60.0, empty_hours=1)
        recs = [r_cov]
        tool, dim, seg, alt, thr = _DRIVER_SPEC[other]
        share = round(thr + epsilon, 4) if other != "D6_BROAD_BASED" else round(thr - epsilon, 4)
        recs.append(_breakdown_receipt(tool, dim, seg, share, second_segment=alt))
        pert = f"data.coverage.complete=0 (gap_minutes=60) preempts {other}"
        return recs, hyps, pert

    r_cov = _cov_receipt(complete=1)
    recs = [r_cov]
    # Special shared-tool pair: D1_ONE_MARKET vs D6_BROAD_BASED (same by.market receipt, threshold 0.50)
    if {winner, other} == {"D1_ONE_MARKET", "D6_BROAD_BASED"}:
        share = round(0.5 + epsilon, 4) if winner == "D1_ONE_MARKET" else round(0.5 - epsilon, 4)
        recs.append(_breakdown_receipt("by.market", "market", "Synthetic Market Alpha", share, second_segment="Synthetic Market Beta"))
        pert = f"by.market.top_share={share} across 0.50 boundary"
        return recs, hyps, pert

    # Special causal-precedence pair: D1_ONE_MARKET vs D2_ONE_CATEGORY
    if {winner, other} == {"D1_ONE_MARKET", "D2_ONE_CATEGORY"}:
        d1_share = round(0.5 + epsilon, 4) if winner == "D1_ONE_MARKET" else round(0.5 - epsilon, 4)
        d2_share = 0.72
        recs.append(_breakdown_receipt("by.market", "market", "Synthetic Market Alpha", d1_share, second_segment="Synthetic Market Beta"))
        recs.append(_breakdown_receipt("by.category", "category", "Sports", d2_share, second_segment="Politics"))
        pert = f"by.market.top_share={d1_share} (D2 stays 0.72; D1 preempts D2 via consequence_of)"
        return recs, hyps, pert

    # General pair among D1..D6 (with optional D0 as `other`)
    if winner == "D6_BROAD_BASED":
        recs.append(_breakdown_receipt("by.market", "market", "Synthetic Market Alpha", round(0.5 - epsilon, 4), second_segment="Synthetic Market Beta"))
        if other != "D0_DATA_PROBLEM" and other != "D1_ONE_MARKET":
            t_o, d_o, _s_o, alt_o, thr_o = _DRIVER_SPEC[other]
            recs.append(_breakdown_receipt(t_o, d_o, alt_o, round(thr_o - epsilon, 4), second_segment=_s_o))
        pert = f"by.market.top_share={round(0.5 - epsilon, 4)} and {other} refuted"
        return recs, hyps, pert

    # Winner is a specific driver D1..D5
    t_w, d_w, seg_w, alt_w, thr_w = _DRIVER_SPEC[winner]
    w_share = round(thr_w + epsilon, 4)
    recs.append(_breakdown_receipt(t_w, d_w, seg_w, w_share, second_segment=alt_w))
    if other == "D6_BROAD_BASED":
        if t_w != "by.market":
            recs.append(_breakdown_receipt("by.market", "market", "Synthetic Market Alpha", 0.40, second_segment="Synthetic Market Beta"))
    elif other != "D0_DATA_PROBLEM":
        t_o, d_o, seg_o, alt_o, thr_o = _DRIVER_SPEC[other]
        if t_o != t_w:
            recs.append(_breakdown_receipt(t_o, d_o, alt_o, round(thr_o - epsilon, 4), second_segment=seg_o))
    pert = f"{t_w}.top_share={w_share} ({seg_w}) with {other} refuted/deferred"
    return recs, hyps, pert


def _make_clean_claim(receipts: list[Receipt], winner: str) -> list[Claim]:
    if winner == "D0_DATA_PROBLEM":
        rc = next(r for r in receipts if r.tool == "data.coverage")
        return [
            Claim(
                text=f"Data coverage is incomplete with {rc.output['gap_minutes']:.0f} gap minutes and {rc.output['empty_hours']} empty hour.",
                receipt_ids=[rc.receipt_id],
                tier="governed",
            )
        ]
    rb = next(r for r in receipts if r.tool != "data.coverage")
    return [
        Claim(
            text=f"{rb.output['top_segment']} accounted for {rb.output['top_share'] * 100:.0f}% of the ${rb.output['total_change']:,.0f} change.",
            receipt_ids=[rb.receipt_id],
            tier="governed",
        )
    ]


# --------------------------------------------------------------------------- Mode 1: Boundary Pair Synthesis


def synthesize_boundary_pair(
    driver_a: str, driver_b: str, *, epsilon: float = 0.02
) -> DistinguishingWitness:
    """Synthesize a minimal D0-first twin pair (Case A, Case B) flipping driver_a -> driver_b."""
    if driver_a not in HYPOTHESIS_TEMPLATES:
        raise ValueError(f"Unknown governed driver: {driver_a}")
    if driver_b not in HYPOTHESIS_TEMPLATES:
        raise ValueError(f"Unknown governed driver: {driver_b}")
    if driver_a == driver_b:
        raise ValueError(f"Drivers must differ: got {driver_a} == {driver_b}")

    recs_a, hyps_a, pert_a = _driver_receipts_for_target(driver_a, driver_b, epsilon=epsilon)
    recs_b, hyps_b, pert_b = _driver_receipts_for_target(driver_b, driver_a, epsilon=epsilon)
    case_a = _assemble_case(
        f"syn-boundary-{driver_a.lower()}-vs-{driver_b.lower()}-a",
        hyps_a,
        recs_a,
        _make_clean_claim(recs_a, driver_a),
    )
    case_b = _assemble_case(
        f"syn-boundary-{driver_a.lower()}-vs-{driver_b.lower()}-b",
        hyps_b,
        recs_b,
        _make_clean_claim(recs_b, driver_b),
    )

    rep_a = trace_case(case_a)
    rep_b = trace_case(case_b)
    if not (rep_a.strict_pass and rep_b.strict_pass):
        raise RuntimeError(
            f"Boundary witness failed strict verification: a={rep_a.strict_pass} b={rep_b.strict_pass}"
        )
    if rep_a.derived_top_hypothesis != driver_a or rep_b.derived_top_hypothesis != driver_b:
        raise RuntimeError(
            f"Boundary witness failed to separate drivers: got {rep_a.derived_top_hypothesis} vs {rep_b.derived_top_hypothesis}"
        )

    return DistinguishingWitness(
        witness_id=f"boundary_{driver_a}_to_{driver_b}",
        kind="boundary_pair",
        description=f"Minimal D0-first twin pair flipping top_hypothesis {driver_a} -> {driver_b}",
        policy_a="case_a",
        policy_b="case_b",
        outcome_a=rep_a.derived_top_hypothesis,
        outcome_b=rep_b.derived_top_hypothesis,
        cases=[case_a, case_b],
        perturbation=f"A: {pert_a} | B: {pert_b}",
        stats={
            "epsilon": epsilon,
            "receipts_a": len(case_a.receipts),
            "receipts_b": len(case_b.receipts),
            "hypotheses_a": len(case_a.plan.hypotheses) if case_a.plan else 0,
            "hypotheses_b": len(case_b.plan.hypotheses) if case_b.plan else 0,
        },
    )


# --------------------------------------------------------------------------- Mode 2: Differential Policy Witness Synthesis

SUPPORTED_POLICY_DIFFS: tuple[tuple[str, str], ...] = (
    ("verifier_legacy", "verifier_strict"),
    ("ranker_current", "ranker_no_causal_deferral"),
    ("ranker_current", "ranker_no_d0_preemption"),
    ("ranker_current", "ranker_high_coverage_gate"),
)


def synthesize_policy_diff(policy_a: str, policy_b: str) -> DistinguishingWitness:
    """Synthesize a tiny D0-first witness case where Policy A and Policy B provably disagree."""
    pair = (policy_a, policy_b)
    if pair == ("verifier_legacy", "verifier_strict"):
        r_cov = _cov_receipt(complete=1)
        r_cmp = _cmp_receipt(now=11600.0, expected=20000.0)  # pct_change = -42.0, baseline_days_used = 7
        r_mkt = _breakdown_receipt("by.market", "market", "Synthetic Market Alpha", 0.60, total_change=-8400.0)
        case = _assemble_case(
            "syn-diff-verifier-sign-and-collision",
            ["D0_DATA_PROBLEM", "D1_ONE_MARKET"],
            [r_cov, r_cmp, r_mkt],
            [
                Claim(
                    text="Volume rose 42% compared with $20,000 expected.",
                    receipt_ids=[r_cmp.receipt_id],
                    tier="governed",
                ),
                Claim(
                    text="Activity jumped 7% over typical levels.",
                    receipt_ids=[r_cmp.receipt_id],
                    tier="derived",
                ),
            ],
        )
        rep = trace_case(case)
        assert rep.legacy_pass and not rep.strict_pass
        return DistinguishingWitness(
            witness_id="diff_verifier_legacy_vs_strict",
            kind="policy_diff",
            description="Minimal 3-receipt case passing legacy verifier.py while failing strict sign & metadata checks",
            policy_a=policy_a,
            policy_b=policy_b,
            outcome_a={"pass": rep.legacy_pass},
            outcome_b={
                "pass": rep.strict_pass,
                "sign_inversions": rep.summary["sign_inversions"],
                "metadata_collisions": rep.summary["metadata_collisions"],
            },
            cases=[case],
            perturbation="pct_change=-42.0 claimed as 'rose 42%'; baseline_days_used=7 claimed as 'jumped 7%'",
            stats={"receipts": len(case.receipts), "claims": len(case.conclusion.claims) if case.conclusion else 0},
        )

    if pair == ("ranker_current", "ranker_no_causal_deferral"):
        # D2_ONE_CATEGORY has higher raw share (0.85) than D1_ONE_MARKET (0.55) so higher confidence,
        # yet D1 preempts D2 ONLY because of consequence_of: [D1_ONE_MARKET].
        r_cov = _cov_receipt(complete=1)
        r_mkt = _breakdown_receipt("by.market", "market", "Synthetic Market Alpha", 0.55)
        r_cat = _breakdown_receipt("by.category", "category", "Sports", 0.85, second_segment="Politics")
        case = _assemble_case(
            "syn-diff-causal-deferral",
            ["D0_DATA_PROBLEM", "D1_ONE_MARKET", "D2_ONE_CATEGORY"],
            [r_cov, r_mkt, r_cat],
            _make_clean_claim([r_cov, r_mkt, r_cat], "D1_ONE_MARKET"),
        )
        assert case.plan is not None
        ev_cur = evaluate_and_rank(case.plan, case.receipt_map(), case.step_receipt_ids, enable_consequence_deferral=True)
        ev_nod = evaluate_and_rank(case.plan, case.receipt_map(), case.step_receipt_ids, enable_consequence_deferral=False)
        assert ev_cur.top_hypothesis == "D1_ONE_MARKET" and ev_nod.top_hypothesis == "D2_ONE_CATEGORY"
        return DistinguishingWitness(
            witness_id="diff_ranker_causal_deferral",
            kind="policy_diff",
            description="Minimal 3-receipt witness where D2 confidence beats D1 but consequence_of keeps D1 on top",
            policy_a=policy_a,
            policy_b=policy_b,
            outcome_a=ev_cur.top_hypothesis,
            outcome_b=ev_nod.top_hypothesis,
            cases=[case],
            perturbation="by.market.top_share=0.55 vs by.category.top_share=0.85 (consequence_of=[D1_ONE_MARKET])",
            stats={"receipts": len(case.receipts), "hypotheses": len(case.plan.hypotheses)},
        )

    if pair == ("ranker_current", "ranker_no_d0_preemption"):
        r_cov = _cov_receipt(complete=0, gap_minutes=60.0, empty_hours=1)
        r_mkt = _breakdown_receipt("by.market", "market", "Synthetic Market Alpha", 0.90)
        case = _assemble_case(
            "syn-diff-d0-preemption",
            ["D0_DATA_PROBLEM", "D1_ONE_MARKET"],
            [r_cov, r_mkt],
            _make_clean_claim([r_cov, r_mkt], "D0_DATA_PROBLEM"),
        )
        assert case.plan is not None
        ev_cur = evaluate_and_rank(case.plan, case.receipt_map(), case.step_receipt_ids, enable_d0_preemption=True)
        ev_nod0 = evaluate_and_rank(case.plan, case.receipt_map(), case.step_receipt_ids, enable_d0_preemption=False)
        assert ev_cur.top_hypothesis == "D0_DATA_PROBLEM" and ev_nod0.top_hypothesis == "D1_ONE_MARKET"
        return DistinguishingWitness(
            witness_id="diff_ranker_d0_preemption",
            kind="policy_diff",
            description="Minimal 2-receipt witness where D1 has higher confidence (0.90 share) but D0 tier-0 preemption wins",
            policy_a=policy_a,
            policy_b=policy_b,
            outcome_a=ev_cur.top_hypothesis,
            outcome_b=ev_nod0.top_hypothesis,
            cases=[case],
            perturbation="data.coverage.complete=0 vs by.market.top_share=0.90",
            stats={"receipts": len(case.receipts), "hypotheses": len(case.plan.hypotheses)},
        )

    if pair == ("ranker_current", "ranker_high_coverage_gate"):
        # D1_ONE_MARKET explains 0.52 of total_change (coverage=0.52 >= 0.30, < 0.60);
        # D2_ONE_CATEGORY explains 0.72 (coverage=0.72 >= 0.60). Under 0.30 gate D1 wins and
        # preempts D2; under 0.60 gate D1 drops to tier 2 so D2 wins!
        r_cov = _cov_receipt(complete=1)
        r_mkt = _breakdown_receipt("by.market", "market", "Synthetic Market Alpha", 0.52)
        r_cat = _breakdown_receipt("by.category", "category", "Sports", 0.72, second_segment="Politics")
        case = _assemble_case(
            "syn-diff-coverage-gate",
            ["D0_DATA_PROBLEM", "D1_ONE_MARKET", "D2_ONE_CATEGORY"],
            [r_cov, r_mkt, r_cat],
            _make_clean_claim([r_cov, r_mkt, r_cat], "D1_ONE_MARKET"),
        )
        assert case.plan is not None
        ev_cur = evaluate_and_rank(case.plan, case.receipt_map(), case.step_receipt_ids, substantial_coverage=0.30)
        ev_hi = evaluate_and_rank(case.plan, case.receipt_map(), case.step_receipt_ids, substantial_coverage=0.60)
        assert ev_cur.top_hypothesis == "D1_ONE_MARKET" and ev_hi.top_hypothesis == "D2_ONE_CATEGORY"
        return DistinguishingWitness(
            witness_id="diff_ranker_coverage_gate",
            kind="policy_diff",
            description="Minimal 3-receipt witness separating SUBSTANTIAL_COVERAGE=0.30 vs 0.60",
            policy_a=policy_a,
            policy_b=policy_b,
            outcome_a=ev_cur.top_hypothesis,
            outcome_b=ev_hi.top_hypothesis,
            cases=[case],
            perturbation="D1 coverage=0.52 (substantial at 0.30, thin at 0.60) vs D2 coverage=0.72",
            stats={"receipts": len(case.receipts), "hypotheses": len(case.plan.hypotheses)},
        )

    supported = ", ".join(f"{a}:{b}" for a, b in SUPPORTED_POLICY_DIFFS)
    raise ValueError(f"Unsupported policy diff pair ({policy_a}, {policy_b}); supported: {supported}")


# --------------------------------------------------------------------------- Mode 3: Hour-Knife Minimization


def synthesize_hour_collapse_regression(
    bundle: CaseBundle,
) -> tuple[DistinguishingWitness, MinimizationResult]:
    """Delta-debug a multi-hour case into a 1-minimal hour-collapse regression fixture."""
    base_hc = analyze_hour_collapse(bundle)
    if not base_hc.verdict_flip_hours:
        raise ValueError(f"Case {bundle.case_id} has no single-hour verdict flip to minimize")

    target_base = base_hc.baseline_top_hypothesis
    target_flip_hour = base_hc.verdict_flip_hours[0]
    target_flip_outcome = next(
        o for o in base_hc.drop_trade_outcomes if o.hour == target_flip_hour
    )
    target_new = target_flip_outcome.new_top_hypothesis

    def preserves_collapse(cand: CaseBundle) -> bool:
        if len(cand.hourly_slices) < 2:
            return False
        tr = trace_case(cand)
        if not tr.strict_pass:
            return False
        try:
            hc = analyze_hour_collapse(cand)
        except Exception:
            return False
        if hc.baseline_top_hypothesis != target_base:
            return False
        return any(
            o.verdict_flipped and o.new_top_hypothesis == target_new
            for o in hc.drop_trade_outcomes
        )

    res = minimize_case(bundle, preserves_collapse, min_hours=2, min_claims=1)
    min_hc = analyze_hour_collapse(res.minimized)
    witness = DistinguishingWitness(
        witness_id=f"hour_knife_{bundle.case_id}",
        kind="hour_knife",
        description=(
            f"Delta-debugged {res.stats.hours_before}h/{res.stats.segments_before}seg case "
            f"-> {res.stats.hours_after}h/{res.stats.segments_after}seg 1-minimal witness "
            f"preserving {target_base} -> {target_new} flip"
        ),
        policy_a="full_window",
        policy_b=f"drop_{min_hc.verdict_flip_hours[0]}",
        outcome_a=target_base,
        outcome_b=target_new,
        cases=[res.minimized],
        perturbation=f"Removing {min_hc.verdict_flip_hours[0]} flips {target_base} -> {target_new}",
        stats=res.stats.to_dict(),
    )
    return witness, res


# --------------------------------------------------------------------------- Mode 4: Runnable Regression Suite Compiler


def export_regression_suite(
    witnesses: list[DistinguishingWitness],
    output_path: Path,
) -> Path:
    """Compile synthesized witnesses into a standalone runnable Python unittest regression module."""
    payload = [w.to_dict() for w in witnesses]
    serialized = json.dumps(payload, indent=2, sort_keys=True)
    code = textwrap.dedent(
        '''\
        """Auto-generated minimal distinguishing regression suite for kmadhok/gridcase.

        Generated by GridCase Proof Debugger (10000x). Every embedded case is strictly
        synthetic, D0-first compliant, and SHA-256 receipt-hash verified.
        """

        from __future__ import annotations

        import json
        import unittest

        from proof_debugger.core import CaseBundle, evaluate_and_rank, validate_plan
        from proof_debugger.counterfactual import analyze_hour_collapse
        from proof_debugger.trace import trace_case

        WITNESSES = json.loads(r"""__PAYLOAD__""")


        class GeneratedDistinguishingRegressions(unittest.TestCase):
            def test_all_witnesses_are_d0_first_and_hash_valid(self) -> None:
                for w in WITNESSES:
                    for raw in w["cases"]:
                        bundle = CaseBundle.from_dict(raw)
                        self.assertIsNotNone(bundle.plan)
                        assert bundle.plan is not None
                        self.assertEqual(bundle.plan.hypotheses[0], "D0_DATA_PROBLEM")
                        self.assertEqual(validate_plan(bundle.plan), [])
                        for r in bundle.receipts:
                            self.assertTrue(r.hash_valid(), f"bad hash in {w['witness_id']}:{r.receipt_id}")

            def test_boundary_pairs_separate_governed_drivers(self) -> None:
                for w in WITNESSES:
                    if w["kind"] != "boundary_pair":
                        continue
                    a = CaseBundle.from_dict(w["cases"][0])
                    b = CaseBundle.from_dict(w["cases"][1])
                    ra, rb = trace_case(a), trace_case(b)
                    self.assertTrue(ra.strict_pass)
                    self.assertTrue(rb.strict_pass)
                    self.assertEqual(ra.derived_top_hypothesis, w["outcome_a"])
                    self.assertEqual(rb.derived_top_hypothesis, w["outcome_b"])
                    self.assertNotEqual(ra.derived_top_hypothesis, rb.derived_top_hypothesis)

            def test_policy_diffs_remain_distinguished(self) -> None:
                for w in WITNESSES:
                    if w["kind"] != "policy_diff":
                        continue
                    c = CaseBundle.from_dict(w["cases"][0])
                    assert c.plan is not None
                    pa, pb = w["policy_a"], w["policy_b"]
                    if (pa, pb) == ("verifier_legacy", "verifier_strict"):
                        rep = trace_case(c)
                        self.assertTrue(rep.legacy_pass)
                        self.assertFalse(rep.strict_pass)
                    elif (pa, pb) == ("ranker_current", "ranker_no_causal_deferral"):
                        ea = evaluate_and_rank(c.plan, c.receipt_map(), c.step_receipt_ids, enable_consequence_deferral=True)
                        eb = evaluate_and_rank(c.plan, c.receipt_map(), c.step_receipt_ids, enable_consequence_deferral=False)
                        self.assertNotEqual(ea.top_hypothesis, eb.top_hypothesis)
                    elif (pa, pb) == ("ranker_current", "ranker_no_d0_preemption"):
                        ea = evaluate_and_rank(c.plan, c.receipt_map(), c.step_receipt_ids, enable_d0_preemption=True)
                        eb = evaluate_and_rank(c.plan, c.receipt_map(), c.step_receipt_ids, enable_d0_preemption=False)
                        self.assertNotEqual(ea.top_hypothesis, eb.top_hypothesis)
                    elif (pa, pb) == ("ranker_current", "ranker_high_coverage_gate"):
                        ea = evaluate_and_rank(c.plan, c.receipt_map(), c.step_receipt_ids, substantial_coverage=0.30)
                        eb = evaluate_and_rank(c.plan, c.receipt_map(), c.step_receipt_ids, substantial_coverage=0.60)
                        self.assertNotEqual(ea.top_hypothesis, eb.top_hypothesis)

            def test_hour_knife_witnesses_preserve_single_hour_flip(self) -> None:
                for w in WITNESSES:
                    if w["kind"] != "hour_knife":
                        continue
                    c = CaseBundle.from_dict(w["cases"][0])
                    hc = analyze_hour_collapse(c)
                    self.assertEqual(hc.baseline_top_hypothesis, w["outcome_a"])
                    self.assertTrue(
                        any(o.verdict_flipped and o.new_top_hypothesis == w["outcome_b"] for o in hc.drop_trade_outcomes)
                    )


        if __name__ == "__main__":
            unittest.main()
        '''
    ).replace("__PAYLOAD__", serialized)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(code, encoding="utf-8")
    return output_path


def format_witness(w: DistinguishingWitness) -> str:
    lines = [
        f"[{w.kind}] {w.witness_id}",
        f"  {w.description}",
        f"  {w.policy_a} -> {w.outcome_a}  |  {w.policy_b} -> {w.outcome_b}",
        f"  perturbation: {w.perturbation}",
        f"  stats: {w.stats}",
    ]
    return "\n".join(lines)
