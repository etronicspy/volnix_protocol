"""Multi-proposer: equal-power genesis validators rotate via proposer priority."""

from __future__ import annotations

from volnix.app.genesis import genesis_seeds_from_doc, load_genesis_doc
from volnix.crypto.keys import derive_keypair


def test_genesis_bootstraps_three_validators(node):
    assert len(node.app.validator_set.validators) == 3
    assert len(node.app.state.genesis_validators) == 3
    assert node.app.state.lzn_minted_tokens == 3


def test_proposer_rotates_across_equal_power_genesis(node):
    seeds = genesis_seeds_from_doc(load_genesis_doc(node.genesis_path))
    addrs = {derive_keypair(s).address for s in seeds}
    assert len(addrs) == 3

    proposers: list[str] = []
    for _ in range(6):
        block = node.produce_block()
        assert block is not None
        proposers.append(block.header.proposer_address)
        assert block.header.proposer_address in addrs
        assert len(node.app.validator_set.validators) == 3

    assert len(set(proposers)) >= 2
    # Equal power → weighted RR should cycle through all three within a few heights.
    assert set(proposers) == addrs
