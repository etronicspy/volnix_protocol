from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from config.settings import Settings
from tests.conftest import write_genesis
from volnix.api.app import create_app
from volnix.app.genesis import parse_time
from volnix.app.state import SCALE, Account
from volnix.crypto.keys import derive_keypair
from volnix.types.role import Role


def test_explorer_and_rpc(tmp_path: Path):
    g = write_genesis(tmp_path / "genesis.default.json", epoch_blocks=10)
    settings = Settings(
        data_dir=tmp_path / "data",
        genesis_path=g,
        auto_produce=False,
        auto_declare=True,  # STAND-ONLY: finalize heights without traffic
    )
    app = create_app(settings, auto_produce=False)
    with TestClient(app) as client:
        r = client.get("/")
        assert r.status_code == 200
        assert r.json()["chain_id"] == "volnix-sim-2"
        st = client.get("/status")
        assert st.status_code == 200
        assert st.json()["result"]["sync_info"]["latest_block_height"] == "0"
        summary = client.get("/api/v1/chain/summary")
        assert summary.status_code == 200
        body = summary.json()
        assert body["height"] == 0
        assert body["params"]["k"] == 150
        assert body["attempt_window_sec"] == 60
        assert body["pace_debt_blocks"] == 0
        assert body["missed_budget_sec"] == 0
        assert body["time_scale"] == 100.0
        assert body["wall_sleep_sec"] == 0.6
        assert body["produce_interval_sec"] == 0.6
        assert body["auto_produce"] is False
        # Genesis anchored to wall UTC (not fixed 2026-01-01 template).
        genesis_dt = parse_time(body["time"])
        assert abs((datetime.now(timezone.utc) - genesis_dt).total_seconds()) < 120
        blocks = client.get("/api/v1/blocks")
        assert blocks.status_code == 200
        assert blocks.json()["latest"] == 0
        produced = client.post("/api/v1/operator/produce", json={"count": 1})
        assert produced.status_code == 200
        assert produced.json()["produced"] == [1]
        b1_time = parse_time(client.get("/api/v1/blocks/1").json()["block"]["header"]["time"])
        assert b1_time - genesis_dt == timedelta(seconds=60)

        pace = client.get("/api/v1/operator/pace")
        assert pace.status_code == 200
        assert pace.json()["attempt_window_sec"] == 60
        assert pace.json()["base_block_time"] == 60
        assert pace.json()["time_scale"] == 100.0
        assert pace.json()["wall_sleep_sec"] == 0.6

        ts = client.post("/api/v1/operator/time-scale", json={"time_scale": 1000})
        assert ts.status_code == 200
        assert ts.json()["time_scale"] == 1000.0
        assert ts.json()["wall_sleep_sec"] == 0.06
        assert ts.json()["produce_interval_sec"] == 0.06
        bad_ts = client.post("/api/v1/operator/time-scale", json={"time_scale": 60})
        assert bad_ts.status_code == 422
        bad_zero = client.post("/api/v1/operator/time-scale", json={"time_scale": 0})
        assert bad_zero.status_code == 422

        interval = client.get("/api/v1/operator/produce-interval")
        assert interval.status_code == 200
        assert interval.json()["interval_sec"] == 0.06
        assert interval.json()["attempt_window_sec"] == 60
        assert interval.json()["time_scale"] == 1000.0

        # Simulate empty attempts then reset via POST
        node = app.state.node
        node.pace.on_empty_attempt()
        assert node.pace.attempt_window_sec == 30
        reset = client.post("/api/v1/operator/pace", json={"reset": True})
        assert reset.status_code == 200
        assert reset.json()["attempt_window_sec"] == 60
        assert reset.json()["missed_budget_sec"] == 0
        assert reset.json()["time_scale"] == 1000.0
        assert reset.json()["wall_sleep_sec"] == 0.06

        summary_iv = client.get("/api/v1/chain/summary")
        assert summary_iv.status_code == 200
        assert summary_iv.json()["attempt_window_sec"] == 60
        assert summary_iv.json()["time_scale"] == 1000.0
        assert summary_iv.json()["produce_interval_sec"] == 0.06

        accounts = client.get("/api/v1/accounts")
        assert accounts.status_code == 200
        body = accounts.json()
        assert body["count"] >= 1
        row = body["accounts"][0]
        assert "address" in row and "role" in row
        assert "wrt_display" in row and "ant_display" in row
        assert row["role"] == "validator"
        assert row["in_validator_set"] is True
        b1 = client.get("/api/v1/blocks/1")
        assert b1.status_code == 200
        body1 = b1.json()
        assert body1["block"]["header"]["height"] == 1
        assert "consensus" in body1
        cons = body1["consensus"]
        assert cons["next_set"] is not None
        assert cons["signing_set"] is not None
        assert cons["commit"] is not None
        assert cons["commit"]["height"] == 1
        assert cons["total_power"] >= 1
        assert cons["voted_power"] >= 1

        tape = client.get("/api/v1/blocks?tail=10")
        assert tape.status_code == 200
        rows = tape.json()["blocks"]
        assert any(r["height"] == 1 for r in rows)
        row1 = next(r for r in rows if r["height"] == 1)
        assert "set_updated" in row1
        assert "n_declares" in row1
        assert "sum_b" in row1
        assert "fill" in row1

        # Second block stores commit for height 1 on last_commit
        produced2 = client.post("/api/v1/operator/produce", json={"count": 1})
        assert produced2.status_code == 200
        b1b = client.get("/api/v1/blocks/1").json()
        assert b1b["consensus"]["commit"]["height"] == 1
        b2 = client.get("/api/v1/blocks/2").json()
        assert b2["consensus"]["commit"]["height"] == 2
        assert b2["block"]["last_commit"]["height"] == 1

        rpc_block = client.get("/block", params={"height": 1})
        assert rpc_block.status_code == 200
        search = client.get("/api/v1/search", params={"q": "1"})
        assert search.json()["kind"] == "block"


def test_reset_chain_reloads_genesis(tmp_path: Path):
    g = write_genesis(tmp_path / "genesis.default.json", epoch_blocks=10)
    settings = Settings(
        data_dir=tmp_path / "data",
        genesis_path=g,
        auto_produce=False,
        auto_declare=True,
    )
    app = create_app(settings, auto_produce=False)
    with TestClient(app) as client:
        assert client.post("/api/v1/operator/produce", json={"count": 1}).json()["produced"] == [1]
        assert client.post("/api/v1/operator/time-scale", json={"time_scale": 250}).status_code == 200
        before = client.get("/api/v1/chain/summary").json()["time"]
        wiped = client.post("/api/v1/operator/reset-chain")
        assert wiped.status_code == 200
        body = wiped.json()
        assert body["height"] == 0
        assert body["time_scale"] == 250.0
        assert client.get("/status").json()["result"]["sync_info"]["latest_block_height"] == "0"
        assert client.get("/api/v1/blocks").json()["latest"] == 0
        assert client.get("/api/v1/blocks/1").status_code == 404
        after = client.get("/api/v1/chain/summary").json()["time"]
        assert after.endswith("Z")
        # Reset re-anchors genesis to a fresh wall UTC (may equal before if same second).
        assert abs((parse_time(after) - parse_time(before)).total_seconds()) < 120
        again = client.post("/api/v1/operator/produce", json={"count": 1})
        assert again.status_code == 200
        assert again.json()["produced"] == [1]
        b1 = parse_time(client.get("/api/v1/blocks/1").json()["block"]["header"]["time"])
        assert b1 - parse_time(after) == timedelta(seconds=60)


def _place(client: TestClient, seed: str, side: str, amount: int, price: int) -> None:
    res = client.post(
        "/api/v1/operator/order",
        json={
            "seed": seed,
            "market": "ANT/WRT",
            "side": side,
            "order_type": "LIMIT",
            "amount": amount,
            "price": price,
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["code"] == 0, body


def test_market_candles(tmp_path: Path):
    g = write_genesis(tmp_path / "genesis.default.json")
    settings = Settings(
        data_dir=tmp_path / "data",
        genesis_path=g,
        auto_produce=False,
        auto_declare=True,
    )
    app = create_app(settings, auto_produce=False)
    with TestClient(app) as client:
        supplier = derive_keypair("candle-supplier")
        app.state.node.app.state.accounts[supplier.address] = Account(
            address=supplier.address,
            pub_hex=supplier.pub_hex,
            role=Role.SUPPLIER,
            ant=3 * SCALE,
        )
        assert client.post("/api/v1/operator/produce", json={"count": 1}).json()["produced"] == [1]

        _place(client, "candle-supplier", "SELL", SCALE, 2_000_000)
        _place(client, "volnix-genesis-validator-v2", "BUY", SCALE, 2_000_000)
        assert client.post("/api/v1/operator/produce", json={"count": 1}).json()["produced"] == [2]

        _place(client, "candle-supplier", "SELL", 2 * SCALE, 5_000_000)
        _place(client, "volnix-genesis-validator-v2", "BUY", 2 * SCALE, 5_000_000)
        assert client.post("/api/v1/operator/produce", json={"count": 1}).json()["produced"] == [3]

        fine = client.get("/api/v1/market/candles", params={"market": "ANT/WRT", "interval": 60})
        assert fine.status_code == 200
        body = fine.json()
        assert body["interval_sec"] == 60
        candles = body["candles"]
        assert len(candles) == 2
        assert candles[0]["open"] == candles[0]["close"] == 2_000_000
        assert candles[0]["high"] == candles[0]["low"] == 2_000_000
        assert candles[0]["volume"] == SCALE
        assert candles[1]["open"] == candles[1]["close"] == 5_000_000
        assert candles[1]["volume"] == 2 * SCALE
        assert candles[1]["time"] == candles[0]["time"] + 60

        merged = client.get("/api/v1/market/candles", params={"market": "ANT/WRT", "interval": 300})
        assert merged.status_code == 200
        one = merged.json()["candles"]
        assert len(one) == 1
        assert one[0]["open"] == 2_000_000
        assert one[0]["high"] == 5_000_000
        assert one[0]["low"] == 2_000_000
        assert one[0]["close"] == 5_000_000
        assert one[0]["volume"] == 3 * SCALE

        lzn = client.get("/api/v1/market/candles", params={"market": "LZN/WRT", "interval": 60})
        assert lzn.status_code == 200
        assert lzn.json()["candles"] == []

        bad_interval = client.get("/api/v1/market/candles", params={"market": "ANT/WRT", "interval": 120})
        assert bad_interval.status_code == 400
        bad_market = client.get("/api/v1/market/candles", params={"market": "NOPE", "interval": 60})
        assert bad_market.status_code == 400

        trades = client.get("/api/v1/market/trades", params={"tail": 40, "market": "ANT/WRT"})
        assert trades.status_code == 200
        rows = trades.json()["trades"]
        assert len(rows) == 2
        assert all(row["market"] == "ANT/WRT" for row in rows)
        assert client.get("/api/v1/market/trades", params={"market": "LZN/WRT"}).json()["trades"] == []

        wiped = client.post("/api/v1/operator/reset-chain")
        assert wiped.status_code == 200
        after = client.get("/api/v1/market/candles", params={"market": "ANT/WRT", "interval": 60})
        assert after.json()["candles"] == []
