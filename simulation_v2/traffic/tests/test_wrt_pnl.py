"""WRT P&L: wealth_wrt, break-even fuel pricing, persona declare tolerance, growth."""

from __future__ import annotations

import sys
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from volnix_traffic.agent import (
    SCALE,
    EnrichmentAgent,
)
from volnix_traffic.enrichment import forecast_validator, wealth_wrt
from volnix_traffic.persona import balanced_persona
from volnix_traffic.profit import (
    ROLE_SUPPLIER,
    ROLE_VALIDATOR,
    AccountView,
    MarketSnapshot,
)
from volnix_traffic.registry import KIND_ENRICHMENT, BotWallet
from volnix_traffic.valuation import ant_floor_supplier, ant_value_validator

ALPHA = Fraction(1, 50)
LAM = Fraction(1, 3)
BALANCED = balanced_persona()


def _wallet(role: str = ROLE_VALIDATOR, address: str = "volnix1val") -> BotWallet:
    return BotWallet(
        seed="v0",
        address=address,
        role=role,
        kind=KIND_ENRICHMENT,
        verified=True,
    )


def _snap(**kwargs) -> MarketSnapshot:
    base = dict(
        height=100,
        ant_price=50 * SCALE,
        lzn_price=100 * SCALE,
        l_total=SCALE,
        n_validators=1,
        block_reward=50 * SCALE,
        lambda_f=1.0 / 3.0,
        epoch_blocks=10_080,
    )
    base.update(kwargs)
    return MarketSnapshot(**base)


def _value(snap: MarketSnapshot, l_i: int = SCALE) -> int:
    return ant_value_validator(
        l_i, snap, [], BALANCED, address="volnix1val", alpha=ALPHA, lam=LAM, k=150
    ).value


def test_wealth_wrt_marks_inventory():
    acc = AccountView(
        address="a",
        role=ROLE_VALIDATOR,
        wrt=1_000,
        ant=100,
        lzn=2,
        lzn_activated=3,
    )
    snap = _snap(ant_price=10 * SCALE, lzn_price=20 * SCALE)
    # cost = qty * price // SCALE
    assert wealth_wrt(acc, snap) == 1_000 + (100 * 10 * SCALE) // SCALE + ((2 + 3) * 20 * SCALE) // SCALE


def test_forecast_validator_without_lzn_charges_lzn_price():
    rich = AccountView(
        address="volnix1v",
        role=ROLE_VALIDATOR,
        wrt=200 * SCALE,
        lzn=0,
        lzn_activated=0,
        ant=2 * SCALE,
    )
    snap = _snap(ant_price=SCALE, lzn_price=100 * SCALE)
    fc = forecast_validator(
        rich,
        snap,
        rivals=[],
        horizon=12,
        alpha=ALPHA,
        lam=LAM,
        k=150,
        b_frac=0.5,
        s_frac=0.4,
    )
    assert fc.cost_wrt == 100 * SCALE  # 1 LZN at 100 WRT
    assert fc.enter is True

    poor = AccountView(
        address="volnix1poor",
        role=ROLE_VALIDATOR,
        wrt=10,  # cannot afford 1 LZN
        lzn=0,
        lzn_activated=0,
        ant=2 * SCALE,
    )
    miss = forecast_validator(
        poor,
        snap,
        rivals=[],
        horizon=12,
        alpha=ALPHA,
        lam=LAM,
        k=150,
        b_frac=0.5,
        s_frac=0.4,
    )
    assert miss.enter is False
    assert miss.cost_wrt == 0
    assert miss.net == 0


def test_forecast_validator_does_not_clamp_negative_net():
    """Very expensive ANT can make entered declare net negative — must not clamp to 0."""
    acc = AccountView(
        address="volnix1v",
        role=ROLE_VALIDATOR,
        wrt=10 * SCALE,
        lzn_activated=SCALE,
        ant=2 * SCALE,
    )
    # ant_price huge vs block reward → burn costs dominate
    snap = _snap(ant_price=10_000 * SCALE, lzn_price=SCALE, block_reward=50 * SCALE)
    fc = forecast_validator(
        acc,
        snap,
        rivals=[],
        horizon=12,
        alpha=ALPHA,
        lam=LAM,
        k=150,
        b_frac=0.5,
        s_frac=0.4,
    )
    if fc.enter:
        assert fc.net < 0


def test_growth_tracks_score_wealth_delta():
    ag = EnrichmentAgent(_wallet(), persona=BALANCED)
    snap = _snap(ant_price=100 * SCALE, lzn_price=SCALE)
    view0 = AccountView(address="volnix1val", role=ROLE_VALIDATOR, wrt=SCALE, ant=0)
    ag._update_growth(wealth_wrt(view0, snap), height=1)
    assert ag.growth_wrt == 0
    view1 = AccountView(address="volnix1val", role=ROLE_VALIDATOR, wrt=SCALE, ant=50_000)
    ag._update_growth(wealth_wrt(view1, snap), height=2)
    assert ag.growth_wrt == (50_000 * 100 * SCALE) // SCALE


@pytest.mark.asyncio
async def test_supplier_ask_follows_sell_through_floor():
    """Early in the epoch the ask stays near the reference; no fixed reservation cap."""
    wallet = BotWallet(
        seed="s0",
        address="volnix1sup",
        role=ROLE_SUPPLIER,
        kind=KIND_ENRICHMENT,
        verified=True,
    )
    ag = EnrichmentAgent(wallet, persona=BALANCED)
    ag.strategy.ask_shade = 2.0
    view = AccountView(address="volnix1sup", role=ROLE_SUPPLIER, wrt=SCALE, ant=100_000)
    snap = _snap(ant_price=0, last_ant_price=100 * SCALE, n_suppliers=1)
    client = AsyncMock()
    with patch("volnix_traffic.agent.actions.place_order", new_callable=AsyncMock) as place:
        place.return_value = True
        ok = await ag._maybe_market(client, view, snap, {})
    assert ok is True
    px = place.await_args.kwargs["price"]
    assert px == ant_floor_supplier(200 * SCALE, snap, 100_000, BALANCED)
    assert 190 * SCALE < px <= 200 * SCALE


@pytest.mark.asyncio
async def test_validator_crosses_ask_below_break_even():
    ag = EnrichmentAgent(_wallet(), persona=BALANCED)
    view = AccountView(
        address="volnix1val",
        role=ROLE_VALIDATOR,
        wrt=100 * SCALE,
        lzn=0,
        lzn_activated=SCALE,
        ant=0,
    )
    snap = _snap(ant_price=10 * SCALE)
    value = _value(snap)
    assert value > 0
    ask_px = value // 2
    book = {
        "asks": [{"order_id": "a1", "owner": "volnix1sup", "price": ask_px, "remaining": SCALE}],
        "bids": [],
    }
    client = AsyncMock()
    with patch("volnix_traffic.agent.actions.place_order", new_callable=AsyncMock) as place:
        place.return_value = True
        ok = await ag._maybe_market(client, view, snap, {}, ant_orderbook=book)
    assert ok is True
    first = place.await_args_list[0].kwargs
    assert first["market"] == "ANT/WRT"
    assert first["side"] == "BUY"
    assert first["price"] == ask_px


@pytest.mark.asyncio
async def test_validator_never_pays_above_break_even():
    """With ample fuel, an ask above break-even is not crossed."""
    ag = EnrichmentAgent(_wallet(), persona=BALANCED)
    # Enough ANT that survival mode stays off.
    view = AccountView(
        address="volnix1val",
        role=ROLE_VALIDATOR,
        wrt=10_000 * SCALE,
        lzn=0,
        lzn_activated=SCALE,
        ant=SCALE,
    )
    snap = _snap(ant_price=10 * SCALE)
    value = _value(snap)
    ask_px = value * 3
    book = {
        "asks": [{"order_id": "a1", "owner": "volnix1sup", "price": ask_px, "remaining": SCALE}],
        "bids": [],
    }
    client = AsyncMock()
    with patch("volnix_traffic.agent.actions.place_order", new_callable=AsyncMock) as place:
        place.return_value = True
        await ag._maybe_market(client, view, snap, {}, ant_orderbook=book)
    ant_buys = [c for c in place.await_args_list if c.kwargs.get("market") == "ANT/WRT"]
    assert ant_buys
    assert all(c.kwargs["price"] <= value for c in ant_buys)


@pytest.mark.asyncio
async def test_validator_survival_may_overpay_up_to_premium():
    """Critically low fuel: cross an ask up to break-even × (1 + premium)."""
    ag = EnrichmentAgent(_wallet(), persona=BALANCED, survival_ant_premium=0.30)
    view = AccountView(
        address="volnix1val",
        role=ROLE_VALIDATOR,
        wrt=10_000 * SCALE,
        lzn=0,
        lzn_activated=SCALE,
        ant=0,
    )
    snap = _snap(ant_price=10 * SCALE)
    value = _value(snap)
    ask_px = int(value * 1.2)
    book = {
        "asks": [{"order_id": "a1", "owner": "volnix1sup", "price": ask_px, "remaining": SCALE}],
        "bids": [],
    }
    client = AsyncMock()
    with patch("volnix_traffic.agent.actions.place_order", new_callable=AsyncMock) as place:
        place.return_value = True
        await ag._maybe_market(client, view, snap, {}, ant_orderbook=book)
    ant_buys = [c for c in place.await_args_list if c.kwargs.get("market") == "ANT/WRT"]
    assert ant_buys
    assert ant_buys[0].kwargs["price"] == ask_px
    assert ask_px <= int(value * 1.30)


@pytest.mark.asyncio
async def test_validator_skips_ant_when_declare_cannot_pay():
    """No subsidy and no fees worth burning for → fuel is worth 0 WRT → no ANT buy."""
    ag = EnrichmentAgent(_wallet(), persona=BALANCED)
    view = AccountView(
        address="volnix1val",
        role=ROLE_VALIDATOR,
        wrt=100 * SCALE,
        lzn=0,
        lzn_activated=SCALE,
        ant=0,
    )
    snap = _snap(ant_price=50 * SCALE, block_reward=0)
    client = AsyncMock()
    with (
        patch("volnix_traffic.agent.FEE_PER_TX", 0),
        patch("volnix_traffic.valuation.FEE_PER_TX", 0),
        patch("volnix_traffic.agent.actions.place_order", new_callable=AsyncMock) as place,
    ):
        place.return_value = True
        await ag._maybe_market(client, view, snap, {})
    ant_buys = [
        c
        for c in place.await_args_list
        if c.kwargs.get("market") == "ANT/WRT" and c.kwargs.get("amount", 0) > 0
    ]
    assert ant_buys == []


async def _tick_with_pick(ag: EnrichmentAgent, pick) -> object:
    snap = _snap()
    row = {
        "address": "volnix1val",
        "role": ROLE_VALIDATOR,
        "wrt": 10 * SCALE,
        "ant": SCALE,
        "lzn": 0,
        "lzn_activated": SCALE,
    }
    client = AsyncMock()
    with (
        patch("volnix_traffic.agent.pick_declare", return_value=pick),
        patch("volnix_traffic.agent.actions.declare", new_callable=AsyncMock) as decl,
        patch.object(ag, "_maybe_market", new_callable=AsyncMock, return_value=False),
    ):
        decl.return_value = True
        out = await ag.tick(
            client,
            height=1,
            snap=snap,
            row=row,
            rivals=[],
            board=[],
            alpha=ALPHA,
            lam=LAM,
            k=150,
            n_suppliers=2,
            n_validators=2,
            min_suppliers=1,
            min_validators=1,
            enable_market=False,
            enable_declare=True,
            enable_role_flip=False,
        )
    return out


@pytest.mark.asyncio
async def test_aggressive_declares_small_loss_conservative_does_not():
    from volnix_traffic.compete import DeclarePick

    # f_i = 0.02 ANT at 50 WRT/ANT → entry cost 1 WRT; loss of 0.5 WRT per block.
    pick = DeclarePick(b_i=1, s_i=1, enter=True, expected_wrt=-SCALE // 2, f_i=20_000)
    aggressive = replace(BALANCED, archetype="aggressive", risk_aversion=0.1)
    conservative = replace(BALANCED, archetype="conservative", risk_aversion=0.9)

    out_a = await _tick_with_pick(EnrichmentAgent(_wallet(), persona=aggressive), pick)
    out_c = await _tick_with_pick(EnrichmentAgent(_wallet(), persona=conservative), pick)
    assert out_a.declared is True
    assert out_c.declared is False


@pytest.mark.asyncio
async def test_no_declare_when_package_cannot_enter_set():
    """f_i burns even outside the set, so a non-entering declare only loses WRT."""
    from volnix_traffic.compete import DeclarePick

    pick = DeclarePick(b_i=1, s_i=1, enter=False, expected_wrt=-1, f_i=20_000)
    out = await _tick_with_pick(EnrichmentAgent(_wallet(), persona=BALANCED), pick)
    assert out.declared is False


@pytest.mark.asyncio
async def test_tick_declares_before_flip_request():
    """Flip must not skip declare: both can appear on the same tick result."""
    from volnix_traffic.compete import DeclarePick

    wallet = BotWallet(
        seed="v0",
        address="volnix1val",
        role=ROLE_VALIDATOR,
        kind=KIND_ENRICHMENT,
        verified=True,
        genesis=False,
    )
    ag = EnrichmentAgent(wallet, persona=BALANCED)
    ag.flip_confirm_ticks = 1
    ag.flip_streak = 1
    ag.flip_target = ROLE_SUPPLIER
    ag.role_flip_margin_wrt = -10**18  # any alt forecast wins
    snap = _snap()
    row = {
        "address": "volnix1val",
        "role": ROLE_VALIDATOR,
        "wrt": 10 * SCALE,
        "ant": SCALE,
        "lzn": 0,
        "lzn_activated": SCALE,
    }
    pick = DeclarePick(b_i=1, s_i=1, enter=True, expected_wrt=1, f_i=20_000)
    client = AsyncMock()
    with (
        patch("volnix_traffic.agent.pick_declare", return_value=pick),
        patch("volnix_traffic.agent.actions.declare", new_callable=AsyncMock) as decl,
        patch.object(ag, "_maybe_market", new_callable=AsyncMock, return_value=False),
        patch(
            "volnix_traffic.agent.forecast_roles",
            return_value={
                ROLE_VALIDATOR: type("F", (), {"net": 0})(),
                ROLE_SUPPLIER: type("F", (), {"net": 1_000_000})(),
            },
        ),
    ):
        decl.return_value = True
        from dataclasses import replace as dc_replace

        # Near epoch end so role-change window is open.
        snap_near = dc_replace(snap, height=106, epoch_blocks=108)
        out = await ag.tick(
            client,
            height=106,
            snap=snap_near,
            row=row,
            rivals=[],
            board=[],
            alpha=ALPHA,
            lam=LAM,
            k=150,
            n_suppliers=2,
            n_validators=2,
            min_suppliers=1,
            min_validators=1,
            enable_market=False,
            enable_declare=True,
            enable_role_flip=True,
        )
    assert out.declared is True
    assert out.flip is not None
    assert out.flip.new_role == ROLE_SUPPLIER
    decl.assert_awaited_once()


@pytest.mark.asyncio
async def test_flip_forecast_starts_from_cash_and_ignores_illiquid_holdings():
    """Unsellable LZN is abandoned on flip (cost 0); the new role is forecast from WRT only."""
    wallet = BotWallet(seed="s9", address="volnix1sup", role=ROLE_SUPPLIER, kind=KIND_ENRICHMENT)
    ag = EnrichmentAgent(wallet, persona=BALANCED)
    seen = []

    def fake_forecast(view, *args, **kwargs):
        seen.append(view)
        net = 1_000 * SCALE if view.lzn == 0 and view.ant == 0 else 0
        return {
            ROLE_VALIDATOR: type("F", (), {"net": net})(),
            ROLE_SUPPLIER: type("F", (), {"net": 0})(),
        }

    row = {
        "address": "volnix1sup",
        "role": ROLE_SUPPLIER,
        "wrt": 5 * SCALE,
        "ant": 0,
        "lzn": 44 * SCALE,
        "lzn_activated": 0,
    }
    with patch("volnix_traffic.agent.forecast_roles", side_effect=fake_forecast):
        await ag.tick(
            AsyncMock(),
            height=1,
            snap=_snap(lzn_price=226 * SCALE),
            row=row,
            rivals=[],
            board=[],
            alpha=ALPHA,
            lam=LAM,
            k=150,
            n_suppliers=5,
            n_validators=1,
            min_suppliers=1,
            min_validators=1,
            enable_market=False,
            enable_declare=False,
            enable_role_flip=True,
            lzn_orderbook={"bids": [], "asks": []},
        )
    cash_views = [v for v in seen if v.lzn == 0 and v.ant == 0]
    assert cash_views and cash_views[0].role == ROLE_VALIDATOR
    assert ag.flip_target == ROLE_VALIDATOR
    assert ag.flip_streak == 1


def test_declare_npv_allows_any_non_negative_expected_wrt():
    from volnix_traffic.compete import DeclarePick

    ag = EnrichmentAgent(_wallet())
    snap = _snap()
    with patch(
        "volnix_traffic.agent.pick_declare",
        return_value=DeclarePick(b_i=1, s_i=1, enter=False, expected_wrt=0, f_i=20_000),
    ):
        assert ag._declare_npv(
            address="volnix1val",
            l_i=SCALE,
            ant=SCALE,
            rivals=[],
            alpha=ALPHA,
            lam=LAM,
            k=150,
            snap=snap,
            ant_price=50 * SCALE,
        )


def test_declare_npv_rejects_negative_expected_wrt():
    from volnix_traffic.compete import DeclarePick

    ag = EnrichmentAgent(_wallet())
    snap = _snap()
    with patch(
        "volnix_traffic.agent.pick_declare",
        return_value=DeclarePick(b_i=1, s_i=1, enter=True, expected_wrt=-1, f_i=20_000),
    ):
        assert not ag._declare_npv(
            address="volnix1val",
            l_i=SCALE,
            ant=SCALE,
            rivals=[],
            alpha=ALPHA,
            lam=LAM,
            k=150,
            snap=snap,
            ant_price=50 * SCALE,
        )
