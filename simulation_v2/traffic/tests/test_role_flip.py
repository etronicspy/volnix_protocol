"""Role flip via new wallet; floor and genesis guards. Bots never retire."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from volnix_traffic.agent import FlipRequest
from volnix_traffic.profit import SCALE, MarketSnapshot
from volnix_traffic.registry import (
    KIND_CITIZEN,
    KIND_ENRICHMENT,
    KIND_RETIRED,
    ROLE_SUPPLIER,
    ROLE_VALIDATOR,
    BotRegistry,
    BotWallet,
)
from volnix_traffic.settings import TrafficSettings
from volnix_traffic.supervisor import EnrichmentSupervisor


def _snap(*, height: int = 106, epoch_blocks: int = 108) -> MarketSnapshot:
    """Default: near ANT epoch end so flips are allowed."""
    return MarketSnapshot(
        height=height,
        epoch_blocks=epoch_blocks,
        ant_price=10 * SCALE,
        lzn_price=10 * SCALE,
        block_reward=50 * SCALE,
    )


@pytest.mark.asyncio
async def test_flip_to_citizen_keeps_old_bot_active():
    settings = TrafficSettings(autostart=False, min_suppliers=1, min_validators=1)
    reg = BotRegistry()
    genesis = BotWallet(
        seed=settings.genesis_seed,
        address="volnix1gen",
        role=ROLE_VALIDATOR,
        kind=KIND_ENRICHMENT,
        genesis=True,
        verified=True,
    )
    old = BotWallet(
        seed="old-s",
        address="volnix1old",
        role=ROLE_SUPPLIER,
        kind=KIND_ENRICHMENT,
        verified=True,
    )
    extra_s = BotWallet(
        seed="other-s",
        address="volnix1os",
        role=ROLE_SUPPLIER,
        kind=KIND_ENRICHMENT,
        verified=True,
    )
    reg.add(genesis)
    reg.add(old)
    reg.add(extra_s)
    sup = EnrichmentSupervisor(settings, reg)
    ag = sup._ensure_agent(old)
    req = FlipRequest(agent=ag, new_role=ROLE_VALIDATOR)
    by_addr = {
        old.address: {
            "address": old.address,
            "wrt": 20 * SCALE,
            "ant": 0,  # inventory already sold
            "lzn": 0,
            "open_orders": 0,
        }
    }

    async def fake_create(_c, bot):
        bot.address = "volnix1new"
        return bot

    with (
        patch("volnix_traffic.supervisor.actions.create_wallet", new=fake_create),
        patch("volnix_traffic.supervisor.actions.send_wrt", new_callable=AsyncMock) as send,
        patch("volnix_traffic.supervisor.actions.resign_role", new_callable=AsyncMock) as resign,
        patch("volnix_traffic.supervisor.actions.verify_identity", new_callable=AsyncMock) as verify,
        patch("volnix_traffic.supervisor.actions.place_order", new_callable=AsyncMock) as order,
    ):
        send.return_value = True
        resign.return_value = True
        verify.return_value = True
        order.return_value = True
        ok = await sup.execute_flip(AsyncMock(), req, _snap(), by_addr)

    assert ok is True
    assert old.kind == KIND_CITIZEN
    assert old.seed not in sup.agents
    assert any(b.address == "volnix1new" and b.kind == KIND_ENRICHMENT for b in reg.all())
    send.assert_awaited()
    resign.assert_awaited()
    verify.assert_awaited()
    assert len(reg.enrichment()) == 3  # genesis + extra supplier + new validator
    assert not any(b.kind == KIND_RETIRED for b in reg.all())
    order.assert_not_awaited()


@pytest.mark.asyncio
async def test_flip_deferred_while_ant_inventory_remains():
    settings = TrafficSettings(autostart=False, min_suppliers=1, min_validators=1)
    reg = BotRegistry()
    genesis = BotWallet(
        seed=settings.genesis_seed,
        address="volnix1gen",
        role=ROLE_VALIDATOR,
        kind=KIND_ENRICHMENT,
        genesis=True,
        verified=True,
    )
    old = BotWallet(
        seed="old-s",
        address="volnix1old",
        role=ROLE_SUPPLIER,
        kind=KIND_ENRICHMENT,
        verified=True,
    )
    extra_s = BotWallet(
        seed="other-s",
        address="volnix1os",
        role=ROLE_SUPPLIER,
        kind=KIND_ENRICHMENT,
        verified=True,
    )
    reg.add(genesis)
    reg.add(old)
    reg.add(extra_s)
    sup = EnrichmentSupervisor(settings, reg)
    ag = sup._ensure_agent(old)
    req = FlipRequest(agent=ag, new_role=ROLE_VALIDATOR)
    by_addr = {
        old.address: {
            "address": old.address,
            "wrt": 20 * SCALE,
            "ant": SCALE,
            "lzn": 0,
            "open_orders": 0,
        }
    }

    with patch("volnix_traffic.supervisor.actions.place_order", new_callable=AsyncMock) as order:
        order.return_value = True
        ok = await sup.execute_flip(AsyncMock(), req, _snap(), by_addr)

    assert ok is False
    assert old.kind == KIND_ENRICHMENT
    order.assert_awaited()
    assert order.await_args.kwargs["side"] == "SELL"


@pytest.mark.asyncio
async def test_flip_refuses_outside_epoch_window():
    settings = TrafficSettings(autostart=False, min_suppliers=1, min_validators=1, flip_epoch_blocks_left=2)
    reg = BotRegistry()
    genesis = BotWallet(
        seed=settings.genesis_seed,
        address="volnix1gen",
        role=ROLE_VALIDATOR,
        kind=KIND_ENRICHMENT,
        genesis=True,
        verified=True,
    )
    old = BotWallet(
        seed="old-s",
        address="volnix1old",
        role=ROLE_SUPPLIER,
        kind=KIND_ENRICHMENT,
        verified=True,
    )
    extra_s = BotWallet(
        seed="other-s",
        address="volnix1os",
        role=ROLE_SUPPLIER,
        kind=KIND_ENRICHMENT,
        verified=True,
    )
    reg.add(genesis)
    reg.add(old)
    reg.add(extra_s)
    sup = EnrichmentSupervisor(settings, reg)
    ag = sup._ensure_agent(old)
    req = FlipRequest(agent=ag, new_role=ROLE_VALIDATOR)
    ok = await sup.execute_flip(
        AsyncMock(),
        req,
        _snap(height=50, epoch_blocks=108),
        {old.address: {"wrt": 20 * SCALE, "ant": 0, "lzn": 0, "open_orders": 0}},
    )
    assert ok is False
    assert old.kind == KIND_ENRICHMENT


@pytest.mark.asyncio
async def test_flip_refuses_last_supplier():
    settings = TrafficSettings(autostart=False, min_suppliers=1, min_validators=1)
    reg = BotRegistry()
    genesis = BotWallet(
        seed=settings.genesis_seed,
        address="volnix1gen",
        role=ROLE_VALIDATOR,
        kind=KIND_ENRICHMENT,
        genesis=True,
        verified=True,
    )
    only_s = BotWallet(
        seed="only-s",
        address="volnix1s",
        role=ROLE_SUPPLIER,
        kind=KIND_ENRICHMENT,
        verified=True,
    )
    reg.add(genesis)
    reg.add(only_s)
    sup = EnrichmentSupervisor(settings, reg)
    ag = sup._ensure_agent(only_s)
    req = FlipRequest(agent=ag, new_role=ROLE_VALIDATOR)
    ok = await sup.execute_flip(AsyncMock(), req, _snap(), {})
    assert ok is False
    assert only_s.kind == KIND_ENRICHMENT


def test_reclaim_retired_suppliers_back_to_enrichment():
    reg = BotRegistry()
    ghost = BotWallet(
        seed="ghost",
        address="volnix1ghost",
        role=ROLE_SUPPLIER,
        kind=KIND_RETIRED,
        verified=True,
    )
    reg.add(ghost)
    assert reg.reclaim_idle() == 1
    assert ghost.kind == KIND_ENRICHMENT
