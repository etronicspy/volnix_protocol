"""CometBFT-style proposer priority."""

from __future__ import annotations

from volnix.types.validator import Validator, ValidatorSet


def increment_proposer_priority(vset: ValidatorSet) -> Validator:
    if not vset.validators:
        raise ValueError("empty validator set")
    total = vset.total_power()
    for v in vset.validators:
        v.proposer_priority += v.power
    # Highest priority first; on ties smaller address wins (§6.1).
    proposer = sorted(vset.validators, key=lambda v: (-v.proposer_priority, v.address))[0]
    proposer.proposer_priority -= total
    vset.proposer = proposer.address
    return proposer
