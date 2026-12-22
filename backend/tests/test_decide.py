from datetime import UTC, date, datetime

import pytest

from app.analysis import options as O
from app.brain.decide import Plan, Verdict, agree, check_plan
from app.brain.packet import Candidate, Packet
from app.clock import expiry_datetime
from app.domain import IndexCode

NOW = datetime(2026, 12, 23, 5, 30, tzinfo=UTC)  # 11:00 IST
EXP = date(2026, 12, 29)
R = 0.06


def packet(spot=26000.0, atr=40.0):
    t = O.years_to(expiry_datetime(EXP), NOW)
    pk = Packet(IndexCode.NIFTY, NOW, spot, atr, spot * 1.0008, EXP, 65, "NSE")
    for i in range(12):
        pk.add("price", f"fact {i}")
    for cid, side, k in (("C1", "CE", 25950), ("C2", "CE", 26000), ("C3", "PE", 26000), ("C4", "PE", 26050)):
        mid = O.price(pk.forward, k, t, 12.0, side, R)
        g = O.greeks(pk.forward, k, t, 12.0, side, R)
        pk.candidates[cid] = Candidate(cid, side, k, EXP, 65, f"OPT:NIFTY:{EXP}:{k}:{side}", f"NIFTY26D29{k}{side}", mid, round(mid - 0.3, 2),
                                       round(mid + 0.3, 2), 12.0, g.delta, g.theta, 5e6, 9e6, 0.4, 1.1)
    return pk


def plan(**k):
    base = dict(action="BUY_CE", confidence=70, contract="C2", entry_low=25990, entry_high=26010, stop=25950, target1=26080, target2=26130,
                valid_minutes=5, max_hold_minutes=60, thesis="t", evidence=["F1", "F3", "C2"], invalidation=[], risks=[])
    return Plan.parse(base | k)


def run(p, min_rr=1.3):
    return check_plan(p, packet(), min_rr=min_rr, risk_free=R, now=NOW)


def test_good_plan_passes_and_is_priced():
    checks, pr = run(plan())
    assert all(c.ok for c in checks), [c.detail for c in checks if not c.ok]
    assert pr is not None and pr.stop < pr.entry_ref < pr.target1 < pr.target2
    assert pr.entry_limit >= pr.entry_ref
    assert pr.risk_reward == pytest.approx((pr.target1 - pr.entry_ref - pr.cost) / (pr.entry_ref - pr.stop + pr.cost), abs=0.01)


@pytest.mark.parametrize("change,why", [
    ({"stop": 26050}, "stop side"),
    ({"stop": 25995}, "stop distance"),  # inside the noise
    ({"stop": 25800}, "stop distance"),  # far beyond 2.5 x ATR
    ({"target1": 26020}, "targets"),
    ({"entry_low": 26300, "entry_high": 26320, "stop": 26260, "target1": 26400, "target2": 26450}, "entry"),
    ({"evidence": ["F1", "F99"]}, "evidence"),
    ({"evidence": ["F1"]}, "evidence"),
])
def test_bad_plans_are_rejected(change, why):
    checks, pr = run(plan(**change))
    assert pr is None or not all(c.ok for c in checks)
    assert any(c.name == why and not c.ok for c in checks)


def test_reward_counts_decay_and_costs():
    checks, _ = run(plan(target1=26045, target2=26060), min_rr=1.3)
    assert any(c.name == "reward" and not c.ok for c in checks) or any(c.name == "targets" and not c.ok for c in checks)


def test_wrong_side_contract_is_replaced():
    _, pr = run(plan(contract="C3"))
    assert pr is not None and pr.candidate.side == "CE"


def test_put_plan():
    checks, pr = run(plan(action="BUY_PE", contract="C3", entry_low=25990, entry_high=26010, stop=26050, target1=25920, target2=25870))
    assert all(c.ok for c in checks), [c.detail for c in checks if not c.ok]
    assert pr.candidate.side == "PE"


def test_parse_is_strict_about_numbers_and_clamps():
    p = Plan.parse({"action": "buy_ce", "confidence": 150, "valid_minutes": 99, "max_hold_minutes": 1, "evidence": ["f1"]})
    assert p.action == "BUY_CE" and p.confidence == 100 and p.valid_minutes == 15 and p.max_hold_minutes == 10 and p.evidence == ["F1"]
    with pytest.raises(ValueError):
        Plan.parse({"action": "SELL_CE"})
    with pytest.raises(ValueError):
        Plan.parse({"action": "BUY_CE", "stop": "nan"})


def verdict(role, p):
    v = Verdict(role, "m", p)
    if p.trade:
        v.checks, v.premiums = run(p)
    return v


def test_agreement_rule():
    s = verdict("scout", plan())
    assert agree(s, verdict("decider", plan(confidence=72)), 65)[0]
    assert not agree(s, verdict("decider", plan(action="BUY_PE", contract="C3", stop=26050, target1=25920, target2=25870)), 65)[0]
    assert not agree(s, verdict("decider", plan(confidence=55)), 65)[0]
    assert not agree(s, verdict("decider", plan(stop=26050)), 65)[0]
    assert not agree(s, None, 65)[0]
    no = Verdict("decider", "m", None, error="timeout: slow")
    assert "did not answer" in agree(s, no, 65)[1]
