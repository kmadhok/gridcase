"""CLI for GridCase Proof Debugger (100x tier)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .core import CaseBundle, Claim, Conclusion
from .fixtures import (
    make_ask_answer_fixture,
    make_clean_sports_case,
    make_d0_violation_case,
    make_tampered_receipt_case,
    make_verifier_blindspot_case,
)
from .trace import format_proof_report, trace_case


def _load_bundle(path: Path, answer_path: Path | None = None) -> CaseBundle:
    raw = json.loads(path.read_text(encoding="utf-8"))
    bundle = CaseBundle.from_dict(raw)
    if answer_path is not None:
        ans = json.loads(answer_path.read_text(encoding="utf-8"))
        sents = ans.get("sentences", ans.get("claims", []))
        claims = [Claim.from_dict(c) for c in sents]
        conc = Conclusion(
            case_id=bundle.case_id,
            top_hypothesis=bundle.conclusion.top_hypothesis if bundle.conclusion else None,
            ranked=bundle.conclusion.ranked if bundle.conclusion else [],
            claims=claims,
            caveats=[],
        )
        bundle = CaseBundle(
            case_id=bundle.case_id,
            entity=bundle.entity,
            metric=bundle.metric,
            as_of=bundle.as_of,
            plan=bundle.plan,
            conclusion=conc,
            receipts=bundle.receipts,
            step_receipt_ids=bundle.step_receipt_ids,
            hourly_slices=bundle.hourly_slices,
            meta=bundle.meta,
        )
    return bundle


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="proof_debugger",
        description="GridCase Proof Debugger (100x): claim-to-receipt proof graphs & integrity checks.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_trace = sub.add_parser("trace", help="Trace claims and driver verdicts in a case/answer JSON.")
    p_trace.add_argument("input", type=Path, help="Path to CaseBundle or ask_answers JSON file.")
    p_trace.add_argument("--answer", type=Path, default=None, help="Optional separate Answer JSON.")
    p_trace.add_argument("--drop-uncited-numbers", action="store_true")
    p_trace.add_argument("--strict", action="store_true", help="Exit nonzero if strict checks fail.")
    p_trace.add_argument("--json", action="store_true", dest="as_json")

    p_demo = sub.add_parser("demo", help="Run built-in synthetic proof-debugging demonstration.")
    p_demo.add_argument("--json", action="store_true", dest="as_json")

    args = parser.parse_args(argv)

    if args.cmd == "trace":
        try:
            bundle = _load_bundle(args.input, args.answer)
        except Exception as exc:
            print(f"error loading input: {exc}", file=sys.stderr)
            return 2
        report = trace_case(bundle, drop_uncited_numbers=args.drop_uncited_numbers)
        if args.as_json:
            print(json.dumps(report.to_dict(), indent=2))
        else:
            print(format_proof_report(report))
        if args.strict and not report.strict_pass:
            return 1
        if not report.legacy_pass:
            return 1
        return 0

    if args.cmd == "demo":
        demos: list[tuple[str, CaseBundle]] = [
            ("clean_sports", make_clean_sports_case()),
            ("verifier_blindspot", make_verifier_blindspot_case()),
            ("tampered_receipt", make_tampered_receipt_case()),
            ("d0_violation", make_d0_violation_case()),
            ("ask_answer_prefix", CaseBundle.from_dict(make_ask_answer_fixture())),
        ]
        results: dict[str, Any] = {}
        for name, bundle in demos:
            rep = trace_case(bundle)
            results[name] = rep.to_dict()
            if not args.as_json:
                print(format_proof_report(rep))
                print()
        if args.as_json:
            print(json.dumps(results, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
