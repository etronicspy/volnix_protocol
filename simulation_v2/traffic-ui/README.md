# Volnix Traffic UI — simulation v2

Пульт стенда `simulation_v2`. Explorer (`simulation_v2/frontend`, порт 5174) — только
read-only цепь; wallet (`simulation_v2/wallet`, порт 5175) — личный кошелёк.

| Секция | Куда ходит | Что делает |
|--------|------------|------------|
| Pace | нода `GET /api/v1/operator/pace`, `POST /api/v1/operator/time-scale` | Режимы ×10/100/250/500/1000/10000 |
| Reset chain | нода `POST /api/v1/operator/reset-chain`, затем traffic `POST /reset` | Сброс блокстора и реестра ботов |
| Traffic | traffic `GET /status`, `POST /start|stop|tick|intensity|release|reset` | Экономика, Intensity, таблица агентов |
| Роли | нода `GET /api/v1/accounts`, `GET /api/v1/validators` | Аккаунты по ролям и текущий ValidatorSet |
| Кошельки | localStorage + traffic `GET /wallets`; нода `/api/v1/operator/*` (в т.ч. `mint`) и `/ws` | Сиды, боты, перевод, роль, declare, LZN, ордера, mint |

Ссылки на адреса и высоты открывают explorer в новой вкладке.

## Run

```bash
# terminal 1 — node (с traffic держите VOLNIX_SIM2_AUTO_DECLARE=false)
cd ../backend && python3 main.py

# terminal 2 — traffic / economy
cd ../traffic && pip install -r requirements.txt && python3 main.py

# terminal 3 — explorer (read-only, для ссылок)
cd ../frontend && npm install && npm run dev

# terminal 4 — traffic UI
cd simulation_v2/traffic-ui
npm install
npm run dev
```

Open [http://127.0.0.1:5176](http://127.0.0.1:5176).

Env overrides:

- `VITE_API_URL` — нода (default `http://127.0.0.1:8001`)
- `VITE_TRAFFIC_URL` — traffic control API (default `http://127.0.0.1:8002`)
- `VITE_EXPLORER_URL` — explorer (default `http://127.0.0.1:5174`)
- `VITE_WALLET_URL` — wallet UI (default `http://127.0.0.1:5175`)
- `VITE_WS_URL` — WebSocket ноды (default `ws://127.0.0.1:8001/ws`)

Сид-фразы локальных кошельков хранятся в `localStorage` (`volnix.traffic.wallets`) открытым текстом — только для стенда.

Контракт traffic API: [`../traffic/README.md`](../traffic/README.md); нода: [`../docs/API.md`](../docs/API.md).
