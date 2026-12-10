-- Schema bootstrap. Placeholder {{SCHEMA}} replaced at apply time.
-- Missing OI must remain NULL — never coerce to zero in application code.

CREATE SCHEMA IF NOT EXISTS {{SCHEMA}};

CREATE TABLE IF NOT EXISTS {{SCHEMA}}.raw_events (
    id              BIGSERIAL PRIMARY KEY,
    received_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    provider        TEXT NOT NULL DEFAULT 'dhan',
    event_type      TEXT NOT NULL,
    underlying      TEXT,
    expiry          DATE,
    request_key     TEXT,
    http_status     INT,
    payload         JSONB NOT NULL,
    error           TEXT
);

CREATE INDEX IF NOT EXISTS raw_events_received_at_idx
    ON {{SCHEMA}}.raw_events (received_at DESC);
CREATE INDEX IF NOT EXISTS raw_events_type_idx
    ON {{SCHEMA}}.raw_events (event_type, received_at DESC);

CREATE TABLE IF NOT EXISTS {{SCHEMA}}.chain_snapshots (
    id                  BIGSERIAL PRIMARY KEY,
    received_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    provider            TEXT NOT NULL DEFAULT 'dhan',
    underlying          TEXT NOT NULL,
    under_security_id   INT NOT NULL,
    under_segment       TEXT NOT NULL,
    expiry              DATE NOT NULL,
    underlying_ltp      DOUBLE PRECISION,
    strike_count        INT,
    -- Observation timing: chain APIs may not give a true OI publish time.
    price_obs_at        TIMESTAMPTZ,
    oi_obs_at           TIMESTAMPTZ,
    greeks_obs_at       TIMESTAMPTZ,
    raw_event_id        BIGINT REFERENCES {{SCHEMA}}.raw_events(id),
    payload             JSONB NOT NULL
);

CREATE INDEX IF NOT EXISTS chain_snapshots_lookup_idx
    ON {{SCHEMA}}.chain_snapshots (underlying, expiry, received_at DESC);

CREATE TABLE IF NOT EXISTS {{SCHEMA}}.chain_legs (
    id                  BIGSERIAL PRIMARY KEY,
    snapshot_id         BIGINT NOT NULL REFERENCES {{SCHEMA}}.chain_snapshots(id) ON DELETE CASCADE,
    strike              DOUBLE PRECISION NOT NULL,
    option_type         CHAR(2) NOT NULL CHECK (option_type IN ('CE', 'PE')),
    security_id         INT,
    last_price          DOUBLE PRECISION,
    bid                 DOUBLE PRECISION,
    ask                 DOUBLE PRECISION,
    bid_qty             INT,
    ask_qty             INT,
    volume              BIGINT,
    oi                  BIGINT,
    oi_change           BIGINT,
    iv                  DOUBLE PRECISION,
    delta               DOUBLE PRECISION,
    gamma               DOUBLE PRECISION,
    theta               DOUBLE PRECISION,
    vega                DOUBLE PRECISION
);

CREATE INDEX IF NOT EXISTS chain_legs_snapshot_idx
    ON {{SCHEMA}}.chain_legs (snapshot_id);
CREATE INDEX IF NOT EXISTS chain_legs_contract_idx
    ON {{SCHEMA}}.chain_legs (security_id, snapshot_id);

CREATE TABLE IF NOT EXISTS {{SCHEMA}}.max_pain_results (
    id                  BIGSERIAL PRIMARY KEY,
    computed_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    snapshot_id         BIGINT NOT NULL REFERENCES {{SCHEMA}}.chain_snapshots(id) ON DELETE CASCADE,
    underlying          TEXT NOT NULL,
    expiry              DATE NOT NULL,
    multiplier          DOUBLE PRECISION NOT NULL DEFAULT 1,
    max_pain_strike     DOUBLE PRECISION,
    min_payout          DOUBLE PRECISION,
    tied_strikes        JSONB,
    coverage_strikes    INT,
    missing_oi_legs     INT,
    payout_curve        JSONB
);

CREATE TABLE IF NOT EXISTS {{SCHEMA}}.recorder_runs (
    id                  BIGSERIAL PRIMARY KEY,
    started_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at            TIMESTAMPTZ,
    status              TEXT NOT NULL,
    note                TEXT
);
