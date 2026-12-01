"""WRT-denominated valuation: the bot's single objective is ending with more WRT.

ANT and LZN are tools. They are worth what they can be turned into WRT for:
liquidation against real bids (suppliers, any LZN holder) or declare income
(validator fuel and capacity).
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Dict, Optional, Sequence

from volnix_traffic.compete import Rival, pick_declare, simulate_enter
from volnix_traffic.persona import Persona
from volnix_traffic.profit import (
    ROLE_SUPPLIER,
    ROLE_VALIDATOR,
    SCALE,
    AccountView,
    MarketSnapshot,
    effective_ant_price,
    private_ant_value,
    quote_cost,
)

FEE_PER_TX = int(0.02 * SCALE)
AVG_TXS_PER_BLOCK = 4
MIN_ORDER = 10_000
# Below this price a MIN_ORDER lot clears for 0 WRT and the matcher skips it as dust.
MIN_TRADE_PRICE = -(-SCALE // MIN_ORDER)
# Inventory is only a promise of WRT; realized cash counts fully in the score.
INVENTORY_WEIGHT = 0.5
# LZN is not wiped at the epoch boundary, so capacity pays back over a longer window.
LZN_HORIZON_MULT = 3


@dataclass(frozen=True)
class AntValuation:
    """Validator's break-even view of declare fuel."""

    value: int  # max micro-WRT per whole ANT worth paying
    burn_per_block: int  # micro-ANT burned per finalized block by the planned package
    reward_per_block: int  # micro-WRT earned per block by that package
    enter: bool


def blocks_to_epoch(snap: MarketSnapshot) -> int:
    epoch = max(1, int(snap.epoch_blocks))
    if int(snap.height) <= 0:
        return epoch
    return epoch - (int(snap.height) % epoch)


def liquidation_value(qty: int, orderbook: Optional[Dict[str, Any]], *, exclude_owner: str = "") -> int:
    """micro-WRT received by selling ``qty`` into the current bids, best first."""
    left = max(0, int(qty))
    if left <= 0 or not orderbook:
        return 0
    bids = sorted(
        (b for b in orderbook.get("bids") or [] if b.get("owner") != exclude_owner),
        key=lambda b: -int(b.get("price") or 0),
    )
    total = 0
    for bid in bids:
        if left <= 0:
            break
        rem = int(bid.get("remaining") or 0)
        px = int(bid.get("price") or 0)
        if rem <= 0 or px <= 0:
            continue
        take = min(rem, left)
        total += quote_cost(take, px)
        left -= take
    return total


def liquidation_wrt(
    view: AccountView,
    snap: MarketSnapshot,
    ant_orderbook: Optional[Dict[str, Any]] = None,
    lzn_orderbook: Optional[Dict[str, Any]] = None,
    *,
    horizon: int = 12,
) -> int:
    """Cash plus what holdings could really become in WRT right now.

    Supplier ANT sells into bids and loses value toward the epoch wipe.
    Validator ANT cannot be sold (§4.1); it is fuel, valued at replacement cost.
    LZN (free + activated) sells into LZN bids.
    """
    total = int(view.wrt)
    ant = int(view.ant)
    if ant > 0:
        if view.role == ROLE_VALIDATOR:
            total += quote_cost(ant, effective_ant_price(snap))
        elif view.role == ROLE_SUPPLIER:
            wipe = min(1.0, blocks_to_epoch(snap) / float(max(1, int(horizon))))
            total += int(liquidation_value(ant, ant_orderbook, exclude_owner=view.address) * wipe)
    lzn = int(view.lzn) + int(view.lzn_activated)
    if lzn > 0:
        total += liquidation_value(lzn, lzn_orderbook, exclude_owner=view.address)
    return total


def score_wealth(view: AccountView, liquidation: int) -> int:
    """Success metric: realized WRT counts fully, inventory at INVENTORY_WEIGHT."""
    cash = int(view.wrt)
    return cash + int(INVENTORY_WEIGHT * max(0, int(liquidation) - cash))


def _fees_per_block() -> int:
    return FEE_PER_TX * AVG_TXS_PER_BLOCK


def ant_value_validator(
    l_i: int,
    snap: MarketSnapshot,
    rivals: Sequence[Rival],
    persona: Persona,
    *,
    address: str,
    alpha: Fraction,
    lam: Fraction,
    k: int,
    b_frac: float = 0.50,
    s_frac: float = 0.40,
) -> AntValuation:
    """Break-even WRT per ANT for the best package at capacity ``l_i``.

    value = reward_per_block / ANT burned per block, then adjusted by the persona
    (optimism bias, risk discount). Not entering the set → fuel is worth 0.
    """
    l_i = int(l_i)
    if l_i <= 0:
        return AntValuation(0, 0, 0, False)
    pick = pick_declare(
        address=address,
        l_i=l_i,
        ant=l_i,
        rivals=rivals,
        alpha=alpha,
        lam=lam,
        k=k,
        subsidy=int(snap.block_reward),
        fees=_fees_per_block(),
        ant_price=max(1, effective_ant_price(snap)),
        b_frac=b_frac,
        s_frac=s_frac,
    )
    if pick is None or not pick.enter:
        return AntValuation(0, pick.f_i if pick else 0, 0, False)
    _enter, b_sum = simulate_enter(address, pick.b_i, pick.s_i, l_i, rivals, alpha, lam, k)
    if b_sum <= 0:
        return AntValuation(0, pick.f_i, 0, False)
    reward = (int(snap.block_reward) + _fees_per_block()) * pick.b_i // b_sum
    burned = pick.f_i + pick.b_i + pick.s_i
    raw = reward * SCALE // max(1, burned)
    value = max(0, int(persona.adjust_income(raw)))
    return AntValuation(value=value, burn_per_block=burned, reward_per_block=reward, enter=True)


def _declare_net_per_block(
    l_i: int,
    snap: MarketSnapshot,
    rivals: Sequence[Rival],
    *,
    address: str,
    alpha: Fraction,
    lam: Fraction,
    k: int,
) -> int:
    if l_i <= 0:
        return 0
    pick = pick_declare(
        address=address,
        l_i=l_i,
        ant=l_i,
        rivals=rivals,
        alpha=alpha,
        lam=lam,
        k=k,
        subsidy=int(snap.block_reward),
        fees=_fees_per_block(),
        ant_price=max(1, effective_ant_price(snap)),
    )
    if pick is None or not pick.enter:
        return 0
    return int(pick.expected_wrt)


def lzn_value(
    l_i: int,
    snap: MarketSnapshot,
    rivals: Sequence[Rival],
    persona: Persona,
    *,
    address: str,
    alpha: Fraction,
    lam: Fraction,
    k: int,
) -> int:
    """Marginal micro-WRT per whole LZN: extra declare net from +1 LZN over a long horizon."""
    base = max(0, int(l_i))
    now = _declare_net_per_block(base, snap, rivals, address=address, alpha=alpha, lam=lam, k=k)
    more = _declare_net_per_block(base + SCALE, snap, rivals, address=address, alpha=alpha, lam=lam, k=k)
    delta = more - now
    if delta <= 0:
        return 0
    horizon = max(1, int(persona.horizon_blocks)) * LZN_HORIZON_MULT
    return max(0, int(persona.adjust_income(delta * horizon)))


def ant_floor_supplier(
    ref_price: int,
    snap: MarketSnapshot,
    inventory: int,
    persona: Persona,
) -> int:
    """Supplier's ANT ask on a sell-through path toward the epoch wipe.

    Unsold ANT burns at the boundary, so any WRT beats holding: the ask decays
    with time left (slower for patient sellers) and with excess inventory
    relative to the demand expected before the wipe.
    """
    ref = max(1, int(ref_price))
    epoch = max(1, int(snap.epoch_blocks))
    left = blocks_to_epoch(snap)
    time_left = left / float(epoch)
    curve = time_left ** max(0.05, 1.0 - persona.patience)
    n_sup = max(1, int(snap.n_suppliers))
    demand = float(snap.lambda_f) * max(1, int(snap.l_total)) * left / n_sup
    pressure = max(1.0, float(inventory) / max(1.0, demand))
    return max(MIN_TRADE_PRICE, int(ref * curve / pressure ** (1.0 - persona.patience)))


def supplier_ant_reference(snap: MarketSnapshot) -> int:
    """Seller's own anchor: last executed trade, else private value.

    Deliberately not the book mid: with no bids the mid is a rival's ask, and
    discounting from it every requote spirals the whole book down to dust.
    """
    if int(snap.last_ant_price) > 0:
        return int(snap.last_ant_price)
    return private_ant_value(snap)


def unsold_decay(blocks_unsold: int, persona: Persona) -> float:
    """Multiplier for an ask that has not filled: halves every half-life (longer if patient)."""
    if blocks_unsold <= 0:
        return 1.0
    half_life = max(1.0, persona.horizon_blocks * (1.0 + 3.0 * persona.patience))
    return 0.5 ** (blocks_unsold / half_life)


def supplier_lot_fraction(snap: MarketSnapshot) -> float:
    """Share of inventory to offer now: grows to 100% as the wipe approaches."""
    time_left = blocks_to_epoch(snap) / float(max(1, int(snap.epoch_blocks)))
    return min(1.0, 0.10 + 0.90 * (1.0 - time_left) ** 2)
