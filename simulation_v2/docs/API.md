# Simulator v2 API

Base URL (default): `http://127.0.0.1:8001`.

Two surfaces share the same node:

1. **CometBFT-compatible RPC** at the root (`/status`, `/block`, …).
2. **Explorer REST** under `/api/v1/` — primary contract for the frontend.
3. **WebSocket** `/ws` for live `new_block` / `new_tx` / `validator_set_update` / `epoch_boundary`.

Amounts in responses are **micro-units** unless a `*_display` field is present
(divide by `1_000_000`).

**WRT supply (canon 5.8-sim):** increases only by block subsidy on each finalized
height; **WRT is never burned**. Tx fees (`F`) are redistributed by `b_i` (applied
set or `last_earners`).

**Order / last-trade `price`:** integer **micro-WRT per 1 whole ANT or LZN**
(fixed-point WRT with 6 decimals). Example: `250_000` = 0.25 WRT per token.
Clearing cost: `(qty × price) // 1_000_000` where `qty` is micro-base.

---

## Explorer `/api/v1`

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/chain/summary` | Height, supplies, `L_total`, epoch/halving countdown, λ/α/K, `last_ant_wrt_price` / `last_lzn_wrt_price` (null until first trade), pace (`attempt_window_sec`, `time_scale`, `wall_sleep_sec` / compat `produce_interval_sec`, debt) + `auto_produce` |
| GET | `/blocks?tail=100` | Block tape (+ PoVB summary: `set_updated`, `n_declares`, `n_passed`, `sum_b`, `fill`, `l_decl`, `b_min`/`b_max`) |
| GET | `/blocks/{height}` | Block + `block_results` + `consensus` (signing/next set, commit for H, PoVB, voted/total power) |
| GET | `/txs` | Recent transactions (`hash`, `height`, `index`, `sender`, `code`, `summary`; `log` when `code ≠ 0`) |
| GET | `/txs/{hash}` | Decoded tx + result events |
| GET | `/accounts` | All wallets: role, set membership, balances (`?role=` optional) |
| GET | `/accounts/{address}` | Role, balances, activated LZN, last activity, open orders |
| GET | `/accounts/{address}/txs` | Account history (same list shape as `/txs`; optional `limit`) |
| GET | `/validators` | Current set: `L_i`, `w_i`, power, proposer |
| GET | `/validators/{address}` | One validator + account |
| GET | `/povb/{height}` | Declares, `f_i`, λ corridor, Fill, exclusions, top-K |
| GET | `/epochs` | Epoch records |
| GET | `/epochs/{n}` | Wipe / emit for one epoch |
| GET | `/market/orderbook?market=ANT/WRT` | Bids / asks (`ANT/WRT` or `LZN/WRT`) |
| GET | `/market/trades?tail=50&market=` | Recent `anteil.trade_executed` (`market` optional: `ANT/WRT` or `LZN/WRT`) |
| GET | `/market/candles?market=ANT/WRT&interval=300` | OHLC from `anteil.trade_executed` and block `header.time` (chain time, not wall clock). `interval` is `60`, `300`, `900`, or `3600` seconds. Price is micro-WRT per whole token; `volume` is micro-base. Buckets with no trades are omitted |
| GET | `/params` | Live DAO/genesis parameters |
| GET | `/supply` | WRT / LZN / ANT aggregates |
| GET | `/search?q=` | Height, tx hash, block hash, or address |
| POST | `/tx` | Broadcast a signed tx (`{ "tx": {…} }`) |

### Operator helpers (stand bootstrap, not protocol messages)

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/operator/account` | Derive `volnix1…` from a seed. Read-only: does not create an account |
| POST | `/operator/mint` | `MsgSend` WRT from genesis (must already hold subsidy; no premint). Used by traffic-ui **Кошельки** |
| POST | `/operator/verify` | Sign + mempool `MsgVerifyIdentity` |
| POST | `/operator/declare` | Sign + mempool `MsgDeclareParticipation` |
| POST | `/operator/order` | Sign + mempool `MsgPlaceOrder` |
| POST | `/operator/tx?seed=` | Sign + mempool arbitrary message list (body = `[{type,…}]`) |
| POST | `/operator/produce` | Produce `count` blocks now (skips a height if no `MsgDeclareParticipation` in mempool, canon 5.8-sim) |
| POST | `/operator/reset-chain` | Wipe the blockstore and reload genesis (height-0 time re-anchored to wall UTC). Stand `time_scale` is kept |
| GET/POST | `/operator/pace` | Adaptive attempt window (canon §6.2): GET status; POST `{ "reset": true }` force-resets to `BaseBlockTime` |
| GET/POST | `/operator/time-scale` | Stand-only acceleration: `{ "time_scale": 10\|100\|250\|500\|1000\|10000 }` → `wall_sleep = T / scale` (default 100). Traffic follows `produce_interval_sec` (= wall sleep). Chain/header time is independent: genesis anchors wall UTC, then +`base_block_time` per height |
| GET/POST | `/operator/produce-interval` | Compat: GET returns wall sleep as `interval_sec`; POST resets canonical attempt window. Prefer `/time-scale` for speed |
| GET/POST | `/operator/consensus` | Fault model: `absent` / `nil_vote` |

---

## Traffic process (`simulation_v2/traffic/`)

Separate economy / bot process. Default control URL: `http://127.0.0.1:8002`.
Talks to the node operator + explorer APIs; env prefix `VOLNIX_SIM2_TRAFFIC_*`.
See [`../traffic/README.md`](../traffic/README.md).

Pace: traffic economy ticks on `POLL_INTERVAL_SEC` (latest chain snapshot, no
per-height catch-up). A liveness loop (`LIVENESS_INTERVAL_SEC`) posts a declare
when the mempool has none so heights can finalize independently of the economy
tick. The **Time scale** slider in
`simulation_v2/traffic-ui` (port 5176) sets `/operator/time-scale`; that app is the stand dashboard (traffic, roles/accounts, wallets); the explorer `simulation_v2/frontend` is read-only chain view.
`intensity` is everyday **spend share** in `[0, 10]`
(0 = none, 10 = every funded wallet; floor also uses `citizen_transfers_per_tick`).

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/status` | running, height, intensity, pools, floor, genesis, `params`, `agents[]`, last tick (`spend_txs` / `citizen_txs`), last liveness (declare keepalive) |
| POST | `/start` | optional `{ "intensity": 2.0 }` |
| POST | `/stop` | pause economy + liveness loops |
| POST | `/intensity` | `{ "intensity": 1.5 }` |
| GET | `/wallets` | local bot registry (seeds / roles / kind); consumed by traffic-ui **Кошельки** |
| POST | `/tick` | force one citizens→enrichment-agents tick |
| POST | `/reset` | clear the local bot registry (chain state unchanged; the loop recruits again) |

---

## CometBFT RPC

`GET /status`, `/genesis`, `/block`, `/block_by_hash`, `/blockchain`,
`/block_results`, `/commit`, `/validators`, `/tx`, `/tx_search`, `/abci_query`,
`/unconfirmed_txs`, `/net_info`.

`POST /broadcast_tx_sync` with `{ "tx": {…} }`.

Responses wrap `{ "jsonrpc": "2.0", "id": -1, "result": … }`.

---

## WebSocket `/ws`

On connect: `{ "type": "init", "height", "chain_id", "app_hash" }`.

Then: `new_block`, `new_tx`, `validator_set_update`, `epoch_boundary`, `ping`.

---

## Transaction shape

```json
{
  "body": { "messages": [{ "type": "povb/MsgDeclareParticipation", "validator": "volnix1…", "b_i": 400000, "s_i": 200000 }], "memo": "", "timeout_height": 0 },
  "auth_info": { "signer_infos": [{ "address": "volnix1…", "pub_hex": "…", "sequence": 0 }], "fee": { "amount": 0, "gas_limit": 200000, "denom": "uwrt" } },
  "signatures": ["<64 hex>"]
}
```

Message types: `bank/MsgSend` (WRT only), `ident/MsgVerifyIdentity`,
`ident/MsgMigrateRole`, `ident/MsgResignRole` (stand: voluntary demotion to citizen for traffic role flip),
`lizenz/MsgActivateLZN`, `lizenz/MsgDeactivateLZN`,
`anteil/MsgPlaceOrder`, `anteil/MsgCancelOrder`, `povb/MsgDeclareParticipation`,
`gov/MsgSubmitProposal`, `gov/MsgVote`.
