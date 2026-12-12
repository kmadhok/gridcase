"""CLI for GridCase Proof Debugger (1000x tier): trace, ablate, hour-collapse, demo."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import CaseBundle, Claim, Conclusion
from .counterfactual import (
    ablate_receipts,
    analyze_hour_collapse,
    format_ablation_report,
    format_hour_collapse_report,
)
from .fixtures import (
    make_clean_sports_case,
    make_fragile_hourly_case,
    make_resilient_hourly_case,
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
        description="GridCase Proof Debugger (1000x): proof graphs + counterfactual collapse.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_trace = sub.add_parser("trace", help="Trace claims and driver verdicts in a case/answer JSON.")
    p_trace.add_argument("input", type=Path)
    p_trace.add_argument("--answer", type=Path, default=None)
    p_trace.add_argument("--drop-uncited-numbers", action="store_true")
    p_trace.add_argument("--strict", action="store_true")
    p_trace.add_argument("--json", action="store_true", dest="as_json")

    p_ablate = sub.add_parser("ablate", help="Run receipt removal ablation and minimum witness analysis.")
    p_ablate.add_argument("input", type=Path)
    p_ablate.add_argument("--max-subset", type=int, default=2)
    p_ablate.add_argument("--fail-if-fragile", type=float, default=None, help="Exit 1 if fragility > threshold.")
    p_ablate.add_argument("--json", action="store_true", dest="as_json")

    p_hour = sub.add_parser("hour-collapse", help="Simulate removing each hour (trades + collector outage).")
    p_hour.add_argument("input", type=Path)
    p_hour.add_argument("--fail-on-verdict-flip", action="store_true", help="Exit 1 if any single hour flips top_hypothesis.")
    p_hour.add_argument("--json", action="store_true", dest="as_json")

    p_demo = sub.add_parser("demo", help="Run 1000x counterfactual collapse demonstration.")
    p_demo.add_argument("--json", action="store_true", dest="as_json")

    args = parser.parse_args(argv)

    if args.cmd == "trace":
        try:
            bundle = _load_bundle(args.input, args.answer)
        except Exception as exc:
            print(f"error loading input: {exc}", file=sys.stderr)
            return 2
        rep = trace_case(bundle, drop_uncited_numbers=args.drop_uncited_numbers)
        print(json.dumps(rep.to_dict(), indent=2) if args.as_json else format_proof_report(rep))
        if (args.strict and not rep.strict_pass) or not rep.legacy_pass:
            return 1
        return 0

    if args.cmd == "ablate":
        try:
            bundle = _load_bundle(args.input)
            rep = ablate_receipts(bundle, max_subset_size=args.max_subset)
        except Exception as exc:
            print(f"error during ablation: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(rep.to_dict(), indent=2) if args.as_json else format_ablation_report(rep))
        if args.fail_if_fragile is not None and rep.fragility_score > args.fail_if_fragile:
            return 1
        return 0

    if args.cmd == "hour-collapse":
        try:
            bundle = _load_bundle(args.input)
            rep = analyze_hour_collapse(bundle)
        except Exception as exc:
            print(f"error during hour-collapse: {exc}", file=sys.stderr)
            return 2
        print(
            json.dumps(rep.to_dict(), indent=2)
            if args.as_json
            else format_hour_collapse_report(rep)
        )
        if args.fail_on_verdict_flip and rep.verdict_flip_hours:
            return 1
        return 0

    if args.cmd == "demo":
        fragile = make_fragile_hourly_case()
        resilient = make_resilient_hourly_case()
        clean = make_clean_sports_case()
        ab_clean = ablate_receipts(clean)
        hc_frag = analyze_hour_collapse(fragile)
        hc_res = analyze_hour_collapse(resilient)
        if args.as_json:
            print(
                json.dumps(
                    {
                        "ablation_clean": ab_clean.to_dict(),
                        "hour_collapse_fragile": hc_frag.to_dict(),
                        "hour_collapse_resilient": hc_res.to_dict(),
                    },
                    indent=2,
                )
            )
        else:
            print(format_ablation_report(ab_clean))
            print()
            print(format_hour_collapse_report(hc_frag))
            print()
            print(format_hour_collapse_report(hc_res))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
