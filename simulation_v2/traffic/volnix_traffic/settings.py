"""Traffic process settings (env prefix VOLNIX_SIM2_TRAFFIC_)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

import yaml
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_YAML = Path(__file__).resolve().parent.parent / "config" / "default.yaml"


class TrafficSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="VOLNIX_SIM2_TRAFFIC_",
        env_file=".env",
        extra="ignore",
    )

    node_url: str = "http://127.0.0.1:8001"
    control_host: str = "127.0.0.1"
    control_port: int = 8002
    autostart: bool = True
    intensity: float = 2.0
    target_enrichment_bots: int = 50
    target_citizens: int = 109
    min_suppliers: int = 1
    min_validators: int = 1
    citizen_transfers_per_tick: int = 3
    horizon_blocks: int = 12
    peer_sample_min: int = 5
    peer_sample_max: int = 10
    role_flip_margin_wrt: int = 5_000_000
    flip_confirm_ticks: int = 3
    # Role change only in the last N blocks of the ANT epoch (emission cycle).
    flip_epoch_blocks_left: int = 2
    # Validators may overpay break-even by this fraction when ANT fuel is critically low.
    survival_ant_premium: float = 0.30
    max_new_per_tick: int = 3
    bootstrap_wrt: int = 5_000_000
    max_actions_per_tick: int = 40
    poll_interval_sec: float = 0.25
    liveness_interval_sec: float = 0.05
    # A pending declare older than this is treated as stuck (invalid at execution):
    # liveness then posts a declare from another validator without one pending.
    liveness_stall_sec: float = 10.0
    enable_market: bool = True
    enable_bots: bool = True
    enable_declare: bool = True
    enable_role_flip: bool = True
    genesis_seed: str = "volnix-genesis-validator-v2"
    genesis_seeds: list[str] = Field(
        default_factory=lambda: [
            "volnix-genesis-validator-v2",
        ]
    )
    config_path: Optional[Path] = None

    def resolved_genesis_seeds(self) -> list[str]:
        seeds = [s for s in self.genesis_seeds if s]
        if self.genesis_seed and self.genesis_seed not in seeds:
            seeds.insert(0, self.genesis_seed)
        return seeds or [self.genesis_seed]

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "TrafficSettings":
        cfg_path = path or _DEFAULT_YAML
        data: Dict[str, Any] = {}
        if cfg_path.is_file():
            with cfg_path.open() as f:
                raw = yaml.safe_load(f) or {}
            if isinstance(raw, dict):
                data = raw
        known = set(cls.model_fields) - {"config_path"}
        inst = cls(**{k: v for k, v in data.items() if k in known})
        inst.config_path = cfg_path
        env_inst = cls()
        for name in cls.model_fields:
            if name == "config_path":
                continue
            env_val = getattr(env_inst, name)
            default = cls.model_fields[name].default
            if env_val != default:
                setattr(inst, name, env_val)
        return inst
