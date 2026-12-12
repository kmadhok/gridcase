"""Unit tests for 1000x Counterfactual Collapse & Ablation Engine."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from proof_debugger.cli import main as cli_main
from proof_debugger.core import CaseBundle, Conclusion
from proof_debugger.counterfactual import ablate_receipts, analyze_hour_collapse
from proof_debugger.fixtures import (
    make_clean_sports_case,
    make_d0_violation_case,
    make_fragile_hourly_case,
    make_resilient_hourly_case,
)
from proof_debugger.trace import trace_case


class CounterfactualTests(unittest.TestCase):
    def test_receipt_ablation_identifies_keystones_d0_compromise_and_verdict_flip(self) -> None:
        case = make_clean_sports_case()
        rep = ablate_receipts(case)
        self.assertEqual(rep.baseline_top_hypothesis, "D1_ONE_MARKET")
        by_tool = {o.removed_tools[0]: o for o in rep.single_ablations}

        # Dropping data.coverage opens D0_DATA_PROBLEM (compromises mandatory data clearance)
        self.assertTrue(by_tool["data.coverage"].d0_compromised)
        self.assertEqual(by_tool["data.coverage"].d0_status_after, "open")
        self.assertEqual(by_tool["data.coverage"].role, "keystone")

        # Dropping by.market flips top_hypothesis from D1_ONE_MARKET to D2_ONE_CATEGORY!
        self.assertTrue(by_tool["by.market"].verdict_flipped)
        self.assertEqual(by_tool["by.market"].new_top_hypothesis, "D2_ONE_CATEGORY")
        self.assertEqual(len(by_tool["by.market"].claims_collapsed), 1)

        # Analytic stability boundary for D1_ONE_MARKET: top_share=0.62 < 0.5 -> delta = -0.12
        d1_b = next(b for b in rep.analytic_boundaries if b.hypothesis_id == "D1_ONE_MARKET")
        self.assertAlmostEqual(d1_b.delta_to_flip or 0.0, -0.12, places=4)

    def test_minimum_witness_set_drops_redundant_receipts(self) -> None:
        base = make_clean_sports_case()
        assert base.conclusion is not None
        # Keep only the kpi.compare and by.market claims so by.category and by.size are uncited
        trimmed = CaseBundle(
            case_id="syn-redundant-test",
            entity=base.entity,
            metric=base.metric,
            as_of=base.as_of,
            plan=base.plan,
            conclusion=Conclusion(
                case_id="syn-redundant-test",
                top_hypothesis=base.conclusion.top_hypothesis,
                ranked=base.conclusion.ranked,
                claims=base.conclusion.claims[:2],
            ),
            receipts=base.receipts,
            step_receipt_ids=base.step_receipt_ids,
        )
        rep = ablate_receipts(trimmed)
        # Minimum witness set needs only data.coverage (D0), kpi.compare (claim 0), by.market (D1 + claim 1) = 3 of 5
        self.assertEqual(len(rep.minimum_witness_receipt_ids), 3)
        by_id = trimmed.receipt_map()
        witness_tools = {by_id[rid].tool for rid in rep.minimum_witness_receipt_ids}
        self.assertEqual(witness_tools, {"data.coverage", "kpi.compare", "by.market"})

    def test_fragile_hourly_case_flips_on_single_peak_hour_and_outage_triggers_d0(self) -> None:
        case = make_fragile_hourly_case()
        tr = trace_case(case)
        self.assertTrue(tr.strict_pass)
        self.assertEqual(tr.derived_top_hypothesis, "D1_ONE_MARKET")

        hc = analyze_hour_collapse(case)
        self.assertEqual(hc.hours_analyzed, 6)
        # Exactly one hour (12:00 UTC) flips top_hypothesis D1_ONE_MARKET -> D6_BROAD_BASED
        self.assertEqual(hc.verdict_flip_hours, ["2026-10-10T12:00:00"])
        peak_drop = next(o for o in hc.drop_trade_outcomes if o.hour == "2026-10-10T12:00:00")
        self.assertEqual(peak_drop.new_top_hypothesis, "D6_BROAD_BASED")
        self.assertLess(peak_drop.new_top_market_share or 1.0, 0.5)
        self.assertGreaterEqual(len(peak_drop.claims_collapsed), 1)

        # Injecting a 60m collector outage in ANY hour MUST preempt to D0_DATA_PROBLEM (D0-first rule!)
        self.assertEqual(len(hc.d0_preempt_hours), 6)

    def test_resilient_hourly_case_has_zero_trade_removal_verdict_flips(self) -> None:
        case = make_resilient_hourly_case()
        hc = analyze_hour_collapse(case)
        self.assertEqual(hc.baseline_top_hypothesis, "D1_ONE_MARKET")
        self.assertEqual(hc.verdict_flip_hours, [])
        # Still preempts to D0_DATA_PROBLEM on a collector outage
        self.assertEqual(len(hc.d0_preempt_hours), 6)

    def test_refuses_d0_violation_and_missing_hourly_slices(self) -> None:
        with self.assertRaises(ValueError):
            ablate_receipts(make_d0_violation_case())
        with self.assertRaises(ValueError):
            analyze_hour_collapse(make_clean_sports_case())  # no hourly_slices

    def test_cli_fail_on_verdict_flip_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p_frag = Path(td) / "fragile.json"
            p_res = Path(td) / "resilient.json"
            p_frag.write_text(json.dumps(make_fragile_hourly_case().to_dict()), encoding="utf-8")
            p_res.write_text(json.dumps(make_resilient_hourly_case().to_dict()), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli_main(["hour-collapse", str(p_frag), "--fail-on-verdict-flip"]), 1)
                self.assertEqual(cli_main(["hour-collapse", str(p_res), "--fail-on-verdict-flip"]), 0)
                self.assertEqual(cli_main(["ablate", str(p_frag), "--json"]), 0)


if __name__ == "__main__":
    unittest.main()
