"""Persona: deterministic temperament derived from the wallet seed."""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from volnix_traffic.agent import EnrichmentAgent, StrategyCard
from volnix_traffic.persona import (
    ARCHETYPE_AGGRESSIVE,
    ARCHETYPE_BALANCED,
    ARCHETYPE_CONSERVATIVE,
    ARCHETYPE_PATIENT,
    HORIZON_MAX,
    HORIZON_MIN,
    balanced_persona,
    persona_from_seed,
)
from volnix_traffic.registry import KIND_ENRICHMENT, ROLE_VALIDATOR, BotWallet


def test_persona_is_deterministic_per_seed():
    assert persona_from_seed("bot-7") == persona_from_seed("bot-7")
    assert persona_from_seed("bot-7") != persona_from_seed("bot-8")


def test_genesis_is_balanced():
    p = persona_from_seed("volnix-genesis-validator-v2", genesis=True)
    assert p == balanced_persona()
    assert p.archetype == ARCHETYPE_BALANCED


def test_archetypes_all_appear_and_stay_in_bounds():
    personas = [persona_from_seed(f"seed-{i}") for i in range(400)]
    counts = Counter(p.archetype for p in personas)
    assert set(counts) == {
        ARCHETYPE_CONSERVATIVE,
        ARCHETYPE_BALANCED,
        ARCHETYPE_AGGRESSIVE,
        ARCHETYPE_PATIENT,
    }
    for p in personas:
        assert 0.0 <= p.risk_aversion <= 1.0
        assert 0.0 <= p.patience <= 1.0
        assert 0.0 <= p.cash_reserve_frac <= 0.9
        assert HORIZON_MIN <= p.horizon_blocks <= HORIZON_MAX
        assert -0.15 <= p.optimism <= 0.15


def test_risk_aversion_shrinks_income_and_tolerance():
    calm = balanced_persona()
    from dataclasses import replace

    timid = replace(calm, risk_aversion=1.0)
    bold = replace(calm, risk_aversion=0.0)
    assert timid.adjust_income(1_000) < bold.adjust_income(1_000)
    assert timid.declare_tolerance(1_000) == 0
    assert bold.declare_tolerance(1_000) == 1_000


def test_agent_takes_horizon_and_inertia_from_persona():
    wallet = BotWallet(seed="bot-x", address="volnix1x", role=ROLE_VALIDATOR, kind=KIND_ENRICHMENT)
    p = persona_from_seed("bot-x", 12)
    ag = EnrichmentAgent(wallet, horizon=12, role_flip_margin_wrt=1_000_000, flip_confirm_ticks=3)
    assert ag.persona == p
    assert ag.horizon == p.horizon_blocks
    assert ag.role_flip_margin_wrt == int(1_000_000 * p.inertia)


def test_adopt_copies_tactics_not_persona():
    wallet = BotWallet(seed="bot-y", address="volnix1y", role=ROLE_VALIDATOR, kind=KIND_ENRICHMENT)
    ag = EnrichmentAgent(wallet)
    before = ag.persona
    ag.adopt(
        StrategyCard(
            address="volnix1peer",
            role=ROLE_VALIDATOR,
            b_frac=0.7,
            s_frac=0.2,
            activate_ratio=1.0,
            ask_shade=1.1,
            bid_shade=0.8,
            desired_role=ROLE_VALIDATOR,
            growth_wrt=1,
            expected_wrt=1,
        )
    )
    assert ag.strategy.b_frac == 0.7
    assert ag.persona == before
