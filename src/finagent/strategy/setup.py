"""Combine SMC + S/R detectors into at most one setup per symbol."""
from __future__ import annotations

import pandas as pd

from .indicators import Setup, htf_bias
from .smc import detect_smc
from .sr import detect_sr

TF_ENTRY = "1h"
TF_HTF = "4h"


def find_setup(symbol: str, df_entry: pd.DataFrame, df_htf: pd.DataFrame, min_rr: float) -> Setup | None:
    bias = htf_bias(df_htf)
    smc = detect_smc(symbol, df_entry, bias, TF_ENTRY, TF_HTF, min_rr)
    sr = detect_sr(symbol, df_entry, bias, TF_ENTRY, TF_HTF, min_rr)
    if smc and sr and smc.side == sr.side:
        smc.tag = "combo"
        smc.detail = f"{smc.detail}+{sr.detail}"
        return smc
    cands = [s for s in (smc, sr) if s]
    return max(cands, key=lambda s: s.rr) if cands else None
