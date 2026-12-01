"""Innate bot temperament. Shapes *how* a bot chases WRT, never *what* it chases.

Derived deterministically from the wallet seed, so it survives restarts without
persistence and is never copied by peer imitation.
"""

from __future__ import annotations

import hashlib
import random
from dataclasses import asdict, dataclass
from typing import Any, Dict, Tuple

ARCHETYPE_CONSERVATIVE = "conservative"
ARCHETYPE_BALANCED = "balanced"
ARCHETYPE_AGGRESSIVE = "aggressive"
ARCHETYPE_PATIENT = "patient_trader"

# (weight, risk_aversion, horizon_mult, patience, cash_reserve_frac, inertia, optimism)
_ARCHETYPES: Dict[str, Tuple[float, float, float, float, float, float, float]] = {
    ARCHETYPE_CONSERVATIVE: (0.25, 0.80, 1.5, 0.70, 0.35, 2.0, -0.10),
    ARCHETYPE_BALANCED: (0.35, 0.50, 1.0, 0.50, 0.20, 1.0, 0.00),
    ARCHETYPE_AGGRESSIVE: (0.20, 0.20, 0.6, 0.25, 0.05, 0.6, 0.10),
    ARCHETYPE_PATIENT: (0.20, 0.50, 2.5, 0.90, 0.25, 1.5, 0.00),
}

JITTER = 0.15
HORIZON_MIN = 6
HORIZON_MAX = 2 * 10_080
OPTIMISM_MAX = 0.15
# Share of a forecast treated as uncertain; risk_aversion discounts this part.
FORECAST_UNCERTAINTY = 0.30


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


@dataclass(frozen=True)
class Persona:
    archetype: str
    risk_aversion: float
    horizon_blocks: int
    patience: float
    cash_reserve_frac: float
    inertia: float
    optimism: float

    def adjust_income(self, wrt: float) -> float:
        """Subjective value of an uncertain WRT forecast."""
        biased = float(wrt) * (1.0 + self.optimism)
        if biased <= 0:
            return biased
        return biased * (1.0 - self.risk_aversion * FORECAST_UNCERTAINTY)

    def declare_tolerance(self, entry_cost_wrt: int) -> int:
        """WRT loss per block accepted to keep a seat in the set (aggressive > conservative)."""
        return int((1.0 - self.risk_aversion) * max(0, int(entry_cost_wrt)))

    def spendable(self, wrt: int, fee_reserve: int = 0) -> int:
        return max(0, int(int(wrt) * (1.0 - self.cash_reserve_frac)) - int(fee_reserve))

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _build(archetype: str, base_horizon: int, rng: random.Random | None) -> Persona:
    _w, risk, h_mult, patience, cash, inertia, optimism = _ARCHETYPES[archetype]

    def j(v: float) -> float:
        if rng is None:
            return v
        return v * (1.0 + rng.uniform(-JITTER, JITTER))

    return Persona(
        archetype=archetype,
        risk_aversion=_clamp(j(risk), 0.0, 1.0),
        horizon_blocks=int(_clamp(round(j(h_mult) * max(1, int(base_horizon))), HORIZON_MIN, HORIZON_MAX)),
        patience=_clamp(j(patience), 0.0, 1.0),
        cash_reserve_frac=_clamp(j(cash), 0.0, 0.9),
        inertia=_clamp(j(inertia), 0.2, 5.0),
        optimism=_clamp(optimism + (rng.uniform(-0.05, 0.05) if rng else 0.0), -OPTIMISM_MAX, OPTIMISM_MAX),
    )


def balanced_persona(base_horizon: int = 12) -> Persona:
    return _build(ARCHETYPE_BALANCED, base_horizon, None)


def persona_from_seed(seed: str, base_horizon: int = 12, *, genesis: bool = False) -> Persona:
    if genesis:
        return balanced_persona(base_horizon)
    digest = hashlib.sha256(f"persona|{seed}".encode()).digest()
    rng = random.Random(int.from_bytes(digest[:8], "big"))
    names = list(_ARCHETYPES)
    weights = [_ARCHETYPES[n][0] for n in names]
    archetype = rng.choices(names, weights=weights, k=1)[0]
    return _build(archetype, base_horizon, rng)
