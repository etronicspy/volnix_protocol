"""Runtime pace sync, wall-clock economy ticks, and declare liveness."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from volnix_traffic.registry import KIND_ENRICHMENT, ROLE_SUPPLIER, ROLE_VALIDATOR, BotWallet
from volnix_traffic.runtime import TrafficRuntime, effective_poll_sec
from volnix_traffic.settings import TrafficSettings


def test_effective_poll_follows_produce_interval():
    assert effective_poll_sec(1.0, 0.25) == pytest.approx(0.25)
    assert effective_poll_sec(0.1, 0.25) == pytest.approx(0.025)
    assert effective_poll_sec(0.001, 0.25) == pytest.approx(0.001)
    assert effective_poll_sec(60.0, 0.25) == pytest.approx(0.25)
    assert effective_poll_sec(0.4, 0.25) == pytest.approx(0.1)


@pytest.mark.asyncio
async def test_tick_once_uses_latest_height_not_catchup(tmp_path: Path):
    settings = TrafficSettings(
        autostart=False,
        node_url="http://127.0.0.1:9",
        poll_interval_sec=0.25,
        enable_market=False,
        enable_bots=False,
        enable_declare=False,
    )
    runtime = TrafficRuntime(settings, state_path=tmp_path / "wallets.json")
    runtime.last_height = 1
    runtime.client.chain_summary = AsyncMock(
        return_value={
            "height": 100,
            "attempt_window_sec": 0.05,
            "produce_interval_sec": 0.05,
            "pace_debt_blocks": 0,
            "l_total": 0,
            "params": {},
        }
    )
    runtime.client.params = AsyncMock(return_value={})
    runtime.client.accounts = AsyncMock(return_value=[])
    runtime.client.orderbook = AsyncMock(return_value={})

    out = await runtime.tick_once()
    assert out["height"] == 100
    assert runtime.last_height == 100
    assert runtime.client.chain_summary.await_count == 1


def test_status_includes_pace_fields(tmp_path: Path):
    settings = TrafficSettings(autostart=False, node_url="http://127.0.0.1:9")
    runtime = TrafficRuntime(settings, state_path=tmp_path / "wallets.json")
    runtime.produce_interval_sec = 0.5
    runtime.attempt_window_sec = 0.5
    runtime.pace_debt_blocks = 2
    runtime.effective_poll_sec = 0.125
    st = runtime.status()
    assert st["produce_interval_sec"] == 0.5
    assert st["attempt_window_sec"] == 0.5
    assert st["pace_debt_blocks"] == 2
    assert st["effective_poll_sec"] == 0.125
    assert st["tick_interval_sec"] == settings.poll_interval_sec
    assert st["liveness_interval_sec"] == settings.liveness_interval_sec
    assert st["last_liveness"] == {}


def test_sync_pace_prefers_wall_sleep(tmp_path: Path):
    settings = TrafficSettings(autostart=False, node_url="http://127.0.0.1:9", poll_interval_sec=0.25)
    runtime = TrafficRuntime(settings, state_path=tmp_path / "wallets.json")
    runtime._sync_pace(
        {
            "attempt_window_sec": 60,
            "wall_sleep_sec": 1.0,
            "produce_interval_sec": 1.0,
            "pace_debt_blocks": 3,
        }
    )
    assert runtime.attempt_window_sec == 60
    assert runtime.produce_interval_sec == 1.0
    assert runtime.pace_debt_blocks == 3
    assert runtime.effective_poll_sec == pytest.approx(0.25)


@pytest.mark.asyncio
async def test_liveness_skips_when_mempool_has_declare(tmp_path: Path):
    settings = TrafficSettings(autostart=False, node_url="http://127.0.0.1:9")
    runtime = TrafficRuntime(settings, state_path=tmp_path / "wallets.json")
    runtime.client.unconfirmed = AsyncMock(
        return_value={
            "result": {
                "n_txs": "1",
                "txs": [{"body": {"messages": [{"type": "povb/MsgDeclareParticipation"}]}}],
            }
        }
    )
    runtime.client.accounts = AsyncMock(return_value=[])
    n = await runtime._liveness_declare()
    assert n == 0
    runtime.client.accounts.assert_not_awaited()


@pytest.mark.asyncio
async def test_liveness_does_not_wait_for_economy_lock(tmp_path: Path):
    settings = TrafficSettings(
        autostart=False,
        node_url="http://127.0.0.1:9",
        genesis_seed="volnix-genesis-validator-v2",
        genesis_seeds=["volnix-genesis-validator-v2"],
    )
    runtime = TrafficRuntime(settings, state_path=tmp_path / "wallets.json")
    runtime.registry.add(
        BotWallet(
            seed="volnix-genesis-validator-v2",
            address="volnix1g",
            role=ROLE_VALIDATOR,
            kind=KIND_ENRICHMENT,
            genesis=True,
        )
    )
    runtime.client.unconfirmed = AsyncMock(return_value={"result": {"n_txs": "0", "txs": []}})
    runtime.client.params = AsyncMock(return_value={"alpha_num": 1, "alpha_den": 50})
    runtime.client.accounts = AsyncMock(
        return_value=[{"address": "volnix1g", "lzn_activated": 1_000_000, "ant": 1_000_000}]
    )
    runtime.client.declare = AsyncMock(return_value={"code": 0, "hash": "ab"})

    async with runtime._lock():
        n = await asyncio.wait_for(runtime._liveness_declare(), timeout=1.0)
    assert n == 1
    runtime.client.declare.assert_awaited()
    assert runtime.last_liveness["declare"] == 1


@pytest.mark.asyncio
async def test_liveness_multi_declares_all_genesis_when_mempool_empty(tmp_path: Path):
    settings = TrafficSettings(
        autostart=False,
        node_url="http://127.0.0.1:9",
        genesis_seeds=[
            "volnix-genesis-validator-v2",
            "volnix-genesis-validator-v2-b",
            "volnix-genesis-validator-v2-c",
        ],
    )
    runtime = TrafficRuntime(settings, state_path=tmp_path / "wallets.json")
    for seed, addr in (
        ("volnix-genesis-validator-v2", "volnix1g"),
        ("volnix-genesis-validator-v2-b", "volnix1gb"),
        ("volnix-genesis-validator-v2-c", "volnix1gc"),
    ):
        runtime.registry.add(
            BotWallet(
                seed=seed,
                address=addr,
                role=ROLE_VALIDATOR,
                kind=KIND_ENRICHMENT,
                genesis=True,
            )
        )
    runtime.client.unconfirmed = AsyncMock(return_value={"result": {"n_txs": "0", "txs": []}})
    runtime.client.params = AsyncMock(return_value={"alpha_num": 1, "alpha_den": 50})
    runtime.client.accounts = AsyncMock(
        return_value=[
            {"address": "volnix1g", "lzn_activated": 1_000_000, "ant": 1_000_000},
            {"address": "volnix1gb", "lzn_activated": 1_000_000, "ant": 1_000_000},
            {"address": "volnix1gc", "lzn_activated": 1_000_000, "ant": 1_000_000},
        ]
    )
    runtime.client.declare = AsyncMock(return_value={"code": 0, "hash": "ab"})
    n = await runtime._liveness_declare()
    assert n == 3
    assert runtime.client.declare.await_count == 3


@pytest.mark.asyncio
async def test_genesis_agent_trades_and_declares_like_others():
    from fractions import Fraction
    from unittest.mock import patch

    from volnix_traffic.agent import EnrichmentAgent
    from volnix_traffic.compete import DeclarePick
    from volnix_traffic.profit import MarketSnapshot

    wallet = BotWallet(
        seed="volnix-genesis-validator-v2",
        address="volnix1g",
        role=ROLE_VALIDATOR,
        kind=KIND_ENRICHMENT,
        genesis=True,
    )
    ag = EnrichmentAgent(wallet)
    pick = DeclarePick(b_i=1, s_i=1, enter=True, expected_wrt=1, f_i=20_000)
    with (
        patch("volnix_traffic.agent.pick_declare", return_value=pick),
        patch("volnix_traffic.agent.actions.declare", new_callable=AsyncMock) as decl,
        patch.object(ag, "_maybe_market", new_callable=AsyncMock, return_value=True) as market,
        patch(
            "volnix_traffic.agent.forecast_roles",
            return_value={
                ROLE_VALIDATOR: type("F", (), {"net": 0})(),
                ROLE_SUPPLIER: type("F", (), {"net": 0})(),
            },
        ),
    ):
        decl.return_value = True
        out = await ag.tick(
            AsyncMock(),
            height=1,
            snap=MarketSnapshot(height=1),
            row={"address": "volnix1g", "role": ROLE_VALIDATOR, "ant": 1, "lzn_activated": 1},
            rivals=[],
            board=[],
            alpha=Fraction(1, 50),
            lam=Fraction(1, 3),
            k=150,
            n_suppliers=1,
            n_validators=1,
            min_suppliers=1,
            min_validators=1,
            enable_market=True,
            enable_declare=True,
            enable_role_flip=False,
        )
    assert out.declared is True
    decl.assert_awaited_once()
    market.assert_awaited_once()


def _genesis_runtime(tmp_path: Path) -> TrafficRuntime:
    settings = TrafficSettings(
        autostart=False,
        node_url="http://127.0.0.1:9",
        genesis_seed="volnix-genesis-validator-v2",
        genesis_seeds=["volnix-genesis-validator-v2"],
    )
    runtime = TrafficRuntime(settings, state_path=tmp_path / "wallets.json")
    runtime.registry.add(
        BotWallet(
            seed="volnix-genesis-validator-v2",
            address="volnix1g",
            role=ROLE_VALIDATOR,
            kind=KIND_ENRICHMENT,
            genesis=True,
        )
    )
    runtime.client.unconfirmed = AsyncMock(return_value={"result": {"n_txs": "0", "txs": []}})
    runtime.client.params = AsyncMock(
        return_value={"alpha_num": 1, "alpha_den": 50, "lambda_num": 1, "lambda_den": 3}
    )
    runtime.client.chain_summary = AsyncMock(
        return_value={
            "height": 134,
            "l_total": 1_000_000,
            "n_validators": 1,
            "n_suppliers": 35,
            "params": {"epoch_blocks": 108, "base_block_reward": 50_000_000},
        }
    )
    runtime.client.declare = AsyncMock(return_value={"code": 0, "hash": "ab"})
    runtime.client.place_order = AsyncMock(return_value={"code": 0, "hash": "cd"})
    return runtime


@pytest.mark.asyncio
async def test_liveness_buys_fuel_when_genesis_runs_dry(tmp_path: Path):
    """Height-134 stall: genesis ant == f_i, suppliers ask cheap → BUY ANT at the ask, no declare."""
    runtime = _genesis_runtime(tmp_path)
    runtime.client.accounts = AsyncMock(
        return_value=[
            {"address": "volnix1g", "lzn_activated": 1_000_000, "ant": 20_000, "wrt": 5_850_000_000}
        ]
    )
    cheap = 2_000_000  # 2 WRT per ANT, well under break-even
    runtime.client.orderbook = AsyncMock(
        return_value={
            "asks": [{"order_id": "a1", "owner": "volnix1sup", "price": cheap, "remaining": 308_571}],
            "bids": [],
        }
    )
    n = await runtime._liveness_declare()
    assert n == 0
    runtime.client.declare.assert_not_awaited()
    runtime.client.place_order.assert_awaited_once()
    kw = runtime.client.place_order.await_args.kwargs
    assert kw["market"] == "ANT/WRT"
    assert kw["side"] == "BUY"
    assert kw["price"] == cheap  # crosses the cheap ask, not "any price"
    assert runtime.last_liveness["fuel"] == 1


@pytest.mark.asyncio
async def test_liveness_refuels_ahead_while_genesis_can_still_declare(tmp_path: Path):
    """A BUY only executes inside a block, so genesis must refill before it hits f_i."""
    runtime = _genesis_runtime(tmp_path)
    runtime.client.accounts = AsyncMock(
        return_value=[
            {"address": "volnix1g", "lzn_activated": 1_000_000, "ant": 3 * 20_001, "wrt": 5_850_000_000}
        ]
    )
    runtime.client.orderbook = AsyncMock(
        return_value={
            "asks": [{"order_id": "a1", "owner": "volnix1sup", "price": 2_000_000, "remaining": 308_571}],
            "bids": [],
        }
    )
    n = await runtime._liveness_declare()
    assert n == 1
    runtime.client.place_order.assert_awaited_once()
    runtime.client.declare.assert_awaited_once()
    assert runtime.last_liveness["fuel"] == 1


@pytest.mark.asyncio
async def test_liveness_no_refuel_with_ample_reserve(tmp_path: Path):
    runtime = _genesis_runtime(tmp_path)
    runtime.client.accounts = AsyncMock(
        return_value=[
            {"address": "volnix1g", "lzn_activated": 1_000_000, "ant": 900_000, "wrt": 5_850_000_000}
        ]
    )
    runtime.client.orderbook = AsyncMock(return_value={"asks": [], "bids": []})
    await runtime._liveness_declare()
    runtime.client.place_order.assert_not_awaited()
    runtime.client.declare.assert_awaited_once()


def _stuck_genesis_mempool() -> dict:
    """Height-264 stall: ActivateLZN (seq 379) runs before declare (seq 380) and raises f_i."""
    signer = {"signer_infos": [{"address": "volnix1g", "sequence": 379}]}
    return {
        "result": {
            "n_txs": "2",
            "txs": [
                {
                    "hash": "act",
                    "auth_info": signer,
                    "body": {"messages": [{"type": "lizenz/MsgActivateLZN", "validator": "volnix1g", "amount": 1_000_039}]},
                },
                {
                    "hash": "decl",
                    "auth_info": signer,
                    "body": {"messages": [{"type": "povb/MsgDeclareParticipation", "validator": "volnix1g"}]},
                },
            ],
        }
    }


@pytest.mark.asyncio
async def test_liveness_waits_on_fresh_pending_declare(tmp_path: Path):
    runtime = _genesis_runtime(tmp_path)
    runtime.client.unconfirmed = AsyncMock(return_value=_stuck_genesis_mempool())
    assert await runtime._liveness_declare() == 0
    runtime.client.declare.assert_not_awaited()


@pytest.mark.asyncio
async def test_liveness_recovers_from_stuck_declare_via_other_validator(tmp_path: Path):
    runtime = _genesis_runtime(tmp_path)
    runtime.registry.add(
        BotWallet(seed="v2", address="volnix1v2", role=ROLE_VALIDATOR, kind=KIND_ENRICHMENT)
    )
    runtime.client.unconfirmed = AsyncMock(return_value=_stuck_genesis_mempool())
    runtime.client.accounts = AsyncMock(
        return_value=[
            {"address": "volnix1g", "lzn_activated": 3_937_451, "ant": 918_748, "wrt": 10**9},
            {"address": "volnix1v2", "lzn_activated": 3_499_992, "ant": 35_752_191, "wrt": 10**8},
        ]
    )
    import time

    # Age the pending declare past liveness_stall_sec (monotonic may start near 0).
    runtime._declare_seen = {"decl": time.monotonic() - runtime.settings.liveness_stall_sec - 1.0}
    assert await runtime._liveness_declare() == 1
    runtime.client.declare.assert_awaited_once()
    # genesis already has a declare pending, so the rescue comes from the other validator
    assert runtime.client.declare.await_args.args[0] == "v2"


def test_liveness_pair_survives_pending_activation(tmp_path: Path):
    from fractions import Fraction

    from volnix_traffic.compete import entry_burn

    runtime = _genesis_runtime(tmp_path)
    bot = runtime.registry.get_by_seed(runtime.settings.genesis_seed)
    alpha = Fraction(1, 50)
    l_i, ant, extra = 3_937_451, 918_748, 1_000_039
    pair = runtime._liveness_pair(
        bot, {"lzn_activated": l_i, "ant": ant}, alpha, pending_activation=extra
    )
    assert pair is not None
    b_i, s_i = pair
    assert entry_burn(l_i + extra, alpha) + b_i + s_i <= ant  # valid after activation
    assert entry_burn(l_i, alpha) + b_i + s_i <= l_i  # and without it


@pytest.mark.asyncio
async def test_liveness_fuel_ignores_dust_asks(tmp_path: Path):
    """An ask at 1 micro-WRT never clears (0-WRT trade); bid a tradable price instead."""
    from volnix_traffic.valuation import MIN_TRADE_PRICE

    runtime = _genesis_runtime(tmp_path)
    runtime.client.accounts = AsyncMock(
        return_value=[
            {"address": "volnix1g", "lzn_activated": 1_000_000, "ant": 0, "wrt": 5_850_000_000}
        ]
    )
    runtime.client.orderbook = AsyncMock(
        return_value={
            "asks": [{"order_id": "a1", "owner": "volnix1sup", "price": 1, "remaining": 308_571}],
            "bids": [],
        }
    )
    await runtime._liveness_declare()
    runtime.client.place_order.assert_awaited_once()
    assert runtime.client.place_order.await_args.kwargs["price"] >= MIN_TRADE_PRICE


@pytest.mark.asyncio
async def test_liveness_fuel_never_bids_above_break_even(tmp_path: Path):
    runtime = _genesis_runtime(tmp_path)
    runtime.client.accounts = AsyncMock(
        return_value=[
            {"address": "volnix1g", "lzn_activated": 1_000_000, "ant": 0, "wrt": 5_850_000_000}
        ]
    )
    absurd = 10**15
    runtime.client.orderbook = AsyncMock(
        return_value={
            "asks": [{"order_id": "a1", "owner": "volnix1sup", "price": absurd, "remaining": 1_000_000}],
            "bids": [],
        }
    )
    await runtime._liveness_declare()
    runtime.client.place_order.assert_awaited_once()
    assert runtime.client.place_order.await_args.kwargs["price"] < absurd


@pytest.mark.asyncio
async def test_liveness_skips_fuel_when_genesis_bid_open(tmp_path: Path):
    runtime = _genesis_runtime(tmp_path)
    runtime.client.accounts = AsyncMock(
        return_value=[{"address": "volnix1g", "lzn_activated": 1_000_000, "ant": 0, "wrt": 10**9}]
    )
    runtime.client.orderbook = AsyncMock(
        return_value={
            "asks": [],
            "bids": [{"order_id": "b1", "owner": "volnix1g", "price": 5, "remaining": 50_000}],
        }
    )
    await runtime._liveness_declare()
    runtime.client.place_order.assert_not_awaited()
