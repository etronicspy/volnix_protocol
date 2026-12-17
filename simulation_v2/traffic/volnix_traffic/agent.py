"""One enrichment wallet — own temperament, own WRT P&L, own txs.

Objective: end the horizon with as much WRT as possible. Every action is taken
only when it raises expected WRT; the Persona decides how much risk, patience
and cash reserve the bot brings to that comparison.
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Any, Dict, Optional, Sequence

from volnix_traffic import actions
from volnix_traffic.client import NodeClient
from volnix_traffic.compete import DeclarePick, Rival, activation_burn, entry_burn, pick_declare
from volnix_traffic.enrichment import (
    HorizonForecast,
    card_score,
    forecast_roles,
    forecast_validator,
    sample_peer_indices,
)
from volnix_traffic.persona import Persona, persona_from_seed
from volnix_traffic.profit import (
    ROLE_SUPPLIER,
    ROLE_VALIDATOR,
    AccountView,
    MarketSnapshot,
    account_view_from_row,
    effective_ant_price,
    qty_affordable,
    quote_ant_ref,
    quote_cost,
    quote_lzn_ref,
)
from volnix_traffic.registry import BotWallet
from volnix_traffic.valuation import (
    MIN_TRADE_PRICE,
    AntValuation,
    ant_floor_supplier,
    ant_value_validator,
    blocks_to_epoch,
    liquidation_wrt,
    lzn_value,
    score_wealth,
    supplier_ant_reference,
    supplier_lot_fraction,
    unsold_decay,
)

MIN_ORDER = 10_000
SCALE = 1_000_000
FEE_PER_TX = 0.02 * SCALE
AVG_TXS_PER_BLOCK = 4.0
# §4.1: per-address activated ≤ ⌊new_L_total/3⌋ (sole/first activator uncapped).
_ACTIVATION_UNLIMITED = 1 << 62
WRT_FEE_RESERVE = int(FEE_PER_TX * 4)
# Requote own order only when the target moved by more than this fraction.
REQUOTE_THRESHOLD = 0.03
# Patient buyers rest their bid this far below break-even when asks are too high.
PATIENT_BID_DISCOUNT = 0.20
# When fuel is critically low, validators may overpay break-even by this fraction.
DEFAULT_SURVIVAL_ANT_PREMIUM = 0.30
SWITCH_FEES_WRT = int(FEE_PER_TX * 3)


def _activation_headroom(activated: int, l_total: int) -> int:
    """Additional micro-LZN activate-able under ⌊L_total/3⌋ (mirrors node lizenz)."""
    activated = int(activated)
    l_total = int(l_total)
    if l_total == 0 and activated == 0:
        return _ACTIVATION_UNLIMITED
    if activated > 0 and l_total == activated:
        return _ACTIVATION_UNLIMITED
    # Others' activated t0; max X with X ≤ ⌊(t0+X)/3⌋ ⇒ X = ⌊t0/2⌋ (O(1), not a t0-loop).
    t0 = max(0, l_total - activated)
    best = t0 // 2
    return max(0, best - activated)


def _side_orders(orderbook: Optional[Dict[str, Any]], address: str, side: str) -> list[Dict[str, Any]]:
    if not orderbook or not address:
        return []
    key = "bids" if side == "BUY" else "asks"
    out: list[Dict[str, Any]] = []
    for raw in orderbook.get(key) or []:
        if raw.get("owner") != address:
            continue
        if int(raw.get("remaining") or 0) <= 0:
            continue
        out.append(raw)
    return out


def _best_ask(orderbook: Optional[Dict[str, Any]], exclude_owner: str = "") -> int:
    asks = [a for a in (orderbook or {}).get("asks") or [] if a.get("owner") != exclude_owner]
    if not asks:
        return 0
    return max(1, int(asks[0].get("price") or 0))


def _best_bid(orderbook: Optional[Dict[str, Any]], exclude_owner: str = "") -> int:
    bids = [b for b in (orderbook or {}).get("bids") or [] if b.get("owner") != exclude_owner]
    if not bids:
        return 0
    return max(1, int(bids[0].get("price") or 0))


def _stale(owned: Sequence[Dict[str, Any]], target: int) -> bool:
    if not owned:
        return False
    px = int(owned[0].get("price") or 0)
    if px <= 0:
        return True
    return abs(px - int(target)) / float(px) > REQUOTE_THRESHOLD


@dataclass
class StrategyProfile:
    """Tactical knobs (copyable by peers). Temperament lives in Persona."""

    b_frac: float = 0.50
    s_frac: float = 0.40
    activate_ratio: float = 1.0
    ask_shade: float = 1.00
    bid_shade: float = 0.95
    desired_role: str = ""

    def copy(self) -> "StrategyProfile":
        return replace(self)


@dataclass(frozen=True)
class StrategyCard:
    address: str
    role: str
    b_frac: float
    s_frac: float
    activate_ratio: float
    ask_shade: float
    bid_shade: float
    desired_role: str
    growth_wrt: int
    expected_wrt: int

    def score(self) -> tuple[int, int]:
        return card_score(self.growth_wrt, self.expected_wrt)


@dataclass
class FlipRequest:
    agent: "EnrichmentAgent"
    new_role: str


@dataclass
class AgentTickResult:
    declared: bool = False
    market: bool = False
    adopted_from: str = ""
    flip: Optional[FlipRequest] = None
    pick: Optional[DeclarePick] = None
    expected_wrt: int = 0
    error: str = ""


def balanced_profile() -> StrategyProfile:
    return StrategyProfile()


class EnrichmentAgent:
    """Independent WRT-maximizing strategy process for one supplier/validator wallet."""

    def __init__(
        self,
        wallet: BotWallet,
        *,
        horizon: int = 12,
        peer_sample_min: int = 5,
        peer_sample_max: int = 10,
        role_flip_margin_wrt: int = 5_000_000,
        flip_confirm_ticks: int = 3,
        flip_epoch_blocks_left: int = 2,
        survival_ant_premium: float = DEFAULT_SURVIVAL_ANT_PREMIUM,
        rng: Optional[random.Random] = None,
        persona: Optional[Persona] = None,
    ) -> None:
        self.wallet = wallet
        self.persona = persona or persona_from_seed(wallet.seed, horizon, genesis=wallet.genesis)
        self.horizon = int(self.persona.horizon_blocks)
        self.peer_sample_min = int(peer_sample_min)
        self.peer_sample_max = int(peer_sample_max)
        self.role_flip_margin_wrt = int(int(role_flip_margin_wrt) * self.persona.inertia)
        self.flip_confirm_ticks = max(1, int(round(int(flip_confirm_ticks) * self.persona.inertia)))
        self.flip_epoch_blocks_left = max(1, int(flip_epoch_blocks_left))
        self.survival_ant_premium = max(0.0, float(survival_ant_premium))
        self.rng = rng or random.Random()
        self.strategy = balanced_profile()
        if wallet.role in (ROLE_SUPPLIER, ROLE_VALIDATOR):
            self.strategy.desired_role = wallet.role
        self.wrt_mark: int = 0
        self.growth_wrt: int = 0
        self.expected_wrt: int = 0
        self.flip_streak: int = 0
        self.flip_target: str = ""
        self.last_pick: Optional[DeclarePick] = None
        self.adopted_from: str = ""
        self._mark_height: int = -1
        # Last valuations, for status / UI.
        self.last_wrt: int = 0
        self.last_liquidation: int = 0
        self.last_ant_value: int = 0
        self.last_ask_floor: int = 0
        # LZN listing clock: height since which inventory has not sold, and last inventory seen.
        self._lzn_listed_at: int = -1
        self._lzn_last_inventory: int = 0
        # Last MsgActivateLZN sent (height, amount); it may still be pending in the mempool.
        self._activation_height: int = -1
        self._pending_activation: int = 0

    def card(self) -> StrategyCard:
        return StrategyCard(
            address=self.wallet.address,
            role=self.wallet.role,
            b_frac=self.strategy.b_frac,
            s_frac=self.strategy.s_frac,
            activate_ratio=self.strategy.activate_ratio,
            ask_shade=self.strategy.ask_shade,
            bid_shade=self.strategy.bid_shade,
            desired_role=self.strategy.desired_role,
            growth_wrt=self.growth_wrt,
            expected_wrt=self.expected_wrt,
        )

    def scout(self, board: Sequence[StrategyCard]) -> Optional[StrategyCard]:
        others = [c for c in board if c.address and c.address != self.wallet.address]
        if not others:
            return None
        idxs = sample_peer_indices(
            len(others), self.peer_sample_min, self.peer_sample_max, self.rng
        )
        if not idxs:
            return None
        sample = [others[i] for i in idxs]
        best = max(sample, key=lambda c: c.score())
        mine = self.card().score()
        if best.score() > mine:
            return best
        return None

    def adopt(self, card: StrategyCard) -> None:
        """Copy tactics only; the persona is innate and never adopted."""
        self.strategy.b_frac = card.b_frac
        self.strategy.s_frac = card.s_frac
        # Capacity race: always max-activate; peer cards cannot teach deactivation.
        self.strategy.activate_ratio = 1.0
        self.strategy.ask_shade = card.ask_shade
        self.strategy.bid_shade = card.bid_shade
        if card.desired_role in (ROLE_SUPPLIER, ROLE_VALIDATOR):
            self.strategy.desired_role = card.desired_role
        self.adopted_from = card.address

    def _update_growth(self, wealth: int, height: int) -> None:
        """Track Δ score wealth (realized WRT weighted over inventory) over the horizon."""
        if self._mark_height < 0:
            self.wrt_mark = wealth
            self._mark_height = height
            self.growth_wrt = 0
            return
        self.growth_wrt = wealth - self.wrt_mark
        if height - self._mark_height >= self.horizon:
            self.wrt_mark = wealth
            self._mark_height = height

    def _ant_valuation(
        self,
        l_i: int,
        snap: MarketSnapshot,
        rivals: Sequence[Rival],
        alpha: Fraction,
        lam: Fraction,
        k: int,
    ) -> AntValuation:
        val = ant_value_validator(
            l_i,
            snap,
            rivals,
            self.persona,
            address=self.wallet.address,
            alpha=alpha,
            lam=lam,
            k=k,
            b_frac=self.strategy.b_frac,
            s_frac=self.strategy.s_frac,
        )
        self.last_ant_value = val.value
        return val

    def should_declare(self, pick: Optional[DeclarePick], ant_price: int) -> bool:
        """Declare only to enter the set, and only if net WRT clears persona tolerance."""
        if pick is None or not pick.enter:
            return False
        entry_cost = quote_cost(pick.f_i, max(1, int(ant_price)))
        return int(pick.expected_wrt) >= -self.persona.declare_tolerance(entry_cost)

    async def tick(
        self,
        client: NodeClient,
        *,
        height: int,
        snap: MarketSnapshot,
        row: Dict[str, Any],
        rivals: Sequence[Rival],
        board: Sequence[StrategyCard],
        alpha: Fraction,
        lam: Fraction,
        k: int,
        n_suppliers: int,
        n_validators: int,
        min_suppliers: int,
        min_validators: int,
        enable_market: bool,
        enable_declare: bool,
        enable_role_flip: bool,
        ant_orderbook: Optional[Dict[str, Any]] = None,
        lzn_orderbook: Optional[Dict[str, Any]] = None,
    ) -> AgentTickResult:
        out = AgentTickResult()
        view = account_view_from_row(row)
        liquidation = liquidation_wrt(
            view, snap, ant_orderbook, lzn_orderbook, horizon=self.horizon
        )
        self.last_wrt = int(view.wrt)
        self.last_liquidation = liquidation
        self._update_growth(score_wealth(view, liquidation), height)
        self.adopted_from = ""

        peer = self.scout(board)
        if peer is not None:
            self.adopt(peer)
            out.adopted_from = peer.address

        forecasts = await asyncio.to_thread(
            forecast_roles,
            view,
            snap,
            list(rivals),
            horizon=self.horizon,
            alpha=alpha,
            lam=lam,
            k=k,
            b_frac=self.strategy.b_frac,
            s_frac=self.strategy.s_frac,
        )
        current = forecasts.get(self.wallet.role) or HorizonForecast(
            role=self.wallet.role, income_wrt=0, cost_wrt=0, risk_wrt=0
        )
        self.expected_wrt = int(self.persona.adjust_income(current.net))
        out.expected_wrt = self.expected_wrt

        alt_role = ROLE_SUPPLIER if self.wallet.role == ROLE_VALIDATOR else ROLE_VALIDATOR
        # A flip moves only WRT to a fresh wallet: the new role starts from cash, and
        # every other holding is left behind (its liquidation value is the cost).
        cash_only = AccountView(
            address=view.address,
            role=alt_role,
            wrt=max(0, int(view.wrt) - SWITCH_FEES_WRT),
        )
        alt_forecasts = await asyncio.to_thread(
            forecast_roles,
            cash_only,
            snap,
            list(rivals),
            horizon=self.horizon,
            alpha=alpha,
            lam=lam,
            k=k,
            b_frac=self.strategy.b_frac,
            s_frac=self.strategy.s_frac,
        )
        alt = alt_forecasts[alt_role]
        switch_cost = max(0, liquidation - int(view.wrt)) + SWITCH_FEES_WRT
        alt_net = int(self.persona.adjust_income(alt.net)) - switch_cost
        if alt_net > self.expected_wrt + self.role_flip_margin_wrt:
            if self.flip_target == alt_role:
                self.flip_streak += 1
            else:
                self.flip_target = alt_role
                self.flip_streak = 1
        else:
            self.flip_streak = 0
            self.flip_target = ""

        # Market + declare before flip so validators never skip mining for a role change.
        try:
            if enable_market:
                out.market = await self._maybe_market(
                    client,
                    view,
                    snap,
                    row,
                    rivals=rivals,
                    alpha=alpha,
                    lam=lam,
                    k=k,
                    ant_orderbook=ant_orderbook,
                    lzn_orderbook=lzn_orderbook,
                )
            if self.wallet.role == ROLE_VALIDATOR and enable_declare:
                ant_price = effective_ant_price(snap)
                pending = (
                    self._pending_activation if self._activation_height == int(snap.height) else 0
                )
                # Stay valid whether or not a pending activation executes first.
                fuel = max(0, int(view.ant) - activation_burn(int(view.lzn_activated), pending, alpha))
                pick = pick_declare(
                    address=self.wallet.address,
                    l_i=view.lzn_activated,
                    ant=fuel,
                    rivals=rivals,
                    alpha=alpha,
                    lam=lam,
                    k=k,
                    subsidy=snap.block_reward,
                    fees=int(FEE_PER_TX * AVG_TXS_PER_BLOCK),
                    ant_price=ant_price,
                    b_frac=self.strategy.b_frac,
                    s_frac=self.strategy.s_frac,
                )
                self.last_pick = pick
                out.pick = pick
                if self.should_declare(pick, ant_price):
                    assert pick is not None
                    out.declared = await actions.declare(
                        client, self.wallet, pick.b_i, pick.s_i
                    )
        except Exception as exc:
            out.error = str(exc)

        if (
            enable_role_flip
            and not self.wallet.genesis
            and self.flip_streak >= self.flip_confirm_ticks
            and blocks_to_epoch(snap) <= self.flip_epoch_blocks_left
            and self._floor_ok(alt_role, n_suppliers, n_validators, min_suppliers, min_validators)
        ):
            out.flip = FlipRequest(agent=self, new_role=alt_role)
        return out

    def _floor_ok(
        self,
        new_role: str,
        n_suppliers: int,
        n_validators: int,
        min_suppliers: int,
        min_validators: int,
    ) -> bool:
        if self.wallet.role == ROLE_SUPPLIER and n_suppliers <= min_suppliers:
            return False
        if self.wallet.role == ROLE_VALIDATOR and n_validators <= min_validators:
            return False
        return new_role in (ROLE_SUPPLIER, ROLE_VALIDATOR)

    async def _maybe_market(
        self,
        client: NodeClient,
        view: AccountView,
        snap: MarketSnapshot,
        row: Dict[str, Any],
        *,
        rivals: Sequence[Rival] = (),
        alpha: Fraction = Fraction(1, 50),
        lam: Fraction = Fraction(1, 3),
        k: int = 150,
        ant_orderbook: Optional[Dict[str, Any]] = None,
        lzn_orderbook: Optional[Dict[str, Any]] = None,
    ) -> bool:
        del row  # freeze/deactivate no longer consulted
        if self.wallet.role == ROLE_VALIDATOR:
            return await self._validator_market(
                client,
                view,
                snap,
                rivals=rivals,
                alpha=alpha,
                lam=lam,
                k=k,
                ant_orderbook=ant_orderbook,
                lzn_orderbook=lzn_orderbook,
            )
        if self.wallet.role != ROLE_SUPPLIER:
            return False
        return await self._supplier_market(
            client,
            view,
            snap,
            rivals=rivals,
            alpha=alpha,
            lam=lam,
            k=k,
            ant_orderbook=ant_orderbook,
            lzn_orderbook=lzn_orderbook,
        )

    async def _post_sell(
        self,
        client: NodeClient,
        *,
        market: str,
        inventory: int,
        lot_frac: float,
        price: int,
        owned: Sequence[Dict[str, Any]],
    ) -> bool:
        rem = sum(int(o.get("remaining") or 0) for o in owned)
        if inventory < MIN_ORDER:
            return False
        need_post = rem <= 0 or _stale(owned, price) or len(owned) > 1
        if not need_post:
            return False
        lot = min(inventory, max(MIN_ORDER, int(inventory * lot_frac)))
        return await self._merge_place(
            client,
            market=market,
            side="SELL",
            amount=lot,
            price=price,
            existing=owned,
        )

    def _typical_validator_lzn(self, snap: MarketSnapshot) -> int:
        return max(0, int(snap.l_total) // max(1, int(snap.n_validators)))

    async def _supplier_market(
        self,
        client: NodeClient,
        view: AccountView,
        snap: MarketSnapshot,
        *,
        rivals: Sequence[Rival] = (),
        alpha: Fraction = Fraction(1, 50),
        lam: Fraction = Fraction(1, 3),
        k: int = 150,
        ant_orderbook: Optional[Dict[str, Any]] = None,
        lzn_orderbook: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """SELL ANT on a sell-through path to the wipe; SELL LZN no lower than its capacity value."""
        did = False
        me = self.wallet.address

        # ANT: any WRT beats a wipe, but sell no cheaper than the time-decayed floor.
        ant_ref = max(1, int(supplier_ant_reference(snap) * self.strategy.ask_shade))
        ant_floor = ant_floor_supplier(ant_ref, snap, int(view.ant), self.persona)
        self.last_ask_floor = ant_floor
        best_ant_bid = _best_bid(ant_orderbook, exclude_owner=me)
        ant_price = best_ant_bid if best_ant_bid >= ant_floor else ant_floor
        if await self._post_sell(
            client,
            market="ANT/WRT",
            inventory=int(view.ant),
            lot_frac=supplier_lot_fraction(snap),
            price=ant_price,
            owned=_side_orders(ant_orderbook, me, "SELL"),
        ):
            did = True

        # LZN: not wiped, so start at what capacity is worth to a typical validator;
        # an ask nobody can pay earns nothing, so it decays while it stays unsold.
        lzn_owned = _side_orders(lzn_orderbook, me, "SELL")
        lzn_inventory = int(view.lzn) + sum(int(o.get("remaining") or 0) for o in lzn_owned)
        height = int(snap.height)
        if lzn_inventory < self._lzn_last_inventory or self._lzn_listed_at < 0:
            self._lzn_listed_at = height
        self._lzn_last_inventory = lzn_inventory
        cap_value = lzn_value(
            self._typical_validator_lzn(snap),
            snap,
            rivals,
            self.persona,
            address="",
            alpha=alpha,
            lam=lam,
            k=k,
        )
        lzn_anchor = max(cap_value, int(quote_lzn_ref(snap) * self.strategy.ask_shade))
        decay = unsold_decay(height - self._lzn_listed_at, self.persona)
        lzn_floor = max(MIN_TRADE_PRICE, int(lzn_anchor * decay))
        best_lzn_bid = _best_bid(lzn_orderbook, exclude_owner=me)
        lzn_price = best_lzn_bid if best_lzn_bid >= lzn_floor else lzn_floor
        if await self._post_sell(
            client,
            market="LZN/WRT",
            inventory=int(view.lzn),
            lot_frac=0.10,
            price=lzn_price,
            owned=lzn_owned,
        ):
            did = True
        return did

    async def _merge_place(
        self,
        client: NodeClient,
        *,
        market: str,
        side: str,
        amount: int,
        price: int,
        existing: Sequence[Dict[str, Any]],
        quote_free: int = 0,
    ) -> bool:
        """Cancel this wallet's open orders on the same side, then post one combined order."""
        extra = max(0, int(amount))
        if extra < MIN_ORDER and len(existing) <= 1:
            return False
        released = 0
        quote_back = 0
        for raw in existing:
            oid = str(raw.get("order_id") or "")
            rem = int(raw.get("remaining") or 0)
            old_px = int(raw.get("price") or 0)
            if not oid or rem <= 0:
                continue
            if await actions.cancel_order(client, self.wallet, oid):
                released += rem
                quote_back += quote_cost(rem, old_px)
        total = extra + released
        if side == "BUY" and price > 0:
            total = min(total, qty_affordable(max(0, quote_free) + quote_back, price))
        if total < MIN_ORDER:
            return released > 0
        return await actions.place_order(
            client,
            self.wallet,
            market=market,
            side=side,
            amount=total,
            price=price,
        )

    def _declare_npv(
        self,
        *,
        address: str,
        l_i: int,
        ant: int,
        rivals: Sequence[Rival],
        alpha: Fraction,
        lam: Fraction,
        k: int,
        snap: MarketSnapshot,
        ant_price: int,
    ) -> bool:
        """Planned capacity is worth buying when its declare would enter with expected_wrt >= 0."""
        if l_i <= 0:
            return False
        pick = pick_declare(
            address=address,
            l_i=l_i,
            ant=ant,
            rivals=rivals,
            alpha=alpha,
            lam=lam,
            k=k,
            subsidy=snap.block_reward,
            fees=int(FEE_PER_TX * AVG_TXS_PER_BLOCK),
            ant_price=max(1, ant_price),
            b_frac=self.strategy.b_frac,
            s_frac=self.strategy.s_frac,
        )
        return pick is not None and pick.expected_wrt >= 0

    def _lzn_buy_npv(
        self,
        view: AccountView,
        snap: MarketSnapshot,
        rivals: Sequence[Rival],
        *,
        alpha: Fraction,
        lam: Fraction,
        k: int,
        delta_lzn: int,
        lzn_price: int,
    ) -> bool:
        """Buy ΔLZN only if horizon WRT net rises (any improvement is enough)."""
        if delta_lzn < MIN_ORDER:
            return False
        fc_now = forecast_validator(
            view,
            snap,
            rivals,
            horizon=self.horizon,
            alpha=alpha,
            lam=lam,
            k=k,
            b_frac=self.strategy.b_frac,
            s_frac=self.strategy.s_frac,
        )
        after = AccountView(
            address=view.address,
            role=view.role,
            wrt=max(0, int(view.wrt) - quote_cost(delta_lzn, max(1, lzn_price))),
            lzn=int(view.lzn) + int(delta_lzn),
            lzn_activated=int(view.lzn_activated),
            ant=int(view.ant),
        )
        fc_after = forecast_validator(
            after,
            snap,
            rivals,
            horizon=self.horizon,
            alpha=alpha,
            lam=lam,
            k=k,
            b_frac=self.strategy.b_frac,
            s_frac=self.strategy.s_frac,
        )
        return fc_after.net > fc_now.net

    def _lzn_joint_npv(
        self,
        *,
        view: AccountView,
        snap: MarketSnapshot,
        rivals: Sequence[Rival],
        alpha: Fraction,
        lam: Fraction,
        k: int,
        delta_lzn: int,
        lzn_price: int,
        ant_price: int,
    ) -> bool:
        """BUY LZN when net improves, or planned activate+fuel has expected_wrt >= 0."""
        if delta_lzn < MIN_ORDER:
            return False
        cost_lzn = quote_cost(delta_lzn, max(1, lzn_price))
        if int(view.wrt) < cost_lzn + WRT_FEE_RESERVE:
            return False
        L_new = int(view.lzn_activated) + int(view.lzn) + int(delta_lzn)
        remaining = int(view.wrt) - cost_lzn - WRT_FEE_RESERVE
        ant_bought = qty_affordable(remaining, max(1, ant_price))
        ant_total = int(view.ant) + ant_bought
        if self._lzn_buy_npv(
            view,
            snap,
            rivals,
            alpha=alpha,
            lam=lam,
            k=k,
            delta_lzn=delta_lzn,
            lzn_price=lzn_price,
        ):
            return True
        return self._declare_npv(
            address=view.address,
            l_i=L_new,
            ant=ant_total,
            rivals=rivals,
            alpha=alpha,
            lam=lam,
            k=k,
            snap=snap,
            ant_price=ant_price,
        )

    def fuel_bid(
        self,
        valuation: AntValuation,
        snap: MarketSnapshot,
        best_ask: int,
        *,
        survival: bool = False,
    ) -> int:
        """Cross an ask at or below the max payable price; else rest a bid under it.

        Normally max = break-even. When ``survival`` (fuel critically low), max rises
        by ``survival_ant_premium`` so the bot can overpay up to ~30% rather than
        strand the chain.
        """
        if valuation.value < MIN_TRADE_PRICE:
            return 0
        ceiling = int(valuation.value * (1.0 + self.survival_ant_premium)) if survival else valuation.value
        ceiling = max(ceiling, valuation.value)
        if MIN_TRADE_PRICE <= best_ask <= ceiling:
            return best_ask
        resting = max(
            MIN_TRADE_PRICE,
            int(ceiling * (1.0 - PATIENT_BID_DISCOUNT * self.persona.patience)),
        )
        if best_ask <= 0:
            # Empty book: open near the market reference, never above the ceiling.
            ref = max(MIN_TRADE_PRICE, int(quote_ant_ref(snap) * self.strategy.bid_shade))
            return min(resting, ref) if not survival else min(max(resting, ref), ceiling)
        return resting

    async def _validator_market(
        self,
        client: NodeClient,
        view: AccountView,
        snap: MarketSnapshot,
        *,
        rivals: Sequence[Rival] = (),
        alpha: Fraction = Fraction(1, 50),
        lam: Fraction = Fraction(1, 3),
        k: int = 150,
        ant_orderbook: Optional[Dict[str, Any]] = None,
        lzn_orderbook: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Activate free LZN → BUY ANT up to break-even → BUY LZN up to capacity value."""
        did = False
        me = self.wallet.address
        free = int(view.lzn)
        activated = int(view.lzn_activated)
        ant = int(view.ant)
        wrt = int(view.wrt)

        room = _activation_headroom(activated, int(snap.l_total))

        # C1: activation widens the declare ceiling but raises f_i = ⌊α·L_i⌋, so only
        # activate once per height and never when fuel would not cover the new f_i.
        if (
            free >= MIN_ORDER
            and room >= MIN_ORDER
            and self._activation_height != int(snap.height)
        ):
            amt = min(free, room)
            # Already dry or would go dry after activate → skip (do not dig the hole deeper).
            if ant > entry_burn(activated + amt, alpha):
                if await actions.activate_lzn(client, self.wallet, amt):
                    did = True
                    self._activation_height = int(snap.height)
                    self._pending_activation = amt
                    free -= amt
                    activated += amt
                    room = _activation_headroom(activated, int(snap.l_total) + amt)

        # A2: fuel for the persona's horizon; survival mode may overpay up to +30%.
        valuation = self._ant_valuation(activated, snap, rivals, alpha, lam, k)
        best_ask = _best_ask(ant_orderbook, exclude_owner=me)
        ant_buys = _side_orders(ant_orderbook, me, "BUY")
        ant_open = sum(int(o.get("remaining") or 0) for o in ant_buys)
        held = ant + ant_open
        f_i = entry_burn(activated, alpha)
        critical = max(f_i + 1, valuation.burn_per_block if valuation.burn_per_block > 0 else f_i + 1)
        survival = activated > 0 and held < critical
        ant_price = self.fuel_bid(valuation, snap, best_ask, survival=survival)
        spendable = self.persona.spendable(wrt, WRT_FEE_RESERVE)
        lot = 0
        if activated > 0 and ant_price > 0 and valuation.burn_per_block > 0:
            target = valuation.burn_per_block * max(1, self.horizon)
            need = max(0, target - held)
            lot = min(need, qty_affordable(spendable, ant_price))
        stale_bid = bool(ant_buys) and ant_price > 0 and _stale(ant_buys, ant_price)
        if lot >= MIN_ORDER or len(ant_buys) > 1 or stale_bid:
            extra = lot if lot >= MIN_ORDER else 0
            if await self._merge_place(
                client,
                market="ANT/WRT",
                side="BUY",
                amount=extra,
                price=ant_price,
                existing=ant_buys,
                quote_free=spendable,
            ):
                did = True
                ant += extra
                wrt -= quote_cost(extra, ant_price)

        # B2: LZN only while its price is below what extra capacity earns in WRT.
        cap_value = lzn_value(
            activated + free,
            snap,
            rivals,
            self.persona,
            address=me,
            alpha=alpha,
            lam=lam,
            k=k,
        )
        lzn_book_ask = _best_ask(lzn_orderbook, exclude_owner=me)
        if lzn_book_ask > 0:
            lzn_price = lzn_book_ask
        else:
            lzn_price = max(1, min(int(quote_lzn_ref(snap) * self.strategy.bid_shade), cap_value))
        lzn_buys = _side_orders(lzn_orderbook, me, "BUY")
        lzn_open = sum(int(o.get("remaining") or 0) for o in lzn_buys)
        room_left = room - lzn_open
        lzn_lot = 0
        lzn_spare = self.persona.spendable(wrt, WRT_FEE_RESERVE)
        if activated > 0 and valuation.burn_per_block > 0 and ant_price > 0:
            # Keep enough WRT to fuel the capacity we already have.
            fuel_need = max(0, valuation.burn_per_block * max(1, self.horizon) - ant)
            lzn_spare -= quote_cost(fuel_need, ant_price)
        if (
            cap_value >= lzn_price
            and room_left >= MIN_ORDER
            and lzn_spare >= quote_cost(MIN_ORDER, lzn_price)
        ):
            n_v = max(1, int(snap.n_validators))
            fair_share = max(MIN_ORDER, int(snap.l_total) // n_v)
            denom = float(alpha) + float(lam)
            effective_ant = ant + max(0, qty_affordable(lzn_spare, max(1, ant_price or lzn_price)))
            max_l_for_ant = int(effective_ant / denom) if denom > 0 and effective_ant > 0 else 0
            room_for_ant = max(0, max_l_for_ant - activated - free - lzn_open)
            if activated + free <= 0:
                room_for_ant = max(
                    room_for_ant, min(SCALE, room_left, qty_affordable(lzn_spare, lzn_price))
                )
            if room_for_ant >= MIN_ORDER:
                view_now = AccountView(
                    address=view.address,
                    role=view.role,
                    wrt=wrt,
                    lzn=free,
                    lzn_activated=activated,
                    ant=ant,
                )
                trials = sorted(
                    {
                        MIN_ORDER,
                        SCALE,
                        min(max(fair_share - lzn_open, MIN_ORDER), room_for_ant),
                        room_for_ant,
                    }
                )
                for trial in trials:
                    candidate = min(room_left, qty_affordable(lzn_spare, lzn_price), trial)
                    if candidate < MIN_ORDER:
                        continue
                    if self._lzn_joint_npv(
                        view=view_now,
                        snap=snap,
                        rivals=rivals,
                        alpha=alpha,
                        lam=lam,
                        k=k,
                        delta_lzn=candidate,
                        lzn_price=lzn_price,
                        ant_price=max(1, ant_price or effective_ant_price(snap)),
                    ):
                        lzn_lot = candidate
        if lzn_lot >= MIN_ORDER or len(lzn_buys) > 1:
            extra = lzn_lot if lzn_lot >= MIN_ORDER else 0
            if await self._merge_place(
                client,
                market="LZN/WRT",
                side="BUY",
                amount=extra,
                price=lzn_price,
                existing=lzn_buys,
                quote_free=max(0, lzn_spare),
            ):
                did = True
        return did
