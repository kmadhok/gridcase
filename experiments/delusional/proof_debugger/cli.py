"""CLI for GridCase Proof Debugger (10000x): trace, ablate, hour-collapse, synthesize, minimize, export-suite, demo."""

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
from .fixtures import make_bloated_24h_fragile_case
from .synthesizer import (
    SUPPORTED_POLICY_DIFFS,
    DistinguishingWitness,
    export_regression_suite,
    format_witness,
    synthesize_boundary_pair,
    synthesize_hour_collapse_regression,
    synthesize_policy_diff,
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
        description="GridCase Proof Debugger (10000x): proof graphs, counterfactual collapse, and autonomous regression synthesis.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_trace = sub.add_parser("trace", help="Trace claims and driver verdicts.")
    p_trace.add_argument("input", type=Path)
    p_trace.add_argument("--answer", type=Path, default=None)
    p_trace.add_argument("--drop-uncited-numbers", action="store_true")
    p_trace.add_argument("--strict", action="store_true")
    p_trace.add_argument("--json", action="store_true", dest="as_json")

    p_ablate = sub.add_parser("ablate", help="Run receipt removal ablation.")
    p_ablate.add_argument("input", type=Path)
    p_ablate.add_argument("--max-subset", type=int, default=2)
    p_ablate.add_argument("--fail-if-fragile", type=float, default=None)
    p_ablate.add_argument("--json", action="store_true", dest="as_json")

    p_hour = sub.add_parser("hour-collapse", help="Simulate removing each hour.")
    p_hour.add_argument("input", type=Path)
    p_hour.add_argument("--fail-on-verdict-flip", action="store_true")
    p_hour.add_argument("--json", action="store_true", dest="as_json")

    p_synth = sub.add_parser("synthesize", help="Synthesize tiny distinguishing regression cases.")
    p_synth.add_argument("--boundary", nargs=2, metavar=("DRIVER_A", "DRIVER_B"), help="Synthesize boundary twin pair.")
    p_synth.add_argument("--policy-diff", nargs=2, metavar=("POLICY_A", "POLICY_B"), help="Synthesize policy diff witness.")
    p_synth.add_argument("--epsilon", type=float, default=0.02)
    p_synth.add_argument("--out", type=Path, default=None, help="Optional JSON path to write witness.")
    p_synth.add_argument("--json", action="store_true", dest="as_json")

    p_min = sub.add_parser("minimize", help="Delta-debug a multi-hour case into a 1-minimal collapse witness.")
    p_min.add_argument("input", type=Path)
    p_min.add_argument("--out", type=Path, default=None, help="Optional JSON path to write minimized CaseBundle.")
    p_min.add_argument("--json", action="store_true", dest="as_json")

    p_exp = sub.add_parser("export-suite", help="Compile all distinguishing witnesses into a runnable Python unittest file.")
    p_exp.add_argument("--out", type=Path, required=True, help="Output .py path.")
    p_exp.add_argument("--input-hourly", type=Path, default=None, help="Optional user hourly case JSON to minimize & include.")

    p_demo = sub.add_parser("demo", help="Run 10000x autonomous synthesis & ddmin minimization demo.")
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
        return 1 if ((args.strict and not rep.strict_pass) or not rep.legacy_pass) else 0

    if args.cmd == "ablate":
        try:
            bundle = _load_bundle(args.input)
            rep = ablate_receipts(bundle, max_subset_size=args.max_subset)
        except Exception as exc:
            print(f"error during ablation: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(rep.to_dict(), indent=2) if args.as_json else format_ablation_report(rep))
        return 1 if (args.fail_if_fragile is not None and rep.fragility_score > args.fail_if_fragile) else 0

    if args.cmd == "hour-collapse":
        try:
            bundle = _load_bundle(args.input)
            rep = analyze_hour_collapse(bundle)
        except Exception as exc:
            print(f"error during hour-collapse: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(rep.to_dict(), indent=2) if args.as_json else format_hour_collapse_report(rep))
        return 1 if (args.fail_on_verdict_flip and rep.verdict_flip_hours) else 0

    if args.cmd == "synthesize":
        try:
            if args.boundary:
                w = synthesize_boundary_pair(args.boundary[0], args.boundary[1], epsilon=args.epsilon)
            elif args.policy_diff:
                w = synthesize_policy_diff(args.policy_diff[0], args.policy_diff[1])
            else:
                print("error: provide --boundary A B or --policy-diff A B", file=sys.stderr)
                return 2
        except Exception as exc:
            print(f"error during synthesis: {exc}", file=sys.stderr)
            return 2
        if args.out is not None:
            args.out.write_text(json.dumps(w.to_dict(), indent=2), encoding="utf-8")
        print(json.dumps(w.to_dict(), indent=2) if args.as_json else format_witness(w))
        return 0

    if args.cmd == "minimize":
        try:
            bundle = _load_bundle(args.input)
            w, res = synthesize_hour_collapse_regression(bundle)
        except Exception as exc:
            print(f"error during minimization: {exc}", file=sys.stderr)
            return 2
        if args.out is not None:
            args.out.write_text(json.dumps(res.minimized.to_dict(), indent=2), encoding="utf-8")
        print(json.dumps(w.to_dict(), indent=2) if args.as_json else format_witness(w))
        return 0

    if args.cmd == "export-suite":
        try:
            witnesses: list[DistinguishingWitness] = [
                synthesize_boundary_pair("D1_ONE_MARKET", "D6_BROAD_BASED"),
                synthesize_boundary_pair("D1_ONE_MARKET", "D2_ONE_CATEGORY"),
                synthesize_boundary_pair("D0_DATA_PROBLEM", "D1_ONE_MARKET"),
                synthesize_boundary_pair("D4_WHALES", "D6_BROAD_BASED"),
                *[synthesize_policy_diff(a, b) for a, b in SUPPORTED_POLICY_DIFFS],
            ]
            hourly_src = _load_bundle(args.input_hourly) if args.input_hourly else make_bloated_24h_fragile_case()
            w_hour, _ = synthesize_hour_collapse_regression(hourly_src)
            witnesses.append(w_hour)
            out_path = export_regression_suite(witnesses, args.out)
            print(f"Exported {len(witnesses)} minimal distinguishing witnesses to {out_path}")
        except Exception as exc:
            print(f"error exporting suite: {exc}", file=sys.stderr)
            return 2
        return 0

    if args.cmd == "demo":
        witnesses = [
            synthesize_boundary_pair("D1_ONE_MARKET", "D6_BROAD_BASED"),
            synthesize_boundary_pair("D1_ONE_MARKET", "D2_ONE_CATEGORY"),
            synthesize_boundary_pair("D0_DATA_PROBLEM", "D1_ONE_MARKET"),
            *[synthesize_policy_diff(a, b) for a, b in SUPPORTED_POLICY_DIFFS],
        ]
        w_hour, _ = synthesize_hour_collapse_regression(make_bloated_24h_fragile_case())
        witnesses.append(w_hour)
        if args.as_json:
            print(json.dumps([w.to_dict() for w in witnesses], indent=2))
        else:
            print(f"=== 10000x AUTONOMOUS DISTINGUISHING REGRESSION SYNTHESIS ({len(witnesses)} witnesses) ===")
            for w in witnesses:
                print(format_witness(w))
                print()
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
