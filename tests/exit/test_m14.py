"""M14 exit: returning_share numeric drilldown (`investigation.wallet_mix`).

Decomposes a single-UTC-day `returning_share` comparison into active, new and returning wallet
counts (actual vs the same complete prior windows as `kpi.compare`), counterfactual shares, the
leading new-wallet event, and the share excluding every wallet that traded in that event without
double-counting. Reads trades only through compiled semantic-layer KPI queries at `compare.as_of`.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import duckdb
import pytest

from gridcase.explain.schema import Claim, Conclusion
from gridcase.explain.verifier import verify
from gridcase.ledger.schema import Receipt
from gridcase.store.db import connect
from gridcase.tools.base import ToolError, rows_hash, run_tool
from gridcase.tools.followthrough import wallet_mix
from gridcase.tools.registry import ALL_INPUTS, TOOL_INPUTS
from tests.polymarket_synth import add_market, add_trades

DAY0 = datetime(2026, 10, 1)


@pytest.fixture()
def db(tmp_path: Path) -> Iterator[duckdb.DuckDBPyConnection]:
    conn = connect(tmp_path / "m14.duckdb")
    add_market(conn, "c_big", "Sports", "Big Fight")
    add_market(conn, "c_big_2", "Sports", "Big Fight")  # second market in same event
    add_market(conn, "c_other", "Sports", "Other Game")
    add_market(conn, "c_third", "Sports", "Third Game")
    add_market(conn, "c_crypto", "Crypto", "O'Brien vs Smith")
    yield conn
    conn.close()


def _seed_returning_wallets(
    conn: duckdb.DuckDBPyConnection, wallets: list[str], day: datetime = DAY0
) -> None:
    """Place an initial trade at `day 00:00` so these wallets are returning on all later days
    and `record_start()` equals `day 00:00`."""
    add_trades(
        conn,
        [
            {
                "ts": day + timedelta(seconds=i),
                "wallet": w,
                "usd": 10.0,
                "condition_id": "c_other",
                "trade_id": f"seed-{w}-{day.date().isoformat()}",
            }
            for i, w in enumerate(wallets)
        ],
    )


def _compare(
    conn: duckdb.DuckDBPyConnection,
    window: tuple[datetime, datetime],
    as_of: datetime,
    *,
    filters: dict[str, str | list[str]] | None = None,
    limits: list[dict[str, object]] | None = None,
    baseline_days: int = 3,
    kpi: str = "returning_share",
) -> Receipt:
    return run_tool(
        conn,
        "kpi.compare",
        {
            "kpi": kpi,
            "filters": filters or {},
            "limits": limits or [],
            "window": window,
            "baseline_days": baseline_days,
        },
        as_of,
    )


def _build_hand_counted_scenario(conn: duckdb.DuckDBPyConnection) -> tuple[Receipt, datetime]:
    """Hand-counted scenario over 3 baseline days (Oct 5-7, 12:00-16:00) and target Oct 8.

    Prior days (12:00-16:00):
      Oct 5: 8 returning, 2 new (1 in Big Fight) -> active 10
      Oct 6: 10 returning, 4 new (2 in Big Fight) -> active 14
      Oct 7: 12 returning, 3 new (0 in Big Fight) -> active 15
      Averages: expected_active=13, expected_new=3, expected_returning=10,
                market_expected_new=1, expected_outside_new=2

    Current window (Oct 8 12:00-16:00):
      Returning (10):
        r1..r3: only Big Fight (3)
        r4..r5: Big Fight + Other Game + Third Game (2, cross-market overlap)
        r6..r10: Other Game + Third Game (5, multi-other-market overlap)
      New (15):
        n1..n10: only Big Fight (across both condition_ids c_big and c_big_2) (10)
        n11..n12: Big Fight + Other Game (2, cross-market overlap)
        n13..n15: Other Game + Third Game (3, multi-other-market overlap)
      Totals: active=25, new=15, returning=10, share=0.4
      Top market: Big Fight -> market_active=17, market_new=12
      Without Big Fight wallets: 8 active, 3 new, 5 returning -> without_market_share=0.625
    """
    ret_wallets = [f"r{i}" for i in range(1, 13)]
    _seed_returning_wallets(conn, ret_wallets, DAY0)

    rows: list[dict[str, object]] = []

    # Prior days: Oct 5 (day offset 4), Oct 6 (offset 5), Oct 7 (offset 6)
    prior_specs = [
        (4, 8, 2, 1),  # (day_offset, n_ret, n_new, n_new_in_big)
        (5, 10, 4, 2),
        (6, 12, 3, 0),
    ]
    for offset, n_ret, n_new, n_new_big in prior_specs:
        base_ts = DAY0 + timedelta(days=offset, hours=12)
        for i in range(n_ret):
            rows.append(
                {
                    "ts": base_ts + timedelta(minutes=i),
                    "wallet": f"r{i + 1}",
                    "usd": 50.0,
                    "condition_id": "c_other",
                    "trade_id": f"p{offset}-r{i}",
                }
            )
        for j in range(n_new):
            cid = "c_big" if j < n_new_big else "c_other"
            rows.append(
                {
                    "ts": base_ts + timedelta(hours=1, minutes=j),
                    "wallet": f"pn{offset}_{j}",
                    "usd": 25.0,
                    "condition_id": cid,
                    "trade_id": f"p{offset}-n{j}",
                }
            )
        # Add out-of-window noise on the same prior day (09:00) that must NOT leak into 12:00-16:00
        rows.append(
            {
                "ts": DAY0 + timedelta(days=offset, hours=9),
                "wallet": f"noise_{offset}",
                "usd": 100.0,
                "condition_id": "c_big",
                "trade_id": f"p{offset}-noise",
            }
        )

    # Current window: Oct 8 12:00-16:00 (day offset 7)
    cur = DAY0 + timedelta(days=7, hours=12)
    # r1..r3: only Big Fight
    for i in range(1, 4):
        rows.append(
            {
                "ts": cur + timedelta(minutes=i),
                "wallet": f"r{i}",
                "usd": 50.0,
                "condition_id": "c_big",
                "trade_id": f"c-r{i}",
            }
        )
    # r4..r5: Big Fight + Other Game + Third Game
    for i in (4, 5):
        for k, cid in enumerate(("c_big", "c_other", "c_third")):
            rows.append(
                {
                    "ts": cur + timedelta(minutes=10 + i * 3 + k),
                    "wallet": f"r{i}",
                    "usd": 50.0,
                    "condition_id": cid,
                    "trade_id": f"c-r{i}-{cid}",
                }
            )
    # r6..r10: Other Game + Third Game (multi-market outside Big Fight)
    for i in range(6, 11):
        for k, cid in enumerate(("c_other", "c_third")):
            rows.append(
                {
                    "ts": cur + timedelta(minutes=30 + i * 2 + k),
                    "wallet": f"r{i}",
                    "usd": 50.0,
                    "condition_id": cid,
                    "trade_id": f"c-r{i}-{cid}",
                }
            )
    # n1..n10: only Big Fight (split across c_big and c_big_2, same event_title)
    for j in range(1, 11):
        cid = "c_big" if j <= 5 else "c_big_2"
        rows.append(
            {
                "ts": cur + timedelta(hours=1, minutes=j),
                "wallet": f"n{j}",
                "usd": 20.0,
                "condition_id": cid,
                "trade_id": f"c-n{j}",
            }
        )
        # Repeat trade by n1 in c_big_2 to ensure same-event multi-market isn't double counted
        if j == 1:
            rows.append(
                {
                    "ts": cur + timedelta(hours=1, minutes=30),
                    "wallet": "n1",
                    "usd": 20.0,
                    "condition_id": "c_big_2",
                    "trade_id": "c-n1-second-cond",
                }
            )
    # n11..n12: Big Fight + Other Game
    for j in (11, 12):
        for k, cid in enumerate(("c_big", "c_other")):
            rows.append(
                {
                    "ts": cur + timedelta(hours=2, minutes=j + k),
                    "wallet": f"n{j}",
                    "usd": 20.0,
                    "condition_id": cid,
                    "trade_id": f"c-n{j}-{cid}",
                }
            )
    # n13..n15: Other Game + Third Game
    for j in (13, 14, 15):
        for k, cid in enumerate(("c_other", "c_third")):
            rows.append(
                {
                    "ts": cur + timedelta(hours=2, minutes=30 + j + k),
                    "wallet": f"n{j}",
                    "usd": 20.0,
                    "condition_id": cid,
                    "trade_id": f"c-n{j}-{cid}",
                }
            )

    add_trades(conn, rows)
    window = (cur, cur + timedelta(hours=4))
    as_of = cur + timedelta(hours=5)
    compare = _compare(conn, window, as_of, baseline_days=3)
    return compare, as_of


def test_1_hand_counted_drilldown_exact_values_and_receipt_contract(
    db: duckdb.DuckDBPyConnection,
) -> None:
    compare, as_of = _build_hand_counted_scenario(db)
    original_inputs = copy.deepcopy(compare.inputs)

    receipt = wallet_mix(db, compare)
    again = wallet_mix(db, compare)

    # Standalone function: not registered in planner or ALL_INPUTS
    assert "investigation.wallet_mix" not in TOOL_INPUTS
    assert "investigation.wallet_mix" not in ALL_INPUTS

    # Receipt metadata, copied inputs, determinism
    assert receipt.tool == "investigation.wallet_mix"
    assert receipt.as_of == as_of
    assert receipt.inputs == original_inputs
    assert receipt.inputs is not compare.inputs
    assert receipt.data_version is not None
    assert receipt.receipt_id == again.receipt_id
    assert receipt.output == again.output
    assert receipt.sql == again.sql

    # Output numbers match hand calculation with zero double counting
    o = receipt.output
    assert o["active"] == 25
    assert o["new"] == 15
    assert o["returning"] == 10
    assert o["expected_active"] == pytest.approx(13.0)
    assert o["expected_new"] == pytest.approx(3.0)
    assert o["expected_returning"] == pytest.approx(10.0)
    assert o["share"] == pytest.approx(0.4)
    assert o["share_typical_new"] == pytest.approx(10.0 / 13.0, abs=1e-6)
    assert o["share_typical_returning"] == pytest.approx(10.0 / 25.0, abs=1e-6)
    assert o["market"] == "Big Fight"
    assert o["market_active"] == 17
    assert o["market_new"] == 12
    assert o["market_expected_new"] == pytest.approx(1.0)
    assert o["without_market_share"] == pytest.approx(5.0 / 8.0, abs=1e-6)
    assert o["outside_new"] == 3
    assert o["expected_outside_new"] == pytest.approx(2.0)

    # Audited compiled SQL only, bounded query count, replayable hashes
    assert 1 <= len(receipt.sql) <= 20
    for entry in receipt.sql:
        assert "trades_as_of" in entry["sql"]
        replayed = [tuple(r) for r in db.execute(entry["sql"]).fetchall()]
        assert rows_hash(replayed) == entry["rows_hash"]

    # Verifier accepts numbers and event title cited from the flat receipt output
    conclusion = Conclusion(
        case_id="hand",
        top_hypothesis=None,
        ranked=[],
        claims=[
            Claim(
                text=(
                    "Returning share fell to 40.0% (10 returning, 15 new vs 3 typical new); "
                    "Big Fight brought 12 new wallets, and without Big Fight the share is 62.5%."
                ),
                receipt_ids=[receipt.receipt_id],
            )
        ],
    )
    verified, dropped = verify(conclusion, {receipt.receipt_id: receipt})
    assert dropped == [] and len(verified.claims) == 1


def test_2_window_ending_at_midnight_and_full_utc_day_are_supported(
    db: duckdb.DuckDBPyConnection,
) -> None:
    _seed_returning_wallets(db, ["r1", "r2", "r3"], DAY0)
    rows: list[dict[str, object]] = []
    # 2 prior days + current day: trades at 20:30-23:30 UTC (and one at 01:00 UTC on current day)
    for d in (1, 2, 3):
        day = DAY0 + timedelta(days=d)
        for i, w in enumerate(("r1", "r2")):
            rows.append(
                {
                    "ts": day + timedelta(hours=21, minutes=i),
                    "wallet": w,
                    "usd": 20.0,
                    "condition_id": "c_other",
                    "trade_id": f"m-{d}-{w}",
                }
            )
        rows.append(
            {
                "ts": day + timedelta(hours=23, minutes=30),
                "wallet": f"late_n_{d}",
                "usd": 20.0,
                "condition_id": "c_big",
                "trade_id": f"m-{d}-n",
            }
        )
        # Early trade on the same day (01:00 UTC)
        rows.append(
            {
                "ts": day + timedelta(hours=1),
                "wallet": "r3",
                "usd": 20.0,
                "condition_id": "c_other",
                "trade_id": f"e-{d}-r3",
            }
        )
    # Trade at exact next midnight (Oct 5 00:00) must be excluded (window is half-open [lo, hi))
    rows.append(
        {
            "ts": DAY0 + timedelta(days=4, hours=0),
            "wallet": "midnight_next_day",
            "usd": 20.0,
            "condition_id": "c_big",
            "trade_id": "next-midnight",
        }
    )
    add_trades(db, rows)
    as_of = DAY0 + timedelta(days=4, hours=2)

    # Partial day ending at midnight: Oct 4 20:00 -> Oct 5 00:00
    w_end_mid = (DAY0 + timedelta(days=3, hours=20), DAY0 + timedelta(days=4))
    r_mid = wallet_mix(db, _compare(db, w_end_mid, as_of, baseline_days=2))
    assert r_mid.output["active"] == 3
    assert r_mid.output["new"] == 1
    assert r_mid.output["returning"] == 2
    assert r_mid.output["expected_active"] == pytest.approx(3.0)
    assert r_mid.output["market"] == "Big Fight"
    assert r_mid.output["without_market_share"] == pytest.approx(1.0)

    # Full UTC day: Oct 4 00:00 -> Oct 5 00:00 (now includes r3 at 01:00 too)
    w_full = (DAY0 + timedelta(days=3), DAY0 + timedelta(days=4))
    r_full = wallet_mix(db, _compare(db, w_full, as_of, baseline_days=2))
    assert r_full.output["active"] == 4
    assert r_full.output["new"] == 1
    assert r_full.output["returning"] == 3
    assert r_full.output["expected_active"] == pytest.approx(4.0)
    assert r_full.output["expected_returning"] == pytest.approx(3.0)


def test_3_respects_filters_quotes_limits_gaps_and_as_of(
    db: duckdb.DuckDBPyConnection,
) -> None:
    _seed_returning_wallets(db, ["r1", "r2", "r3"], DAY0)
    rows: list[dict[str, object]] = []
    # Days 1..4 (Oct 2..5), hours 10..12
    for d in (1, 2, 3, 4):
        t = DAY0 + timedelta(days=d, hours=10)
        # Sports trades
        rows.append(
            {
                "ts": t,
                "wallet": "r1",
                "usd": 500.0,
                "condition_id": "c_other",
                "trade_id": f"s-{d}-r1",
            }
        )
        rows.append(
            {
                "ts": t + timedelta(minutes=10),
                "wallet": f"sn_{d}",
                "usd": 500.0,
                "condition_id": "c_big",
                "trade_id": f"s-{d}-n",
            }
        )
        # Crypto trades in a market title containing a single quote ("O'Brien vs Smith")
        rows.append(
            {
                "ts": t + timedelta(minutes=20),
                "wallet": "r2",
                "usd": 50.0,
                "condition_id": "c_crypto",
                "trade_id": f"cr-{d}-r2",
            }
        )
        rows.append(
            {
                "ts": t + timedelta(minutes=30),
                "wallet": f"cn_{d}",
                "usd": 50.0,
                "condition_id": "c_crypto",
                "trade_id": f"cr-{d}-n",
            }
        )
        # On day 2 (gap day), add huge outlier in Sports that must be ignored because of gap
        if d == 2:
            for k in range(20):
                rows.append(
                    {
                        "ts": t + timedelta(minutes=40 + k),
                        "wallet": f"gap_n_{k}",
                        "usd": 500.0,
                        "condition_id": "c_big",
                        "trade_id": f"gap-{k}",
                    }
                )
    # Extra trade on day 4 collected AFTER as_of (must remain invisible)
    day4 = DAY0 + timedelta(days=4, hours=10)
    as_of = day4 + timedelta(hours=3)
    rows.append(
        {
            "ts": day4 + timedelta(minutes=5),
            "wallet": "future_collected",
            "usd": 500.0,
            "condition_id": "c_big",
            "trade_id": "late-collected",
            "collected_at": as_of + timedelta(hours=1),
        }
    )
    add_trades(db, rows)

    # Record a collector gap overlapping day 2's window, known by as_of
    gap_day = DAY0 + timedelta(days=2, hours=10)
    db.execute(
        "INSERT INTO collector_gaps VALUES (?, ?, ?)",
        [
            gap_day + timedelta(minutes=5),
            gap_day + timedelta(minutes=50),
            gap_day + timedelta(hours=1),
        ],
    )

    window = (day4, day4 + timedelta(hours=2))

    # Category=Sports filter excludes Crypto wallets and skips gapped day 2 (uses days 1 and 3)
    r_sports = wallet_mix(
        db, _compare(db, window, as_of, filters={"category": "Sports"}, baseline_days=3)
    )
    assert r_sports.output["active"] == 2
    assert r_sports.output["new"] == 1
    assert r_sports.output["returning"] == 1
    assert r_sports.output["expected_active"] == pytest.approx(2.0)
    assert r_sports.output["expected_new"] == pytest.approx(1.0)
    assert r_sports.output["market"] == "Big Fight"
    assert r_sports.output["market_expected_new"] == pytest.approx(1.0)
    assert r_sports.output["outside_new"] == 0
    assert r_sports.output["expected_outside_new"] == pytest.approx(0.0)

    # A quoted title and a single market with no outside wallets.
    r_crypto = wallet_mix(
        db, _compare(db, window, as_of, filters={"category": "Crypto"}, baseline_days=3)
    )
    assert r_crypto.output["market"] == "O'Brien vs Smith"
    assert r_crypto.output["market_active"] == 2
    assert r_crypto.output["market_new"] == 1
    assert r_crypto.output["market_expected_new"] == pytest.approx(1.0)
    assert r_crypto.output["without_market_share"] is None  # all active wallets in that market

    # Multi-value filter + numeric limit (>= $100 excludes Crypto $50 trades)
    r_lim = wallet_mix(
        db,
        _compare(
            db,
            window,
            as_of,
            filters={"category": ["Sports", "Crypto"]},
            limits=[{"field": "trade_usd", "op": ">=", "value": 100.0}],
            baseline_days=3,
        ),
    )
    assert r_lim.output["active"] == 2
    assert r_lim.output["market"] == "Big Fight"


def test_4_stays_within_query_budget_for_7_and_28_day_baselines_and_subhour_windows(
    db: duckdb.DuckDBPyConnection,
) -> None:
    _seed_returning_wallets(db, ["r1", "r2"], DAY0)
    rows: list[dict[str, object]] = []
    for d in range(1, 30):
        t = DAY0 + timedelta(days=d, hours=12, minutes=20)
        rows.append(
            {
                "ts": t,
                "wallet": "r1",
                "usd": 20.0,
                "condition_id": "c_other",
                "trade_id": f"b28-{d}-r1",
            }
        )
        rows.append(
            {
                "ts": t + timedelta(minutes=5),
                "wallet": f"n28_{d}",
                "usd": 20.0,
                "condition_id": "c_big",
                "trade_id": f"b28-{d}-n",
            }
        )
    add_trades(db, rows)
    cur = DAY0 + timedelta(days=29, hours=12)
    as_of = cur + timedelta(hours=3)

    r7 = wallet_mix(db, _compare(db, (cur, cur + timedelta(hours=2)), as_of, baseline_days=7))
    assert len(r7.sql) <= 20
    assert r7.output["expected_active"] == pytest.approx(2.0)

    r28 = wallet_mix(db, _compare(db, (cur, cur + timedelta(hours=2)), as_of, baseline_days=28))
    assert len(r28.sql) <= 20
    assert r28.output["expected_active"] == pytest.approx(2.0)
    assert r28.output["market_expected_new"] == pytest.approx(1.0)

    # Non-whole-hour window (12:15 to 12:45) falls back cleanly and stays <= 20 for 7 days
    w_sub = (cur + timedelta(minutes=15), cur + timedelta(minutes=45))
    r_sub = wallet_mix(db, _compare(db, w_sub, as_of, baseline_days=7))
    assert len(r_sub.sql) <= 20
    assert r_sub.output["active"] == 2
    assert r_sub.output["expected_active"] == pytest.approx(2.0)


def test_5_zero_new_wallets_and_tie_breaking_and_zero_counterfactual_denominator(
    db: duckdb.DuckDBPyConnection,
) -> None:
    _seed_returning_wallets(db, ["r1", "r2"], DAY0)
    rows: list[dict[str, object]] = []
    # Day 1 (baseline): r1 + 1 new wallet
    d1 = DAY0 + timedelta(days=1, hours=10)
    rows.append(
        {"ts": d1, "wallet": "r1", "usd": 10.0, "condition_id": "c_other", "trade_id": "z1"}
    )
    rows.append(
        {
            "ts": d1 + timedelta(minutes=5),
            "wallet": "n_d1",
            "usd": 10.0,
            "condition_id": "c_big",
            "trade_id": "z2",
        }
    )
    # Day 2 (current): 0 new wallets, 2 returning wallets
    d2 = DAY0 + timedelta(days=2, hours=10)
    rows.append(
        {"ts": d2, "wallet": "r1", "usd": 10.0, "condition_id": "c_other", "trade_id": "z3"}
    )
    rows.append(
        {
            "ts": d2 + timedelta(minutes=5),
            "wallet": "r2",
            "usd": 10.0,
            "condition_id": "c_big",
            "trade_id": "z4",
        }
    )
    # Day 3: tie between Big Fight and Other Game (1 new wallet each)
    d3 = DAY0 + timedelta(days=3, hours=10)
    rows.append(
        {"ts": d3, "wallet": "r1", "usd": 10.0, "condition_id": "c_third", "trade_id": "z5"}
    )
    rows.append(
        {
            "ts": d3 + timedelta(minutes=1),
            "wallet": "t_a",
            "usd": 10.0,
            "condition_id": "c_other",
            "trade_id": "z6",
        }
    )
    rows.append(
        {
            "ts": d3 + timedelta(minutes=2),
            "wallet": "t_b",
            "usd": 10.0,
            "condition_id": "c_big",
            "trade_id": "z7",
        }
    )
    # No returning wallets on day four.
    d4 = DAY0 + timedelta(days=4, hours=10)
    rows.append(
        {"ts": d4, "wallet": "only_new", "usd": 10.0, "condition_id": "c_big", "trade_id": "z8"}
    )
    add_trades(db, rows)

    as_of = DAY0 + timedelta(days=5)

    # Zero new wallets today -> market keys are None, share_typical_new still computed
    r_zero_new = wallet_mix(db, _compare(db, (d2, d2 + timedelta(hours=1)), as_of, baseline_days=1))
    assert r_zero_new.output["share"] == pytest.approx(1.0)
    assert r_zero_new.output["new"] == 0
    assert r_zero_new.output["share_typical_new"] == pytest.approx(2.0 / 3.0, abs=1e-6)
    assert r_zero_new.output["market"] is None
    assert r_zero_new.output["market_active"] is None
    assert r_zero_new.output["market_new"] is None
    assert r_zero_new.output["market_expected_new"] is None
    assert r_zero_new.output["without_market_share"] is None
    assert r_zero_new.output["outside_new"] is None
    assert r_zero_new.output["expected_outside_new"] is None

    # Tie-breaking picks alphabetically first event title ("Big Fight" < "Other Game")
    r_tie = wallet_mix(db, _compare(db, (d3, d3 + timedelta(hours=1)), as_of, baseline_days=2))
    assert r_tie.output["market"] == "Big Fight"
    assert r_tie.output["market_new"] == 1

    # A zero denominator when there are no returners and no new wallets expected.
    d5 = DAY0 + timedelta(days=5, hours=10)
    d6 = DAY0 + timedelta(days=6, hours=10)
    add_trades(
        db,
        [
            {"ts": d5, "wallet": "r1", "usd": 10.0, "condition_id": "c_other", "trade_id": "z9"},
            {
                "ts": d6,
                "wallet": "only_new_6",
                "usd": 10.0,
                "condition_id": "c_big",
                "trade_id": "z10",
            },
        ],
    )
    r_cf0 = wallet_mix(
        db, _compare(db, (d6, d6 + timedelta(hours=1)), DAY0 + timedelta(days=7), baseline_days=1)
    )
    assert r_cf0.output["share"] == pytest.approx(0.0)
    assert r_cf0.output["share_typical_new"] is None  # 0 / (0 + 0)
    assert r_cf0.output["share_typical_returning"] == pytest.approx(0.5)


def test_6_rejects_unsafe_and_missing_conditions_with_tool_error(
    db: duckdb.DuckDBPyConnection,
) -> None:
    compare, as_of = _build_hand_counted_scenario(db)
    cur = DAY0 + timedelta(days=7, hours=12)

    # 1. Cross-day windows (crossing midnight, 1 second past midnight, multi-day)
    for bad_window in (
        (DAY0 + timedelta(days=7, hours=22), DAY0 + timedelta(days=8, hours=2)),
        (DAY0 + timedelta(days=7, hours=20), DAY0 + timedelta(days=8, seconds=1)),
        (DAY0 + timedelta(days=6), DAY0 + timedelta(days=8)),
    ):
        bad_cmp = Receipt.build(
            tool="kpi.compare",
            inputs={
                "kpi": "returning_share",
                "filters": {},
                "window": [bad_window[0].isoformat(), bad_window[1].isoformat()],
                "baseline_days": 3,
            },
            as_of=DAY0 + timedelta(days=9),
            output={},
            data_version=None,
            effect_size=None,
            runtime_ms=0,
            sql=[],
        )
        with pytest.raises(ToolError):
            wallet_mix(db, bad_cmp)

    # 2. trader_type filtered (single string or list)
    for tt_val in ("new", ["returning"]):
        tt_cmp = _compare(
            db, (cur, cur + timedelta(hours=4)), as_of, filters={"trader_type": tt_val}
        )
        with pytest.raises(ToolError):
            wallet_mix(db, tt_cmp)

    # 3. Wrong tool or wrong KPI
    vol_cmp = _compare(db, (cur, cur + timedelta(hours=4)), as_of, kpi="volume_usd")
    with pytest.raises(ToolError):
        wallet_mix(db, vol_cmp)

    wrong_tool = Receipt.build(
        tool="by.market",
        inputs=dict(compare.inputs),
        as_of=as_of,
        output={},
        data_version=None,
        effect_size=None,
        runtime_ms=0,
        sql=[],
    )
    with pytest.raises(ToolError):
        wallet_mix(db, wrong_tool)

    # 4. No denominator in current window (0 active wallets matching filter)
    empty_cur = _compare(
        db, (cur, cur + timedelta(hours=4)), as_of, filters={"category": "Weather"}
    )
    with pytest.raises(ToolError):
        wallet_mix(db, empty_cur)

    # 5. No complete prior windows (window on DAY0 itself, before any prior days exist)
    day0_cmp = _compare(db, (DAY0, DAY0 + timedelta(hours=2)), as_of, baseline_days=3)
    with pytest.raises(ToolError):
        wallet_mix(db, day0_cmp)

    # 6. Complete prior windows exist, but 0 baseline active wallets in filtered slice
    add_trades(
        db,
        [
            {
                "ts": cur + timedelta(minutes=1),
                "wallet": "crypto_only_today",
                "usd": 10.0,
                "condition_id": "c_crypto",
                "trade_id": "crypto-no-base",
            }
        ],
    )
    no_base_slice = _compare(
        db, (cur, cur + timedelta(hours=4)), as_of, filters={"category": "Crypto"}, baseline_days=3
    )
    with pytest.raises(ToolError):
        wallet_mix(db, no_base_slice)


def test_only_days_with_a_defined_share_count(db: duckdb.DuckDBPyConnection) -> None:
    _seed_returning_wallets(db, ["a", "b"])
    start = DAY0 + timedelta(days=7, hours=12)
    add_trades(
        db,
        [
            dict(ts=start - timedelta(days=1), wallet=w, usd=3.0, condition_id="c_big")
            for w in ["a", "b", "first"]
        ]
        + [dict(ts=start, wallet=w, usd=3.0, condition_id="c_big") for w in ["a", "second"]],
    )
    compare = _compare(db, (start, start + timedelta(hours=1)), start + timedelta(hours=2))
    mix = wallet_mix(db, compare).output
    assert mix["baseline_days_used"] == compare.output["baseline_days_used"] == 1
    assert mix["expected_new"] == mix["market_expected_new"] == 1
    assert mix["expected_returning"] == 2
