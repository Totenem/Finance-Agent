from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class SetupVerdict(BaseModel):
    decision: Literal["take", "skip"]
    news_bias: Literal["bullish", "bearish", "neutral"] = "neutral"
    confidence: float = Field(0.0, ge=0.0, le=1.0)
    reason: str = ""


class HeadlineSummary(BaseModel):
    index: int
    summary: str


class HeadlineSummaries(BaseModel):
    items: list[HeadlineSummary]
