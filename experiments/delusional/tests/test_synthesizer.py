"""Unit tests for 10000x Autonomous Regression Synthesizer, ddmin Minimizer, & Suite Compiler."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from proof_debugger.cli import main as cli_main
from proof_debugger.core import validate_plan
from proof_debugger.counterfactual import analyze_hour_collapse
from proof_debugger.fixtures import make_bloated_24h_fragile_case, make_resilient_hourly_case
from proof_debugger.synthesizer import (
    SUPPORTED_POLICY_DIFFS,
    export_regression_suite,
    synthesize_boundary_pair,
    synthesize_hour_collapse_regression,
    synthesize_policy_diff,
)
from proof_debugger.trace import trace_case


class SynthesizerAndMinimizerTests(unittest.TestCase):
    def test_boundary_pairs_across_governed_drivers_are_tiny_d0_first_and_strict_clean(self) -> None:
        pairs = [
            ("D1_ONE_MARKET", "D6_BROAD_BASED"),
            ("D1_ONE_MARKET", "D2_ONE_CATEGORY"),
            ("D0_DATA_PROBLEM", "D1_ONE_MARKET"),
            ("D4_WHALES", "D6_BROAD_BASED"),
            ("D3_NEW_TRADERS", "D5_LONGSHOTS"),
        ]
        for a, b in pairs:
            w = synthesize_boundary_pair(a, b)
            self.assertEqual(w.outcome_a, a)
            self.assertEqual(w.outcome_b, b)
            for c in w.cases:
                assert c.plan is not None
                self.assertEqual(c.plan.hypotheses[0], "D0_DATA_PROBLEM")
                self.assertEqual(validate_plan(c.plan), [])
                self.assertLessEqual(len(c.receipts), 3)
                self.assertTrue(trace_case(c).strict_pass)

    def test_all_policy_diff_witnesses_distinguish_policies_with_d0_first(self) -> None:
        for pa, pb in SUPPORTED_POLICY_DIFFS:
            w = synthesize_policy_diff(pa, pb)
            self.assertNotEqual(w.outcome_a, w.outcome_b)
            c = w.cases[0]
            assert c.plan is not None
            self.assertEqual(c.plan.hypotheses[0], "D0_DATA_PROBLEM")
            self.assertEqual(validate_plan(c.plan), [])
            self.assertTrue(all(r.hash_valid() for r in c.receipts))

    def test_ddmin_shrinks_24h_10market_case_to_1minimal_2h_witness(self) -> None:
        bloated = make_bloated_24h_fragile_case()
        self.assertEqual(len(bloated.hourly_slices), 24)
        self.assertEqual(len(bloated.receipts), 5)

        w, res = synthesize_hour_collapse_regression(bloated)
        st = res.stats
        # Must shrink dramatically across hours, segments, hypotheses, receipts, and bytes!
        self.assertEqual(st.hours_before, 24)
        self.assertEqual(st.hours_after, 2)
        self.assertLess(st.segments_after, st.segments_before)
        self.assertLessEqual(st.receipts_after, 3)
        self.assertLess(st.compression_ratio, 0.30)
        self.assertTrue(st.one_minimal_hours)
        self.assertTrue(st.one_minimal_hypotheses)

        # Minimized case preserves D0-first, SHA-256 hashes, strict trace, and D1 -> D6 hour flip!
        mc = res.minimized
        assert mc.plan is not None
        self.assertEqual(mc.plan.hypotheses[0], "D0_DATA_PROBLEM")
        self.assertEqual(validate_plan(mc.plan), [])
        self.assertTrue(trace_case(mc).strict_pass)
        hc = analyze_hour_collapse(mc)
        self.assertEqual(hc.baseline_top_hypothesis, "D1_ONE_MARKET")
        self.assertTrue(any(o.new_top_hypothesis == "D6_BROAD_BASED" for o in hc.drop_trade_outcomes))
        self.assertEqual(w.outcome_a, "D1_ONE_MARKET")
        self.assertEqual(w.outcome_b, "D6_BROAD_BASED")

    def test_exported_regression_suite_runs_and_passes_under_unittest(self) -> None:
        witnesses = [
            synthesize_boundary_pair("D1_ONE_MARKET", "D6_BROAD_BASED"),
            synthesize_boundary_pair("D1_ONE_MARKET", "D2_ONE_CATEGORY"),
            *[synthesize_policy_diff(a, b) for a, b in SUPPORTED_POLICY_DIFFS],
        ]
        w_hour, _ = synthesize_hour_collapse_regression(make_bloated_24h_fragile_case())
        witnesses.append(w_hour)

        with tempfile.TemporaryDirectory() as td:
            out_py = Path(td) / "test_generated_regressions.py"
            export_regression_suite(witnesses, out_py)
            self.assertTrue(out_py.exists())
            import os

            env = dict(os.environ, PYTHONPATH=str(Path.cwd()))
            proc = subprocess.run(
                [sys.executable, str(out_py), "-v"],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=f"Generated suite failed:\n{proc.stdout}\n{proc.stderr}")

    def test_failure_cases_invalid_driver_same_driver_unsupported_policy_and_resilient_minimize(self) -> None:
        with self.assertRaises(ValueError):
            synthesize_boundary_pair("D9_INVENTED_DRIVER", "D1_ONE_MARKET")
        with self.assertRaises(ValueError):
            synthesize_boundary_pair("D1_ONE_MARKET", "D1_ONE_MARKET")
        with self.assertRaises(ValueError):
            synthesize_policy_diff("unknown_a", "unknown_b")
        with self.assertRaises(ValueError):
            synthesize_hour_collapse_regression(make_resilient_hourly_case())

    def test_cli_minimize_and_export_suite_on_user_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            in_json = Path(td) / "bloated.json"
            out_min = Path(td) / "minimized.json"
            out_py = Path(td) / "suite.py"
            in_json.write_text(json.dumps(make_bloated_24h_fragile_case().to_dict()), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli_main(["minimize", str(in_json), "--out", str(out_min)]), 0)
                self.assertEqual(
                    cli_main(["export-suite", "--input-hourly", str(in_json), "--out", str(out_py)]), 0
                )
            self.assertTrue(out_min.exists())
            self.assertTrue(out_py.exists())
            # Failure case: unknown driver exits nonzero
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertNotEqual(cli_main(["synthesize", "--boundary", "D9_NOPE", "D1_ONE_MARKET"]), 0)


if __name__ == "__main__":
    unittest.main()
