"""Valuation core: break-even fuel, supplier sell-through floor, capacity value."""

from __future__ import annotations

import sys
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from volnix_traffic.compete import Rival
from volnix_traffic.persona import balanced_persona
from volnix_traffic.profit import SCALE, MarketSnapshot
from volnix_traffic.valuation import (
    ant_floor_supplier,
    ant_value_validator,
    lzn_value,
    supplier_lot_fraction,
)

ALPHA = Fraction(1, 50)
LAM = Fraction(1, 3)
BALANCED = balanced_persona()


def _snap(**kwargs) -> MarketSnapshot:
    base = dict(
        height=10,
        ant_price=10 * SCALE,
        lzn_price=100 * SCALE,
        l_total=SCALE,
        n_validators=1,
        n_suppliers=2,
        block_reward=50 * SCALE,
        lambda_f=1.0 / 3.0,
        epoch_blocks=1_000,
    )
    base.update(kwargs)
    return MarketSnapshot(**base)


def _value(snap, persona=BALANCED, rivals=(), l_i=SCALE):
    return ant_value_validator(
        l_i, snap, list(rivals), persona, address="volnix1me", alpha=ALPHA, lam=LAM, k=150
    )


def test_break_even_equals_reward_over_burn():
    v = _value(_snap())
    assert v.enter is True
    assert v.burn_per_block > 0
    raw = v.reward_per_block * SCALE // v.burn_per_block
    assert v.value == int(BALANCED.adjust_income(raw))


def test_ant_value_zero_without_capacity_or_income():
    assert _value(_snap(), l_i=0).value == 0
    # Nothing to earn (no subsidy, no fees) → burning fuel never pays back.
    with patch("volnix_traffic.valuation.FEE_PER_TX", 0):
        assert _value(_snap(block_reward=0)).value == 0


def test_risk_aversion_lowers_ant_value():
    timid = replace(BALANCED, risk_aversion=1.0)
    bold = replace(BALANCED, risk_aversion=0.0)
    assert _value(_snap(), timid).value < _value(_snap(), bold).value


def test_competition_lowers_ant_value():
    alone = _value(_snap(l_total=2 * SCALE, n_validators=2)).value
    rival = Rival(address="volnix1rival", l_i=SCALE, b_i=SCALE // 2, s_i=SCALE // 4)
    shared = _value(_snap(l_total=2 * SCALE, n_validators=2), rivals=[rival]).value
    assert 0 < shared < alone


def test_supplier_floor_decays_monotonically_to_the_wipe():
    ref = 40 * SCALE
    floors = [
        ant_floor_supplier(ref, _snap(height=h), 10_000, BALANCED) for h in range(1, 1_000, 50)
    ]
    assert floors == sorted(floors, reverse=True)
    assert floors[0] <= ref
    assert floors[-1] < floors[0] // 4


def test_patient_seller_holds_price_longer():
    snap = _snap(height=700)
    patient = replace(BALANCED, patience=0.9)
    hasty = replace(BALANCED, patience=0.1)
    assert ant_floor_supplier(40 * SCALE, snap, 10_000, patient) > ant_floor_supplier(
        40 * SCALE, snap, 10_000, hasty
    )


def test_excess_inventory_lowers_floor():
    snap = _snap(height=500)
    small = ant_floor_supplier(40 * SCALE, snap, 10_000, BALANCED)
    huge = ant_floor_supplier(40 * SCALE, snap, 10**12, BALANCED)
    assert huge < small


def test_floor_never_below_tradable_price():
    from volnix_traffic.valuation import MIN_TRADE_PRICE

    floor = ant_floor_supplier(1, _snap(height=999), 10**12, BALANCED)
    assert floor == MIN_TRADE_PRICE
    assert MIN_TRADE_PRICE * 10_000 // SCALE >= 1  # MIN_ORDER lot clears for ≥ 1 micro-WRT


def test_supplier_reference_ignores_book_mid():
    from volnix_traffic.profit import private_ant_value
    from volnix_traffic.valuation import supplier_ant_reference

    snap = _snap(ant_price=1, last_ant_price=0)  # mid dragged to 1 by a rival's ask
    assert supplier_ant_reference(snap) == private_ant_value(snap)
    assert supplier_ant_reference(_snap(ant_price=1, last_ant_price=7 * SCALE)) == 7 * SCALE


def test_unsold_decay_halves_and_patience_slows_it():
    from volnix_traffic.valuation import unsold_decay

    assert unsold_decay(0, BALANCED) == 1.0
    half = BALANCED.horizon_blocks * (1 + 3 * BALANCED.patience)
    assert abs(unsold_decay(int(half), BALANCED) - 0.5) < 0.05
    patient = replace(BALANCED, patience=0.9)
    hasty = replace(BALANCED, patience=0.0)
    assert unsold_decay(50, patient) > unsold_decay(50, hasty)


def test_lot_fraction_grows_to_full_inventory():
    assert supplier_lot_fraction(_snap(height=1)) < 0.2
    assert supplier_lot_fraction(_snap(height=999)) > 0.95


def test_lzn_value_positive_from_zero_capacity():
    v = lzn_value(0, _snap(), [], BALANCED, address="volnix1me", alpha=ALPHA, lam=LAM, k=150)
    assert v > 0


def test_lzn_value_zero_when_more_capacity_only_raises_burn():
    """A lone validator already takes the whole reward; +LZN only raises B_min burn."""
    v = lzn_value(SCALE, _snap(), [], BALANCED, address="volnix1me", alpha=ALPHA, lam=LAM, k=150)
    assert v == 0
