"""Our Kite decoder and the stand-in server's encoder, both checked against Zerodha's own parser."""

import sys
from pathlib import Path

import pytest

from app.providers.kite import KiteProvider

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
kitewire = pytest.importorskip("kitewire")
from tests.kite_reference import ReferenceTicker  # noqa: E402


def sample():
    idx = kitewire.index_packet(256265, 26012.35, 26040.1, 25880.0, 25921.5, 25890.1, 1798000000)
    opt = kitewire.full_packet((1234 << 8) | 2, 101.25, ltq=65, atp=98.4, volume=1_234_500, buy_qty=40000, sell_qty=35000, open_=90.0,
                               high=110.5, low=85.25, close=95.0, ltt=1797999990, oi=4_550_000, oi_high=4_600_000, oi_low=4_100_000, ts=1798000000,
                               bids=[(650, 101.2, 3), (1300, 101.15, 5)], asks=[(325, 101.3, 2), (975, 101.35, 4)])
    return kitewire.frame([idx, opt])


def test_reference_parser_reads_the_stand_in_packets():
    ref = ReferenceTicker()._parse_binary(sample())
    i, o = ref
    assert i["mode"] == "full" and i["last_price"] == 26012.35 and i["ohlc"]["open"] == 25921.5 and i["ohlc"]["close"] == 25890.1
    assert o["mode"] == "full" and o["last_price"] == 101.25 and o["volume_traded"] == 1_234_500 and o["oi"] == 4_550_000
    assert o["depth"]["buy"][0] == {"quantity": 650, "price": 101.2, "orders": 3}
    assert o["depth"]["sell"][1] == {"quantity": 975, "price": 101.35, "orders": 4}


def test_our_decoder_agrees_with_the_reference():
    raw = sample()
    ref = ReferenceTicker()._parse_binary(raw)
    ours = KiteProvider.decode(raw, {256265: "IDX:NIFTY", (1234 << 8) | 2: "OPT:X"})
    i, o = ours
    assert i.ltp == ref[0]["last_price"] and i.high == ref[0]["ohlc"]["high"] and i.prev_close == ref[0]["ohlc"]["close"]
    assert int(i.ts.timestamp()) == 1798000000
    assert o.ltp == ref[1]["last_price"] and o.volume == ref[1]["volume_traded"] and o.oi == ref[1]["oi"]
    assert o.atp == ref[1]["average_traded_price"] and o.prev_close == ref[1]["ohlc"]["close"]
    assert (o.bid, o.bid_qty) == (ref[1]["depth"]["buy"][0]["price"], ref[1]["depth"]["buy"][0]["quantity"])
    assert (o.ask, o.ask_qty) == (ref[1]["depth"]["sell"][0]["price"], ref[1]["depth"]["sell"][0]["quantity"])
    assert KiteProvider.decode(b"\x00", {}) == []  # heartbeat
