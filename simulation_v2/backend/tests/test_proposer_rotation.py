"""Sole genesis member; CometBFT-style proposer priority rotates on the live set."""

from __future__ import annotations

from volnix.app.genesis import genesis_seeds_from_doc, load_genesis_doc
from volnix.consensus.validator_set import increment_proposer_priority
from volnix.crypto.keys import derive_keypair
from volnix.types.validator import Validator, ValidatorSet, voting_power


def test_genesis_bootstraps_one_validator(node):
    assert len(node.app.validator_set.validators) == 1
    assert len(node.app.state.genesis_validators) == 1
    assert node.app.state.lzn_minted_tokens == 1
    seeds = genesis_seeds_from_doc(load_genesis_doc(node.genesis_path))
    assert seeds == ["volnix-genesis-validator-v2"]
    assert node.app.validator_set.proposer == derive_keypair(seeds[0]).address


def test_single_genesis_proposes_blocks(node):
    addr = node.app.state.genesis_validator
    for _ in range(3):
        block = node.produce_block()
        assert block is not None
        assert block.header.proposer_address == addr
        assert len(node.app.validator_set.validators) == 1


def test_proposer_priority_rotates_equal_power_set():
    """K is not capped by genesis size: any equal-power set rotates proposers."""
    scale = 1_000_000
    vals = []
    for i, label in enumerate(("a", "b", "c")):
        addr = f"volnix1{label}"
        vals.append(
            Validator(
                address=addr,
                pub_hex=f"{i:064x}",
                l_i=scale,
                s_i=scale,
                w_i=1.0,
                power=voting_power(scale, scale),
                proposer_priority=0,
            )
        )
    vset = ValidatorSet(validators=vals, proposer=vals[0].address)
    addrs = {v.address for v in vals}
    seen: list[str] = []
    for _ in range(6):
        p = increment_proposer_priority(vset)
        seen.append(p.address)
        assert p.address in addrs
    assert set(seen) == addrs
