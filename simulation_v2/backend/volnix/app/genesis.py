from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from volnix.app.state import SCALE, Account, AppState, Params
from volnix.crypto.hashing import hash_obj
from volnix.crypto.keys import derive_keypair
from volnix.types.block import Block, BlockResults, Commit, Header, empty_block_id, evidence_hash
from volnix.types.role import Role
from volnix.types.validator import Validator, ValidatorSet, voting_power


def load_genesis_doc(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def genesis_validator_entries(app: dict[str, Any]) -> list[dict[str, Any]]:
    """Prefer genesis_validators[]; singular genesis_validator still accepted."""
    raw = app.get("genesis_validators")
    if isinstance(raw, list) and raw:
        return [e for e in raw if isinstance(e, dict) and e.get("seed")]
    gv = app.get("genesis_validator")
    if isinstance(gv, dict) and gv.get("seed"):
        return [gv]
    return [{"seed": "volnix-genesis-validator-v2", "lzn_activated": 1, "wrt": 0}]


def genesis_seeds_from_doc(doc: dict[str, Any]) -> list[str]:
    return [str(e["seed"]) for e in genesis_validator_entries(doc.get("app_state", {}))]


def init_state(doc: dict[str, Any]) -> tuple[AppState, ValidatorSet, Block]:
    app = doc.get("app_state", {})
    params = Params.from_dict(app.get("params", {}))
    entries = genesis_validator_entries(app)
    if len(entries) != 1:
        raise ValueError("canon §6.3 requires exactly one genesis validator")
    params.validate()

    state = AppState()
    state.params = params
    state.chain_id = doc.get("chain_id", "volnix-sim-2")
    state.genesis_time = doc.get("genesis_time", "2026-01-01T00:00:00Z")
    state.height = 0

    validators: list[Validator] = []
    minted_tokens = 0
    for entry in entries:
        kp = derive_keypair(str(entry["seed"]))
        lzn_tokens = int(entry.get("lzn_activated", 1))
        lzn_act = lzn_tokens * SCALE
        # §6.3: genesis ANT = EpochBlocks × L_total (whole tokens → micro).
        ant_tokens = int(params.epoch_blocks) * lzn_tokens
        ant = ant_tokens * SCALE
        wrt = int(entry.get("wrt", 0))
        acc = Account(
            address=kp.address,
            pub_hex=kp.pub_hex,
            role=Role.VALIDATOR,
            wrt=wrt,
            lzn=0,
            lzn_activated=lzn_act,
            ant=ant,
            last_tx_height=0,
            genesis_no_zkp=True,
            created_height=0,
            lzn_freeze_until=params.lzn_freeze_period,
        )
        state.accounts[kp.address] = acc
        state.wrt_supply += wrt
        minted_tokens += lzn_tokens
        # Bootstrap weight: full stake so each genesis validator can propose.
        validators.append(
            Validator(
                address=kp.address,
                pub_hex=kp.pub_hex,
                l_i=lzn_act,
                s_i=lzn_act,
                w_i=1.0,
                power=voting_power(lzn_act, lzn_act),
                proposer_priority=0,
            )
        )

    if not validators:
        raise ValueError("genesis requires at least one validator")

    state.genesis_validator = validators[0].address
    state.genesis_validators = [v.address for v in validators]
    state.lzn_minted_tokens = minted_tokens
    state.lzn_pool_remaining = params.lzn_total_supply - minted_tokens

    vset = ValidatorSet(validators=validators, proposer=validators[0].address)

    consensus_hash = hash_obj(doc.get("consensus_params", {}))
    header = Header(
        version={"block": "11", "app": "1"},
        chain_id=state.chain_id,
        height=0,
        time=state.genesis_time,
        last_block_id=empty_block_id(),
        last_commit_hash=hash_obj({"height": 0, "round": 0, "signatures": []}),
        data_hash=hash_obj({"txs": []}),
        validators_hash=vset.hash(),
        next_validators_hash=vset.hash(),
        consensus_hash=consensus_hash,
        app_hash=state.app_hash(),
        last_results_hash=hash_obj([]),
        evidence_hash=evidence_hash([]),
        proposer_address=validators[0].address,
    )
    block = Block(
        header=header,
        data={"txs": []},
        evidence=[],
        last_commit=Commit(height=0, round=0, block_id=empty_block_id(), signatures=[]),
    )
    return state, vset, block


def genesis_results() -> BlockResults:
    return BlockResults(height=0)


def parse_time(iso: str) -> datetime:
    if iso.endswith("Z"):
        iso = iso[:-1] + "+00:00"
    return datetime.fromisoformat(iso).astimezone(timezone.utc)


def format_time(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def wall_now_iso() -> str:
    """Current wall-clock UTC for genesis anchoring (stand start / reset)."""
    return format_time(datetime.now(timezone.utc))


def stamp_genesis_wall_time(state: AppState, genesis_block: Block) -> str:
    """Anchor height-0 header (and state.genesis_time) to wall UTC now.

    After this, every produced height advances by ``base_block_time`` only —
    internal sim time, not wall clock.
    """
    now = wall_now_iso()
    state.genesis_time = now
    genesis_block.header.time = now
    return now
