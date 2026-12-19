-- Live NIFTY Futures orderflow tables (1-minute footprint bars, microstructure events, 20-depth snapshots).
-- Placeholder {{SCHEMA}} is replaced at apply time by fo_scanner.db.ensure_schema().

CREATE TABLE IF NOT EXISTS {{SCHEMA}}.orderflow_bars_1m (
    id                 BIGSERIAL PRIMARY KEY,
    symbol             TEXT NOT NULL,
    security_id        TEXT NOT NULL,
    bar_ts             TIMESTAMPTZ NOT NULL,
    open               DOUBLE PRECISION NOT NULL,
    high               DOUBLE PRECISION NOT NULL,
    low                DOUBLE PRECISION NOT NULL,
    close              DOUBLE PRECISION NOT NULL,
    volume             BIGINT NOT NULL,
    buy_vol            BIGINT NOT NULL,
    sell_vol           BIGINT NOT NULL,
    bar_delta          BIGINT NOT NULL,
    session_cvd        BIGINT NOT NULL,
    max_delta          BIGINT NOT NULL,
    min_delta          BIGINT NOT NULL,
    oi_open            BIGINT,
    oi_close           BIGINT,
    oi_delta           BIGINT,
    tick_count         INT NOT NULL DEFAULT 0,
    poc                DOUBLE PRECISION,
    vah                DOUBLE PRECISION,
    val                DOUBLE PRECISION,
    buildup_regime     TEXT,
    buildup_is_strong  BOOLEAN NOT NULL DEFAULT FALSE,
    buildup_dp         DOUBLE PRECISION,
    buildup_doi        BIGINT,
    footprint          JSONB NOT NULL DEFAULT '{}'::jsonb,
    imbalances         JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (symbol, bar_ts)
);

CREATE INDEX IF NOT EXISTS orderflow_bars_1m_symbol_ts_idx
    ON {{SCHEMA}}.orderflow_bars_1m (symbol, bar_ts DESC);

CREATE TABLE IF NOT EXISTS {{SCHEMA}}.orderflow_events (
    id                 BIGSERIAL PRIMARY KEY,
    event_uid          TEXT NOT NULL UNIQUE,
    symbol             TEXT NOT NULL,
    security_id        TEXT NOT NULL,
    event_ts           TIMESTAMPTZ NOT NULL,
    event_type         TEXT NOT NULL,
    side               TEXT NOT NULL,
    price              DOUBLE PRECISION,
    qty                BIGINT,
    strength           DOUBLE PRECISION,
    details            JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS orderflow_events_symbol_ts_idx
    ON {{SCHEMA}}.orderflow_events (symbol, event_ts DESC);

CREATE INDEX IF NOT EXISTS orderflow_events_type_ts_idx
    ON {{SCHEMA}}.orderflow_events (event_type, event_ts DESC);

CREATE TABLE IF NOT EXISTS {{SCHEMA}}.orderflow_depth_snapshots (
    id                 BIGSERIAL PRIMARY KEY,
    symbol             TEXT NOT NULL,
    security_id        TEXT NOT NULL,
    snap_ts            TIMESTAMPTZ NOT NULL,
    depth_levels       INT NOT NULL DEFAULT 20,
    best_bid           DOUBLE PRECISION,
    best_ask           DOUBLE PRECISION,
    spread             DOUBLE PRECISION,
    total_bid_qty      BIGINT NOT NULL,
    total_ask_qty      BIGINT NOT NULL,
    imbalance_ratio    DOUBLE PRECISION,
    bids               JSONB NOT NULL DEFAULT '[]'::jsonb,
    asks               JSONB NOT NULL DEFAULT '[]'::jsonb,
    walls              JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (symbol, snap_ts)
);

CREATE INDEX IF NOT EXISTS orderflow_depth_snapshots_symbol_ts_idx
    ON {{SCHEMA}}.orderflow_depth_snapshots (symbol, snap_ts DESC);
