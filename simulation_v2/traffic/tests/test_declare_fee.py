"""Declare uses ANT PoVB cost; WRT competitive fee is for ordinary txs only."""

import pytest
from unittest.mock import AsyncMock

from volnix_traffic.actions import competitive_fee, declare
from volnix_traffic.registry import BotWallet, KIND_ENRICHMENT, ROLE_VALIDATOR


@pytest.mark.asyncio
async def test_competitive_fee_beats_pending_max():
    client = AsyncMock()
    client.unconfirmed = AsyncMock(
        return_value={
            "result": {
                "txs": [
                    {"auth_info": {"fee": {"amount": 3}}},
                    {"auth_info": {"fee": {"amount": 7}}},
                ]
            }
        }
    )
    assert await competitive_fee(client) == 8


@pytest.mark.asyncio
async def test_declare_defaults_to_zero_wrt_fee():
    """§5.4: first cost is ANT f_i; declare must not require WRT gas fee."""
    client = AsyncMock()
    client.declare = AsyncMock(return_value={"code": 0, "hash": "ab"})
    bot = BotWallet(seed="s", address="volnix1x", role=ROLE_VALIDATOR, kind=KIND_ENRICHMENT)
    assert await declare(client, bot, 1, 1) is True
    assert client.declare.await_args.kwargs["fee"] == 0
    client.unconfirmed.assert_not_awaited()
