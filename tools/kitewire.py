"""Encode Kite WebSocket tick packets (full mode). Used by the stand-in Kite server."""

from __future__ import annotations

import struct
from collections.abc import Iterable


def index_packet(token: int, ltp: float, high: float, low: float, open_: float, close: float, ts: int) -> bytes:
    p = lambda x: int(round(x * 100))
    return struct.pack(">IIIIIIII", token, p(ltp), p(high), p(low), p(open_), p(close), p(ltp - close) & 0xFFFFFFFF, ts)


def full_packet(token: int, ltp: float, *, ltq: int, atp: float, volume: int, buy_qty: int, sell_qty: int, open_: float, high: float,
                low: float, close: float, ltt: int, oi: int, oi_high: int, oi_low: int, ts: int,
                bids: list[tuple[int, float, int]], asks: list[tuple[int, float, int]]) -> bytes:
    p = lambda x: int(round(x * 100))
    head = struct.pack(">16I", token, p(ltp), ltq, p(atp), volume, buy_qty, sell_qty, p(open_), p(high), p(low), p(close), ltt, oi, oi_high,
                       oi_low, ts)
    depth = b""
    for side in (bids, asks):
        rows = (list(side) + [(0, 0.0, 0)] * 5)[:5]
        for q, px, n in rows:
            depth += struct.pack(">IIHH", q, p(px), n, 0)
    assert len(head + depth) == 184
    return head + depth


def frame(packets: Iterable[bytes]) -> bytes:
    ps = list(packets)
    out = struct.pack(">H", len(ps))
    for pk in ps:
        out += struct.pack(">H", len(pk)) + pk
    return out
