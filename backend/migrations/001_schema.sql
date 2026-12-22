-- Index Desk schema. Runs on PostgreSQL 14+; becomes a TimescaleDB database when the extension exists.

DO $$
BEGIN
  CREATE EXTENSION IF NOT EXISTS timescaledb;
EXCEPTION WHEN OTHERS THEN
  RAISE NOTICE 'timescaledb not available, using plain PostgreSQL tables';
END $$;

-- Helper: make a hypertable only when TimescaleDB is present.
CREATE OR REPLACE FUNCTION make_hypertable(tbl regclass, chunk interval, compress_after interval, seg text)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'timescaledb') THEN
    EXECUTE format('SELECT create_hypertable(%L, ''ts'', chunk_time_interval => %L::interval, if_not_exists => TRUE)', tbl::text, chunk::text);
    IF compress_after IS NOT NULL THEN
      EXECUTE format('ALTER TABLE %s SET (timescaledb.compress, timescaledb.compress_segmentby = %L, timescaledb.compress_orderby = ''ts DESC'')', tbl, seg);
      EXECUTE format('SELECT add_compression_policy(%L, %L::interval, if_not_exists => TRUE)', tbl::text, compress_after::text);
    END IF;
  END IF;
END $$;

-- ---------- Reference data ----------

CREATE TABLE contracts (
  provider      text NOT NULL,
  provider_key  text NOT NULL,
  index_code    text NOT NULL,
  kind          text NOT NULL CHECK (kind IN ('FUT','CE','PE')),
  expiry        date NOT NULL,
  strike        double precision,
  lot_size      integer NOT NULL,          -- always from the exchange master: it changes
  tick_size     double precision NOT NULL,
  symbol        text NOT NULL,
  updated_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (provider, provider_key)
);
CREATE INDEX contracts_lookup ON contracts (index_code, kind, expiry, strike);

CREATE TABLE market_holidays (
  day          date NOT NULL,
  exchange     text NOT NULL DEFAULT 'NSE',
  description  text NOT NULL,
  open_from    time,                       -- set for special sessions
  open_to      time,
  source       text NOT NULL,
  PRIMARY KEY (day, exchange)
);

CREATE TABLE economic_events (
  id           bigserial PRIMARY KEY,
  starts_at    timestamptz NOT NULL,
  country      text NOT NULL,
  title        text NOT NULL,
  importance   smallint NOT NULL CHECK (importance BETWEEN 1 AND 3),
  source_url   text,
  source       text NOT NULL,
  UNIQUE (starts_at, title)
);

-- ---------- Market data (measured, never generated) ----------

CREATE TABLE candles (
  key     text NOT NULL,                   -- IDX:NIFTY, FUT:NIFTY, IDX:INDIAVIX
  tf      text NOT NULL,                   -- 1m, 5m, 1d
  ts      timestamptz NOT NULL,            -- bar open
  open    double precision NOT NULL,
  high    double precision NOT NULL,
  low     double precision NOT NULL,
  close   double precision NOT NULL,
  volume  double precision NOT NULL DEFAULT 0,
  oi      double precision,
  source  text NOT NULL,                   -- provider name, or 'ticks' until the official bar replaces it
  PRIMARY KEY (key, tf, ts)
);
SELECT make_hypertable('candles', INTERVAL '30 days', INTERVAL '60 days', 'key, tf');

CREATE TABLE chain_rows (
  ts          timestamptz NOT NULL,
  index_code  text NOT NULL,
  expiry      date NOT NULL,
  strike      double precision NOT NULL,
  side        text NOT NULL,
  ltp double precision, bid double precision, ask double precision,
  volume bigint, oi double precision, prev_oi double precision,
  iv double precision, delta double precision, gamma double precision, theta double precision, vega double precision,
  source      text NOT NULL,
  PRIMARY KEY (index_code, expiry, strike, side, ts)
);
SELECT make_hypertable('chain_rows', INTERVAL '7 days', INTERVAL '14 days', 'index_code, expiry, strike, side');

CREATE TABLE chain_summary (
  ts          timestamptz NOT NULL,
  index_code  text NOT NULL,
  expiry      date NOT NULL,
  spot        double precision NOT NULL,
  future      double precision,
  atm_strike  double precision,
  atm_iv      double precision,
  pcr_oi      double precision,
  pcr_volume  double precision,
  max_pain    double precision,
  call_wall   double precision,
  put_wall    double precision,
  score       double precision,
  PRIMARY KEY (index_code, expiry, ts)
);
SELECT make_hypertable('chain_summary', INTERVAL '30 days', NULL, 'index_code');

CREATE TABLE global_quotes (
  code        text NOT NULL,
  ts          timestamptz NOT NULL,
  last        double precision NOT NULL,
  prev_close  double precision,
  source      text NOT NULL,
  latency_s   integer NOT NULL DEFAULT 0,
  PRIMARY KEY (code, ts)
);
SELECT make_hypertable('global_quotes', INTERVAL '30 days', NULL, 'code');

CREATE TABLE global_daily (
  code text NOT NULL, day date NOT NULL, close double precision NOT NULL, source text NOT NULL,
  PRIMARY KEY (code, day)
);

CREATE TABLE institutional_flows (
  day date NOT NULL, participant text NOT NULL, segment text NOT NULL,
  buy_cr double precision NOT NULL, sell_cr double precision NOT NULL,
  long_contracts double precision, short_contracts double precision,
  source text NOT NULL, fetched_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (day, participant, segment)
);

-- ---------- News ----------

CREATE TABLE news_sources (
  id             text PRIMARY KEY,
  name           text NOT NULL,
  kind           text NOT NULL DEFAULT 'rss',
  url            text NOT NULL,
  region         text NOT NULL DEFAULT 'IN',
  reliability    double precision NOT NULL CHECK (reliability BETWEEN 0 AND 1),
  official       boolean NOT NULL DEFAULT false,
  naive_tz       text NOT NULL DEFAULT 'UTC',   -- zone for feeds that omit the offset
  enabled        boolean NOT NULL DEFAULT true,
  note           text NOT NULL DEFAULT '',
  etag           text, last_modified text,
  last_ok_at     timestamptz, last_item_at timestamptz,
  last_error     text, last_error_at timestamptz,
  consecutive_failures integer NOT NULL DEFAULT 0
);

CREATE TABLE news_clusters (
  id           bigserial PRIMARY KEY,
  headline     text NOT NULL,
  first_seen   timestamptz NOT NULL,
  last_seen    timestamptz NOT NULL,
  source_count integer NOT NULL DEFAULT 1,
  official     boolean NOT NULL DEFAULT false
);
CREATE INDEX news_clusters_last ON news_clusters (last_seen DESC);

CREATE TABLE news_items (
  id           bigserial PRIMARY KEY,
  cluster_id   bigint NOT NULL REFERENCES news_clusters(id) ON DELETE CASCADE,
  source_id    text NOT NULL REFERENCES news_sources(id),
  url          text NOT NULL UNIQUE,
  title        text NOT NULL,
  summary      text NOT NULL DEFAULT '',
  published_at timestamptz NOT NULL,
  fetched_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX news_items_pub ON news_items (published_at DESC);
CREATE INDEX news_items_cluster ON news_items (cluster_id);

CREATE TABLE news_assessments (
  cluster_id   bigint PRIMARY KEY REFERENCES news_clusters(id) ON DELETE CASCADE,
  method       text NOT NULL,              -- 'llm:<model>' or 'rules'
  relevant     boolean NOT NULL,
  sentiment    text NOT NULL CHECK (sentiment IN ('POSITIVE','NEGATIVE','NEUTRAL')),
  impact       integer NOT NULL CHECK (impact BETWEEN -100 AND 100),
  impact_by_index jsonb NOT NULL,          -- {"NIFTY": 40, ...}
  horizon      text NOT NULL CHECK (horizon IN ('INTRADAY','SHORT_TERM','POSITIONAL')),
  category     text NOT NULL,
  sectors      text[] NOT NULL DEFAULT '{}',
  key_points   text[] NOT NULL DEFAULT '{}',
  rationale    text NOT NULL DEFAULT '',
  assessed_at  timestamptz NOT NULL DEFAULT now(),
  priced_in    text NOT NULL DEFAULT 'UNKNOWN' CHECK (priced_in IN ('NEW','PARTLY','LIKELY_PRICED_IN','UNKNOWN')),
  priced_in_detail jsonb NOT NULL DEFAULT '{}'
);

-- ---------- Model decisions: what each model saw, what it said, what it cost ----------

CREATE TABLE model_calls (
  id          bigserial PRIMARY KEY,
  ts          timestamptz NOT NULL DEFAULT now(),
  purpose     text NOT NULL,               -- scout / decider / shadow / manage / news
  model       text NOT NULL,
  provider    text NOT NULL DEFAULT '',
  ok          boolean NOT NULL,
  error       text NOT NULL DEFAULT '',
  latency_ms  integer NOT NULL,
  tokens_in   integer NOT NULL,
  tokens_out  integer NOT NULL,
  cost_usd    double precision NOT NULL
);
CREATE INDEX model_calls_ts ON model_calls (ts DESC);

-- The exact facts a decision was based on. Every fact has an id the models must cite.
CREATE TABLE packets (
  id          bigserial PRIMARY KEY,
  ts          timestamptz NOT NULL,
  index_code  text NOT NULL,
  payload     jsonb NOT NULL
);
CREATE INDEX packets_ts ON packets (ts DESC);

CREATE TABLE decisions (
  id          bigserial PRIMARY KEY,
  ts          timestamptz NOT NULL DEFAULT now(),
  packet_id   bigint NOT NULL REFERENCES packets(id) ON DELETE CASCADE,
  index_code  text NOT NULL,
  role        text NOT NULL CHECK (role IN ('scout','decider','shadow')),
  model       text NOT NULL,
  action      text NOT NULL CHECK (action IN ('BUY_CE','BUY_PE','NO_TRADE')),
  confidence  double precision NOT NULL,
  valid       boolean NOT NULL DEFAULT false,  -- passed the app's checks
  outcome     text NOT NULL DEFAULT '',
  payload     jsonb NOT NULL
);
CREATE INDEX decisions_ts ON decisions (ts DESC);
CREATE INDEX decisions_model ON decisions (model, ts DESC);

-- ---------- Trades ----------

CREATE TABLE trades (
  id             bigserial PRIMARY KEY,
  created_at     timestamptz NOT NULL DEFAULT now(),
  mode           text NOT NULL CHECK (mode IN ('PAPER','LIVE')),
  origin         text NOT NULL DEFAULT 'desk' CHECK (origin IN ('desk','shadow')),  -- shadow = scoring a model on its own
  model          text NOT NULL,
  index_code     text NOT NULL,
  action         text NOT NULL CHECK (action IN ('BUY_CE','BUY_PE')),
  exchange       text NOT NULL,            -- NFO / BFO
  symbol         text NOT NULL,
  contract_key   text NOT NULL,
  strike         double precision NOT NULL,
  expiry         date NOT NULL,
  lot_size       integer NOT NULL CHECK (lot_size > 0),
  lots           integer NOT NULL CHECK (lots > 0),
  scout_decision    bigint REFERENCES decisions(id),
  decider_decision  bigint REFERENCES decisions(id),
  confidence     double precision NOT NULL,
  -- plan
  entry_limit    double precision NOT NULL,
  stop_loss      double precision NOT NULL,
  target1        double precision NOT NULL,
  target2        double precision NOT NULL,
  index_entry    double precision NOT NULL,
  index_stop     double precision NOT NULL,
  index_target1  double precision NOT NULL,
  index_target2  double precision NOT NULL,
  risk_reward    double precision NOT NULL,
  max_hold_min   integer NOT NULL,
  plan           jsonb NOT NULL,
  -- life
  state          text NOT NULL CHECK (state IN ('PROPOSED','ENTERING','OPEN','EXITING','CLOSED','CANCELLED','EXPIRED','REJECTED')),
  expires_at     timestamptz,              -- a proposal waiting for approval
  valid_until    timestamptz NOT NULL,     -- entry must happen before this
  filled_qty     integer NOT NULL DEFAULT 0,
  open_qty       integer NOT NULL DEFAULT 0,
  entry_price    double precision,
  entered_at     timestamptz,
  stop_now       double precision,
  t1_done        boolean NOT NULL DEFAULT false,
  exit_value     double precision NOT NULL DEFAULT 0,   -- sum of qty * price sold
  exited_at      timestamptz,
  exit_reason    text,
  high_price     double precision,
  low_price      double precision,
  gross_pnl      double precision,
  charges        double precision,
  net_pnl        double precision,
  note           text NOT NULL DEFAULT ''
);
CREATE INDEX trades_recent ON trades (created_at DESC);
CREATE INDEX trades_active ON trades (state) WHERE state IN ('PROPOSED','ENTERING','OPEN','EXITING');
-- One live desk trade per index, enforced by the database as well as the code.
CREATE UNIQUE INDEX trades_one_per_index ON trades (index_code)
  WHERE origin = 'desk' AND state IN ('ENTERING','OPEN','EXITING');

-- Written before each request to the broker. `tag` goes on the order, so after a timeout we can ask the order book
-- whether it arrived instead of sending it twice.
CREATE TABLE orders (
  id             bigserial PRIMARY KEY,
  trade_id       bigint NOT NULL REFERENCES trades(id) ON DELETE CASCADE,
  purpose        text NOT NULL CHECK (purpose IN ('ENTRY','STOP','BOOK','EXIT')),
  tag            text NOT NULL UNIQUE,
  broker_id      text UNIQUE,
  side           text NOT NULL CHECK (side IN ('BUY','SELL')),
  order_type     text NOT NULL,
  qty            integer NOT NULL,
  price          double precision,
  trigger_price  double precision,
  status         text NOT NULL,
  filled_qty     integer NOT NULL DEFAULT 0,
  avg_price      double precision,
  modifications  integer NOT NULL DEFAULT 0,
  message        text NOT NULL DEFAULT '',
  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX orders_trade ON orders (trade_id);

CREATE TABLE trade_events (
  id bigserial PRIMARY KEY, trade_id bigint NOT NULL REFERENCES trades(id) ON DELETE CASCADE,
  ts timestamptz NOT NULL DEFAULT now(), kind text NOT NULL, detail text NOT NULL DEFAULT '', data jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX trade_events_trade ON trade_events (trade_id, ts);

-- ---------- App ----------

CREATE TABLE devices (
  token text PRIMARY KEY, platform text NOT NULL DEFAULT 'android',
  created_at timestamptz NOT NULL DEFAULT now(), last_seen timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE alerts (
  id bigserial PRIMARY KEY, ts timestamptz NOT NULL DEFAULT now(),
  kind text NOT NULL, index_code text, title text NOT NULL, body text NOT NULL,
  dedupe_key text NOT NULL, data jsonb NOT NULL DEFAULT '{}', pushed boolean NOT NULL DEFAULT false
);
CREATE INDEX alerts_recent ON alerts (ts DESC);
CREATE INDEX alerts_dedupe ON alerts (dedupe_key, ts DESC);

CREATE TABLE settings_kv (
  key text PRIMARY KEY, value jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE provider_tokens (
  provider text PRIMARY KEY, token_enc bytea NOT NULL, expires_at timestamptz, updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE audit_log (
  id bigserial PRIMARY KEY, ts timestamptz NOT NULL DEFAULT now(), actor text NOT NULL, action text NOT NULL, detail jsonb NOT NULL DEFAULT '{}'
);
