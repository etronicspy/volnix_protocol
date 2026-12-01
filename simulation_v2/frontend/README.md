# Volnix Explorer — simulation v2 frontend

Read-only blockchain explorer for the v2 simulator node (`simulation_v2/backend`).

Talks to explorer REST `/api/v1` and WebSocket `/ws` (default backend `http://127.0.0.1:8001`).
Stand dashboard (traffic, roles/accounts, wallets, time scale, reset) lives in
[`../traffic-ui`](../traffic-ui/README.md) (port 5176); the header links to it.

## Run

```bash
# terminal 1 — node
cd ../backend && python3 main.py

# terminal 2 — traffic / economy (optional)
cd ../traffic && pip install -r requirements.txt && python3 main.py

# terminal 3 — UI
cd simulation_v2/frontend
npm install
npm run dev

# terminal 4 — stand control UI (optional)
cd ../traffic-ui && npm install && npm run dev
```

Open [http://127.0.0.1:5174](http://127.0.0.1:5174).

Env overrides:

- `VITE_API_URL` — REST base (default `http://127.0.0.1:8001`)
- `VITE_WS_URL` — WebSocket (default `ws://127.0.0.1:8001/ws`)
- `VITE_TRAFFIC_UI_URL` — stand control UI for the header link (default `http://127.0.0.1:5176`)

## Pages

| Route | Purpose |
|-------|---------|
| `/` | Chain overview, supplies, recent blocks/txs |
| `/blocks`, `/blocks/:height` | Block tape + consensus (commit, PoVB, set diff, txs, events) |
| `/txs/:hash` | Transaction detail |
| `/accounts/:address` | Account deep-link (balances, orders, history) |
| `/market` | ANT/WRT and LZN/WRT books + trades |
| `/epochs` | Epoch boundary records |

Accounts-by-role and live ValidatorSet live in traffic-ui (**Роли**), not here.

API contract: [`../docs/API.md`](../docs/API.md).
