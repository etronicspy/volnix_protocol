"""Objective: as much WRT as possible — holdings count only by what they turn into."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from volnix_traffic.agent import StrategyCard
from volnix_traffic.profit import ROLE_SUPPLIER, ROLE_VALIDATOR, SCALE, AccountView, MarketSnapshot
from volnix_traffic.valuation import liquidation_value, liquidation_wrt, score_wealth


def _snap(**kwargs) -> MarketSnapshot:
    base = dict(height=10, epoch_blocks=1_000, ant_price=50 * SCALE, lzn_price=100 * SCALE)
    base.update(kwargs)
    return MarketSnapshot(**base)


def test_ant_without_bids_is_worth_nothing_to_supplier():
    view = AccountView(address="s", role=ROLE_SUPPLIER, wrt=7, ant=10 * SCALE)
    assert liquidation_wrt(view, _snap(), {"bids": [], "asks": []}) == 7


def test_liquidation_walks_bid_depth():
    book = {
        "bids": [
            {"owner": "a", "price": 2 * SCALE, "remaining": SCALE},
            {"owner": "b", "price": 1 * SCALE, "remaining": 5 * SCALE},
        ]
    }
    # 1 ANT at 2 WRT + 2 ANT at 1 WRT
    assert liquidation_value(3 * SCALE, book) == 4 * SCALE


def test_own_bids_do_not_count():
    book = {"bids": [{"owner": "me", "price": 9 * SCALE, "remaining": SCALE}]}
    assert liquidation_value(SCALE, book, exclude_owner="me") == 0


def test_supplier_ant_worth_zero_at_the_wipe():
    view = AccountView(address="s", role=ROLE_SUPPLIER, wrt=0, ant=SCALE)
    book = {"bids": [{"owner": "v", "price": 5 * SCALE, "remaining": SCALE}]}
    far = liquidation_wrt(view, _snap(height=10), book, horizon=12)
    near = liquidation_wrt(view, _snap(height=999), book, horizon=12)
    assert far == 5 * SCALE
    assert near < far // 10


def test_validator_fuel_valued_at_replacement_cost():
    view = AccountView(address="v", role=ROLE_VALIDATOR, wrt=0, ant=SCALE)
    assert liquidation_wrt(view, _snap(ant_price=3 * SCALE)) == 3 * SCALE


def test_realized_wrt_outscores_equal_inventory():
    cash = AccountView(address="c", role=ROLE_SUPPLIER, wrt=100 * SCALE)
    stock = AccountView(address="s", role=ROLE_SUPPLIER, wrt=0, ant=SCALE)
    assert score_wealth(cash, 100 * SCALE) > score_wealth(stock, 100 * SCALE)


def test_card_score_prefers_realized_growth():
    def card(growth: int) -> StrategyCard:
        return StrategyCard(
            address="x",
            role=ROLE_SUPPLIER,
            b_frac=0.5,
            s_frac=0.4,
            activate_ratio=1.0,
            ask_shade=1.0,
            bid_shade=0.95,
            desired_role=ROLE_SUPPLIER,
            growth_wrt=growth,
            expected_wrt=0,
        )

    cash = AccountView(address="c", role=ROLE_SUPPLIER, wrt=200 * SCALE)
    stock = AccountView(address="s", role=ROLE_SUPPLIER, wrt=100 * SCALE, ant=SCALE)
    g_cash = score_wealth(cash, 200 * SCALE) - 100 * SCALE
    g_stock = score_wealth(stock, 200 * SCALE) - 100 * SCALE
    assert card(g_cash).score() > card(g_stock).score()
