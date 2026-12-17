"""Orchestrator: wall-clock economy tick + independent declare liveness.

Economy (market, citizens, strategy) runs on `poll_interval_sec` and is not 1:1
with chain height. A separate liveness loop keeps at least one
`MsgDeclareParticipation` in the mempool so the node can finalize without
waiting for the heavy tick.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from volnix_traffic import actions
from volnix_traffic.agent import MIN_ORDER, WRT_FEE_RESERVE, _best_ask, _side_orders
from volnix_traffic.citizens import CitizenTraffic
from volnix_traffic.client import NodeClient
from volnix_traffic.compete import activation_burn, entry_burn
from volnix_traffic.declare import suggest_declare_bs
from volnix_traffic.persona import balanced_persona
from volnix_traffic.profit import qty_affordable, snapshot_from_chain
from volnix_traffic.valuation import MIN_TRADE_PRICE, ant_value_validator
from volnix_traffic.registry import KIND_CITIZEN, KIND_ENRICHMENT, KIND_RETIRED, BotRegistry, BotWallet
from volnix_traffic.settings import TrafficSettings
from volnix_traffic.supervisor import EnrichmentSupervisor

log = logging.getLogger("volnix_traffic.loop")

_DEFAULT_STATE = Path(__file__).resolve().parent.parent / "data" / "wallets.json"
_DECLARE_TYPE = "povb/MsgDeclareParticipation"
_ACTIVATE_TYPE = "lizenz/MsgActivateLZN"
# Fallback fuel lot for genesis, in blocks of its planned burn.
LIVENESS_FUEL_BLOCKS = 16
LIVENESS_RESERVE_BLOCKS = 8


@dataclass
class _MempoolView:
    declare_keys: Set[str] = field(default_factory=set)
    declare_senders: Set[str] = field(default_factory=set)
    activations: Dict[str, int] = field(default_factory=dict)


def effective_poll_sec(produce_interval_sec: float, configured_poll: float) -> float:
    """Poll often enough to see new heights when the chain is faster than configured poll."""
    configured = max(0.001, float(configured_poll))
    produce = max(0.001, float(produce_interval_sec))
    return max(0.001, min(configured, produce * 0.25))


class TrafficRuntime:
    def __init__(self, settings: TrafficSettings, state_path: Optional[Path] = None) -> None:
        self.settings = settings
        self.state_path = state_path or _DEFAULT_STATE
        self.client = NodeClient(settings.node_url)
        self.registry = BotRegistry()
        self.supervisor = EnrichmentSupervisor(settings, self.registry)
        self.citizens = CitizenTraffic(settings, self.registry)
        self.running = False
        self.last_height = -1
        self.chain_time: str = ""
        self.last_tick: Dict[str, Any] = {}
        self.produce_interval_sec: float = 60.0
        self.attempt_window_sec: float = 60.0
        self.pace_debt_blocks: int = 0
        self.effective_poll_sec: float = float(settings.poll_interval_sec)
        self._task: Optional[asyncio.Task] = None
        self._liveness_task: Optional[asyncio.Task] = None
        # Created on first use so it binds to uvicorn's loop (Python 3.9 locks capture the loop at init).
        self._op_lock: Optional[asyncio.Lock] = None
        self.release = False
        self.intensity = float(settings.intensity)
        self.last_liveness: Dict[str, Any] = {}
        self._declare_seen: Dict[str, float] = {}

    def _lock(self) -> asyncio.Lock:
        if self._op_lock is None:
            self._op_lock = asyncio.Lock()
        return self._op_lock

    def set_intensity(self, value: float) -> None:
        # Spend share 0–10 (0 = none, 10 = everyone with spare WRT).
        self.intensity = max(0.0, min(10.0, float(value)))

    def status(self) -> Dict[str, Any]:
        roles = {"citizen": 0, "supplier": 0, "validator": 0}
        pools = {KIND_CITIZEN: 0, KIND_ENRICHMENT: 0, KIND_RETIRED: 0}
        genesis_addr = ""
        for b in self.registry.all():
            roles[b.role] = roles.get(b.role, 0) + 1
            pools[b.kind] = pools.get(b.kind, 0) + 1
            if b.genesis:
                genesis_addr = b.address
        floor = {
            "min_suppliers": self.settings.min_suppliers,
            "min_validators": self.settings.min_validators,
            "suppliers": len(self.registry.suppliers()),
            "validators": len(self.registry.validators()),
        }
        errors = list(self.supervisor.last_errors)
        return {
            "running": self.running,
            "release": self.release,
            "height": self.last_height,
            "chain_time": self.chain_time,
            "intensity": self.intensity,
            "wallets": len(self.registry),
            "roles": roles,
            "pools": pools,
            "floor": floor,
            "genesis": {"address": genesis_addr, "managed": bool(genesis_addr)},
            "agents": self.supervisor.agent_statuses(),
            "horizon_blocks": self.settings.horizon_blocks,
            "params": {
                "target_enrichment_bots": self.settings.target_enrichment_bots,
                "target_citizens": self.settings.target_citizens,
                "citizen_transfers_per_tick": self.settings.citizen_transfers_per_tick,
                "horizon_blocks": self.settings.horizon_blocks,
                "peer_sample_min": self.settings.peer_sample_min,
                "peer_sample_max": self.settings.peer_sample_max,
            },
            "last_tick": self.last_tick,
            "last_liveness": self.last_liveness,
            "last_errors": errors[-20:],
            "node_url": self.settings.node_url,
            "produce_interval_sec": self.produce_interval_sec,
            "attempt_window_sec": self.attempt_window_sec,
            "pace_debt_blocks": self.pace_debt_blocks,
            "effective_poll_sec": self.effective_poll_sec,
            "tick_interval_sec": float(self.settings.poll_interval_sec),
            "liveness_interval_sec": float(self.settings.liveness_interval_sec),
            "flags": {
                "market": self.settings.enable_market,
                "bots": self.settings.enable_bots,
                "declare": self.settings.enable_declare,
            },
        }

    def wallets(self) -> List[Dict[str, Any]]:
        return [b.to_dict() for b in self.registry.all()]

    def start(self, intensity: Optional[float] = None) -> None:
        if intensity is not None:
            self.set_intensity(intensity)
        self.release = False
        self.running = True
        self._ensure_loop()

    def stop(self) -> None:
        self.running = False

    async def reset_bots(self) -> Dict[str, Any]:
        """Drop the local bot registry. Chain state is unchanged; the loop recruits again."""
        async with self._lock():
            self.registry.clear()
            self.supervisor.agents.clear()
            self.supervisor.board.clear()
            self.supervisor.last_errors.clear()
            self.supervisor._next_index = 0
            self.supervisor._forced_supplier_done = False
            self.citizens._next_index = 0
            self.last_tick = {}
            self.last_liveness = {}
            self.last_height = -1
            self.release = False
            self._persist()
            return self.status()

    async def release_bots(self) -> Dict[str, Any]:
        """Pause every bot except genesis validators (multi-declare keeps the set size)."""
        async with self._lock():
            self.release = True
            self.running = True
            seeds = set(self.settings.resolved_genesis_seeds())
            self.supervisor.agents = {
                key: agent for key, agent in self.supervisor.agents.items() if key in seeds
            }
            self.supervisor.board = [agent.card() for agent in self.supervisor.agents.values()]
            self._ensure_loop()
            return self.status()

    def _ensure_loop(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._task is None or self._task.done():
            self._task = loop.create_task(self._loop(), name="traffic-economy")
        if self._liveness_task is None or self._liveness_task.done():
            self._liveness_task = loop.create_task(self._liveness_loop(), name="traffic-liveness")

    def _persist(self) -> None:
        try:
            self.registry.save(self.state_path)
        except OSError as exc:
            log.warning("persist wallets failed: %s", exc)

    def _sync_pace(self, summary: Dict[str, Any]) -> None:
        # Prefer wall-clock sleep (after stand time_scale); keep attempt_window for display.
        raw = summary.get("wall_sleep_sec")
        if raw is None:
            raw = summary.get("produce_interval_sec")
        if raw is None:
            raw = summary.get("attempt_window_sec")
        if raw is not None:
            try:
                wall = max(0.001, float(raw))
                self.produce_interval_sec = wall
            except (TypeError, ValueError):
                pass
        canon = summary.get("attempt_window_sec")
        if canon is not None:
            try:
                self.attempt_window_sec = max(0.001, float(canon))
            except (TypeError, ValueError):
                pass
        debt = summary.get("pace_debt_blocks")
        if debt is not None:
            try:
                self.pace_debt_blocks = int(debt)
            except (TypeError, ValueError):
                pass
        chain_time = summary.get("time")
        if isinstance(chain_time, str) and chain_time:
            self.chain_time = chain_time
        self.effective_poll_sec = effective_poll_sec(
            self.produce_interval_sec,
            self.settings.poll_interval_sec,
        )

    async def ensure_started(self) -> None:
        loaded = self.registry.load(self.state_path)
        if loaded:
            self.supervisor.sync_index(loaded)
            self.citizens.sync_index(loaded)
            log.info("loaded %s bot wallets from %s", loaded, self.state_path)
        if self.settings.autostart:
            self.running = True
        self._ensure_loop()

    async def aclose(self) -> None:
        self.running = False
        self._persist()
        for task in (self._task, self._liveness_task):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        await self.client.aclose()

    async def tick_once(self, height: Optional[int] = None) -> Dict[str, Any]:
        async with self._lock():
            return await self._tick_once(height)

    async def _tick_once(self, height: Optional[int] = None) -> Dict[str, Any]:
        summary = await self.client.chain_summary()
        self._sync_pace(summary)
        h = int(height if height is not None else (summary.get("height") or 0))
        params = await self.client.params()
        accounts = await self.client.accounts()
        orderbook = await self.client.orderbook("ANT/WRT")
        lzn_orderbook = await self.client.orderbook("LZN/WRT")
        by_addr = {a["address"]: a for a in accounts}
        snap = snapshot_from_chain(
            summary,
            orderbook,
            lzn_orderbook=lzn_orderbook,
            lambda_num=int(params.get("lambda_num") or 1),
            lambda_den=int(params.get("lambda_den") or 3),
        )
        snap.height = h

        citizen_n = bot_n = decl_n = market_n = 0
        if self.settings.enable_bots and self.release:
            # Liveness loop posts genesis declare; economy stays idle.
            bot_n = 1
            self._persist()
        elif self.settings.enable_bots:
            await self.supervisor.adopt_genesis(self.client)
            max_new = self.settings.max_new_per_tick
            citizen_created = await self.citizens.ensure_pool(self.client, max_new=max_new)
            enr_created = await self.supervisor.grow_enrichment(
                self.client, snap, accounts, max_new=max_new
            )
            self.registry.sync_from_chain(accounts)
            # Re-fetch after creates so new addresses appear
            if citizen_created or enr_created:
                accounts = await self.client.accounts()
                by_addr = {a["address"]: a for a in accounts}
                self.registry.sync_from_chain(accounts)

            counts = await self.supervisor.tick_agents(
                self.client,
                height=h,
                snap=snap,
                accounts_by_addr=by_addr,
                alpha=Fraction(int(params.get("alpha_num") or 1), int(params.get("alpha_den") or 50)),
                lam=Fraction(int(params.get("lambda_num") or 1), int(params.get("lambda_den") or 3)),
                k=int(params.get("max_active_validators") or params.get("k") or 150),
                ant_orderbook=orderbook,
                lzn_orderbook=lzn_orderbook,
            )
            bot_n = counts.get("agents", 0)
            decl_n = counts.get("declare", 0)
            market_n = counts.get("market", 0)
            # Everyday spend after strategy txs; genesis is excluded (liveness owns its sequence).
            citizen_n = await self.citizens.step(
                self.client, by_addr, intensity=self.intensity
            )
            self._persist()

        self.last_height = h
        self.last_tick = {
            "height": h,
            "market": market_n,
            "bots": bot_n,
            "declare": decl_n,
            "citizen_txs": citizen_n,
            "spend_txs": citizen_n,
        }
        return self.last_tick

    async def _mempool_view(self) -> _MempoolView:
        view = _MempoolView()
        try:
            data = await self.client.unconfirmed()
        except Exception:
            return view
        result = data.get("result") if isinstance(data.get("result"), dict) else data
        txs = result.get("txs") if isinstance(result, dict) else None
        if not isinstance(txs, list):
            return view
        for i, tx in enumerate(txs):
            if not isinstance(tx, dict):
                continue
            body = tx.get("body") if isinstance(tx.get("body"), dict) else tx
            messages = body.get("messages") if isinstance(body, dict) else None
            if not isinstance(messages, list):
                continue
            auth = tx.get("auth_info") if isinstance(tx.get("auth_info"), dict) else {}
            signers = auth.get("signer_infos") or [{}]
            sender = str((signers[0] or {}).get("address") or "")
            for msg in messages:
                if not isinstance(msg, dict):
                    continue
                kind = str(msg.get("type") or "")
                if kind == _DECLARE_TYPE:
                    view.declare_keys.add(str(tx.get("hash") or f"#{i}"))
                    view.declare_senders.add(sender or str(msg.get("validator") or ""))
                elif kind == _ACTIVATE_TYPE:
                    owner = sender or str(msg.get("validator") or "")
                    view.activations[owner] = view.activations.get(owner, 0) + int(msg.get("amount") or 0)
        return view

    def _declare_stalled(self, keys: set) -> bool:
        """True when every pending declare has outlived liveness_stall_sec (none is landing)."""
        now = time.monotonic()
        self._declare_seen = {key: self._declare_seen.get(key, now) for key in keys}
        if not self._declare_seen:
            return False
        newest = max(self._declare_seen.values())
        return now - newest >= float(self.settings.liveness_stall_sec)

    def _liveness_bots(self) -> List[BotWallet]:
        out: List[BotWallet] = []
        seen: set[str] = set()
        for seed in self.settings.resolved_genesis_seeds():
            bot = self.registry.get_by_seed(seed)
            if bot is None:
                continue
            out.append(bot)
            seen.add(bot.seed)
        if self.release:
            return out
        for bot in self.registry.validators():
            if bot.seed in seen:
                continue
            out.append(bot)
            seen.add(bot.seed)
        return out

    async def _liveness_declare(self) -> int:
        """Keep declares in the mempool. Empty mempool → declare for all ready bots.

        Stall rescue still posts from validators that do not already have a pending
        declare. Does not take the economy lock.
        """
        if not self.settings.enable_declare:
            return 0
        mempool = await self._mempool_view()
        if mempool.declare_keys and not self._declare_stalled(mempool.declare_keys):
            return 0
        if not mempool.declare_keys:
            self._declare_seen = {}
        if not any(self.registry.get_by_seed(s) for s in self.settings.resolved_genesis_seeds()):
            await self.supervisor.adopt_genesis(self.client)
        params = await self.client.params()
        accounts = await self.client.accounts()
        by_addr = {a["address"]: a for a in accounts if a.get("address")}
        alpha = Fraction(int(params.get("alpha_num") or 1), int(params.get("alpha_den") or 50))
        submitted = 0
        fuel = 0
        fill_all = not bool(mempool.declare_keys)
        for bot in self._liveness_bots():
            if not bot.address or bot.address in mempool.declare_senders:
                continue
            row = by_addr.get(bot.address) or {}
            if bot.genesis and await self._liveness_fuel(bot, row, params, by_addr):
                fuel = 1
            pair = self._liveness_pair(
                bot, row, alpha, pending_activation=mempool.activations.get(bot.address, 0)
            )
            if pair is None:
                continue
            if await actions.declare(self.client, bot, pair[0], pair[1]):
                submitted += 1
                if not fill_all:
                    break
        self.last_liveness = {"height": self.last_height, "declare": submitted, "fuel": fuel}
        return submitted

    def _liveness_pair(
        self,
        bot: BotWallet,
        row: Dict[str, Any],
        alpha: Fraction,
        *,
        pending_activation: int = 0,
    ) -> Optional[Tuple[int, int]]:
        """Prefer the agent's competitive package if still affordable, else the reference split.

        A pending MsgActivateLZN may execute first and raise f_i, so the package must
        stay valid with or without it.
        """
        l_i = int(row.get("lzn_activated") or 0)
        ant = max(0, int(row.get("ant") or 0) - activation_burn(l_i, pending_activation, alpha))
        agent = self.supervisor.agents.get(bot.seed)
        pick = agent.last_pick if agent is not None else None
        if pick is not None and pick.enter and l_i > 0:
            need = entry_burn(l_i, alpha) + pick.b_i + pick.s_i
            if pick.s_i > 0 and need <= l_i and need <= ant:
                return pick.b_i, pick.s_i
        return suggest_declare_bs(l_i, ant, alpha)

    async def _liveness_fuel(
        self,
        bot: BotWallet,
        row: Dict[str, Any],
        params: Dict[str, Any],
        by_addr: Dict[str, Dict[str, Any]],
    ) -> bool:
        """Genesis low on fuel: BUY ANT, paying up to break-even + survival premium.

        Orders execute inside a block, so refill starts while genesis can still
        declare (reserve of LIVENESS_RESERVE_BLOCKS). Critical fuel may overpay by
        ``survival_ant_premium`` so the stand does not strand itself.
        """
        alpha = Fraction(int(params.get("alpha_num") or 1), int(params.get("alpha_den") or 50))
        lam = Fraction(int(params.get("lambda_num") or 1), int(params.get("lambda_den") or 3))
        k = int(params.get("max_active_validators") or params.get("k") or 150)
        l_i = int(row.get("lzn_activated") or 0)
        ant = int(row.get("ant") or 0)
        f_i = entry_burn(l_i, alpha)
        if l_i <= 0 or ant >= LIVENESS_RESERVE_BLOCKS * (f_i + 1):
            return False
        book = await self.client.orderbook("ANT/WRT")
        if _side_orders(book, bot.address, "BUY"):
            return False
        summary = await self.client.chain_summary()
        snap = snapshot_from_chain(
            summary, book, lambda_num=lam.numerator, lambda_den=lam.denominator
        )
        agent = self.supervisor.agents.get(bot.seed)
        persona = agent.persona if agent is not None else balanced_persona(self.settings.horizon_blocks)
        rivals = self.supervisor.build_rivals(by_addr, bot.address)
        val = ant_value_validator(
            l_i, snap, rivals, persona, address=bot.address, alpha=alpha, lam=lam, k=k
        )
        if val.value < MIN_TRADE_PRICE:
            return False
        premium = max(0.0, float(self.settings.survival_ant_premium))
        ceiling = int(val.value * (1.0 + premium))
        best_ask = _best_ask(book, exclude_owner=bot.address)
        price = best_ask if MIN_TRADE_PRICE <= best_ask <= ceiling else ceiling
        want = LIVENESS_FUEL_BLOCKS * max(f_i + 1, val.burn_per_block)
        spendable = persona.spendable(int(row.get("wrt") or 0), WRT_FEE_RESERVE)
        qty = min(want, qty_affordable(spendable, price))
        if qty < MIN_ORDER:
            return False
        return await actions.place_order(
            self.client, bot, market="ANT/WRT", side="BUY", amount=qty, price=price
        )

    async def _liveness_loop(self) -> None:
        interval = max(0.01, float(self.settings.liveness_interval_sec))
        log.info("traffic liveness started interval=%.3fs → %s", interval, self.settings.node_url)
        while True:
            try:
                if self.running and self.settings.enable_declare:
                    await self._liveness_declare()
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("liveness error: %s", exc)
                self.supervisor._note(f"liveness: {exc}")
                await asyncio.sleep(max(1.0, interval))

    async def _loop(self) -> None:
        log.info("traffic economy started interval=%.3fs → %s", self.settings.poll_interval_sec, self.settings.node_url)
        while True:
            try:
                if not self.running:
                    await asyncio.sleep(self.settings.poll_interval_sec)
                    continue
                started = time.monotonic()
                await self.tick_once()
                elapsed = time.monotonic() - started
                delay = max(0.0, float(self.settings.poll_interval_sec) - elapsed)
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("tick error: %s", exc)
                self.supervisor._note(f"loop: {exc}")
                await asyncio.sleep(max(1.0, float(self.settings.poll_interval_sec)))
