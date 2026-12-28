"""Second-round checks. Decisions use the original scope, not model-provided drill filters."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta

import duckdb

from gridcase.explain.schema import Claim, Conclusion, HypothesisVerdict
from gridcase.explain.verifier import verify
from gridcase.ledger.schema import Receipt
from gridcase.ledger.store import write_receipt
from gridcase.semantic.kpis import load_kpis
from gridcase.tools.base import ToolError, run_tool
from gridcase.tools.drill import covered, detail, matchups, observed
from gridcase.tools.registry import KpiWindow
from gridcase.trace import active_tracer

log = logging.getLogger("gridcase")
NEW = "D3_NEW_TRADERS"
DATA = "D0_DATA_PROBLEM"
LEADS = {
    "D1_ONE_MARKET": "by.market",
    "D2_ONE_CATEGORY": "by.category",
    NEW: "by.trader",
    "D4_WHALES": "by.size",
    "D5_LONGSHOTS": "by.odds",
}


def segment(receipts: list[Receipt], compare: Receipt, tool: str) -> Receipt | None:
    """Only use a breakdown that describes exactly the population and hours in question."""
    scope = KpiWindow.model_validate(compare.inputs)
    return next(
        (
            r
            for r in receipts
            if r.tool == tool
            and r.as_of == compare.as_of
            and KpiWindow.model_validate(r.inputs) == scope
            and r.output.get("top_segment")
            and (r.output.get("top_share") or 0) > 0
        ),
        None,
    )


def can_drill(conn: duckdb.DuckDBPyConnection, compare: Receipt, receipts: list[Receipt]) -> bool:
    q = KpiWindow.model_validate(compare.inputs)
    return (
        compare.output.get("expected") is not None
        and any(
            r.tool == "data.coverage"
            and r.as_of == compare.as_of
            and r.inputs["window"] == compare.inputs["window"]
            and r.output.get("complete")
            and not r.output.get("before_record_start")
            for r in receipts
        )
        and covered(conn, q.window[1], compare.as_of)
    )


def drill(
    conn: duckdb.DuckDBPyConnection,
    compare: Receipt,
    receipts: list[Receipt],
    ranked: list[HypothesisVerdict],
) -> list[Receipt]:
    if not can_drill(conn, compare, receipts):
        return []
    q = KpiWindow.model_validate(compare.inputs)
    top = next((v.id for v in ranked if v.status == "supported"), None)
    leader = segment(receipts, compare, LEADS.get(top or "", ""))
    checks: list[tuple[str, Callable[[], Receipt]]] = []
    if q.kpi == "returning_share":
        from gridcase.tools.followthrough import wallet_mix

        checks.append(("wallet_mix", lambda: wallet_mix(conn, compare)))
    else:
        checks.append(("detail", lambda: detail(conn, compare, leader)))
    cat = segment(receipts, compare, "by.category")
    checks.append(("matchups", lambda: matchups(conn, compare)))
    result: list[Receipt] = []
    tracer = active_tracer.get()
    for name, check in checks:
        if name == "matchups":
            sports = q.filters.get("category") in ("Sports", ["Sports"])
            if "category" not in q.filters:
                sports = bool(cat and cat.output["top_segment"] == "Sports") or any(
                    r.output.get("market_sports") for r in result
                )
            if not sports:
                continue
        try:
            if tracer:
                with tracer.span("tool", "investigation." + name, inputs=compare.inputs) as span:
                    r = check()
                    span.update(receipt_id=r.receipt_id, inputs=r.inputs)
            else:
                r = check()
            result.append(r)
        except (ToolError, duckdb.Error, ValueError) as e:
            # The first-round receipts remain usable if a deeper comparison is unavailable.
            log.info("Second round unavailable for %s (%s)", name, type(e).__name__)
    return result


def mix_status(mix: Receipt | None, compare: Receipt) -> bool | None:
    """Does normalising new wallets undo more of this move than normalising returners?"""
    if mix is None or not compare.output.get("change"):
        return None
    o = mix.output
    a, b = o["share_typical_new"], o["share_typical_returning"]
    if a is None or b is None or a == b:
        return None
    direction = 1 if compare.output["change"] > 0 else -1
    undo_new = (o["share"] - a) * direction
    undo_returning = (o["share"] - b) * direction
    # Mean daily shares can differ from the share of the mean counts.
    if max(undo_new, undo_returning) <= 0:
        return None
    return bool(undo_new > undo_returning)


def independent_drivers(ranked: list[HypothesisVerdict], kpi: str) -> list[HypothesisVerdict]:
    """The new-wallet split cannot independently explain the count of new wallets."""
    if kpi != "new_traders":
        return ranked
    return [v for v in ranked if v.id != NEW] + [
        v.model_copy(update={"status": "open", "margin": None, "coverage": None})
        for v in ranked
        if v.id == NEW
    ]


def rerank(
    ranked: list[HypothesisVerdict], compare: Receipt, mix: Receipt | None
) -> list[HypothesisVerdict]:
    if compare.output["kpi"] != "returning_share":
        return ranked
    newer = mix_status(mix, compare)
    # Within new wallets returning share is identically zero. Other wallet groups can
    # overlap, so a weighted group contribution cannot rule in/out an event either.
    out = []
    for v in ranked:
        if v.id == DATA:
            out.append(v)
            continue
        status = "open"
        if v.id == NEW and newer is not None:
            status = "supported" if newer else "refuted"
        out.append(v.model_copy(update={"status": status, "coverage": None, "margin": None}))
    return sorted(out, key=lambda v: {"supported": 0, "open": 1, "refuted": 2}[v.status])


def count_text(value: float) -> str:
    if abs(value) < 100 and not float(value).is_integer():
        return f"{value:,.1f}"
    return f"{value:,.0f}"


def amount(kpi: str, value: float) -> str:
    unit = load_kpis()[0][kpi].unit
    if unit == "share":
        return f"{value:.1%}"
    if unit == "usd":
        return f"${value:,.2f}"
    return f"{value:,.2f}" if unit == "ratio" else count_text(value)


def limited_opening(conclusion: Conclusion) -> bool:
    return conclusion.top_hypothesis == DATA or (
        any(c.section == "verdict" for c in conclusion.claims)
        and not any(c.section == "evidence" for c in conclusion.claims)
    )


def coverage_only(
    conn: duckdb.DuckDBPyConnection,
    compare: Receipt,
    at: datetime,
    receipts: list[Receipt],
    verdicts: dict[str, str],
) -> str | None:
    """Later coverage can resolve the gap, but cannot confirm an unsupported opening cause."""
    check = next(
        (
            r
            for r in receipts
            if r.as_of == at
            and r.tool == "data.coverage"
            and r.inputs["window"] == compare.inputs["window"]
        ),
        None,
    )
    for key in verdicts:
        verdicts[key] = "open"
    if not check or DATA not in verdicts:
        return None
    if (
        check.output["complete"]
        and not check.output.get("before_record_start")
        and covered(conn, KpiWindow.model_validate(compare.inputs).window[1], at)
    ):
        verdicts[DATA] = "refuted"
        return None
    verdicts[DATA] = "confirmed"
    return DATA


def follow_up(
    conn: duckdb.DuckDBPyConnection, compare: Receipt, as_of: datetime, conclusion: Conclusion
) -> tuple[Claim, list[Receipt]] | None:
    q = KpiWindow.model_validate(compare.inputs)
    lo, hi = q.window
    if hi - lo > timedelta(days=1):
        return None
    q.window = (lo + timedelta(days=1), hi + timedelta(days=1))
    if q.window[1] > as_of or not covered(conn, q.window[1], as_of):
        return None
    try:
        coverage = run_tool(conn, "data.coverage", {"window": q.window}, as_of)
        if not coverage.output["complete"] or coverage.output["before_record_start"]:
            return None
        later = observed(conn, q, as_of)
    except (ToolError, duckdb.Error):
        return None
    now = later.output["now"]
    expected = compare.output["expected"]
    first = compare.output["now"]
    label = load_kpis()[0][q.kpi].label.lower()
    if limited_opening(conclusion) or first is None or expected is None:
        claim = Claim(
            text=f"The same hours the next day showed {label} at {amount(q.kpi, now)}. "
            "The original window does not support a reliable comparison.",
            receipt_ids=[later.receipt_id, coverage.receipt_id],
        )
    else:
        if compare.output["lowest_past"] <= now <= compare.output["highest_past"]:
            result = "within the original comparison range"
        elif abs(now - expected) < abs(first - expected):
            result = "closer to the original average"
        else:
            result = "still outside the original comparison range"
        claim = Claim(
            text=f"The same hours the next day showed {label} at {amount(q.kpi, now)}, "
            f"{result} (originally {amount(q.kpi, first)}, usual {amount(q.kpi, expected)}).",
            receipt_ids=[later.receipt_id, compare.receipt_id, coverage.receipt_id],
        )
    verified, _ = verify(
        conclusion.model_copy(update={"claims": [claim]}),
        {r.receipt_id: r for r in [compare, later, coverage]},
        True,
    )
    if not verified.claims:
        return None
    return verified.claims[0], [later, coverage]


def save_follow_up(
    conn: duckdb.DuckDBPyConnection, compare: Receipt, as_of: datetime, conclusion: Conclusion
) -> dict[str, object]:
    result = follow_up(conn, compare, as_of, conclusion)
    if not result:
        return {}
    claim, receipts = result
    for r in receipts:
        write_receipt(conn, conclusion.case_id, r)
    return {"follow_up": claim.model_dump(mode="json")}
