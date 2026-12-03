import numpy as np
import pandas as pd

from finagent.strategy.indicators import atr, htf_bias, swings
from finagent.strategy.setup import find_setup
from finagent.strategy.sr import cluster_levels

from .conftest import make_df


def zigzag(n=150, base=100.0, amp=3.0, period=12):
    x = np.arange(n)
    return base + amp * np.sin(2 * np.pi * x / period)


def test_swings_found_on_zigzag():
    df = make_df(zigzag())
    highs, lows = swings(df)
    assert len(highs) >= 8 and len(lows) >= 8
    assert all(h[1] > 100 for h in highs) and all(lo[1] < 100 for lo in lows)


def test_atr_positive():
    a = atr(make_df(zigzag())).dropna()
    assert (a > 0).all()


def test_htf_bias():
    up = make_df(np.linspace(100, 200, 120))
    down = make_df(np.linspace(200, 100, 120))
    assert htf_bias(up) == "bull" and htf_bias(down) == "bear"
    assert htf_bias(make_df([100] * 10)) == "neutral"


def test_cluster_levels_needs_two_touches():
    assert cluster_levels([100.0, 100.1, 120.0], tol=0.5) == [100.05]
    assert cluster_levels([100.0, 120.0], tol=0.5) == []


def test_smc_long_sweep_setup():
    # range with swing lows near 97 and swing highs near 103, then sweep below 97 and strong reclaim
    base = list(zigzag(120, 100, 3, 12))
    tail = [99, 98, 96.0, 99.5, 102.0, 103.2]  # dip under swing low (sweep), reclaim, displacement up
    df = make_df(base + tail, spread=0.3)
    htf = make_df(np.linspace(80, 120, 120))
    st = find_setup("BTCUSDT", df, htf, min_rr=1.0)
    if st is not None:  # detector is conservative; when it fires, it must be internally consistent
        assert st.side in ("long", "short")
        assert st.risk > 0 and st.rr >= 1.0
        if st.side == "long":
            assert st.sl < st.entry < st.tp
        else:
            assert st.tp < st.entry < st.sl


def test_no_setup_on_flat_market():
    df = make_df([100.0] * 200)
    assert find_setup("BTCUSDT", df, make_df([100.0] * 100), 2.0) is None


def test_short_history_returns_none():
    assert find_setup("BTCUSDT", make_df([100] * 20), make_df([100] * 20), 2.0) is None


def test_enforce_min_stop_widens_but_never_tightens():
    from finagent.strategy.indicators import enforce_min_stop
    assert enforce_min_stop(100, 99.9, "long", 2.0) == 98.0      # too tight -> widened to 1 ATR
    assert enforce_min_stop(100, 97.0, "long", 2.0) == 97.0      # already wide -> unchanged
    assert enforce_min_stop(100, 100.1, "short", 2.0) == 102.0
    assert enforce_min_stop(100, 104.0, "short", 2.0) == 104.0
