"""Answer one question: let the asker read the context and run up to MAX_CHECKS read-only
checks at the case's as_of, then verify every sentence against the evidence."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

import duckdb
from pydantic import ValidationError

from gridcase.ask.schema import Answer
from gridcase.explain.schema import Claim, Conclusion
from gridcase.explain.verifier import verify
from gridcase.ledger.schema import Receipt
from gridcase.memory.cases import CaseRecord
from gridcase.planner.llm import LLMUsage
from gridcase.planner.llm_schema import LLM_INPUTS, tool_inputs
from gridcase.tools.base import ToolError, run_tool

MAX_CHECKS = 3

RunCheck = Callable[[str, dict[str, Any]], Receipt]


class Asker(Protocol):
    calls: int

    def ask(
        self, question: str, context: dict[str, Any], run_check: RunCheck, checks_enabled: bool
    ) -> tuple[Answer | None, LLMUsage]: ...


@dataclass
class AskResult:
    sentences: list[Claim]
    refused: bool
    new_receipts: list[Receipt] = field(default_factory=list)
    dropped: int = 0
    usage: LLMUsage = field(default_factory=LLMUsage)


@dataclass
class AskTimings:
    model_ms: float = 0.0
    checks_ms: float = 0.0
    verify_ms: float = 0.0


def case_checker(conn: duckdb.DuckDBPyConnection, case: CaseRecord) -> RunCheck:
    """Run a check exactly as the investigation could have: at the case's as_of, read-only
    (no case id, so nothing is written to the ledger)."""
    return checker_at(conn, case.as_of)


def checker_at(conn: duckdb.DuckDBPyConnection, as_of: datetime) -> RunCheck:
    """Read-only checks on the data as known at `as_of` (now, on the Now page)."""

    def run(tool: str, raw: dict[str, Any]) -> Receipt:
        if tool not in LLM_INPUTS:
            raise ToolError(f"unknown check {tool}")
        try:
            inputs = tool_inputs(tool, raw)
        except ValidationError as e:
            raise ToolError(f"invalid inputs for {tool}: {e.errors()[0]['msg']}") from e
        return run_tool(conn, tool, inputs, as_of)

    return run


def resolve_citations(sentences: list[Claim], pool: dict[str, Receipt]) -> list[Claim]:
    """Map short evidence codes (unique prefixes) to full receipt ids; unknown codes are left
    as they are, so the verifier drops the sentence as citing unknown evidence."""
    out = []
    for c in sentences:
        ids = []
        for cid in c.receipt_ids:
            matches = [cid] if cid in pool else [rid for rid in pool if rid.startswith(cid)]
            ids.append(matches[0] if len(matches) == 1 else cid)
        out.append(c.model_copy(update={"receipt_ids": ids}))
    return out


def answer_question(
    asker: Asker,
    question: str,
    *,
    context: dict[str, Any],
    receipts: dict[str, Receipt],
    run_check: RunCheck | None,
    max_checks: int = MAX_CHECKS,
    timings: AskTimings | None = None,
) -> AskResult:
    new: list[Receipt] = []
    timings = timings if timings is not None else AskTimings()

    def limited(tool: str, raw: dict[str, Any]) -> Receipt:
        if run_check is None:
            raise ToolError("checks are not available on this page")
        if len(new) >= max_checks:
            raise ToolError(f"at most {max_checks} checks per question")
        start = time.perf_counter()
        try:
            rec = run_check(tool, raw)
        finally:
            timings.checks_ms += (time.perf_counter() - start) * 1000
        new.append(rec)
        return rec

    start = time.perf_counter()
    checks_before = timings.checks_ms
    try:
        answer, usage = asker.ask(question, context, limited, run_check is not None)
    finally:
        timings.model_ms += (time.perf_counter() - start) * 1000 - (
            timings.checks_ms - checks_before
        )
    if answer is None:
        note = Claim(text="Sorry, I couldn't put together an answer just now.", tier="inferred")
        return AskResult([note], False, new, 0, usage)
    start = time.perf_counter()
    try:
        pool = {**receipts, **{r.receipt_id: r for r in new}}
        sentences = resolve_citations(answer.sentences, pool)
        checked, dropped = verify(
            Conclusion(case_id="ask", top_hypothesis=None, ranked=[], claims=sentences),
            pool,
            drop_uncited_numbers=True,
        )
    finally:
        timings.verify_ms += (time.perf_counter() - start) * 1000
    return AskResult(checked.claims, answer.refused, new, len(dropped), usage)
