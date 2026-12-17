"""WRT ops matrix: supplier LZN sell, joint LZN buy, activate gate, ANT hold."""

from __future__ import annotations

import sys
from fractions import Fraction
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from volnix_traffic.agent import (
    MIN_ORDER,
    SCALE,
    EnrichmentAgent,
)
from volnix_traffic.persona import balanced_persona
from volnix_traffic.profit import (
    ROLE_SUPPLIER,
    ROLE_VALIDATOR,
    AccountView,
    MarketSnapshot,
    ProfitStrategy,
)
from volnix_traffic.registry import KIND_ENRICHMENT, BotWallet
from volnix_traffic.valuation import ant_floor_supplier

ALPHA = Fraction(1, 50)
LAM = Fraction(1, 3)
BALANCED = balanced_persona()


def _snap(**kwargs) -> MarketSnapshot:
    base = dict(
        height=100,
        ant_price=50 * SCALE,
        lzn_price=100 * SCALE,
        l_total=SCALE,
        n_validators=1,
        n_suppliers=2,
        block_reward=50 * SCALE,
        lambda_f=1.0 / 3.0,
        epoch_blocks=10_080,
        ant_sold_hint=50 * SCALE,
    )
    base.update(kwargs)
    return MarketSnapshot(**base)


def _supplier() -> EnrichmentAgent:
    return EnrichmentAgent(
        BotWallet(
            seed="s0",
            address="volnix1sup",
            role=ROLE_SUPPLIER,
            kind=KIND_ENRICHMENT,
            verified=True,
        ),
        persona=BALANCED,
    )


def _validator() -> EnrichmentAgent:
    return EnrichmentAgent(
        BotWallet(
            seed="v0",
            address="volnix1val",
            role=ROLE_VALIDATOR,
            kind=KIND_ENRICHMENT,
            verified=True,
        ),
        persona=BALANCED,
    )


@pytest.mark.asyncio
async def test_supplier_sells_free_lzn():
    ag = _supplier()
    view = AccountView(
        address="volnix1sup",
        role=ROLE_SUPPLIER,
        wrt=SCALE,
        ant=0,
        lzn=10 * SCALE,
    )
    client = AsyncMock()
    with patch("volnix_traffic.agent.actions.place_order", new_callable=AsyncMock) as place:
        place.return_value = True
        ok = await ag._maybe_market(client, view, _snap(lzn_price=150 * SCALE), {})
    assert ok is True
    place.assert_awaited()
    kwargs = place.await_args.kwargs
    assert kwargs["market"] == "LZN/WRT"
    assert kwargs["side"] == "SELL"
    assert kwargs["amount"] >= MIN_ORDER
    assert kwargs["price"] >= 1


async def _ant_ask(ag: EnrichmentAgent, view: AccountView, snap: MarketSnapshot, book=None):
    client = AsyncMock()
    with (
        patch("volnix_traffic.agent.actions.cancel_order", new_callable=AsyncMock) as cancel,
        patch("volnix_traffic.agent.actions.place_order", new_callable=AsyncMock) as place,
    ):
        cancel.return_value = True
        place.return_value = True
        await ag._maybe_market(client, view, snap, {}, ant_orderbook=book)
    sells = [
        c
        for c in place.await_args_list
        if c.kwargs.get("market") == "ANT/WRT" and c.kwargs.get("side") == "SELL"
    ]
    return sells


@pytest.mark.asyncio
async def test_supplier_ask_decays_toward_epoch_wipe():
    """Unsold ANT burns at the boundary: the ask and the offered share move toward a sale."""
    ag = _supplier()
    view = AccountView(address="volnix1sup", role=ROLE_SUPPLIER, wrt=SCALE, ant=100_000)
    early = await _ant_ask(ag, view, _snap(ant_price=0, lzn_price=0, last_ant_price=40 * SCALE, height=10))
    late = await _ant_ask(
        ag, view, _snap(ant_price=0, lzn_price=0, last_ant_price=40 * SCALE, height=10_070)
    )
    assert early and late
    assert late[0].kwargs["price"] < early[0].kwargs["price"]
    assert late[0].kwargs["amount"] > early[0].kwargs["amount"]


@pytest.mark.asyncio
async def test_supplier_keeps_ask_when_target_unchanged():
    """Own ask already at target → no cancel/requote churn."""
    ag = _supplier()
    view = AccountView(address="volnix1sup", role=ROLE_SUPPLIER, wrt=SCALE, ant=100_000)
    snap = _snap(ant_price=0, lzn_price=0, last_ant_price=40 * SCALE, height=10)
    first = await _ant_ask(ag, view, snap)
    px = first[0].kwargs["price"]
    book = {
        "asks": [{"order_id": "o1", "owner": "volnix1sup", "price": px, "remaining": 10_000}],
        "bids": [],
    }
    again = await _ant_ask(ag, view, snap, book)
    assert again == []


@pytest.mark.asyncio
async def test_validator_joint_lzn_buy_when_ant_zero():
    ag = _validator()
    view = AccountView(
        address="volnix1val",
        role=ROLE_VALIDATOR,
        wrt=200 * SCALE,
        lzn=0,
        lzn_activated=0,
        ant=0,
    )
    client = AsyncMock()
    with (
        patch("volnix_traffic.agent.actions.activate_lzn", new_callable=AsyncMock) as act,
        patch("volnix_traffic.agent.actions.place_order", new_callable=AsyncMock) as place,
    ):
        act.return_value = True
        place.return_value = True
        ok = await ag._maybe_market(
            client,
            view,
            _snap(lzn_price=1 * SCALE, ant_price=1 * SCALE, l_total=SCALE, n_validators=1),
            {},
        )
    assert ok is True
    lzn_buys = [
        c
        for c in place.await_args_list
        if c.kwargs.get("market") == "LZN/WRT" and c.kwargs.get("side") == "BUY" and c.kwargs.get("amount", 0) > 0
    ]
    assert lzn_buys
    assert lzn_buys[0].kwargs["amount"] >= MIN_ORDER


@pytest.mark.asyncio
async def test_activate_free_lzn_when_fuel_covers_new_fi():
    """Free LZN activates without NPV, but only if ANT still covers the new f_i."""
    ag = _validator()
    # f_i after +1 LZN = ⌊α·SCALE⌋ = 20_000; ant must stay strictly above that.
    view = AccountView(
        address="volnix1val",
        role=ROLE_VALIDATOR,
        wrt=100,  # cannot buy corridor fuel
        lzn=SCALE,
        lzn_activated=0,
        ant=30_000,
    )
    client = AsyncMock()
    with (
        patch("volnix_traffic.agent.actions.activate_lzn", new_callable=AsyncMock) as act,
        patch("volnix_traffic.agent.actions.place_order", new_callable=AsyncMock) as place,
    ):
        act.return_value = True
        place.return_value = True
        await ag._maybe_market(
            client,
            view,
            _snap(ant_price=50 * SCALE, lzn_price=100 * SCALE, l_total=0),
            {},
        )
    act.assert_awaited_once()
    assert act.await_args.args[2] == SCALE


@pytest.mark.asyncio
async def test_activate_skipped_when_ant_cannot_cover_new_fi():
    ag = _validator()
    view = AccountView(
        address="volnix1val",
        role=ROLE_VALIDATOR,
        wrt=100 * SCALE,
        lzn=SCALE,
        lzn_activated=0,
        ant=0,
    )
    client = AsyncMock()
    with patch("volnix_traffic.agent.actions.activate_lzn", new_callable=AsyncMock) as act:
        act.return_value = True
        await ag._maybe_market(
            client,
            view,
            _snap(ant_price=50 * SCALE, lzn_price=100 * SCALE, l_total=0),
            {},
        )
    act.assert_not_awaited()


def test_best_first_role_uses_horizon_forecast():
    strat = ProfitStrategy()
    snap = _snap(ant_price=1 * SCALE, lzn_price=1 * SCALE)
    rich = AccountView(address="a", role="citizen", wrt=100 * SCALE, lzn=SCALE, ant=2 * SCALE)
    role = strat.best_first_role(rich, snap, alpha=ALPHA, lam=LAM, k=150)
    assert role in (ROLE_SUPPLIER, ROLE_VALIDATOR)
    cached = strat.get_cached_roi("a")
    assert cached is not None
    assert ROLE_VALIDATOR in cached and ROLE_SUPPLIER in cached


@pytest.mark.asyncio
async def test_supplier_empty_book_asks_floor_from_private_reference():
    """No book mid / last trade → floor anchored on private reference × ask_shade."""
    from volnix_traffic.profit import private_ant_value

    ag = _supplier()
    ag.strategy.ask_shade = 1.0
    view = AccountView(address="volnix1sup", role=ROLE_SUPPLIER, wrt=SCALE, ant=100_000)
    snap = _snap(ant_price=0, lzn_price=0, last_ant_price=0)
    expected = ant_floor_supplier(private_ant_value(snap), snap, 100_000, BALANCED)
    sells = await _ant_ask(ag, view, snap)
    assert sells
    assert sells[0].kwargs["price"] == expected


@pytest.mark.asyncio
async def test_supplier_does_not_chase_rival_dust_ask():
    """A rival's ask at 1 drags the mid; our ask stays on our own anchor (no spiral)."""
    from volnix_traffic.profit import private_ant_value

    ag = _supplier()
    view = AccountView(address="volnix1sup", role=ROLE_SUPPLIER, wrt=SCALE, ant=100_000)
    snap = _snap(ant_price=1, lzn_price=0, last_ant_price=0)
    book = {"asks": [{"order_id": "r1", "owner": "rival", "price": 1, "remaining": 500_000}], "bids": []}
    sells = await _ant_ask(ag, view, snap, book)
    assert sells
    assert sells[0].kwargs["price"] == ant_floor_supplier(private_ant_value(snap), snap, 100_000, BALANCED)
    assert sells[0].kwargs["price"] > 1


@pytest.mark.asyncio
async def test_unsold_lzn_ask_decays_over_time():
    ag = _supplier()
    view = AccountView(address="volnix1sup", role=ROLE_SUPPLIER, wrt=SCALE, ant=0, lzn=10 * SCALE)
    client = AsyncMock()

    async def lzn_ask(height: int, book=None) -> int:
        with (
            patch("volnix_traffic.agent.actions.cancel_order", new_callable=AsyncMock) as cancel,
            patch("volnix_traffic.agent.actions.place_order", new_callable=AsyncMock) as place,
        ):
            cancel.return_value = True
            place.return_value = True
            await ag._maybe_market(
                client, view, _snap(height=height, lzn_price=150 * SCALE), {}, lzn_orderbook=book
            )
        calls = [c for c in place.await_args_list if c.kwargs.get("market") == "LZN/WRT"]
        return calls[0].kwargs["price"] if calls else 0

    first = await lzn_ask(10)
    assert first > 0
    own = {"asks": [{"order_id": "l1", "owner": "volnix1sup", "price": first, "remaining": SCALE}], "bids": []}
    later = await lzn_ask(10 + 10 * ag.horizon, own)
    assert 0 < later < first


@pytest.mark.asyncio
async def test_supplier_sells_into_bid_above_floor():
    ag = _supplier()
    view = AccountView(address="volnix1sup", role=ROLE_SUPPLIER, wrt=SCALE, ant=100_000)
    snap = _snap(ant_price=0, lzn_price=0, last_ant_price=10 * SCALE)
    bid = 12 * SCALE
    book = {"bids": [{"price": bid, "remaining": 50_000, "owner": "other"}], "asks": []}
    sells = await _ant_ask(ag, view, snap, book)
    assert sells
    assert sells[0].kwargs["price"] == bid


@pytest.mark.asyncio
async def test_supplier_does_not_dump_into_lowball_bid_early():
    """Early in the epoch a bid far under the floor is not hit; ask rests at the floor."""
    ag = _supplier()
    view = AccountView(address="volnix1sup", role=ROLE_SUPPLIER, wrt=SCALE, ant=100_000)
    snap = _snap(ant_price=0, lzn_price=0, last_ant_price=33 * SCALE)
    book = {"bids": [{"price": 77, "remaining": 50_000, "owner": "other"}], "asks": []}
    sells = await _ant_ask(ag, view, snap, book)
    assert sells
    assert sells[0].kwargs["price"] == ant_floor_supplier(33 * SCALE, snap, 100_000, BALANCED)
    assert sells[0].kwargs["price"] > 77
