"""High-level bot actions via NodeClient (stub ZKP, transfers, market, activate)."""

from __future__ import annotations

import logging
import uuid
from typing import Any, Optional

from volnix_traffic.client import NodeClient
from volnix_traffic.registry import ROLE_SUPPLIER, ROLE_VALIDATOR, BotWallet

log = logging.getLogger("volnix_traffic.actions")


def stub_zkp() -> str:
    return f"stub-zkp-{uuid.uuid4().hex}"


def ok_broadcast(resp: dict[str, Any]) -> bool:
    code = resp.get("code")
    if code is None and "broadcast" in resp:
        code = (resp.get("broadcast") or {}).get("code")
    return code == 0 or code == "0" or code is None and "hash" in resp


async def create_wallet(client: NodeClient, bot: BotWallet) -> BotWallet:
    out = await client.create_account(bot.seed)
    bot.address = str(out.get("address") or "")
    bot.pub_hex = str(out.get("pub_hex") or "")
    return bot


async def fund_wrt(client: NodeClient, bot: BotWallet, amount: int) -> bool:
    if amount <= 0 or not bot.address:
        return False
    try:
        out = await client.mint_wrt(bot.address, amount)
    except Exception as exc:
        log.debug("fund %s failed: %s", bot.address, exc)
        return False
    ok = ok_broadcast(out)
    if ok:
        bot.funded = True
    return ok


async def verify_identity(client: NodeClient, bot: BotWallet, desired_role: str) -> bool:
    if desired_role not in (ROLE_SUPPLIER, ROLE_VALIDATOR):
        return False
    proof = bot.zkp_id or stub_zkp()
    try:
        out = await client.verify(bot.seed, desired_role, proof)
    except Exception as exc:
        log.debug("verify %s failed: %s", bot.seed, exc)
        return False
    if ok_broadcast(out):
        bot.zkp_id = proof
        bot.verified = True
        bot.desired_role = desired_role
        bot.role = desired_role
        return True
    return False


async def send_wrt(client: NodeClient, bot: BotWallet, to_address: str, amount: int) -> bool:
    if amount <= 0 or not bot.address or not to_address:
        return False
    try:
        fee = await competitive_fee(client)
        out = await client.signed_tx(
            bot.seed,
            [
                {
                    "type": "bank/MsgSend",
                    "from_address": bot.address,
                    "to_address": to_address,
                    "denom": "uwrt",
                    "amount": int(amount),
                }
            ],
            fee=fee,
        )
    except Exception as exc:
        log.debug("send %s failed: %s", bot.address, exc)
        return False
    return ok_broadcast(out)


async def deactivate_lzn(client: NodeClient, bot: BotWallet, amount: int, reason: str = "strategy") -> bool:
    if amount <= 0 or not bot.address:
        return False
    try:
        fee = await competitive_fee(client)
        out = await client.signed_tx(
            bot.seed,
            [
                {
                    "type": "lizenz/MsgDeactivateLZN",
                    "validator": bot.address,
                    "amount": int(amount),
                    "reason": reason,
                }
            ],
            fee=fee,
        )
    except Exception as exc:
        log.debug("deactivate %s failed: %s", bot.address, exc)
        return False
    return ok_broadcast(out)


async def activate_lzn(client: NodeClient, bot: BotWallet, amount: int) -> bool:
    if amount <= 0 or not bot.address:
        return False
    try:
        fee = await competitive_fee(client)
        out = await client.signed_tx(
            bot.seed,
            [
                {
                    "type": "lizenz/MsgActivateLZN",
                    "validator": bot.address,
                    "amount": int(amount),
                }
            ],
            fee=fee,
        )
    except Exception as exc:
        log.debug("activate %s failed: %s", bot.address, exc)
        return False
    return ok_broadcast(out)


async def place_order(
    client: NodeClient,
    bot: BotWallet,
    *,
    market: str,
    side: str,
    amount: int,
    price: int,
    order_type: str = "LIMIT",
) -> bool:
    if amount <= 0:
        return False
    try:
        fee = await competitive_fee(client)
        out = await client.place_order(
            bot.seed,
            market=market,
            side=side,
            amount=amount,
            price=price,
            order_type=order_type,
            fee=fee,
        )
    except Exception as exc:
        log.debug("order %s failed: %s", bot.address, exc)
        return False
    return ok_broadcast(out)


async def resign_role(client: NodeClient, bot: BotWallet) -> bool:
    """On-chain demotion to citizen (frees ZKP for the flip wallet)."""
    if not bot.address:
        return False
    try:
        fee = await competitive_fee(client)
        out = await client.signed_tx(
            bot.seed,
            [{"type": "ident/MsgResignRole", "address": bot.address}],
            fee=fee,
        )
    except Exception as exc:
        log.debug("resign %s failed: %s", bot.address, exc)
        return False
    return ok_broadcast(out)


async def cancel_order(client: NodeClient, bot: BotWallet, order_id: str) -> bool:
    if not order_id:
        return False
    try:
        fee = await competitive_fee(client)
        out = await client.signed_tx(
            bot.seed,
            [
                {
                    "type": "anteil/MsgCancelOrder",
                    "owner": bot.address,
                    "order_id": order_id,
                }
            ],
            fee=fee,
        )
    except Exception as exc:
        log.debug("cancel %s failed: %s", bot.address, exc)
        return False
    return ok_broadcast(out)


async def competitive_fee(client: NodeClient, *, bump: int = 1) -> int:
    """Beat the highest pending WRT fee so ordinary txs win §5.2 packing among ready tips.

    Not used for MsgDeclareParticipation: PoVB cost is ANT (`f_i` + `b_i` + `s_i`), not WRT.
    """
    floor = max(1, int(bump))
    try:
        data = await client.unconfirmed()
    except Exception:
        return floor
    result = data.get("result") if isinstance(data.get("result"), dict) else data
    txs = result.get("txs") if isinstance(result, dict) else None
    if not isinstance(txs, list):
        return floor
    top = 0
    for tx in txs:
        if not isinstance(tx, dict):
            continue
        auth = tx.get("auth_info") if isinstance(tx.get("auth_info"), dict) else {}
        fee = auth.get("fee") if isinstance(auth.get("fee"), dict) else {}
        top = max(top, int(fee.get("amount") or 0))
    return max(floor, top + 1)


async def declare(
    client: NodeClient,
    bot: BotWallet,
    b_i: int,
    s_i: int,
    *,
    fee: int = 0,
) -> bool:
    """Post declare. WRT tx-fee defaults to 0 — entry cost is ANT f_i (§5.4), not gas market."""
    try:
        out = await client.declare(bot.seed, b_i, s_i, fee=max(0, int(fee)))
    except Exception as exc:
        log.debug("declare %s failed: %s", bot.address, exc)
        return False
    return ok_broadcast(out)
