from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


class SetupVerdict(BaseModel):
    decision: Literal["take", "skip"]
    news_bias: Literal["bullish", "bearish", "neutral"] = "neutral"
    confidence: float = Field(0.0, ge=0.0, le=1.0)
    reason: str = ""
    # Dataset fields: optional with safe defaults so free models that omit or garble them still validate.
    sentiment: float = 0.0               # -1.0 (bearish for the asset) .. +1.0 (bullish)
    catalyst_index: int | None = None    # index of the single most relevant headline

    @field_validator("sentiment", mode="before")
    @classmethod
    def _clamp_sentiment(cls, v):
        try:
            return max(-1.0, min(1.0, float(v)))
        except (TypeError, ValueError):
            return 0.0

    @field_validator("catalyst_index", mode="before")
    @classmethod
    def _clean_index(cls, v):
        try:
            return int(v) if v is not None else None
        except (TypeError, ValueError):
            return None


class HeadlineSummary(BaseModel):
    index: int
    summary: str


class HeadlineSummaries(BaseModel):
    items: list[HeadlineSummary]
