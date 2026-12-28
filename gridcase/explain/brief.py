"""A verified, readable answer even when a model claim fails verification."""

from __future__ import annotations

from gridcase.explain.explainer import DRIVER_WORDS
from gridcase.explain.schema import Claim, Conclusion, Section
from gridcase.explain.verifier import verify
from gridcase.followthrough import DATA, LEADS, amount, count_text, mix_status, segment
from gridcase.ledger.schema import Receipt
from gridcase.semantic.kpis import load_kpis


def _claim(section: Section, text: str, *refs: Receipt) -> Claim:
    return Claim(
        section=section,
        text=text,
        receipt_ids=[r.receipt_id for r in refs],
        tier="inferred" if section == "recommendation" else "derived",
    )


def wallet_claims(compare: Receipt, mix: Receipt) -> list[Claim]:
    o = mix.output
    baseline = compare.output["expected"]
    newer = mix_status(mix, compare)
    outside = o.get("without_market_share")
    named = (
        newer
        and o["new"] > o["expected_new"]
        and o["market"]
        and o["market_new"] > o["market_expected_new"]
        and o["market_new"] >= o["new"] * 0.5
        and outside is not None
        and abs(outside - baseline) < abs(o["share"] - baseline) / 2
    )
    if named:
        why = f"The strongest explanation is a surge in newly seen wallets trading {o['market']}."
    elif newer:
        why = "The bigger influence was the change in wallets first seen that day."
    elif newer is False:
        why = "The bigger influence was the change in returning wallet activity."
    else:
        why = "The two wallet counts do not point to a clear winner."
    claims = [
        _claim(
            "verdict",
            f"Returning share was {o['share']:.1%} against the usual {baseline:.1%}. {why}",
            compare,
            mix,
        ),
        _claim(
            "evidence",
            f"{o['new']:,.0f} active wallets first appeared in our record that day "
            f"(usual {count_text(o['expected_new'])}). Returning wallets numbered "
            f"{o['returning']:,.0f} (usual {count_text(o['expected_returning'])}).",
            mix,
        ),
    ]
    if o["market"] and o["market_new"]:
        claims.append(
            _claim(
                "evidence",
                f"{o['market']} had {o['market_new']:,.0f} newly seen "
                f"wallets, against {count_text(o['market_expected_new'])} in a typical window.",
                mix,
            )
        )
        if outside is not None:
            claims.append(
                _claim(
                    "evidence",
                    f"Among wallets that did not trade that event, "
                    f"returning share was {outside:.1%}.",
                    mix,
                )
            )
    if o["share_typical_new"] is not None and o["share_typical_returning"] is not None:
        claims.append(
            _claim(
                "alternatives",
                f"Holding the new wallet count at its usual level puts returning share at "
                f"{o['share_typical_new']:.1%}. Holding returners at their usual level instead "
                f"puts it at {o['share_typical_returning']:.1%}.",
                mix,
            )
        )
    else:
        claims.append(
            _claim(
                "alternatives",
                "There were too few active wallets to separate the effects of the two counts.",
                mix,
            )
        )
    action = (
        "Treat this as an event-specific change in audience. Keep the retention plan unchanged."
        if named
        else "Keep first appearances and returning activity separate in reporting. "
        "A change in this share alone cannot establish churn."
    )
    claims.append(_claim("recommendation", action, mix))
    return claims


def activity_claims(
    base: Conclusion, compare: Receipt, receipts: list[Receipt], detail: Receipt
) -> list[Claim]:
    k = compare.output["kpi"]
    o = compare.output
    top = next((v.id for v in base.ranked if v.status == "supported"), None)
    lead = segment(receipts, compare, LEADS.get(top or "", ""))
    market = segment(receipts, compare, "by.market")
    label = load_kpis()[0][k].label
    headline = f"{label} reached {amount(k, o['now'])} versus the usual {amount(k, o['expected'])}."
    refs = [compare]
    if not o["change"]:
        headline += " There was no net change to explain."
    elif lead:
        name = lead.output["top_segment"]
        if top == "D4_WHALES":
            name = f"Trades of {name}"
        elif top == "D3_NEW_TRADERS":
            name = "Wallets first seen that day"
        elif top == "D5_LONGSHOTS":
            name = "Long-shot bets"
        if lead.output.get("explained_by"):
            headline += f" {name} led the shift in trading volume."
        else:
            headline += f" {name} led the {'decline' if o['change'] < 0 else 'increase'}."
        refs.append(lead)
    elif top == "D6_BROAD_BASED" and market:
        headline += (
            " Volume shifted across several markets."
            if market.output.get("explained_by")
            else " The change was spread across markets."
        )
        refs.append(market)
    else:
        headline += " The checks did not isolate a single driver."
    d = detail.output
    metric = d["kpi"]
    scope = ", ".join(v if isinstance(v, str) else " or ".join(v) for v in d["filters"].values())
    prefix = f"For {scope}, " if scope else "Across the selected trades, "
    evidence = (
        f"{prefix}{load_kpis()[0][metric].label.lower()} reached "
        f"{amount(metric, d['now'])} against the usual {amount(metric, d['expected'])}."
    )
    if (
        lead
        and d["filters"] != o["filters"]
        and d.get("primary") == k
        and d.get("primary_expected") is not None
    ):
        evidence = (
            f"{prefix}{label.lower()} reached {amount(k, d['primary_now'])} versus "
            f"{amount(k, d['primary_expected'])} usually. "
            f"{load_kpis()[0][metric].label} reached {amount(metric, d['now'])} "
            f"versus {amount(metric, d['expected'])}."
        )
        if k == "volume_usd" and d["expected"] > 0 and d["now"] > 0 and d["primary_expected"] > 0:
            if d["primary_now"] > d["primary_expected"] and d["now"] <= d["expected"]:
                headline += " Larger average trades drove that segment's increase."
                refs.append(detail)
            elif d["primary_now"] < d["primary_expected"] and d["now"] >= d["expected"]:
                headline += " Smaller average trades drove that segment's decline."
                refs.append(detail)
    claims = [_claim("verdict", headline, *refs), _claim("evidence", evidence, detail)]
    # Preserve the analyst's verified specifics, never its unsupported headline.
    claims.extend(
        [
            c
            for c in base.claims
            if c.section == "evidence" and c.receipt_ids and c.tier != "inferred"
        ][:3]
    )
    alternative = next(
        (
            c
            for c in base.claims
            if c.section == "alternatives" and c.receipt_ids and c.tier != "inferred"
        ),
        None,
    )
    if alternative:
        claims.append(alternative)
    elif market and market.output.get("top_share") is not None:
        alt = market.output
        subject = "volume change" if alt.get("explained_by") else "change"
        qualifier = (
            f"One market dominated the {subject}"
            if alt["top_share"] >= 0.5
            else f"No individual market dominated the {subject}"
        )
        claims.append(
            _claim(
                "alternatives",
                f"{qualifier}. "
                f"{alt['top_segment']} had the largest contribution in the direction of the move.",
                market,
            )
        )
    else:
        claims.append(
            _claim(
                "alternatives",
                "The available market comparison could not "
                "distinguish a single event from a wider shift.",
                compare,
            )
        )
    action = next(
        (
            c
            for c in base.claims
            if c.section == "recommendation"
            and c.tier == "inferred"
            and not c.text.lower().startswith(("check", "next", "investigate"))
        ),
        None,
    )
    if action is None:
        reason = DRIVER_WORDS.get(top or "")
        advice = (
            f"Treat {reason} as the leading explanation for this window. "
            "Avoid extrapolating it to the whole platform."
            if reason and lead
            else "Keep the current plan in place until the next observation shows persistence."
        )
        action = _claim("recommendation", advice, *refs)
    claims.append(action)
    return claims


def assemble(
    base: Conclusion, compare: Receipt, receipts: list[Receipt], extra: list[Receipt]
) -> tuple[Conclusion, list[str]]:
    by_tool = {r.tool: r for r in extra}
    mix = by_tool.get("investigation.wallet_mix")
    detail = by_tool.get("investigation.detail")
    slate = by_tool.get("investigation.matchups")
    coverage = next(
        (
            r
            for r in receipts
            if r.tool == "data.coverage"
            and r.as_of == compare.as_of
            and r.inputs.get("window") == compare.inputs.get("window")
        ),
        None,
    )
    if coverage and (not coverage.output["complete"] or coverage.output.get("before_record_start")):
        o = coverage.output
        evidence = f"Of {o['hours_checked']} hours checked, {o['empty_hours']} had no trades."
        if o.get("freshness_minutes") is not None:
            evidence += f" The newest data was {o['freshness_minutes']:.1f} minutes old."
        claims = [
            _claim(
                "verdict",
                "The record was incomplete at opening. The apparent move is unreliable.",
                coverage,
            ),
            _claim("evidence", evidence, coverage),
            _claim(
                "alternatives",
                "Missing data prevents a reliable comparison across groups.",
                coverage,
            ),
            _claim("recommendation", "Exclude this alert from product decisions.", coverage),
        ]
        ranked = [
            v.model_copy(
                update={
                    "status": "supported" if v.id == DATA else "open",
                    "coverage": None,
                    "margin": None,
                }
            )
            for v in base.ranked
        ]
        answer = base.model_copy(
            update={"claims": claims, "top_hypothesis": DATA, "ranked": ranked, "caveats": []}
        )
        return verify(answer, {coverage.receipt_id: coverage}, True)
    if base.top_hypothesis == DATA:
        return base, []
    if mix:
        claims = wallet_claims(compare, mix)
    elif detail:
        claims = activity_claims(base, compare, receipts, detail)
    elif compare.output["kpi"] == "returning_share":
        claims = [
            _claim(
                "verdict",
                "The available evidence cannot separate a change in new "
                "wallets from a change in returning activity.",
                compare,
            ),
            _claim("recommendation", "Do not infer churn from this share alone.", compare),
        ]
    else:
        claims = [
            _claim(
                "verdict",
                "The follow-up comparison could not establish a reliable cause for this window.",
                compare,
            ),
            _claim(
                "recommendation", "Hold off on changing the product based on this alert.", compare
            ),
        ]
        base = base.model_copy(
            update={
                "top_hypothesis": None,
                "ranked": [
                    v.model_copy(update={"status": "open"}) if v.status == "supported" else v
                    for v in base.ranked
                ],
            }
        )
    if slate:
        o = slate.output
        claims.append(
            _claim(
                "alternatives",
                f"Trades covered {o['now']:,} identifiable same-day "
                f"sports matchups versus {count_text(o['expected'])} usually. "
                "This counts only matchups that traded. The full schedule may differ.",
                slate,
            )
        )
    top = next((v.id for v in base.ranked if v.status == "supported"), None)
    if detail:
        top = base.top_hypothesis
    answer = base.model_copy(
        update={"claims": claims, "top_hypothesis": top, "caveats": [] if mix else base.caveats}
    )
    return verify(answer, {r.receipt_id: r for r in [compare, *receipts, *extra]}, True)
