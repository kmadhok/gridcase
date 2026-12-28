import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { CaseView } from "../views/CaseView";
import { CASE } from "./fixtures";

describe("CaseView", () => {
  it("shows the drivers, the answer by tier, and expands a sentence to its evidence and query", async () => {
    render(<CaseView id={CASE.case_id} initial={CASE} />);
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Why did trading volume move?");
    expect(screen.getByTestId("hypothesis-tree")).toHaveTextContent("One market");
    expect(screen.getAllByText("measured").length).toBeGreaterThan(0);
    expect(screen.queryByTestId("receipt-sql")).not.toBeInTheDocument();
    await userEvent.click(screen.getByTestId("claim-0"));
    expect(screen.getByTestId("receipt")).toHaveTextContent("Which market drove it?");
    await userEvent.click(screen.getByTestId("toggle-sql"));
    expect(screen.getByTestId("receipt-sql")).toHaveTextContent("WITH win AS");
  });

  it("says a retracted case was retracted and why, and nothing for a case that stands", () => {
    const retracted = { at: "2026-10-23T09:00:00", reason: "Data outage: filled later.", span: null };
    const { unmount } = render(<CaseView id={CASE.case_id} initial={{ ...CASE, retracted }} />);
    expect(screen.getByTestId("retracted")).toHaveTextContent("Retracted: Data outage: filled later.");
    unmount();
    render(<CaseView id={CASE.case_id} initial={CASE} />);
    expect(screen.queryByTestId("retracted")).not.toBeInTheDocument();
  });

  it("marks uncited sentences as interpretation with no evidence", async () => {
    render(<CaseView id={CASE.case_id} initial={CASE} />);
    await userEvent.click(screen.getByTestId("claim-1"));
    expect(screen.getByText(/nothing in the data backs this sentence/)).toBeInTheDocument();
  });

  it("says why an automatic case was opened, with its evidence", async () => {
    const trigger = {
      receipt_id: "t1", tool: "kpi.alarm", inputs: {}, as_of: "2026-10-05T14:20:00", data_version: null,
      output: { status: "alarm", direction: "up", run_hours: 2, value: 2400000, expected: 780000, ratio: 3.1, k_sigma: 3, kpi: "volume_usd", filters: { category: "Sports" } },
      effect_size: 22, runtime_ms: 1, sql: [{ sql: "SELECT 1", rows_hash: "x" }],
    };
    render(<CaseView id={CASE.case_id} initial={{ ...CASE, receipts: [...CASE.receipts, trigger] }} />);
    const note = screen.getByTestId("trigger");
    expect(note).toHaveTextContent("Opened automatically.");
    expect(note).toHaveTextContent("3.1 times its usual level");
    await userEvent.click(within(note).getByRole("button", { name: /show evidence/i }));
    expect(within(note).getByTestId("receipt")).toHaveTextContent("Why was this investigation opened?");
  });

  it("writes a drop as a share of usual, and a drop to nothing as the two values", () => {
    const alarm = (value: number, ratio: number) => ({
      receipt_id: `t-${ratio}`, tool: "kpi.alarm", inputs: {}, as_of: "2026-10-05T14:20:00", data_version: null,
      output: { status: "alarm", direction: "down", run_hours: 2, value, expected: 52, ratio, k_sigma: 3, kpi: "odds_flips", filters: {} },
      effect_size: -6, runtime_ms: 1, sql: [{ sql: "SELECT 1", rows_hash: "x" }],
    });
    const { unmount } = render(<CaseView id={CASE.case_id} initial={{ ...CASE, receipts: [...CASE.receipts, alarm(21, 0.4)] }} />);
    expect(screen.getByTestId("trigger")).toHaveTextContent("40% of its usual level");
    unmount();
    render(<CaseView id={CASE.case_id} initial={{ ...CASE, receipts: [...CASE.receipts, alarm(0, 0)] }} />);
    expect(screen.getByTestId("trigger")).toHaveTextContent("was 0 against a usual level of about 52");
    expect(screen.getByTestId("trigger")).not.toHaveTextContent("times its usual");
  });

  describe("driver cards", () => {
    // s2's inputs match receipt r1 in a different key order, as the API may return them.
    const steps = [
      { step_id: "s1", tool: "data.coverage", inputs: {}, hypothesis_ids: ["D0_DATA_PROBLEM"], depends_on: [] },
      { step_id: "s2", tool: "by.market", inputs: { filters: {}, kpi: "volume_usd" }, hypothesis_ids: ["D1_ONE_MARKET", "D6_BROAD_BASED"], depends_on: [] },
    ];
    const ranked = [...CASE.conclusion!.ranked, { id: "D5_LONGSHOTS", status: "refuted" as const, confidence: 0.02, margin: -1, coverage: null }];
    const tested = { ...CASE, plan: { ...CASE.plan!, steps }, conclusion: { ...CASE.conclusion!, ranked }, step_errors: { s1: "data not published yet" } };

    it("opens any driver, not just the top one, to the sentences and evidence that tested it", async () => {
      render(<CaseView id={CASE.case_id} initial={tested} />);
      const card = screen.getByTestId("driver-D6_BROAD_BASED");
      expect(card).toHaveAttribute("aria-expanded", "false");
      await userEvent.click(card);
      expect(card).toHaveAttribute("aria-expanded", "true");
      const evidence = screen.getByTestId("driver-evidence-D6_BROAD_BASED");
      expect(evidence).toHaveTextContent("England vs Czechia accounts for 72%");
      expect(within(evidence).getByTestId("receipt")).toHaveTextContent("Which market drove it?");
      expect(screen.queryByTestId("driver-evidence-D1_ONE_MARKET")).not.toBeInTheDocument();
      await userEvent.click(card);
      expect(screen.queryByTestId("driver-evidence-D6_BROAD_BASED")).not.toBeInTheDocument();
    });

    it("says when the check for a driver couldn't run", async () => {
      render(<CaseView id={CASE.case_id} initial={tested} />);
      await userEvent.click(screen.getByTestId("driver-D0_DATA_PROBLEM"));
      const evidence = screen.getByTestId("driver-evidence-D0_DATA_PROBLEM");
      expect(evidence).toHaveTextContent("couldn't run (data not published yet)");
      expect(within(evidence).queryByTestId("receipt")).not.toBeInTheDocument();
    });

    it("says when no check tested a driver", async () => {
      render(<CaseView id={CASE.case_id} initial={tested} />);
      expect(screen.getByTestId("driver-D5_LONGSHOTS")).toHaveTextContent("show how it was tested (0)");
      await userEvent.click(screen.getByTestId("driver-D5_LONGSHOTS"));
      expect(screen.getByTestId("driver-evidence-D5_LONGSHOTS")).toHaveTextContent("No check in this investigation tested this driver.");
    });
  });
  it("flags a case opened while the collector was down, and only that one", () => {
    const { unmount } = render(<CaseView id={CASE.case_id} initial={{ ...CASE, judged_without_data: true }} />);
    expect(screen.getByTestId("judged-without-data")).toHaveTextContent("Opened while our collector was down");
    unmount();
    render(<CaseView id={CASE.case_id} initial={CASE} />);
    expect(screen.queryByTestId("judged-without-data")).not.toBeInTheDocument();
  });

  it("explains the order when the first driver scores lower than one below it", () => {
    const conclusion = CASE.conclusion!;
    const ranked = [
      { id: "D2_ONE_CATEGORY", status: "supported" as const, confidence: 0.38, margin: 1, coverage: 0.89 },
      { id: "D6_BROAD_BASED", status: "supported" as const, confidence: 0.52, margin: 1, coverage: 1 },
    ];
    const { unmount } = render(<CaseView id={CASE.case_id} initial={{ ...CASE, conclusion: { ...conclusion, top_hypothesis: "D2_ONE_CATEGORY", ranked } }} />);
    expect(screen.getByTestId("rank-note")).toHaveTextContent("Listed by cause, not by score");
    unmount();
    render(<CaseView id={CASE.case_id} initial={CASE} />);
    expect(screen.queryByTestId("rank-note")).not.toBeInTheDocument();
  });
  describe("a structured (deeper) investigation", () => {
    const wallet = {
      receipt_id: "w1", tool: "investigation.wallet_mix", inputs: {}, as_of: "2026-10-05T14:20:00", data_version: null,
      output: { first_seen_wallets: 41, returning_wallets: 388 }, effect_size: null, runtime_ms: 4, sql: [{ sql: "SELECT wallet_mix", rows_hash: "w" }],
    };
    const later = {
      receipt_id: "f1", tool: "investigation.detail", inputs: {}, as_of: "2026-10-06T14:20:00", data_version: null,
      output: { value: 910000 }, effect_size: null, runtime_ms: 3, sql: [{ sql: "SELECT later_window", rows_hash: "f" }],
    };
    const claims = [
      { text: "One World Cup match drove the jump.", receipt_ids: ["r1"], tier: "governed" as const, section: "verdict" as const },
      { text: "England vs Czechia accounts for 72% of the change.", receipt_ids: ["r1"], tier: "governed" as const, section: "evidence" as const },
      { text: "It was not a wave of first-seen wallets: 41 of 429.", receipt_ids: ["w1"], tier: "governed" as const, section: "alternatives" as const },
      { text: "No action: expect volume to settle after the match.", receipt_ids: [], tier: "inferred" as const, section: "recommendation" as const },
    ];
    const deep = {
      ...CASE,
      conclusion: { ...CASE.conclusion!, claims },
      receipts: [...CASE.receipts, wallet, later],
      recheck: { ...CASE.recheck!, follow_up: { text: "A day later volume was back to $910k.", receipt_ids: ["f1"], tier: "governed" as const } },
    };

    it("leads with the verdict, before the driver list, with its evidence and query", async () => {
      render(<CaseView id={CASE.case_id} initial={deep} />);
      const verdict = screen.getByTestId("verdict");
      expect(verdict).toHaveTextContent("One World Cup match drove the jump.");
      expect(verdict.compareDocumentPosition(screen.getByTestId("hypothesis-tree")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(screen.queryByText(/Best-supported cause/)).not.toBeInTheDocument();
      await userEvent.click(within(verdict).getByTestId("claim-0"));
      await userEvent.click(within(verdict).getByTestId("toggle-sql"));
      expect(within(verdict).getByTestId("receipt-sql")).toHaveTextContent("WITH win AS");
    });

    it("groups evidence, the alternatives it ruled out and the recommendation", async () => {
      render(<CaseView id={CASE.case_id} initial={deep} />);
      expect(within(screen.getByTestId("section-evidence")).getByTestId("claim-1")).toHaveTextContent("72% of the change");
      const alt = screen.getByTestId("section-alternatives");
      expect(alt).toHaveTextContent("Other explanations checked");
      await userEvent.click(within(alt).getByTestId("claim-2"));
      expect(within(alt).getByTestId("receipt")).toHaveTextContent("First-seen wallets or returning ones?");
      expect(screen.getByTestId("section-recommendation")).toHaveTextContent("No action: expect volume to settle");
      expect(within(screen.getByTestId("claims")).queryByTestId("claim-0")).not.toBeInTheDocument();
    });

    it("does not present heuristic scores as likelihood or share explained", () => {
      const { container } = render(<CaseView id={CASE.case_id} initial={deep} />);
      expect(container).not.toHaveTextContent(/% likely/);
      expect(container).not.toHaveTextContent(/of the gap/);
      expect(screen.queryByTestId("rank-note")).not.toBeInTheDocument();
    });

    it("keeps the later follow-up apart from the re-run of the original window", async () => {
      render(<CaseView id={CASE.case_id} initial={deep} />);
      const fu = screen.getByTestId("follow-up");
      expect(fu).toHaveTextContent("What happened afterwards");
      expect(fu).toHaveTextContent("A day later volume was back to $910k.");
      await userEvent.click(within(fu).getByTestId("follow-up-claim"));
      await userEvent.click(within(fu).getByTestId("toggle-sql"));
      expect(within(fu).getByTestId("receipt-sql")).toHaveTextContent("SELECT later_window");
      expect(screen.getByTestId("rerun")).toHaveTextContent("Same hours, checked again");
      expect(screen.getByTestId("verify-diff")).toBeInTheDocument();
    });

    it("leaves a legacy case as it was", () => {
      render(<CaseView id={CASE.case_id} initial={{ ...CASE, conclusion: { ...CASE.conclusion!, claims: CASE.conclusion!.claims.map((c) => ({ ...c, section: null })) } }} />);
      expect(screen.getByText(/Best-supported cause/)).toBeInTheDocument();
      expect(screen.queryByTestId("verdict")).not.toBeInTheDocument();
      expect(screen.queryByTestId("follow-up")).not.toBeInTheDocument();
      expect(screen.getByTestId("hypothesis-tree")).toHaveTextContent("68% likely");
    });
  });

  it("never calls first-seen wallets new to Polymarket", async () => {
    const { HYPOTHESES } = await import("../labels");
    expect(JSON.stringify(HYPOTHESES)).not.toMatch(/new to Polymarket/i);
  });
});
