"""Regression tests for multi-value segment filters in the plan validator."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from gridcase.planner.context import PlanContext
from gridcase.planner.llm import FakeLLM
from gridcase.planner.llm_schema import (
    CoverageIn,
    Filter,
    KpiIn,
    LLMPlan,
    LLMToolStep,
    Window,
    to_plan,
)
from gridcase.planner.planner import make_plan
from gridcase.planner.schema import InvestigationPlan, ToolStep
from gridcase.planner.validate import validate_plan

AS_OF = datetime(2026, 10, 5, 14)
W = (datetime(2026, 10, 5, 8), AS_OF)


def _plan_with_filters(filters: Mapping[str, object]) -> InvestigationPlan:
    return InvestigationPlan(
        case_id="c1",
        as_of=AS_OF,
        hypotheses=["D0_DATA_PROBLEM", "D1_ONE_MARKET"],
        steps=[
            ToolStep(
                step_id="s1",
                tool="data.coverage",
                inputs={"window": [W[0], W[1]]},
                hypothesis_ids=["D0_DATA_PROBLEM"],
            ),
            ToolStep(
                step_id="s2",
                tool="by.market",
                inputs={
                    "kpi": "volume_usd",
                    "filters": dict(filters),
                    "window": [W[0], W[1]],
                    "baseline_days": 7,
                },
                hypothesis_ids=["D1_ONE_MARKET"],
                depends_on=["s1"],
            ),
        ],
    )


def test_llm_plan_with_multi_value_filter_passes_validation() -> None:
    llm_plan = LLMPlan(
        hypotheses=["D0_DATA_PROBLEM", "D1_ONE_MARKET"],
        steps=[
            LLMToolStep(
                step_id="s1",
                tool="data.coverage",
                inputs=CoverageIn(window=Window(start=W[0], end=W[1])),
                hypothesis_ids=["D0_DATA_PROBLEM"],
            ),
            LLMToolStep(
                step_id="s2",
                tool="by.market",
                inputs=KpiIn(
                    kpi="volume_usd",
                    filters=[
                        Filter(dimension="category", value="Sports"),
                        Filter(dimension="category", value="Crypto"),
                    ],
                    window=Window(start=W[0], end=W[1]),
                ),
                hypothesis_ids=["D1_ONE_MARKET"],
                depends_on=["s1"],
            ),
        ],
    )
    plan = to_plan(llm_plan, "c1", AS_OF)
    assert plan.steps[1].inputs["filters"] == {"category": ["Sports", "Crypto"]}
    assert validate_plan(plan) == []


def test_single_element_list_and_unbounded_dimension_lists_pass_validation() -> None:
    assert validate_plan(_plan_with_filters({"category": ["Sports"]})) == []
    assert validate_plan(_plan_with_filters({"market": ["Match A", "Match B"]})) == []


def test_multi_value_filter_with_unknown_segment_reports_only_the_bad_value() -> None:
    errors = [
        e
        for e in validate_plan(_plan_with_filters({"category": ["Sports", "Chess"]}))
        if e.code == "E_UNKNOWN_SEGMENT"
    ]
    assert len(errors) == 1
    assert "Chess" in errors[0].message and "Sports" not in errors[0].message


def test_empty_segment_filter_list_is_rejected_for_bounded_and_unbounded_dimensions() -> None:
    for dim in ("category", "market"):
        errors = [
            e
            for e in validate_plan(_plan_with_filters({dim: []}))
            if e.code == "E_UNKNOWN_SEGMENT"
        ]
        assert len(errors) == 1
        assert "empty" in errors[0].message


def test_make_plan_accepts_multi_value_filter_plan_on_first_attempt() -> None:
    ctx = PlanContext(
        case_id="c1",
        kpi="volume_usd",
        filters={"category": ["Sports", "Crypto"]},
        as_of=AS_OF,
        window=W,
        baseline_days=7,
        record_days=30,
        applicable=["D0_DATA_PROBLEM", "D1_ONE_MARKET"],
        priors={"D0_DATA_PROBLEM": 0.1, "D1_ONE_MARKET": 0.4},
    )
    plan, attempts, _ = make_plan(FakeLLM(plans=[_plan_with_filters(ctx.filters)]), ctx)
    assert attempts == 1 and plan.source == "llm"
    assert plan.steps[1].inputs["filters"] == {"category": ["Sports", "Crypto"]}
