"""Synthetic governed CaseBundle fixtures including multi-hour fragile & resilient cases."""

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
from .counterfactual import rebuild_receipts_from_hours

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
    base = make_clean_sports_case()
    d = base.to_dict()
    d["case_id"] = "syn-tampered-receipt"
    d["receipts"][2]["output"]["top_share"] = 0.91
    return CaseBundle.from_dict(d)


def make_d0_violation_case() -> CaseBundle:
    base = make_clean_sports_case()
    d = base.to_dict()
    d["case_id"] = "syn-d0-not-first"
    d["plan"]["hypotheses"] = ["D1_ONE_MARKET", "D0_DATA_PROBLEM", "D2_ONE_CATEGORY"]
    return CaseBundle.from_dict(d)


def make_verifier_blindspot_case() -> CaseBundle:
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
        Claim(
            text="Crypto trading volume rose 42% compared with its baseline of $20,000.",
            receipt_ids=[r_cmp.receipt_id],
            tier="governed",
        ),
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


def _build_case_from_hourly_slices(
    case_id: str,
    slices: list[dict[str, Any]],
    hypotheses: list[str] | None = None,
) -> CaseBundle:
    """Build a self-consistent, SHA-256 content-hashed governed CaseBundle from hourly slices."""
    hyps = hypotheses or ["D0_DATA_PROBLEM", "D1_ONE_MARKET", "D2_ONE_CATEGORY", "D4_WHALES", "D6_BROAD_BASED"]
    win = [slices[0]["hour"], slices[-1]["hour"]]
    seed_receipts = [
        Receipt.build("data.coverage", {"window": win}, AS_OF, {}, DATA_VER),
        Receipt.build("kpi.compare", {"kpi": "volume_usd", "filters": {}, "limits": [], "window": win, "baseline_days": 7}, AS_OF, {}, DATA_VER),
        Receipt.build("by.market", {"kpi": "volume_usd", "filters": {}, "limits": [], "window": win, "baseline_days": 7, "top_n": 5}, AS_OF, {}, DATA_VER),
        Receipt.build("by.category", {"kpi": "volume_usd", "filters": {}, "limits": [], "window": win, "baseline_days": 7, "top_n": 5}, AS_OF, {}, DATA_VER),
        Receipt.build("by.size", {"kpi": "volume_usd", "filters": {}, "limits": [], "window": win, "baseline_days": 7, "top_n": 5}, AS_OF, {}, DATA_VER),
    ]
    skeleton = CaseBundle(
        case_id=case_id,
        entity="all",
        metric="volume_usd",
        as_of=AS_OF,
        plan=None,
        conclusion=None,
        receipts=seed_receipts,
        hourly_slices=slices,
    )
    receipts, _ = rebuild_receipts_from_hours(skeleton, slices)
    by_tool = {r.tool: r for r in receipts}
    steps = [
        ToolStep("s0", "data.coverage", by_tool["data.coverage"].inputs, ["D0_DATA_PROBLEM"]),
        ToolStep("s1", "kpi.compare", by_tool["kpi.compare"].inputs, [], ["s0"]),
        ToolStep(
            "s2",
            "by.market",
            by_tool["by.market"].inputs,
            [h for h in ("D1_ONE_MARKET", "D6_BROAD_BASED") if h in hyps],
            ["s0"],
        ),
    ]
    step_map = {"s0": by_tool["data.coverage"].receipt_id, "s1": by_tool["kpi.compare"].receipt_id, "s2": by_tool["by.market"].receipt_id}
    if "D2_ONE_CATEGORY" in hyps:
        steps.append(ToolStep("s3", "by.category", by_tool["by.category"].inputs, ["D2_ONE_CATEGORY"], ["s0"]))
        step_map["s3"] = by_tool["by.category"].receipt_id
    if "D4_WHALES" in hyps:
        steps.append(ToolStep("s4", "by.size", by_tool["by.size"].inputs, ["D4_WHALES"], ["s0"]))
        step_map["s4"] = by_tool["by.size"].receipt_id

    kept_receipts = [r for r in receipts if r.receipt_id in set(step_map.values())]
    plan = InvestigationPlan(case_id=case_id, as_of=AS_OF, hypotheses=hyps, steps=steps)
    ev = evaluate_and_rank(plan, {r.receipt_id: r for r in kept_receipts}, step_map)

    cmp_out = by_tool["kpi.compare"].output
    mkt_out = by_tool["by.market"].output
    claims = [
        Claim(
            text=f"Volume rose {cmp_out['pct_change']:.0f}% to ${cmp_out['now']:,.0f} versus ${cmp_out['expected']:,.0f} expected.",
            receipt_ids=[by_tool["kpi.compare"].receipt_id],
            tier="governed",
        ),
        Claim(
            text=f"{mkt_out['top_segment']} drove {mkt_out['top_share'] * 100:.0f}% of the ${mkt_out['total_change']:,.0f} change.",
            receipt_ids=[by_tool["by.market"].receipt_id],
            tier="governed",
        ),
    ]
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
        receipts=kept_receipts,
        step_receipt_ids=step_map,
        hourly_slices=slices,
    )


def make_fragile_hourly_case() -> CaseBundle:
    """6-hour case where D1_ONE_MARKET wins ONLY because of a single peak hour (12:00 UTC).

    - Full 6 hours: total_change = +20,000; Synthetic Derby Final = +11,400 (top_share = 0.57 >= 0.50)
      -> D1_ONE_MARKET supported (top_hypothesis), D6_BROAD_BASED refuted.
    - Drop 2026-10-10T12:00:00: total_change = +12,000; Synthetic Derby Final = +4,400 (top_share = 0.367 < 0.50)
      -> D1_ONE_MARKET refuted, D6_BROAD_BASED supported (verdict flips!) AND published claim numbers break +/-1%.
    """
    hours = [
        ("2026-10-10T08:00:00", 1200, 300, 1000, 600, 1000, 600),
        ("2026-10-10T09:00:00", 1200, 300, 1000, 600, 1000, 600),
        ("2026-10-10T10:00:00", 1200, 300, 1200, 600, 1100, 600),
        ("2026-10-10T11:00:00", 1200, 300, 1200, 600, 1100, 600),
        ("2026-10-10T12:00:00", 7300, 300, 1100, 600, 1100, 600),  # single peak hour: +7,000 in Derby Final
        ("2026-10-10T13:00:00", 1100, 300, 1700, 600, 1600, 600),
    ]
    slices: list[dict[str, Any]] = []
    for h, m1_n, m1_e, m2_n, m2_e, m3_n, m3_e in hours:
        now_t = m1_n + m2_n + m3_n
        exp_t = m1_e + m2_e + m3_e
        slices.append(
            {
                "hour": h,
                "present": True,
                "gap_minutes": 0.0,
                "now": now_t,
                "expected": exp_t,
                "dimensions": {
                    "market": {
                        "Synthetic Derby Final": {"now": m1_n, "expected": m1_e},
                        "Synthetic Senate Race": {"now": m2_n, "expected": m2_e},
                        "Synthetic Token Launch": {"now": m3_n, "expected": m3_e},
                    },
                    "category": {
                        "Sports": {"now": m1_n, "expected": m1_e},
                        "Politics": {"now": m2_n, "expected": m2_e},
                        "Crypto": {"now": m3_n, "expected": m3_e},
                    },
                    "size_band": {
                        "$100-1k": {"now": round(now_t * 0.6, 2), "expected": round(exp_t * 0.6, 2)},
                        "$1k+": {"now": round(now_t * 0.4, 2), "expected": round(exp_t * 0.4, 2)},
                    },
                },
            }
        )
    return _build_case_from_hourly_slices("syn-fragile-hour-20261010", slices)


def make_resilient_hourly_case() -> CaseBundle:
    """6-hour case where D1_ONE_MARKET wins evenly across all 6 hours (zero single-hour verdict flips)."""
    slices: list[dict[str, Any]] = []
    for i in range(6):
        h = f"2026-10-10T{8 + i:02d}:00:00"
        m1_n, m1_e = 3500, 500
        m2_n, m2_e = 1000, 600
        m3_n, m3_e = 1000, 600
        now_t = m1_n + m2_n + m3_n
        exp_t = m1_e + m2_e + m3_e
        slices.append(
            {
                "hour": h,
                "present": True,
                "gap_minutes": 0.0,
                "now": now_t,
                "expected": exp_t,
                "dimensions": {
                    "market": {
                        "Synthetic Derby Final": {"now": m1_n, "expected": m1_e},
                        "Synthetic Senate Race": {"now": m2_n, "expected": m2_e},
                        "Synthetic Token Launch": {"now": m3_n, "expected": m3_e},
                    },
                    "category": {
                        "Sports": {"now": m1_n, "expected": m1_e},
                        "Politics": {"now": m2_n, "expected": m2_e},
                        "Crypto": {"now": m3_n, "expected": m3_e},
                    },
                    "size_band": {
                        "$100-1k": {"now": round(now_t * 0.65, 2), "expected": round(exp_t * 0.65, 2)},
                        "$1k+": {"now": round(now_t * 0.35, 2), "expected": round(exp_t * 0.35, 2)},
                    },
                },
            }
        )
    return _build_case_from_hourly_slices("syn-resilient-hour-20261010", slices)


def make_bloated_24h_fragile_case() -> CaseBundle:
    """24-hour, 10-market, 5-driver case where one spike hour (18:00 UTC) carries D1_ONE_MARKET.

    Built specifically to prove Zeller ddmin shrinks a 24h/10-market/5-receipt case down to a
    tiny 1-minimal 2-hour distinguishing regression fixture preserving D1 -> D6 collapse.
    """
    tail_markets = [
        ("Synthetic Senate Race", "Politics"),
        ("Synthetic Token Launch", "Crypto"),
        ("Synthetic Cup Semifinal", "Sports"),
        ("Synthetic Rate Cut Vote", "Economy & Finance"),
        ("Synthetic Box Office Hit", "Culture"),
        ("Synthetic AI Benchmark", "Tech & Science"),
        ("Synthetic Storm Track", "Weather"),
        ("Synthetic League Draft", "Sports"),
        ("Synthetic Trade Tariff", "Politics"),
    ]
    slices: list[dict[str, Any]] = []
    for hour_idx in range(24):
        h = f"2026-10-10T{hour_idx:02d}:00:00"
        mkt_map: dict[str, dict[str, float]] = {}
        cat_now: dict[str, float] = {}
        cat_exp: dict[str, float] = {}

        # Peak hour 18:00 UTC gives Synthetic Derby Final a massive +14,000 surge;
        # other hours give small background noise across all 10 markets.
        if hour_idx == 18:
            m1_n, m1_e = 14500.0, 500.0
        elif hour_idx == 17:
            m1_n, m1_e = 800.0, 500.0
        else:
            m1_n, m1_e = 560.0, 500.0
        mkt_map["Synthetic Derby Final"] = {"now": m1_n, "expected": m1_e}
        cat_now["Sports"] = cat_now.get("Sports", 0.0) + m1_n
        cat_exp["Sports"] = cat_exp.get("Sports", 0.0) + m1_e

        for j, (mname, cname) in enumerate(tail_markets):
            base_e = 200.0 + j * 10.0
            # Give tail market 0 a meaningful +3,000 bump in hour 17 and small bumps elsewhere
            if hour_idx == 17 and j == 0:
                delta = 3200.0
            elif hour_idx == 17 and j == 1:
                delta = 2600.0
            else:
                delta = 35.0 + (j % 3) * 10.0
            nv = base_e + delta
            mkt_map[mname] = {"now": nv, "expected": base_e}
            cat_now[cname] = cat_now.get(cname, 0.0) + nv
            cat_exp[cname] = cat_exp.get(cname, 0.0) + base_e

        now_t = sum(v["now"] for v in mkt_map.values())
        exp_t = sum(v["expected"] for v in mkt_map.values())
        cat_map = {c: {"now": cat_now[c], "expected": cat_exp[c]} for c in cat_now}
        slices.append(
            {
                "hour": h,
                "present": True,
                "gap_minutes": 0.0,
                "now": round(now_t, 4),
                "expected": round(exp_t, 4),
                "dimensions": {
                    "market": mkt_map,
                    "category": cat_map,
                    "size_band": {
                        "$100-1k": {"now": round(now_t * 0.62, 4), "expected": round(exp_t * 0.62, 4)},
                        "$1k+": {"now": round(now_t * 0.38, 4), "expected": round(exp_t * 0.38, 4)},
                    },
                },
            }
        )
    return _build_case_from_hourly_slices("syn-bloated-24h-20261010", slices)
