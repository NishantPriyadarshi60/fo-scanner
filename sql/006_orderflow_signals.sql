-- Unified GEX + Orderflow trade indications & post-trade outcome grading table.
-- Placeholder {{SCHEMA}} is replaced at apply time by fo_scanner.db.ensure_schema().

CREATE TABLE IF NOT EXISTS {{SCHEMA}}.orderflow_signals (
    id                  BIGSERIAL PRIMARY KEY,
    signal_uid          TEXT NOT NULL UNIQUE,
    symbol              TEXT NOT NULL,
    signal_ts           TIMESTAMPTZ NOT NULL,
    direction           TEXT NOT NULL CHECK (direction IN ('LONG', 'SHORT')),
    setup_type          TEXT NOT NULL,
    tier                TEXT NOT NULL CHECK (tier IN ('A', 'B')),
    entry_ref           DOUBLE PRECISION NOT NULL,
    invalidation_level  DOUBLE PRECISION,
    target_level        DOUBLE PRECISION,
    gex_regime          TEXT NOT NULL,
    spot                DOUBLE PRECISION,
    zero_gamma_flip     DOUBLE PRECISION,
    net_gex_cr          DOUBLE PRECISION,
    reasons             JSONB NOT NULL DEFAULT '[]'::jsonb,
    context             JSONB NOT NULL DEFAULT '{}'::jsonb,
    ret_15m             DOUBLE PRECISION,
    ret_30m             DOUBLE PRECISION,
    ret_60m             DOUBLE PRECISION,
    outcome_status      TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS orderflow_signals_symbol_ts_idx
    ON {{SCHEMA}}.orderflow_signals (symbol, signal_ts DESC);

CREATE INDEX IF NOT EXISTS orderflow_signals_setup_ts_idx
    ON {{SCHEMA}}.orderflow_signals (setup_type, signal_ts DESC);
