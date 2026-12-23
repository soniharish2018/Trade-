# Index Desk

AI-decided intraday options trading on **NIFTY 50, SENSEX and BANK NIFTY** through **Zerodha Kite Connect** or
**Upstox** (you choose when the server starts).
Models on **Hugging Face** read live prices, the option chain and live news and decide; a server you own checks every plan,
places the orders and keeps a stop-loss resting at the exchange; an **Android app** shows everything and lets you approve,
exit or stop.

> **Real money.** In *Approve* or *Automatic* mode this places real orders in your Zerodha or Upstox account. No AI model has a
> proven edge in trading, and SEBI found that nearly 9 in 10 individual F&O traders lost money in FY26.
> Run it in *Paper* mode first and watch the model scoreboard.

## How a trade happens

1. Every 5 minutes from 09:30 to 14:30, the server writes a fact sheet for each index (about 50 numbered facts: price,
   VWAP, multi-timeframe indicators, support and resistance, 30-session history, option chain, contracts with live bid
   and offer, news with the model's impact score, overseas markets, flows).
2. The **scout** model reads it and answers BUY_CE, BUY_PE or NO_TRADE, with an entry range, stop and two targets in
   index points, citing the facts it relied on.
3. If the scout's plan passes the checks, the **decider** (a stronger model from a different lab) reads the same
   facts without seeing the scout's answer. Both must pick the same side.
4. The server turns the decider's index levels into option prices with Black-76, adds every charge, and rejects plans
   with levels on the wrong side, a stop inside the noise or too far, or less than 1.3× reward after decay and costs.
5. Your limits size the trade (loss per trade, loss per day, lots, trades per day, losses in a row). Then, depending
   on the mode: a paper trade, a request for your approval on the phone, or a live order.
6. Once filled, a stop-loss order rests at the broker for every unit. Half is booked at target 1 and the stop moves to
   entry; the rest goes at target 2, on a 5-minute close through the index stop, at the time limit, or at 15:05.
   Every 10 minutes the decider reviews the open trade and may exit or tighten the stop, never widen it.

Every model answer, the exact facts it read, every order and every fill is stored and visible in the app.

## Folders

| Folder | What it is |
|---|---|
| `backend/` | Python service (FastAPI, PostgreSQL): Zerodha or Upstox data and orders, news, analysis, models, trading desk, app API |
| `android/` | The phone app (Kotlin, Jetpack Compose) |
| `infra/` | Docker Compose with HTTPS and an installer for a small cloud server with a static IP |
| `start.sh` | One script for Termux or Ubuntu: clone, install, ask Zerodha or Upstox, open an HTTPS tunnel, wait for you to save the broker's redirect URL, then run (paper trading, or live from home with your ISP's static IP) |
| `tools/` | Stand-in Zerodha, Upstox and Hugging Face servers and a full rehearsal script |
| `docs/` | [Setup: what to buy, in order](docs/SETUP.md) · [How it decides and what protects you](docs/HOW-IT-WORKS.md) |

## Checks

- `cd backend && python -m pytest` — 150 tests, needs PostgreSQL.
- `tools/e2e_run.sh`, then `APP_TOKEN=rehearsal-app-token-0123456789abcdef python3 tools/e2e_check.py` — the real
  backend against a stand-in broker and Hugging Face, with the clock set to 10:57 IST: broker login, live data,
  both models, a live order, the stop at the exchange, target 1, the breakeven exit, the kill switch (26 checks).
  Prefix both commands with `BROKER=upstox` to rehearse against the stand-in Upstox instead of Zerodha.
- The CI workflow runs the tests and builds the Android APK on every push.
