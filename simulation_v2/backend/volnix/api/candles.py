"""OHLC built from on-chain ``anteil.trade_executed`` events and block time."""

from __future__ import annotations

import threading
from typing import Any, NamedTuple

from volnix.app.genesis import parse_time

CANDLE_INTERVALS = frozenset({60, 300, 900, 3600})


class Fill(NamedTuple):
    market: str
    time: int
    price: int
    amount: int


def aggregate_candles(fills: list[Fill], market: str, interval: int) -> list[dict[str, int]]:
    """Bucket fills in execution order. Empty buckets are omitted."""
    candles: list[dict[str, int]] = []
    current: dict[str, int] | None = None
    for fill in fills:
        if fill.market != market:
            continue
        bucket = fill.time - (fill.time % interval)
        if current is None or current["time"] != bucket:
            if current is not None:
                candles.append(current)
            current = {
                "time": bucket,
                "open": fill.price,
                "high": fill.price,
                "low": fill.price,
                "close": fill.price,
                "volume": fill.amount,
            }
            continue
        if fill.price > current["high"]:
            current["high"] = fill.price
        if fill.price < current["low"]:
            current["low"] = fill.price
        current["close"] = fill.price
        current["volume"] += fill.amount
    if current is not None:
        candles.append(current)
    return candles


class FillIndex:
    """Incremental scan of ``blocks.jsonl`` + ``block_results.jsonl``.

    ``_scanned`` is the number of paired records already consumed. A chain reset
    drops the on-disk count below that watermark and the index is rebuilt.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._scanned = 0
        self._times: dict[int, str] = {}
        self._fills: list[Fill] = []

    def candles(self, node: Any, market: str, interval: int) -> list[dict[str, int]]:
        with self._lock:
            self._sync(node)
            return aggregate_candles(self._fills, market, interval)

    def _sync(self, node: Any) -> None:
        n = min(node.blocks.record_count(), node.results.record_count())
        if n < self._scanned:
            self._scanned = 0
            self._times.clear()
            self._fills.clear()
        if n == self._scanned:
            return
        start = self._scanned
        for i, rec in enumerate(node.blocks.iter_raw_from(start)):
            if start + i >= n:
                break
            header = rec.get("header") or {}
            try:
                height = int(header["height"])
            except (KeyError, TypeError, ValueError):
                continue
            self._times[height] = str(header.get("time") or "")
        for i, rec in enumerate(node.results.iter_raw_from(start)):
            if start + i >= n:
                break
            self._ingest_results(rec)
        self._scanned = n

    def _ingest_results(self, rec: dict[str, Any]) -> None:
        try:
            height = int(rec["height"])
        except (KeyError, TypeError, ValueError):
            return
        raw_time = self._times.get(height) or ""
        if not raw_time:
            return
        try:
            unix = int(parse_time(raw_time).timestamp())
        except ValueError:
            return
        for tx in rec.get("txs_results") or []:
            for event in tx.get("events") or []:
                if event.get("type") != "anteil.trade_executed":
                    continue
                attrs = {
                    str(item.get("key")): item.get("value")
                    for item in (event.get("attributes") or [])
                    if isinstance(item, dict)
                }
                try:
                    price = int(attrs.get("price") or 0)
                    amount = int(attrs.get("amount") or 0)
                except (TypeError, ValueError):
                    continue
                market = str(attrs.get("market") or "")
                if not market or price <= 0 or amount <= 0:
                    continue
                self._fills.append(Fill(market, unix, price, amount))
