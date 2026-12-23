# How it decides, and what protects you

## Inputs

| Source | What | Notes |
|---|---|---|
| Broker live feed (Kite WebSocket, or Upstox's market data feed) | ticks for the three indices, India VIX, near-month futures, and option strikes near the money | best bid and offer; Upstox adds option IV and greeks |
| Broker REST (Kite or Upstox) | option chain snapshot every minute, candles, instrument list, previous day's open interest | the broker chosen with `BROKER` |
| News feeds | RBI, SEBI, US Fed, PIB, NSE, Economic Times, Business Standard, Mint, Moneycontrol, CNBC-TV18, CNBC, MarketWatch | Reuters and Bloomberg need paid licences |
| Kite (overseas, with Zerodha) | GIFT NIFTY, USD/INR, crude, natural gas, gold, silver | |
| Upstox (optional, free token) | US, European and Asian indices, US yields, FII/DII figures | without it these lines are left out of the fact sheet |

News items are grouped by event across sources, then the news model scores each event's effect on each index from
-100 to +100, with its time horizon, whether more than one source confirms it, and whether the index has already moved
by about that much since it was published.

## The decision

The fact sheet gives each fact an id (F for facts, B for bar tables, C for tradable contracts). Models must cite ids,
and an answer that cites ids that do not exist is rejected. That keeps every recommendation traceable to its inputs:
the app shows the exact fact sheet behind every answer.

**Why two models.** A single model's answer is noisy. The decider reads the same facts without seeing the scout's
answer, and only an agreement trades. Models from different labs make different mistakes.

**What the models choose:** side, contract, entry range, stop, two targets (all in index points), how long the entry
stays valid, how long to hold, confidence, the facts relied on, what would prove it wrong.

**What the code works out:** option prices at each level (Black-76 with the contract's own implied volatility, time
decay included, the live spread kept), every charge (brokerage, STT at the April 2026 rate, exchange fees, SEBI fee,
stamp duty, GST), the reward-to-risk after costs, and the position size. Language models make arithmetic slips, so no
price the model writes is ever sent to the exchange.

**Checks every plan must pass:** levels on the right side of the price; entry range at the current price; stop between
0.4 and 2.5 times the 15-minute ATR and within 1.5% of the index; target 1 at least as far as the stop; all levels
within 3% of the index; at least two real facts cited; reward at least 1.3× risk after decay and costs; decider
confidence at least your minimum (65 by default).

## Choosing models

There is no reliable benchmark for "the best model for Indian options". Public trading benchmarks are short and noisy:
on TradeRank's live leaderboard only about a third of model-seasons finished profitable, rankings change from one season
to the next, and on StockBench most models failed to beat buy-and-hold. Back-testing language models on past Indian
market data is not reliable either, because those years are in their training data.

So the defaults are a cheap, fast scout (DeepSeek V4.1 Flash, MIT licence) and the strongest open model on the
Artificial Analysis index as decider (Kimi K3.1 Pro), from different labs. The measurement that counts is forward:
every plan that passes the checks is traded on paper for the model that made it, and Performance → model scoreboard
shows each model's trades, wins, R multiples, speed, failures and cost on your indices. You can add up to four extra
models to that comparison and switch scout or decider in Settings at any time.

## What protects you

- **Your limits come first.** Loss per trade, loss per day, lots, trades per day and losses in a row are set by you;
  live modes stay locked until both loss limits are set. Models cannot change them.
- **One trade at a time** across the three indices; the database itself refuses a second open trade on the same index.
- **Stop-loss at the exchange.** From the moment of the fill, a stop-loss order covers every unit held, so the
  position is protected even if the server goes down. If the price is already through the stop, it sells at once.
- **Sells never exceed what you hold.** Profit is booked by shrinking the stop order first; an exit converts the stop
  order itself. You can never be left short an option.
- **No duplicate orders.** Each order is saved with a unique tag before it is sent. If the broker's reply is lost, the
  app looks the tag up in the order book instead of sending again.
- **Sales made in the broker's own app are noticed** within about 8 seconds, and the stop-loss order shrinks to match.
- **Exits that don't fill go to market.** A triggered stop or an exit limit order not filled within 4 seconds becomes a
  market order with the broker's market protection.
- **Daily loss limit** closes everything and stops trading for the day; so does the kill switch.
- **Square-off at 15:05**. New entries only from 09:30 to 14:30, and none in the 30 minutes before a scheduled
  high-impact event such as an RBI or Fed decision.
- **Intraday product** (MIS at Zerodha, I at Upstox), so the broker squares off by itself if everything on our side fails.
- **Restarts are safe.** Open trades are rebuilt from the database and the order book, and stop-loss orders checked.
- **AI spend is capped** per day (`HF_DAILY_BUDGET_USD`). When the cap or the credits run out, no new trades are
  opened; open trades keep their exchange stop-loss and exit rules.

## Broker and SEBI rules the app follows

- Orders come from the server's registered static IP (required since 1 April 2026), and leave over IPv4 so the
  address the broker sees is the one you registered.
- Market orders carry market protection, as both Zerodha and Upstox require.
- At most 5 order requests a second, under the 10 a second allowed without registering an algo with the exchange.
- Upstox orders carry the contract's instrument key and go to Upstox's order host; an exchange-registered algo name,
  if you have one, is sent as `X-Algo-Name`.
- Index options lot sizes and weekly expiries (NIFTY on Tuesday, SENSEX on Thursday, BANK NIFTY monthly) are read
  from the live instrument list each day, not hard-coded.
