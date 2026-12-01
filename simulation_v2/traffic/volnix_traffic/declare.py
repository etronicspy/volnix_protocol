"""Declare helpers for traffic liveness (§5.4 / §6.3)."""

from __future__ import annotations

from fractions import Fraction
from typing import Optional, Tuple

from volnix_traffic.compete import entry_burn


def suggest_declare_bs(l_i: int, ant: int, alpha: Fraction) -> Optional[Tuple[int, int]]:
    """Mirror node povb.suggest_declare_bs (§6.3(5) proportions)."""
    f_i = entry_burn(l_i, alpha)
    if l_i <= 0 or ant < f_i + 1:
        return None
    b_i = l_i // 2
    s_i = (2 * l_i) // 5
    if s_i <= 0:
        s_i = 1
    if f_i + b_i + s_i > l_i:
        b_i = max(0, l_i - f_i - s_i)
    need = f_i + b_i + s_i
    if need > ant:
        budget = ant - f_i
        if budget < 1:
            return None
        b_i = min(b_i, (budget * 5) // 9)
        s_i = budget - b_i
        if s_i <= 0:
            s_i = 1
            b_i = budget - 1
        if b_i < 0:
            return None
    if f_i + b_i + s_i > l_i or s_i <= 0:
        return None
    return b_i, s_i
