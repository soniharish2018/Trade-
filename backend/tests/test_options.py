import math
from datetime import UTC, date, datetime

import pytest
from scipy.stats import norm

from app.analysis import options as O
from app.domain import IndexCode, OptionChain, OptionQuote

R = 0.06


def ref_price(f, k, t, s, side):
    d1 = (math.log(f / k) + 0.5 * s * s * t) / (s * math.sqrt(t))
    d2 = d1 - s * math.sqrt(t)
    df = math.exp(-R * t)
    return df * (f * norm.cdf(d1) - k * norm.cdf(d2)) if side == "CE" else df * (k * norm.cdf(-d2) - f * norm.cdf(-d1))


@pytest.mark.parametrize("side", ["CE", "PE"])
@pytest.mark.parametrize("k", [25000, 26000, 27000])
@pytest.mark.parametrize("days", [0.2, 3, 30])
def test_price_and_greeks_against_scipy_and_finite_differences(side, k, days):
    f, t, iv = 26010.0, days / 365, 13.5
    assert O.price(f, k, t, iv, side, R) == pytest.approx(ref_price(f, k, t, iv / 100, side), rel=1e-9, abs=1e-9)
    g = O.greeks(f, k, t, iv, side, R)
    h = 0.5

    def p(ff=f, tt=t, vv=iv):
        return O.price(ff, k, tt, vv, side, R)

    assert g.delta == pytest.approx((p(ff=f + h) - p(ff=f - h)) / (2 * h), abs=1e-4)
    assert g.gamma == pytest.approx((p(ff=f + h) - 2 * p() + p(ff=f - h)) / h**2, abs=1e-5)
    assert g.vega == pytest.approx((p(vv=iv + 0.01) - p(vv=iv - 0.01)) / 0.02, rel=1e-3, abs=1e-4)
    dt = t * 1e-4
    assert g.theta == pytest.approx((p(tt=t - dt) - p(tt=t + dt)) / (2 * dt * 365), rel=1e-3, abs=1e-3)


@pytest.mark.parametrize("iv", [8, 14, 30, 90])
@pytest.mark.parametrize("k", [25500, 26000, 26500])
def test_implied_vol_round_trip(iv, k):
    t = 4 / 365
    for side in ("CE", "PE"):
        px = O.price(26000, k, t, iv, side, R)
        if px > 0.05 and O.greeks(26000, k, t, iv, side, R).vega > 0.05:
            assert O.implied_vol(px, 26000, k, t, side, R) == pytest.approx(iv, abs=1e-3)


def test_implied_vol_rejects_impossible_prices():
    assert O.implied_vol(1.0, 26000, 25000, 0.01, "CE", R) is None  # below intrinsic
    assert O.implied_vol(30000, 26000, 26000, 0.01, "CE", R) is None


NOW = datetime(2026, 12, 23, 5, 0, tzinfo=UTC)


def make_chain(spot=26000.0, iv=13.0, call_add=0.0, put_add=0.0, prev=True):
    exp = date(2026, 12, 29)
    t = O.years_to(O.expiry_datetime(exp), NOW)
    fwd = spot * 1.001
    qs = []
    for k in range(25000, 27050, 50):
        for side in ("CE", "PE"):
            px = O.price(fwd, k, t, iv, side, R)
            base = 1e5 * math.exp(-(((k - (26300 if side == "CE" else 25700)) / 250) ** 2)) + 2000
            chg = call_add if side == "CE" else put_add
            qs.append(
                OptionQuote(float(k), side, ltp=px, bid=px * 0.998, ask=px * 1.002, volume=5000, oi=base * (1 + chg),
                            prev_oi=base if prev else None, close=px * 1.05)
            )
    return OptionChain(IndexCode.NIFTY, exp, spot, NOW, "test", 65, qs)


def test_chain_recovers_iv_forward_and_walls():
    v = O.analyse_chain(make_chain(), R)
    assert v.atm_iv == pytest.approx(13.0, abs=0.15)
    assert v.forward == pytest.approx(26026, abs=3)
    assert v.call_wall == 26300 and v.put_wall == 25700
    assert v.max_pain == pytest.approx(26000, abs=100)
    assert v.pcr_oi == pytest.approx(1.0, abs=0.1)
    assert v.expected_move and 200 < v.expected_move < 500


def test_chain_score_direction():
    puts = O.analyse_chain(make_chain(put_add=0.4), R).score
    calls = O.analyse_chain(make_chain(call_add=0.4), R).score
    assert puts > 25 > -25 > calls


def test_missing_previous_oi_is_reported_not_invented():
    v = O.analyse_chain(make_chain(prev=False), R)
    assert v.pcr_oi_change is None and v.buildups == {}
    assert any("not available" in n for n in v.notes)


def test_max_pain_by_brute_force():
    ch = make_chain()
    legs = [(q.strike, q.side, q.oi) for q in ch.quotes]
    pains = {s: sum(oi * max(0, (s - k) if sd == "CE" else (k - s)) for k, sd, oi in legs) for s in ch.strikes()}
    assert O.max_pain(ch) == min(pains, key=pains.get)


def test_buildup_labels():
    def q(oi, px):
        return OptionQuote(1, "CE", ltp=px, close=100, oi=oi, prev_oi=1000)

    assert [O.buildup(q(*a)) for a in [(1200, 120), (1200, 80), (800, 120), (800, 80), (1001, 120)]] == [
        "LONG_BUILDUP", "SHORT_BUILDUP", "SHORT_COVERING", "LONG_UNWINDING", "FLAT"]
