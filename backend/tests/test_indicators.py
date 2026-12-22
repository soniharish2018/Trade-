"""Indicators against independent reference implementations, plus the no-look-ahead property."""

import numpy as np
import pandas as pd
import pytest

from app.analysis import indicators as I

rng = np.random.default_rng(7)
N = 400
C = 25000 + np.cumsum(rng.normal(0, 12, N))
H = C + rng.uniform(1, 15, N)
L = C - rng.uniform(1, 15, N)
V = rng.uniform(1e4, 9e4, N)
SESSION = np.arange(N) // 75
SLOT = np.arange(N) % 75


def test_rsi_matches_pandas_wilder():
    d = pd.Series(C).diff()
    up, dn = d.clip(lower=0), (-d).clip(lower=0)
    n = 14
    au, ad = up.copy() * np.nan, dn.copy() * np.nan
    au.iloc[n], ad.iloc[n] = up.iloc[1 : n + 1].mean(), dn.iloc[1 : n + 1].mean()
    for i in range(n + 1, N):
        au.iloc[i] = (au.iloc[i - 1] * (n - 1) + up.iloc[i]) / n
        ad.iloc[i] = (ad.iloc[i - 1] * (n - 1) + dn.iloc[i]) / n
    ref = 100 - 100 / (1 + au / ad)
    np.testing.assert_allclose(I.rsi(C)[n:], ref.to_numpy()[n:], rtol=1e-9)


def test_rsi_textbook_series():
    # StockCharts' worked example: 70.46 to 70.53 depending on how the input prices were rounded
    px = np.array([44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61, 46.28, 46.28])
    assert I.rsi(px)[14] == pytest.approx(70.46, abs=0.1)


def test_rsi_extremes():
    assert I.rsi(np.arange(1.0, 40.0))[-1] == 100
    assert I.rsi(np.full(40, 5.0))[-1] == 50


def test_ema_and_macd():
    s = pd.Series(C)
    seed = s[:20].mean()
    ref = pd.concat([pd.Series([seed]), s[20:]]).ewm(span=20, adjust=False).mean().to_numpy()
    np.testing.assert_allclose(I.ema(C, 20)[19:], ref, rtol=1e-12)
    line, sig, hist = I.macd(C)
    np.testing.assert_allclose(hist[40:], (line - sig)[40:])


def test_bollinger_and_atr():
    lo, m, hi = I.bollinger(C)
    s = pd.Series(C)
    np.testing.assert_allclose(m[19:], s.rolling(20).mean()[19:])
    np.testing.assert_allclose((hi - lo)[19:], 4 * s.rolling(20).std(ddof=0)[19:], rtol=1e-9)
    tr = I.true_range(H, L, C)
    assert I.atr(H, L, C)[13] == pytest.approx(tr[:14].mean())


def test_vwap_resets_each_session_and_needs_volume():
    w = I.session_vwap(H, L, C, V, SESSION)
    tp = (H + L + C) / 3
    assert w[75] == pytest.approx(tp[75])
    s = slice(75, 120)
    assert w[119] == pytest.approx((tp[s] * V[s]).sum() / V[s].sum())
    assert np.isnan(I.session_vwap(H, L, C, np.zeros(N), SESSION)).all()


def test_relative_volume_compares_same_time_of_day():
    v = np.tile(np.r_[np.full(5, 100.0), np.full(70, 10.0)], 6)
    v[5 * 75 + 40] = 30.0
    rv = I.relative_volume(v, np.arange(len(v)) % 75)
    assert rv[5 * 75] == pytest.approx(1.0)  # busy open is normal for the open
    assert rv[5 * 75 + 40] == pytest.approx(3.0)


@pytest.mark.parametrize("cut", [120, 201, 333])
def test_no_indicator_sees_the_future(cut):
    """Replace everything after `cut` with garbage; nothing before it may change."""
    h2, l2, c2, v2 = H.copy(), L.copy(), C.copy(), V.copy()
    c2[cut:] = 1e6
    h2[cut:], l2[cut:], v2[cut:] = 2e6, 1.0, 9e9
    pairs = [
        (I.ema(C, 20), I.ema(c2, 20)),
        (I.sma(C, 20), I.sma(c2, 20)),
        (I.rsi(C), I.rsi(c2)),
        *zip(I.macd(C), I.macd(c2), strict=True),
        (I.atr(H, L, C), I.atr(h2, l2, c2)),
        *zip(I.adx(H, L, C), I.adx(h2, l2, c2), strict=True),
        *zip(I.bollinger(C), I.bollinger(c2), strict=True),
        (I.session_vwap(H, L, C, V, SESSION), I.session_vwap(h2, l2, c2, v2, SESSION)),
        (I.relative_volume(V, SLOT), I.relative_volume(v2, SLOT)),
        (I.realised_vol(C), I.realised_vol(c2)),
    ]
    for a, b in pairs:
        np.testing.assert_allclose(a[:cut], b[:cut], rtol=1e-7, atol=1e-6)


def test_swings_are_never_confirmed_early():
    hi, lo = I.swings(H, L, 3, 3)
    for cut in range(50, N, 37):
        h_cut, l_cut = I.swings(H[:cut], L[:cut], 3, 3)
        assert h_cut == [i for i in hi if i < cut - 3]
        assert l_cut == [i for i in lo if i < cut - 3]
