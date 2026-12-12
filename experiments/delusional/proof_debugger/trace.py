"""Token-level Claim-to-Receipt Proof Graph & Forensic Grounding Debugger (100x).

Traces every numeric token in every governed Claim back to exact (receipt_id, json_path)
witnesses, audits SHA-256 receipt integrity, enforces D0-first plan rules, surfaces silent
verifier blind spots (sign inversion, metadata field collisions, ambiguous bindings), and
traces every D0..D6 hypothesis verdict through its falsifier AST and causal precedence chain.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .core import (
    HYPOTHESIS_TEMPLATES,
    TOLERANCE,
    And,
    CaseBundle,
    Claim,
    Cmp,
    EvaluatedCase,
    Not,
    NumberToken,
    Or,
    PlanError,
    Receipt,
    Rule,
    collect_labels,
    eval_falsifier,
    evaluate_and_rank,
    extract_number_tokens,
    falsifier_margin,
    lookup_path,
    parse_falsifier,
    resolve_citations,
    strip_labels,
    validate_plan,
)

# Fields that hold counts/config/status metadata rather than KPI metric magnitudes.
METADATA_LEAF_KEYS: frozenset[str] = frozenset(
    {
        "baseline_days_used",
        "gaps",
        "empty_hours",
        "hours_checked",
        "complete",
        "before_record_start",
        "n_segments",
        "segments_total",
        "warmup_days",
        "top_n",
    }
)

# Fields whose sign carries direction (rising vs falling).
SIGNED_DELTA_LEAF_KEYS: frozenset[str] = frozenset(
    {"change", "total_change", "pct_change", "effect_size"}
)

_POS_WORDS = re.compile(
    r"\b(?:rose|rises|rising|up|jumped|jump|increased|increase|gained|gain|surged|surge"
    r"|lifted|lift|higher|above|grew|growth|climbed|climb|spiked|spike)\b",
    re.IGNORECASE,
)
_NEG_WORDS = re.compile(
    r"\b(?:fell|falls|falling|down|dropped|drop|decreased|decrease|declined|decline"
    r"|slumped|slump|lower|below|shrank|contracted|plunged|plunge|lost|loss|dipped|dip)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class WitnessEntry:
    receipt_id: str
    tool: str
    json_path: str
    leaf_key: str
    raw_value: float
    effective_value: float
    pct_scaled: bool
    role: str  # "metric" | "metadata"

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "tool": self.tool,
            "json_path": self.json_path,
            "leaf_key": self.leaf_key,
            "raw_value": self.raw_value,
            "effective_value": self.effective_value,
            "pct_scaled": self.pct_scaled,
            "role": self.role,
        }


@dataclass(frozen=True)
class WitnessMatch:
    witness: WitnessEntry
    match_kind: str  # exact | pct_scaled | scale_slack | tolerance_1pct | small_int_round
    rel_error: float
    sign_conflict: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "witness": self.witness.to_dict(),
            "match_kind": self.match_kind,
            "rel_error": round(self.rel_error, 6),
            "sign_conflict": self.sign_conflict,
        }


@dataclass(frozen=True)
class TokenProof:
    raw: str
    value: float
    slack: float
    is_percent: bool
    implied_sign: int | None  # +1 | -1 | None
    matches: list[WitnessMatch]
    warnings: list[str] = field(default_factory=list)

    @property
    def legacy_supported(self) -> bool:
        return len(self.matches) > 0

    @property
    def strict_supported(self) -> bool:
        if not self.matches:
            return False
        # Must have at least one non-conflicting witness that is either a metric field
        # or matches a count claim cleanly (metadata collision fails strict check).
        clean = [
            m
            for m in self.matches
            if not m.sign_conflict and not (self.is_percent and m.witness.role == "metadata")
        ]
        if not clean:
            return False
        # If every match is metadata and the claim uses currency/percent phrasing, fail strict.
        if all(m.witness.role == "metadata" for m in clean) and (
            self.is_percent or self.raw.startswith("$")
        ):
            return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw": self.raw,
            "value": self.value,
            "slack": self.slack,
            "is_percent": self.is_percent,
            "implied_sign": self.implied_sign,
            "legacy_supported": self.legacy_supported,
            "strict_supported": self.strict_supported,
            "warnings": list(self.warnings),
            "matches": [m.to_dict() for m in self.matches],
        }


@dataclass(frozen=True)
class ClaimProof:
    claim_index: int
    text: str
    tier: str
    cited_ids: list[str]
    resolved_ids: list[str]
    missing_ids: list[str]
    status: str  # grounded | inferred | rejected_legacy | suspect_strict
    rejection_code: str | None
    tokens: list[TokenProof]
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim_index": self.claim_index,
            "text": self.text,
            "tier": self.tier,
            "cited_ids": list(self.cited_ids),
            "resolved_ids": list(self.resolved_ids),
            "missing_ids": list(self.missing_ids),
            "status": self.status,
            "rejection_code": self.rejection_code,
            "warnings": list(self.warnings),
            "tokens": [t.to_dict() for t in self.tokens],
        }


@dataclass(frozen=True)
class LeafTrace:
    path: str
    op: str
    threshold: float | str
    observed: Any
    truth: bool | None
    leaf_margin: float
    source_receipt_ids: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "op": self.op,
            "threshold": self.threshold,
            "observed": self.observed,
            "truth": self.truth,
            "leaf_margin": round(self.leaf_margin, 6),
            "source_receipt_ids": list(self.source_receipt_ids),
        }


@dataclass(frozen=True)
class DriverProof:
    hypothesis_id: str
    falsifier: str
    falsifier_truth: bool | None
    status: str
    confidence: float
    margin: float | None
    coverage: float | None
    deferred_by: list[str]
    leaves: list[LeafTrace]

    def to_dict(self) -> dict[str, Any]:
        return {
            "hypothesis_id": self.hypothesis_id,
            "falsifier": self.falsifier,
            "falsifier_truth": self.falsifier_truth,
            "status": self.status,
            "confidence": round(self.confidence, 6),
            "margin": None if self.margin is None else round(self.margin, 6),
            "coverage": None if self.coverage is None else round(self.coverage, 6),
            "deferred_by": list(self.deferred_by),
            "leaves": [lf.to_dict() for lf in self.leaves],
        }


@dataclass(frozen=True)
class ReceiptAudit:
    receipt_id: str
    tool: str
    expected_id: str
    hash_valid: bool
    sql_count: int
    cited_by_claims: list[int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "tool": self.tool,
            "expected_id": self.expected_id,
            "hash_valid": self.hash_valid,
            "sql_count": self.sql_count,
            "cited_by_claims": list(self.cited_by_claims),
        }


@dataclass(frozen=True)
class ProofReport:
    case_id: str
    plan_errors: list[PlanError]
    receipt_audits: list[ReceiptAudit]
    recorded_top_hypothesis: str | None
    derived_top_hypothesis: str | None
    verdict_drift: bool
    driver_proofs: list[DriverProof]
    claim_proofs: list[ClaimProof]
    legacy_pass: bool
    strict_pass: bool
    summary: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "plan_errors": [e.to_dict() for e in self.plan_errors],
            "receipt_audits": [a.to_dict() for a in self.receipt_audits],
            "recorded_top_hypothesis": self.recorded_top_hypothesis,
            "derived_top_hypothesis": self.derived_top_hypothesis,
            "verdict_drift": self.verdict_drift,
            "driver_proofs": [d.to_dict() for d in self.driver_proofs],
            "claim_proofs": [c.to_dict() for c in self.claim_proofs],
            "legacy_pass": self.legacy_pass,
            "strict_pass": self.strict_pass,
            "summary": dict(self.summary),
        }


def index_receipt_witnesses(receipt: Receipt) -> list[WitnessEntry]:
    """Walk receipt.output and effect_size, emitting path-tagged WitnessEntry records."""
    entries: list[WitnessEntry] = []

    def walk(obj: Any, path: str, leaf_key: str) -> None:
        if isinstance(obj, bool):
            return
        if isinstance(obj, int | float):
            val = float(obj)
            role = "metadata" if leaf_key in METADATA_LEAF_KEYS else "metric"
            entries.append(
                WitnessEntry(
                    receipt_id=receipt.receipt_id,
                    tool=receipt.tool,
                    json_path=path,
                    leaf_key=leaf_key,
                    raw_value=val,
                    effective_value=val,
                    pct_scaled=False,
                    role=role,
                )
            )
            if 0.0 <= val <= 1.0 and role == "metric":
                entries.append(
                    WitnessEntry(
                        receipt_id=receipt.receipt_id,
                        tool=receipt.tool,
                        json_path=f"{path} (*100%)",
                        leaf_key=leaf_key,
                        raw_value=val,
                        effective_value=val * 100.0,
                        pct_scaled=True,
                        role=role,
                    )
                )
        elif isinstance(obj, dict):
            for k, v in obj.items():
                walk(v, f"{path}.{k}", str(k))
        elif isinstance(obj, list | tuple):
            for i, v in enumerate(obj):
                walk(v, f"{path}[{i}]", leaf_key)

    walk(receipt.output, "output", "output")
    if receipt.effect_size is not None:
        entries.append(
            WitnessEntry(
                receipt_id=receipt.receipt_id,
                tool=receipt.tool,
                json_path="effect_size",
                leaf_key="effect_size",
                raw_value=float(receipt.effect_size),
                effective_value=float(receipt.effect_size),
                pct_scaled=False,
                role="metric",
            )
        )
    return entries


def _infer_implied_sign(text: str, tok: NumberToken) -> int | None:
    if tok.value < 0:
        return -1
    if tok.start > 0 and text[tok.start - 1] == "+":
        return 1
    # Inspect the local clause preceding the token (up to 36 chars or clause punctuation).
    lo = max(0, tok.start - 40)
    prefix = text[lo : tok.start]
    # Keep only text after the last clause delimiter so earlier clauses don't bleed in.
    for sep in (";", ".", ",", " while ", " whereas ", " versus ", " vs "):
        pos = prefix.rfind(sep)
        if pos != -1:
            prefix = prefix[pos + len(sep) :]
    pos_hits = list(_POS_WORDS.finditer(prefix))
    neg_hits = list(_NEG_WORDS.finditer(prefix))
    if not pos_hits and not neg_hits:
        return None
    last_pos = pos_hits[-1].end() if pos_hits else -1
    last_neg = neg_hits[-1].end() if neg_hits else -1
    return 1 if last_pos > last_neg else -1


def _classify_match(tok: NumberToken, w: WitnessEntry) -> tuple[str, float] | None:
    a = abs(tok.value)
    b = abs(w.effective_value)
    diff = abs(a - b)
    rel = diff / max(a, b, 1e-9)
    if a == b:
        return ("pct_scaled" if w.pct_scaled else "exact", 0.0)
    if tok.slack > 0.0 and diff <= tok.slack:
        return ("scale_slack", rel)
    if diff <= TOLERANCE * max(a, b, 1e-9):
        return ("pct_scaled" if w.pct_scaled else "tolerance_1pct", rel)
    if diff < 0.5 and b < 100.0:
        return ("small_int_round", rel)
    return None


def _match_rank(m: WitnessMatch) -> tuple[int, int, int, float]:
    kind_order = {
        "exact": 0,
        "pct_scaled": 1,
        "scale_slack": 2,
        "tolerance_1pct": 3,
        "small_int_round": 4,
    }
    return (
        1 if m.sign_conflict else 0,
        0 if m.witness.role == "metric" else 1,
        kind_order.get(m.match_kind, 5),
        m.rel_error,
    )


def _trace_claim(
    idx: int,
    original: Claim,
    resolved: Claim,
    receipts: dict[str, Receipt],
    witness_index: dict[str, list[WitnessEntry]],
    drop_uncited_numbers: bool,
) -> ClaimProof:
    if not resolved.receipt_ids:
        toks = extract_number_tokens(resolved.text)
        if drop_uncited_numbers and toks:
            return ClaimProof(
                claim_index=idx,
                text=resolved.text,
                tier="inferred",
                cited_ids=list(original.receipt_ids),
                resolved_ids=[],
                missing_ids=[],
                status="rejected_legacy",
                rejection_code="uncited_number",
                tokens=[
                    TokenProof(
                        raw=t.raw,
                        value=t.value,
                        slack=t.slack,
                        is_percent=t.is_percent,
                        implied_sign=_infer_implied_sign(resolved.text, t),
                        matches=[],
                        warnings=["uncited_number"],
                    )
                    for t in toks
                ],
                warnings=["states a number without evidence"],
            )
        return ClaimProof(
            claim_index=idx,
            text=resolved.text,
            tier="inferred",
            cited_ids=[],
            resolved_ids=[],
            missing_ids=[],
            status="inferred",
            rejection_code=None,
            tokens=[],
            warnings=[],
        )

    missing = [rid for rid in resolved.receipt_ids if rid not in receipts]
    if missing:
        return ClaimProof(
            claim_index=idx,
            text=resolved.text,
            tier=resolved.tier,
            cited_ids=list(original.receipt_ids),
            resolved_ids=list(resolved.receipt_ids),
            missing_ids=missing,
            status="rejected_legacy",
            rejection_code="unknown_receipt",
            tokens=[],
            warnings=[f"unknown receipt {missing[0]}"],
        )

    labels: set[str] = set()
    pool_witnesses: list[WitnessEntry] = []
    for rid in resolved.receipt_ids:
        collect_labels(receipts[rid].output, labels)
        pool_witnesses.extend(witness_index[rid])

    stripped = strip_labels(resolved.text, labels)
    # Also check currency prefix in original text by matching tokens on stripped text
    tokens = extract_number_tokens(stripped)
    token_proofs: list[TokenProof] = []
    claim_warnings: list[str] = []
    any_legacy_bad = False
    any_strict_bad = False

    for tok in tokens:
        implied_sign = _infer_implied_sign(stripped, tok)
        matches: list[WitnessMatch] = []
        for w in pool_witnesses:
            cls = _classify_match(tok, w)
            if cls is None:
                continue
            kind, rel = cls
            sign_conflict = False
            if (
                implied_sign is not None
                and w.leaf_key in SIGNED_DELTA_LEAF_KEYS
                and w.raw_value != 0.0
            ):
                w_sign = 1 if w.raw_value > 0 else -1
                if implied_sign != w_sign:
                    sign_conflict = True
            matches.append(
                WitnessMatch(
                    witness=w,
                    match_kind=kind,
                    rel_error=rel,
                    sign_conflict=sign_conflict,
                )
            )
        matches.sort(key=_match_rank)

        twarns: list[str] = []
        if not matches:
            any_legacy_bad = True
            any_strict_bad = True
            twarns.append(f"unsupported_number:{tok.raw}")
        else:
            metric_clean = [
                m for m in matches if m.witness.role == "metric" and not m.sign_conflict
            ]
            metric_conflict = [
                m for m in matches if m.witness.role == "metric" and m.sign_conflict
            ]
            meta_only = all(m.witness.role == "metadata" for m in matches)
            if metric_conflict and not metric_clean:
                twarns.append(
                    f"sign_inversion:{tok.raw} vs {metric_conflict[0].witness.json_path}={metric_conflict[0].witness.raw_value}"
                )
                any_strict_bad = True
            if meta_only and (tok.is_percent or (tok.start > 0 and stripped[tok.start - 1] == "$")):
                twarns.append(
                    f"metadata_collision:{tok.raw} matched only {matches[0].witness.json_path}"
                )
                any_strict_bad = True
            elif meta_only and len(matches) == 1:
                # Even without %, warn if a metadata field like baseline_days_used is used in prose
                # alongside directional change words (e.g. "rose 7" matching baseline_days_used=7).
                if implied_sign is not None:
                    twarns.append(
                        f"metadata_collision:{tok.raw} matched only {matches[0].witness.json_path}"
                    )
                    any_strict_bad = True
            distinct_vals = {round(m.witness.effective_value, 4) for m in matches}
            if len(distinct_vals) > 1:
                twarns.append(f"ambiguous_witness:{len(matches)} paths across {len(distinct_vals)} values")

        token_proofs.append(
            TokenProof(
                raw=tok.raw,
                value=tok.value,
                slack=tok.slack,
                is_percent=tok.is_percent,
                implied_sign=implied_sign,
                matches=matches,
                warnings=twarns,
            )
        )
        claim_warnings.extend(twarns)

    if any_legacy_bad:
        status = "rejected_legacy"
        code: str | None = "unsupported_number"
    elif any_strict_bad:
        status = "suspect_strict"
        code = "strict_grounding_warning"
    else:
        status = "grounded"
        code = None

    return ClaimProof(
        claim_index=idx,
        text=resolved.text,
        tier=resolved.tier,
        cited_ids=list(original.receipt_ids),
        resolved_ids=list(resolved.receipt_ids),
        missing_ids=[],
        status=status,
        rejection_code=code,
        tokens=token_proofs,
        warnings=claim_warnings,
    )


def _collect_leaf_traces(
    rule: Rule,
    outputs: dict[str, Any],
    tool_receipts: dict[str, list[str]],
) -> list[LeafTrace]:
    if isinstance(rule, Cmp):
        tool = ".".join(rule.path.split(".")[:2])
        observed = lookup_path(outputs, rule.path)
        truth = eval_falsifier(rule, outputs)
        m = falsifier_margin(rule, outputs)
        return [
            LeafTrace(
                path=rule.path,
                op=rule.op,
                threshold=rule.value,
                observed=observed,
                truth=truth,
                leaf_margin=m,
                source_receipt_ids=list(tool_receipts.get(tool, [])),
            )
        ]
    if isinstance(rule, Not):
        return _collect_leaf_traces(rule.operand, outputs, tool_receipts)
    out: list[LeafTrace] = []
    for p in rule.parts:
        out.extend(_collect_leaf_traces(p, outputs, tool_receipts))
    return out


def trace_case(
    bundle: CaseBundle,
    *,
    drop_uncited_numbers: bool = False,
) -> ProofReport:
    """Build a complete forensic proof graph for a governed CaseBundle."""
    receipts = bundle.receipt_map()
    plan_errors = validate_plan(bundle.plan) if bundle.plan else []

    witness_index = {rid: index_receipt_witnesses(r) for rid, r in receipts.items()}
    claims = bundle.conclusion.claims if bundle.conclusion else []
    resolved_claims = resolve_citations(claims, receipts)

    cited_by: dict[str, list[int]] = {rid: [] for rid in receipts}
    claim_proofs: list[ClaimProof] = []
    for idx, (orig, res) in enumerate(zip(claims, resolved_claims, strict=True)):
        for rid in res.receipt_ids:
            if rid in cited_by:
                cited_by[rid].append(idx)
        claim_proofs.append(
            _trace_claim(idx, orig, res, receipts, witness_index, drop_uncited_numbers)
        )

    receipt_audits = [
        ReceiptAudit(
            receipt_id=r.receipt_id,
            tool=r.tool,
            expected_id=r.expected_id(),
            hash_valid=r.hash_valid(),
            sql_count=len(r.sql),
            cited_by_claims=cited_by.get(r.receipt_id, []),
        )
        for r in bundle.receipts
    ]

    tool_receipts: dict[str, list[str]] = {}
    for r in bundle.receipts:
        tool_receipts.setdefault(r.tool, []).append(r.receipt_id)

    driver_proofs: list[DriverProof] = []
    derived_top: str | None = None
    if bundle.plan is not None:
        ev: EvaluatedCase = evaluate_and_rank(
            bundle.plan, receipts, bundle.step_receipt_ids
        )
        derived_top = ev.top_hypothesis
        for v in ev.ranked:
            tmpl = HYPOTHESIS_TEMPLATES.get(v.id)
            if tmpl is None:
                continue
            rule = parse_falsifier(tmpl.falsifier)
            leaves = _collect_leaf_traces(
                rule, ev.hypothesis_outputs.get(v.id, {}), tool_receipts
            )
            driver_proofs.append(
                DriverProof(
                    hypothesis_id=v.id,
                    falsifier=tmpl.falsifier,
                    falsifier_truth=ev.evaluation.get(v.id),
                    status=v.status,
                    confidence=v.confidence,
                    margin=v.margin,
                    coverage=v.coverage,
                    deferred_by=ev.deferrals.get(v.id, []),
                    leaves=leaves,
                )
            )

    recorded_top = bundle.conclusion.top_hypothesis if bundle.conclusion else None
    verdict_drift = bundle.plan is not None and recorded_top != derived_top

    all_hashes_valid = all(a.hash_valid for a in receipt_audits)
    legacy_pass = all(c.status != "rejected_legacy" for c in claim_proofs)
    strict_pass = (
        legacy_pass
        and not plan_errors
        and all_hashes_valid
        and not verdict_drift
        and all(c.status != "suspect_strict" for c in claim_proofs)
    )

    n_tokens = sum(len(c.tokens) for c in claim_proofs)
    n_sign_conflicts = sum(
        1 for c in claim_proofs for w in c.warnings if w.startswith("sign_inversion:")
    )
    n_meta_collisions = sum(
        1 for c in claim_proofs for w in c.warnings if w.startswith("metadata_collision:")
    )

    summary = {
        "receipts_total": len(receipt_audits),
        "receipts_hash_valid": sum(1 for a in receipt_audits if a.hash_valid),
        "plan_errors": len(plan_errors),
        "claims_total": len(claim_proofs),
        "claims_grounded": sum(1 for c in claim_proofs if c.status == "grounded"),
        "claims_inferred": sum(1 for c in claim_proofs if c.status == "inferred"),
        "claims_rejected_legacy": sum(1 for c in claim_proofs if c.status == "rejected_legacy"),
        "claims_suspect_strict": sum(1 for c in claim_proofs if c.status == "suspect_strict"),
        "tokens_traced": n_tokens,
        "sign_inversions": n_sign_conflicts,
        "metadata_collisions": n_meta_collisions,
        "verdict_drift": verdict_drift,
    }

    return ProofReport(
        case_id=bundle.case_id,
        plan_errors=plan_errors,
        receipt_audits=receipt_audits,
        recorded_top_hypothesis=recorded_top,
        derived_top_hypothesis=derived_top,
        verdict_drift=verdict_drift,
        driver_proofs=driver_proofs,
        claim_proofs=claim_proofs,
        legacy_pass=legacy_pass,
        strict_pass=strict_pass,
        summary=summary,
    )


def format_proof_report(report: ProofReport) -> str:
    lines: list[str] = []
    lines.append(
        f"=== PROOF TRACE: {report.case_id} | legacy={'PASS' if report.legacy_pass else 'FAIL'} "
        f"| strict={'PASS' if report.strict_pass else 'FAIL'} ==="
    )
    if report.plan_errors:
        lines.append("Plan Governance Errors:")
        for e in report.plan_errors:
            lines.append(f"  [ERR] {e.code}: {e.message}")
    bad_hashes = [a for a in report.receipt_audits if not a.hash_valid]
    lines.append(
        f"Receipts: {len(report.receipt_audits)} total, "
        f"{len(report.receipt_audits) - len(bad_hashes)} hash-valid"
    )
    for a in bad_hashes:
        lines.append(
            f"  [TAMPER] {a.receipt_id} ({a.tool}): expected SHA256={a.expected_id}"
        )
    if report.driver_proofs:
        drift = " [DRIFT!]" if report.verdict_drift else ""
        lines.append(
            f"Top Hypothesis: recorded={report.recorded_top_hypothesis} "
            f"derived={report.derived_top_hypothesis}{drift}"
        )
        for dp in report.driver_proofs:
            defer = f" (deferred by {', '.join(dp.deferred_by)})" if dp.deferred_by else ""
            cov_s = "n/a" if dp.coverage is None else f"{dp.coverage:.2f}"
            lines.append(
                f"  - {dp.hypothesis_id}: {dp.status} conf={dp.confidence:.3f} "
                f"margin={dp.margin if dp.margin is not None else 'n/a'} cov={cov_s}{defer}"
            )
            for lf in dp.leaves:
                lines.append(
                    f"      leaf {lf.path} {lf.op} {lf.threshold!r} -> obs={lf.observed!r} "
                    f"(truth={lf.truth}, m={lf.leaf_margin:+.3f})"
                )
    lines.append(f"Claims ({len(report.claim_proofs)}):")
    for cp in report.claim_proofs:
        lines.append(f"  [{cp.claim_index}] ({cp.status}, tier={cp.tier}) {cp.text}")
        for tp in cp.tokens:
            if tp.matches:
                best = tp.matches[0]
                lines.append(
                    f"      token {tp.raw!r} -> {best.witness.receipt_id[:8]}:{best.witness.json_path}"
                    f"={best.witness.raw_value} [{best.match_kind}]"
                    + (f" WARN={','.join(tp.warnings)}" if tp.warnings else "")
                )
            else:
                lines.append(f"      token {tp.raw!r} -> NO WITNESS ({','.join(tp.warnings)})")
        if cp.missing_ids:
            lines.append(f"      missing_receipts={cp.missing_ids}")
    return "\n".join(lines)
