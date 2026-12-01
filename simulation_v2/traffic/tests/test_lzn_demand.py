"""Unit tests for LZN demand helpers in traffic (no live node)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from volnix_traffic.profit import (
    SCALE,
    reservation_bootstrap,
    snapshot_from_chain,
)


def _summary(**kwargs):
    base = {
        "height": 10,
        "l_total": SCALE,
        "n_validators": 1,
        "n_suppliers": 0,
        "params": {
            "epoch_blocks": 10080,
            "current_block_reward": 50 * SCALE,
            "base_block_reward": 50 * SCALE,
        },
        "supply": {"ant": 100 * SCALE},
    }
    base.update(kwargs)
    return base


def test_lzn_price_zero_when_book_empty():
    summary = _summary()
    ant_book = {
        "bids": [{"price": 100, "remaining": 1000}],
        "asks": [{"price": 200, "remaining": 2000}],
    }
    snap = snapshot_from_chain(summary, ant_book, lzn_orderbook={"bids": [], "asks": []})
    assert snap.ant_price == 150  # ANT book mid
    assert snap.lzn_price == 0  # no synthetic bootstrap mid


def test_empty_books_no_synthetic_mid():
    summary = _summary()
    snap = snapshot_from_chain(
        summary, {"bids": [], "asks": []}, lzn_orderbook={"bids": [], "asks": []}
    )
    assert snap.ant_price == 0
    assert snap.lzn_price == 0


def test_last_trade_from_summary():
    summary = _summary(last_ant_wrt_price=42, last_lzn_wrt_price=7)
    snap = snapshot_from_chain(
        summary, {"bids": [], "asks": []}, lzn_orderbook={"bids": [], "asks": []}
    )
    assert snap.ant_price == 0
    assert snap.last_ant_price == 42
    assert snap.last_lzn_price == 7
    assert reservation_bootstrap(50 * SCALE, 1 / 3, SCALE) == 25 * SCALE  # WRT/ANT × SCALE


def test_lzn_price_from_lzn_book_mid():
    summary = _summary()
    ant_book = {"bids": [], "asks": []}
    lzn_book = {
        "bids": [{"price": 400, "remaining": 500}],
        "asks": [{"price": 600, "remaining": 500}],
    }
    snap = snapshot_from_chain(summary, ant_book, lzn_orderbook=lzn_book)
    assert snap.lzn_price == 500
