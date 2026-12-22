"""Regression tests for trades sharing a boundary timestamp across collector pages."""

from __future__ import annotations

from pathlib import Path

from gridcase.ingest.polymarket import CollectorState, fill_gaps, poll_once, trade_key
from tests.unit.test_polymarket_collector import (
    T0,
    Feed,
    filled,
    gaps,
    read_raw,
    trade,
    write_gaps,
)


def _v1_key(raw: dict[str, object]) -> tuple[object, ...]:
    return trade_key(
        {
            "transactionHash": raw["transaction_hash"],
            "asset": raw["token_id"],
            "side": raw["side"],
            "size": raw["size"],
            "price": raw["price"],
        }
    )


def test_poll_once_keeps_same_second_trades_split_across_page_boundary(tmp_path: Path) -> None:
    already = trade(T0, "t_seen")
    state = CollectorState(last_ts=T0, seen={_v1_key(already): T0})
    feed = Feed(
        [
            [trade(T0 + 10, "t_new"), trade(T0, "t_p1")],
            [trade(T0, "t_p2"), already, trade(T0 - 1, "t_old")],
            [trade(T0 - 60, "never_fetched")],
        ]
    )

    r = poll_once(feed.client(), tmp_path, state, retry_wait=0)
    assert r.error is None and r.gap is False and r.pages == 2
    assert r.new == 3
    assert {x["transactionHash"] for x in read_raw(tmp_path)} == {"t_new", "t_p1", "t_p2"}
    assert gaps(tmp_path) == []
    assert len(feed.requests) == 2


def test_poll_once_walks_multiple_same_second_pages_before_stopping(tmp_path: Path) -> None:
    state = CollectorState(last_ts=T0)
    feed = Feed(
        [
            [trade(T0 + 5, "t_new"), trade(T0, "t_p1")],
            [trade(T0, "t_p2"), trade(T0, "t_p3")],
            [trade(T0, "t_p4"), trade(T0 - 1, "t_old")],
        ]
    )

    r = poll_once(feed.client(), tmp_path, state, retry_wait=0)
    assert r.gap is False and r.pages == 3 and r.new == 5
    assert {x["transactionHash"] for x in read_raw(tmp_path)} == {
        "t_new",
        "t_p1",
        "t_p2",
        "t_p3",
        "t_p4",
    }


def test_poll_once_treats_exact_boundary_at_feed_end_or_empty_next_page_as_complete(
    tmp_path: Path,
) -> None:
    # Feed ends on page 1 at ts == last_ts (cursor is None).
    r1 = poll_once(
        Feed([[trade(T0 + 10, "t1"), trade(T0, "t0")]]).client(),
        tmp_path / "end",
        CollectorState(last_ts=T0),
        retry_wait=0,
    )
    assert r1.gap is False and r1.pages == 1 and gaps(tmp_path / "end") == []

    # Page 1 ends at ts == last_ts with a cursor, and page 2 is empty.
    r2 = poll_once(
        Feed([[trade(T0 + 10, "t1"), trade(T0, "t0")], []]).client(),
        tmp_path / "empty_next",
        CollectorState(last_ts=T0),
        retry_wait=0,
    )
    assert r2.gap is False and r2.pages == 2 and gaps(tmp_path / "empty_next") == []

    # Page 1 stops strictly above last_ts and page 2 is empty: still a gap.
    r3 = poll_once(
        Feed([[trade(T0 + 50, "t1")], []]).client(),
        tmp_path / "empty_gap",
        CollectorState(last_ts=T0),
        retry_wait=0,
    )
    assert r3.gap is True and gaps(tmp_path / "empty_gap") == [(T0, T0 + 50)]


def test_poll_once_hitting_max_pages_at_exact_last_ts_records_a_gap(tmp_path: Path) -> None:
    state = CollectorState(last_ts=T0)
    feed = Feed(
        [
            [trade(T0 + 10, "t_new"), trade(T0, "t_p1")],
            [trade(T0, "t_p2"), trade(T0 - 1, "t_old")],
        ]
    )

    r = poll_once(feed.client(), tmp_path, state, max_pages=1, retry_wait=0)
    assert r.gap is True and r.pages == 1
    assert gaps(tmp_path) == [(T0, T0)]


def test_fill_gaps_keeps_same_second_trades_at_from_ts_across_pages(tmp_path: Path) -> None:
    write_gaps(tmp_path, (T0 + 100, T0 + 200))
    feed = Feed(
        [
            [trade(T0 + 150, "g_mid"), trade(T0 + 100, "g_p1")],
            [trade(T0 + 100, "g_p2"), trade(T0 + 99, "before_gap")],
            [trade(T0 + 50, "never_fetched")],
        ]
    )

    r = fill_gaps(feed.client(), tmp_path, retry_wait=0)
    assert r.error is None and r.filled == 1 and r.unfilled == 0 and r.pages == 2
    assert {x["transactionHash"] for x in read_raw(tmp_path)} == {"g_mid", "g_p1", "g_p2"}
    assert filled(tmp_path) == [(T0 + 100, T0 + 200)]
    assert len(feed.requests) == 2


def test_fill_gaps_max_pages_at_exact_from_ts_leaves_gap_unfilled(tmp_path: Path) -> None:
    write_gaps(tmp_path, (T0 + 100, T0 + 200))
    feed = Feed(
        [
            [trade(T0 + 150, "g_mid"), trade(T0 + 100, "g_p1")],
            [trade(T0 + 100, "g_p2"), trade(T0 + 99, "before_gap")],
        ]
    )

    r = fill_gaps(feed.client(), tmp_path, max_pages=1, retry_wait=0)
    assert r.filled == 0 and r.unfilled == 1 and r.pages == 1
    assert filled(tmp_path) == []


def test_fill_gaps_marks_gap_filled_when_feed_ends_at_exact_from_ts(tmp_path: Path) -> None:
    write_gaps(tmp_path / "end", (T0 + 100, T0 + 200))
    feed = Feed([[trade(T0 + 150, "g_mid"), trade(T0 + 100, "g_edge")]])

    r = fill_gaps(feed.client(), tmp_path / "end", retry_wait=0)
    assert r.filled == 1 and r.unfilled == 0 and r.pages == 1
    assert filled(tmp_path / "end") == [(T0 + 100, T0 + 200)]

    # Page 1 ends at from_ts with a cursor, and page 2 is empty.
    write_gaps(tmp_path / "empty_next", (T0 + 100, T0 + 200))
    feed2 = Feed([[trade(T0 + 150, "g_mid"), trade(T0 + 100, "g_edge")], []])
    r2 = fill_gaps(feed2.client(), tmp_path / "empty_next", retry_wait=0)
    assert r2.filled == 1 and r2.unfilled == 0 and r2.pages == 2
    assert filled(tmp_path / "empty_next") == [(T0 + 100, T0 + 200)]
