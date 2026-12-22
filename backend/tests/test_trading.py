from datetime import UTC, date, datetime, timedelta

import pytest

from app.signals.charges import charges, rates_on
from app.signals.params import DEFAULT_PARAMS, StrategyParams
from app.signals.trade import PaperTrade

T0 = datetime(2026, 12, 23, 5, 0, tzinfo=UTC)


def trade(**k):
    return PaperTrade(100.0, 80.0, 130.0, 150.0, 65, "NSE", T0, **k)


def test_charges_by_hand():
    # 1 lot NIFTY: buy 65 @ 100, sell 65 @ 110, two orders, after 1 April 2026
    c = charges(date(2026, 12, 23), "NSE", 6500, 7150, 2)
    assert c.brokerage == 40
    assert c.stt == pytest.approx(10.725)
    assert c.exchange == pytest.approx(13650 * 0.0003553)
    assert c.stamp == pytest.approx(0.195)
    assert c.gst == pytest.approx(0.18 * (40 + 13650 * 0.0003553 + 0.01365))
    assert c.total == pytest.approx(63.86, abs=0.02)


def test_rates_follow_the_trade_date():
    assert rates_on(date(2026, 3, 31)).stt_sell == 0.0010
    assert rates_on(date(2026, 4, 1)).stt_sell == 0.0015
    a = charges(date(2026, 3, 31), "NSE", 0, 100000, 1).total
    b = charges(date(2026, 4, 1), "NSE", 0, 100000, 1).total
    assert b - a == pytest.approx(50)


def test_sensex_uses_bse_rate():
    assert charges(date(2026, 12, 1), "BSE", 1e6, 1e6, 2).exchange == pytest.approx(650)


def test_stop_comes_first_when_a_bar_touches_both():
    t = trade()
    t.on_bar(T0, 100, 140, 79, 120)
    assert t.reason == "STOP" and t.exit_price == 80


def test_gap_through_stop_fills_at_the_open():
    t = trade()
    t.on_bar(T0, 60, 65, 50, 55)
    assert t.exit_price == 60


def test_target1_then_breakeven():
    t = trade()
    t.on_bar(T0, 100, 131, 99, 128)
    assert t.lots_left == 1 and t.stop == 100
    t.on_bar(T0 + timedelta(minutes=5), 128, 129, 95, 97)
    assert t.reason == "BREAKEVEN" and t.points == pytest.approx(15)


def test_both_targets():
    t = trade()
    t.on_bar(T0, 100, 155, 99, 150)
    assert [e.kind for e in t.events] == ["FILLED", "T1", "T2"]
    assert t.points == pytest.approx(40)
    r = t.result(date(2026, 12, 23))
    assert r["gross"] == pytest.approx(40 * 130) and r["net"] < r["gross"]


def test_live_ticks_never_fill_better_than_the_bid_on_a_stop():
    t = trade()
    t.on_tick(T0, 79.5, bid=78.0)
    assert t.exit_price == 78.0


def test_params_versioning_and_guards():
    p = StrategyParams.from_dict(DEFAULT_PARAMS.as_dict())
    assert p.version == DEFAULT_PARAMS.version
    assert StrategyParams.from_dict({"min_risk_reward": 1.5}).version != p.version
    for bad in ({"min_risk_reward": 0.8}, {"square_off": "15:25"}, {"weights": {"technical": -1}}, {"nonsense": 1},
                {"entry_to": "09:00"}):
        with pytest.raises(ValueError):
            StrategyParams.from_dict(bad)
