# Volnix Simulator v2 — Traffic / Economy Engine

Separate process that drives **network traffic and economic behaviour** against
the simulation_v2 node. It does **not** live inside `backend/volnix/node/`.

Canon: working stand **5.8-sim** ([`../docs/volnix_protocol.md`](../docs/volnix_protocol.md)).

## What it does

Economy runs on its own wall-clock interval (`POLL_INTERVAL_SEC`), not 1:1 with
block height. A separate **liveness** loop keeps a `MsgDeclareParticipation` in
the mempool so the node can finalize while agents are still thinking.

1. **Adopt genesis** — seed `volnix-genesis-validator-v2` is enrichment agent #1 from tick 0.
2. **Citizen pool** — grow to 109 unverified wallets (no ZKP).
3. **Everyday spend** — *all* traffic wallets (citizens, enrichment, genesis) may send a small `bank/MsgSend` WRT each economy tick (mempool → consensus). Imitation of spending money; Intensity is the share that spends (0 = none, 10 = everyone with spare WRT). When intensity > 0, at least `CITIZEN_TRANSFERS_PER_TICK` (clamped 2–4) wallets spend.
4. **Enrichment pool** — up to 50 independent agents (including genesis). Each has its own P&L forecast, competitive `(b_i, s_i)` declare, and may sample 5–10 peer strategy cards to copy the best WRT growth. First new ZKP is a supplier (floor 1+1). Strategy details: [Bot strategy](#bot-strategy).
5. **Role change** — only near the ANT epoch end, after sellable inventory is gone; WRT moves to a new enrichment wallet with the new role, and the old bot stays as a **citizen** (bots never retire). Genesis cannot flip. Last supplier/validator cannot flip.

## Bot strategy

**Objective: end the horizon with as much WRT as possible.** ANT, LZN, roles and declares are only tools. Every action (buy, sell, activate, declare, flip) is taken only if it raises expected WRT.

- **Valuation in WRT** ([`valuation.py`](volnix_traffic/valuation.py)). Holdings count by **liquidation value**: what they would fetch against real bids now, walking book depth, own orders excluded. Supplier ANT is discounted toward 0 near the epoch wipe. Validator ANT cannot be sold (§4.1), so it counts at replacement cost. The success metric (`growth_wrt`, peer `card_score`) weights realized WRT fully and inventory at 50%, so bots copy whoever actually earned WRT.
- **Persona** ([`persona.py`](volnix_traffic/persona.py)). Each bot gets an innate temperament derived from `sha256(seed)` (stable across restarts, never copied by peers): `conservative`, `balanced`, `aggressive`, `patient_trader`, each with jitter. Fields: `risk_aversion`, `horizon_blocks` (scales `HORIZON_BLOCKS`), `patience`, `cash_reserve_frac`, `inertia` (scales flip margin and confirm ticks), `optimism`. Genesis is always `balanced`.
- **Validators.** Activate free LZN only when fuel still covers the new `f_i` (never activate while dry). Buy ANT up to break-even normally; when fuel is critically low, overpay by up to **`survival_ant_premium` (default 30%)** so the stand does not strand. An ask at or below that ceiling is crossed; otherwise a bid rests under it. The lot covers the persona's horizon, capped by its cash reserve. Buy LZN only while its price is below the extra declare income it brings over ~3× the horizon (LZN is not wiped). Declare only to **enter** the set (`f_i` burns anyway), and only if net WRT ≥ −tolerance; aggressive bots accept a small loss to keep their seat.
- **Suppliers.** Unsold ANT burns at the boundary, so the ANT ask follows a sell-through curve: it decays with time left (slower for patient sellers) and with inventory in excess of expected demand. The curve is anchored on the bot's own reference (last trade, otherwise private value), never on rivals' asks, so prices cannot spiral down to dust. The offered share grows to 100% near the wipe. A bid at or above the floor is hit. LZN starts at what capacity is worth to a typical validator; an ask that stays unsold halves every `horizon × (1 + 3·patience)` blocks.
- **Minimum tradable price.** Every ask and bid is at least `MIN_TRADE_PRICE` (100 micro-WRT per ANT), so a `MIN_ORDER` lot always costs ≥ 1 micro-WRT; the matcher skips 0-cost trades.
- **Role change.** Only in the last `flip_epoch_blocks_left` blocks of the ANT epoch, and only after ANT/free-LZN inventory is sold. Only WRT moves to the new enrichment wallet; the old wallet becomes a citizen bot (still earns WRT). Forecast of the new role is from cash alone.
- **Genesis** trades and declares like any other agent. Liveness fallback: if its ANT is below the reserve, the liveness loop posts one BUY ANT at up to break-even + survival premium.

The node signs operator txs atomically (`Node.compose_and_broadcast`) and keeps at most one pending declare per sender, so a bot can trade and declare in the same window without sequence gaps.

**Live path:** enrichment supervisor (`EnrichmentSupervisor` + `EnrichmentAgent`) plus
citizen spend and liveness declare.

**Two loops:** **liveness** (`LIVENESS_INTERVAL_SEC`, default 50 ms) posts declares
if the mempool has none (genesis first, then other validators). **Economy**
(`POLL_INTERVAL_SEC`, default 0.25 s) runs citizens / agent market / strategy against the
latest snapshot and does **not** catch up missed heights. traffic-ui **Time scale**
slider → node `/operator/time-scale` (compresses block wall-clock; traffic is independent).

Signing is done by the node via `/api/v1/operator/*` (seed → keypair → mempool).

When traffic is running, set **`VOLNIX_SIM2_AUTO_DECLARE=false`** on the node so in-node
genesis auto-declare does not overwrite the agent's competitive `(b_i, s_i)`. Leave
`AUTO_DECLARE=true` only as a fallback when traffic is stopped.

## Run

Terminal 1 — node:

```bash
cd simulation_v2/backend
pip install -r requirements-dev.txt
# recommended with traffic:
# export VOLNIX_SIM2_AUTO_DECLARE=false
python3 main.py
```

Terminal 2 — traffic:

```bash
cd simulation_v2/traffic
pip install -r requirements.txt
python3 main.py
```

Control API (default): `http://127.0.0.1:8002`

The stand dashboard (traffic controls, wallets/roles, time scale, reset) is
[`simulation_v2/traffic-ui`](../traffic-ui/README.md) (port 5176, `VITE_TRAFFIC_URL`, default `:8002`).
The explorer (`simulation_v2/frontend`) is read-only chain view and does not talk to this API.

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/status` | running, height, pools, floor, genesis, `params`, agents[], last tick, last liveness |
| POST | `/start` | `{ "intensity": 2.0 }` optional |
| POST | `/stop` | |
| POST | `/intensity` | `{ "intensity": 1.5 }` |
| GET | `/wallets` | local bot registry |
| POST | `/tick` | force one tick |
| POST | `/reset` | drop the local bot registry; chain state is unchanged |
| POST | `/release` | pause every bot except genesis; genesis only declares so blocks keep finalizing |

## Config

[`config/default.yaml`](config/default.yaml) plus env prefix **`VOLNIX_SIM2_TRAFFIC_`**:

| Variable | Default | Meaning |
|----------|---------|---------|
| `NODE_URL` | `http://127.0.0.1:8001` | Node base URL |
| `CONTROL_PORT` | `8002` | Control HTTP port |
| `AUTOSTART` | `true` | Start economy + liveness loops on boot |
| `TARGET_ENRICHMENT_BOTS` | `50` | Active S/V agents including genesis |
| `TARGET_CITIZENS` | `109` | Spontaneous WRT pool |
| `CITIZEN_TRANSFERS_PER_TICK` | `3` | Min MsgSend count per height when intensity > 0 (clamped 2–4) |
| `HORIZON_BLOCKS` | `12` | Per-agent P&L horizon |
| `PEER_SAMPLE_MIN` / `MAX` | `5` / `10` | Peer strategy cards sampled each tick |
| `MIN_SUPPLIERS` / `MIN_VALIDATORS` | `1` / `1` | Flip floor (keep at least one of each enrichment role) |
| `ROLE_FLIP_MARGIN_WRT` | `5000000` | Net-WRT gap before considering flip |
| `FLIP_CONFIRM_TICKS` | `3` | Consecutive ticks of flip signal before acting |
| `FLIP_EPOCH_BLOCKS_LEFT` | `2` | Role change only this many blocks before ANT epoch end |
| `SURVIVAL_ANT_PREMIUM` | `0.30` | Max overpay vs break-even when validator fuel is critical |
| `MAX_NEW_PER_TICK` | `3` | Max new citizens + enrichment wallets per economy tick |
| `BOOTSTRAP_WRT` | `5000000` | Mint to new wallets |
| `MAX_ACTIONS_PER_TICK` | `40` | Cap on everyday spenders per height |
| `ENABLE_ROLE_FLIP` | `true` | Allow enrichment role flips |
| `GENESIS_SEED` | `volnix-genesis-validator-v2` | Primary genesis (first of `genesis_seeds`) |
| `GENESIS_SEEDS` | three stand seeds | All adopted on start; empty mempool → multi-declare |
| `INTENSITY` | `2.0` | Spend share 0–10 (status / start / `/intensity`) |
| `POLL_INTERVAL_SEC` | `0.25` | Minimum spacing between economy ticks |
| `LIVENESS_INTERVAL_SEC` | `0.05` | How often to ensure declares are in the mempool |
| `ENABLE_MARKET` / `ENABLE_BOTS` / `ENABLE_DECLARE` | `true` | Daemon toggles |

## Funding note

Genesis has **no WRT premint** (§6.3). Bootstrap mint uses `/operator/mint` from the genesis validator after it earns block subsidy. Traffic declares genesis itself — keep node `VOLNIX_SIM2_AUTO_DECLARE=false` while this process is up.

## Tests

```bash
cd simulation_v2/traffic
python3 -m pytest -q
```
