from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator

from volnix.node.pace import TIME_SCALE_ALLOWED


class BroadcastTxRequest(BaseModel):
    tx: dict[str, Any]


class OperatorAccountRequest(BaseModel):
    seed: str


class OperatorMintRequest(BaseModel):
    address: str
    denom: str = "uwrt"
    amount: int


class OperatorRoleRequest(BaseModel):
    seed: str
    desired_role: str
    zkp_proof: str


class OperatorDeclareRequest(BaseModel):
    seed: str
    b_i: int
    s_i: int
    fee: int = 0


class OperatorOrderRequest(BaseModel):
    seed: str
    market: str
    side: str
    order_type: str = "LIMIT"
    amount: int
    price: int = 0
    fee: int = 0


class ConsensusFaultRequest(BaseModel):
    absent: list[str] = Field(default_factory=list)
    nil_vote: list[str] = Field(default_factory=list)


class ProduceRequest(BaseModel):
    count: int = 1


class PaceResetRequest(BaseModel):
    """Optional body for POST /operator/pace (force-reset attempt window)."""

    reset: bool = True


class TimeScaleRequest(BaseModel):
    """Stand-only wall-clock acceleration (discrete modes ×10…×10000)."""

    time_scale: float

    @field_validator("time_scale")
    @classmethod
    def _allowed_scale(cls, value: float) -> float:
        try:
            numeric = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("time_scale must be a number") from exc
        as_int = int(numeric)
        if as_int not in TIME_SCALE_ALLOWED or float(as_int) != numeric:
            allowed = ", ".join(str(x) for x in sorted(TIME_SCALE_ALLOWED))
            raise ValueError(f"time_scale must be one of: {allowed}")
        return float(as_int)
