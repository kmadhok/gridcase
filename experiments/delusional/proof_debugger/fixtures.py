"""Synthetic governed CaseBundle fixtures (zero real data; mirrors real gridcase schemas)."""

from __future__ import annotations

from typing import Any

from .core import (
    CaseBundle,
    Claim,
    Conclusion,
    InvestigationPlan,
    Receipt,
    ToolStep,
    evaluate_and_rank,
)

AS_OF = "2026-10-10T14:20:00"
DATA_VER = "2026-10-10T14:16:00"
WINDOW = ["2026-10-10T08:00:00", "2026-10-10T14:00:00"]


def make_clean_sports_case() -> CaseBundle:
    """Clean synthetic case: D0 refuted (complete=1), D1_ONE_MARKET supported & preempts D2."""
    r_cov = Receipt.build(
        tool="data.coverage",
        inputs={"window": WINDOW},
        as_of=AS_OF,
        data_version=DATA_VER,
        output={
            "gap_minutes": 0.0,
            "gaps": 0,
            "empty_hours": 0,
            "hours_checked": 6,
            "freshness_minutes": 4.0,
            "complete": 1,
            "before_record_start": 0,
        },
        effect_size=0.0,
        runtime_ms=8,
        sql=[{"sql": "SELECT gap_from, gap_to FROM collector_gaps", "rows_hash": "syn_cov_01"}],
    )
    r_cmp = Receipt.build(
        tool="kpi.compare",
        inputs={"kpi": "volume_usd", "filters": {}, "limits": [], "window": WINDOW, "baseline_days": 7},
        as_of=AS_OF,
        data_version=DATA_VER,
        output={
            "kpi": "volume_usd",
            "filters": {},
            "now": 48000.0,
            "expected": 20000.0,
            "change": 28000.0,
            "abs_change": 28000.0,
            "ratio": 2.4,
            "pct_change": 140.0,
            "direction": "up",
            "typical_spread": 2100.0,
            "baseline_days_used": 7,
            "lowest_past": 17200.0,
            "highest_past": 23100.0,
            "insufficient": False,
        },
        effect_size=140.0,
        runtime_ms=12,
        sql=[{"sql": "SELECT sum(usd) FROM trades_as_of(?)", "rows_hash": "syn_cmp_01"}],
    )
    r_mkt = Receipt.build(
        tool="by.market",
        inputs={"kpi": "volume_usd", "filters": {}, "limits": [], "window": WINDOW, "baseline_days": 7, "top_n": 5},
        as_of=AS_OF,
        data_version=DATA_VER,
        output={
            "kpi": "volume_usd",
            "dimension": "market",
            "filters": {},
            "total_change": 28000.0,
            "direction": "up",
            "top_segment": "Synthetic Derby Final",
            "top_share": 0.62,
            "top_change": 17360.0,
            "second_share": 0.14,
            "n_segments": 4,
            "segments": [
                {"segment": "Synthetic Derby Final", "now": 24360.0, "expected": 7000.0, "change": 17360.0, "share_of_change": 0.62},
                {"segment": "Synthetic Cup Semifinal", "now": 8920.0, "expected": 5000.0, "change": 3920.0, "share_of_change": 0.14},
                {"segment": "Synthetic Senate Race", "now": 7800.0, "expected": 4500.0, "change": 3300.0, "share_of_change": 0.1179},
                {"segment": "Synthetic Token Launch", "now": 6920.0, "expected": 3500.0, "change": 3420.0, "share_of_change": 0.1221},
            ],
            "baseline_days_used": 7,
            "insufficient": False,
        },
        effect_size=0.62,
        runtime_ms=15,
        sql=[{"sql": "SELECT market, sum(usd) FROM trades_as_of(?) GROUP BY 1", "rows_hash": "syn_mkt_01"}],
    )
    r_cat = Receipt.build(
        tool="by.category",
        inputs={"kpi": "volume_usd", "filters": {}, "limits": [], "window": WINDOW, "baseline_days": 7, "top_n": 5},
        as_of=AS_OF,
        data_version=DATA_VER,
        output={
            "kpi": "volume_usd",
            "dimension": "category",
            "filters": {},
            "total_change": 28000.0,
            "direction": "up",
            "top_segment": "Sports",
            "top_share": 0.76,
            "top_change": 21280.0,
            "second_share": 0.1221,
            "n_segments": 3,
            "segments": [
                {"segment": "Sports", "now": 33280.0, "expected": 12000.0, "change": 21280.0, "share_of_change": 0.76},
                {"segment": "Crypto", "now": 6920.0, "expected": 3500.0, "change": 3420.0, "share_of_change": 0.1221},
                {"segment": "Politics", "now": 7800.0, "expected": 4500.0, "change": 3300.0, "share_of_change": 0.1179},
            ],
            "baseline_days_used": 7,
            "insufficient": False,
        },
        effect_size=0.76,
        runtime_ms=14,
        sql=[{"sql": "SELECT category, sum(usd) FROM trades_as_of(?) GROUP BY 1", "rows_hash": "syn_cat_01"}],
    )
    r_size = Receipt.build(
        tool="by.size",
        inputs={"kpi": "volume_usd", "filters": {}, "limits": [], "window": WINDOW, "baseline_days": 7, "top_n": 5},
        as_of=AS_OF,
        data_version=DATA_VER,
        output={
            "kpi": "volume_usd",
            "dimension": "size_band",
            "filters": {},
            "total_change": 28000.0,
            "direction": "up",
            "top_segment": "$100-1k",
            "top_share": 0.55,
            "top_change": 15400.0,
            "second_share": 0.30,
            "n_segments": 4,
            "segments": [
                {"segment": "$100-1k", "now": 25400.0, "expected": 10000.0, "change": 15400.0, "share_of_change": 0.55},
                {"segment": "$1k+", "now": 13400.0, "expected": 5000.0, "change": 8400.0, "share_of_change": 0.30},
            ],
            "baseline_days_used": 7,
            "insufficient": False,
        },
        effect_size=0.55,
        runtime_ms=13,
        sql=[{"sql": "SELECT size_band, sum(usd) FROM trades_as_of(?) GROUP BY 1", "rows_hash": "syn_size_01"}],
    )

    plan = InvestigationPlan(
        case_id="syn-sports-20261010T14",
        as_of=AS_OF,
        hypotheses=["D0_DATA_PROBLEM", "D1_ONE_MARKET", "D2_ONE_CATEGORY", "D4_WHALES", "D6_BROAD_BASED"],
        steps=[
            ToolStep("s0", "data.coverage", r_cov.inputs, ["D0_DATA_PROBLEM"], []),
            ToolStep("s1", "kpi.compare", r_cmp.inputs, [], ["s0"]),
            ToolStep("s2", "by.market", r_mkt.inputs, ["D1_ONE_MARKET", "D6_BROAD_BASED"], ["s0"]),
            ToolStep("s3", "by.category", r_cat.inputs, ["D2_ONE_CATEGORY"], ["s0"]),
            ToolStep("s4", "by.size", r_size.inputs, ["D4_WHALES"], ["s0"]),
        ],
    )
    receipts = [r_cov, r_cmp, r_mkt, r_cat, r_size]
    step_map = {
        "s0": r_cov.receipt_id,
        "s1": r_cmp.receipt_id,
        "s2": r_mkt.receipt_id,
        "s3": r_cat.receipt_id,
        "s4": r_size.receipt_id,
    }
    ev = evaluate_and_rank(plan, {r.receipt_id: r for r in receipts}, step_map)
    claims = [
        Claim(
            text="Total trading volume rose 140% to $48,000 versus an expected $20,000 starting 2026-10-10T08:00:00.",
            receipt_ids=[r_cmp.receipt_id],
            tier="governed",
        ),
        Claim(
            text="Synthetic Derby Final alone drove 62% of the $28,000 gain (+$17,360), ruling out a broad-based shift.",
            receipt_ids=[r_mkt.receipt_id],
            tier="governed",
        ),
        Claim(
            text="Sports accounted for 76% of the increase ($21,280), a downstream consequence of Synthetic Derby Final.",
            receipt_ids=[r_cat.receipt_id],
            tier="derived",
        ),
        Claim(
            text="Mid-sized $100-1k orders led at 55% of the gain while $1k+ whale trades were 30%.",
            receipt_ids=[r_size.receipt_id],
            tier="governed",
        ),
    ]
    return CaseBundle(
        case_id=plan.case_id,
        entity="all",
        metric="volume_usd",
        as_of=AS_OF,
        plan=plan,
        conclusion=Conclusion(
            case_id=plan.case_id,
            top_hypothesis=ev.top_hypothesis,
            ranked=ev.ranked,
            claims=claims,
            caveats=[],
        ),
        receipts=receipts,
        step_receipt_ids=step_map,
    )


def make_tampered_receipt_case() -> CaseBundle:
    """Mutates a receipt output without updating its SHA-256 receipt_id."""
    base = make_clean_sports_case()
    d = base.to_dict()
    d["case_id"] = "syn-tampered-receipt"
    d["receipts"][2]["output"]["top_share"] = 0.91  # tampered without re-hashing
    return CaseBundle.from_dict(d)


def make_d0_violation_case() -> CaseBundle:
    """Places D1_ONE_MARKET before D0_DATA_PROBLEM (violates Hard Rule 4)."""
    base = make_clean_sports_case()
    d = base.to_dict()
    d["case_id"] = "syn-d0-not-first"
    d["plan"]["hypotheses"] = ["D1_ONE_MARKET", "D0_DATA_PROBLEM", "D2_ONE_CATEGORY"]
    return CaseBundle.from_dict(d)


def make_verifier_blindspot_case() -> CaseBundle:
    """Passes legacy verifier.py verbatim, but contains sign inversion and metadata collision."""
    r_cov = Receipt.build(
        tool="data.coverage",
        inputs={"window": WINDOW},
        as_of=AS_OF,
        data_version=DATA_VER,
        output={
            "gap_minutes": 0.0,
            "gaps": 0,
            "empty_hours": 0,
            "hours_checked": 6,
            "freshness_minutes": 3.0,
            "complete": 1,
            "before_record_start": 0,
        },
        effect_size=0.0,
    )
    r_cmp = Receipt.build(
        tool="kpi.compare",
        inputs={"kpi": "volume_usd", "filters": {"category": "Crypto"}, "limits": [], "window": WINDOW, "baseline_days": 7},
        as_of=AS_OF,
        data_version=DATA_VER,
        output={
            "kpi": "volume_usd",
            "filters": {"category": "Crypto"},
            "now": 11600.0,
            "expected": 20000.0,
            "change": -8400.0,
            "abs_change": 8400.0,
            "ratio": 0.58,
            "pct_change": -42.0,
            "direction": "down",
            "typical_spread": 1500.0,
            "baseline_days_used": 7,
            "lowest_past": 17000.0,
            "highest_past": 22000.0,
            "insufficient": False,
        },
        effect_size=-42.0,
    )
    r_mkt = Receipt.build(
        tool="by.market",
        inputs={"kpi": "volume_usd", "filters": {"category": "Crypto"}, "limits": [], "window": WINDOW, "baseline_days": 7, "top_n": 5},
        as_of=AS_OF,
        data_version=DATA_VER,
        output={
            "kpi": "volume_usd",
            "dimension": "market",
            "filters": {"category": "Crypto"},
            "total_change": -8400.0,
            "direction": "down",
            "top_segment": "Synthetic Coin Flip",
            "top_share": 0.65,
            "top_change": 5460.0,
            "second_share": 0.20,
            "n_segments": 3,
            "segments": [],
            "baseline_days_used": 7,
            "insufficient": False,
        },
        effect_size=0.65,
    )
    plan = InvestigationPlan(
        case_id="syn-verifier-blindspot",
        as_of=AS_OF,
        hypotheses=["D0_DATA_PROBLEM", "D1_ONE_MARKET", "D6_BROAD_BASED"],
        steps=[
            ToolStep("s0", "data.coverage", r_cov.inputs, ["D0_DATA_PROBLEM"]),
            ToolStep("s1", "kpi.compare", r_cmp.inputs, [], ["s0"]),
            ToolStep("s2", "by.market", r_mkt.inputs, ["D1_ONE_MARKET", "D6_BROAD_BASED"], ["s0"]),
        ],
    )
    receipts = [r_cov, r_cmp, r_mkt]
    step_map = {"s0": r_cov.receipt_id, "s1": r_cmp.receipt_id, "s2": r_mkt.receipt_id}
    ev = evaluate_and_rank(plan, {r.receipt_id: r for r in receipts}, step_map)
    claims = [
        # Sign inversion: pct_change is -42.0, yet claim says "rose 42%" (passes legacy abs() check!)
        Claim(
            text="Crypto trading volume rose 42% compared with its baseline of $20,000.",
            receipt_ids=[r_cmp.receipt_id],
            tier="governed",
        ),
        # Metadata collision: "7%" does not exist as a metric; it accidentally matches baseline_days_used=7!
        Claim(
            text="Trading activity jumped 7% over typical levels.",
            receipt_ids=[r_cmp.receipt_id],
            tier="derived",
        ),
    ]
    return CaseBundle(
        case_id=plan.case_id,
        entity="Crypto",
        metric="volume_usd",
        as_of=AS_OF,
        plan=plan,
        conclusion=Conclusion(
            case_id=plan.case_id,
            top_hypothesis=ev.top_hypothesis,
            ranked=ev.ranked,
            claims=claims,
        ),
        receipts=receipts,
        step_receipt_ids=step_map,
    )


def make_ask_answer_fixture() -> dict[str, Any]:
    """Synthetic ask_answers fixture matching gridcase's tests/fixtures/ask_answers/*.json shape."""
    base = make_clean_sports_case()
    r_cmp = base.receipts[1]
    r_cat = base.receipts[3]
    return {
        "rows": [
            {
                "question": "Why is overall volume elevated?",
                "attempts": [
                    {
                        "answer": {
                            "sentences": [
                                {
                                    "text": "Volume is up 140% to $48,000 compared with $20,000 expected.",
                                    "receipt_ids": [r_cmp.receipt_id[:8]],
                                    "tier": "governed",
                                },
                                {
                                    "text": "Sports accounts for 76% of the increase ($21,280).",
                                    "receipt_ids": [r_cat.receipt_id[:8]],
                                    "tier": "derived",
                                },
                            ],
                            "refused": False,
                        }
                    }
                ],
                "receipts": [r_cmp.to_dict(), r_cat.to_dict()],
            }
        ]
    }
