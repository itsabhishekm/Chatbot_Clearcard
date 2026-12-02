-- =====================================================================
-- Chat assistant data model (additive). Runs AFTER the pipeline's cc schema.
-- cc.*   = verified card data from the JSON files (already defined by the pipeline)
-- chat.* = everything the assistant adds: sessions, messages, citations, feedback,
--          guardrail events, evals, and the registry that links Qdrant points to cc.*
-- No raw user text is stored: messages hold the PII-redacted version only.
-- =====================================================================
CREATE SCHEMA IF NOT EXISTS chat;

CREATE TYPE chat.msg_role     AS ENUM ('user', 'assistant');
CREATE TYPE chat.msg_status   AS ENUM ('answered', 'refused', 'unverified', 'error');
CREATE TYPE chat.guard_action AS ENUM ('allow', 'redact', 'block');
CREATE TYPE chat.guard_stage  AS ENUM ('input_pii', 'input_injection', 'input_topic', 'evidence_sanitize', 'output_pii', 'verifier');
CREATE TYPE chat.chunk_kind   AS ENUM ('field', 'regulation', 'summary', 'page');

-- ---------- 1. sessions: one conversation about one card ----------------
CREATE TABLE chat.sessions (
    session_id   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    card_id      INT REFERENCES cc.cards(card_id),        -- the card the cardholder is asking about
    started_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    client_hash  TEXT                                      -- salted hash of IP / device, for rate limiting only
);

-- ---------- 2. messages ---------------------------------------------------
CREATE TABLE chat.messages (
    message_id     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id     UUID NOT NULL REFERENCES chat.sessions(session_id) ON DELETE CASCADE,
    role           chat.msg_role NOT NULL,
    content        TEXT NOT NULL,                          -- PII-redacted
    status         chat.msg_status,                        -- assistant messages only
    version_id     INT REFERENCES cc.card_versions(version_id),   -- terms version the answer was based on
    trace_id       UUID,                                   -- LangSmith run id
    models         JSONB,                                  -- {"agent": "...", "generation": "...", "judge": "..."}
    tokens_in      INT,
    tokens_out     INT,
    cost_usd       NUMERIC(10,5),
    latency_ms     INT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ON chat.messages (session_id, created_at);
CREATE INDEX ON chat.messages (trace_id);

-- ---------- 3. citations: which evidence supported an answer ----------------
CREATE TABLE chat.message_citations (
    message_id     UUID NOT NULL REFERENCES chat.messages(message_id) ON DELETE CASCADE,
    marker         INT  NOT NULL,                          -- the [1], [2] shown in the answer
    value_id       BIGINT REFERENCES cc.field_values(value_id),   -- set for field evidence
    mention_id     BIGINT REFERENCES cc.regulation_mentions(mention_id),
    source_sha256  CHAR(64) REFERENCES cc.documents(sha256),
    page_no        INT,
    quote          TEXT,
    PRIMARY KEY (message_id, marker)
);

-- ---------- 4. feedback: thumbs up/down linked to the message and trace ---
CREATE TABLE chat.feedback (
    feedback_id    BIGSERIAL PRIMARY KEY,
    message_id     UUID NOT NULL REFERENCES chat.messages(message_id) ON DELETE CASCADE,
    rating         SMALLINT NOT NULL CHECK (rating IN (-1, 1)),
    comment        TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------- 5. guardrail events: what was caught, never the raw text -----
CREATE TABLE chat.guardrail_events (
    event_id       BIGSERIAL PRIMARY KEY,
    message_id     UUID REFERENCES chat.messages(message_id) ON DELETE CASCADE,
    stage          chat.guard_stage NOT NULL,
    action         chat.guard_action NOT NULL,
    rule           TEXT NOT NULL,                          -- e.g. 'ssn', 'ignore_previous', 'off_topic'
    details        JSONB,                                  -- counts and scores only
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ON chat.guardrail_events (stage, rule);

-- ---------- 6. vector registry: links each Qdrant point to its source row -
-- Lets you re-index, delete or audit vectors without scanning Qdrant.
CREATE TABLE chat.vector_chunks (
    chunk_id       UUID PRIMARY KEY,                       -- = Qdrant point id (uuid5 of card|version|type|key)
    card_id        INT NOT NULL REFERENCES cc.cards(card_id),
    version_id     INT REFERENCES cc.card_versions(version_id) ON DELETE CASCADE,
    kind           chat.chunk_kind NOT NULL,
    field_name     TEXT REFERENCES cc.field_definitions(field_name),
    source_sha256  CHAR(64) REFERENCES cc.documents(sha256),
    page_no        INT,
    text_sha256    CHAR(64) NOT NULL,                      -- skip re-embedding unchanged text
    embedding_model TEXT NOT NULL,
    embedded_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ON chat.vector_chunks (card_id, kind);

-- ---------- 7. evals: release gate ----------------------------------------
CREATE TABLE chat.eval_runs (
    eval_run_id    SERIAL PRIMARY KEY,
    code_version   TEXT,
    dataset        TEXT NOT NULL,                          -- 'golden-v1'
    n_questions    INT NOT NULL,
    faithfulness   NUMERIC(5,4),
    context_recall NUMERIC(5,4),
    refusal_accuracy NUMERIC(5,4),
    passed         BOOLEAN NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE chat.eval_results (
    eval_run_id    INT NOT NULL REFERENCES chat.eval_runs(eval_run_id) ON DELETE CASCADE,
    question_id    TEXT NOT NULL,
    question       TEXT NOT NULL,
    answer         TEXT,
    faithfulness   NUMERIC(5,4),
    context_recall NUMERIC(5,4),
    trace_id       UUID,
    PRIMARY KEY (eval_run_id, question_id)
);

-- =====================================================================
-- Read-only surface for the Comparison Agent (read-only SQL over verified data)
-- =====================================================================
-- Flat, chat-friendly view of every card's latest validated terms.
CREATE OR REPLACE VIEW cc.v_card_compare AS
SELECT i.bank_slug || '__' || c.card_slug                         AS card_key,
       i.folder_name                                              AS issuer,
       c.card_name,
       v.terms_as_of,
       MAX((f.normalized_value->>'min')::numeric)        FILTER (WHERE f.field_name = 'purchase_apr')      AS purchase_apr_min,
       MAX((f.normalized_value->>'max')::numeric)        FILTER (WHERE f.field_name = 'purchase_apr')      AS purchase_apr_max,
       MAX((f.normalized_value->>'margin_min')::numeric) FILTER (WHERE f.field_name = 'purchase_apr')      AS purchase_margin_min,
       MAX((f.normalized_value->>'margin_max')::numeric) FILTER (WHERE f.field_name = 'purchase_apr')      AS purchase_margin_max,
       MAX((f.normalized_value->>'max_usd')::numeric)    FILTER (WHERE f.field_name = 'annual_fee')        AS annual_fee_usd,
       MAX((f.normalized_value->>'max_usd')::numeric)    FILTER (WHERE f.field_name = 'late_fee')          AS late_fee_max_usd,
       MAX((f.normalized_value->>'pct')::numeric)        FILTER (WHERE f.field_name = 'balance_transfer_fee') AS balance_transfer_fee_pct,
       MAX((f.normalized_value->>'pct')::numeric)        FILTER (WHERE f.field_name = 'cash_advance_fee')  AS cash_advance_fee_pct,
       MAX(NULLIF(f.normalized_value #>> '{}', '')::numeric) FILTER (WHERE f.field_name = 'foreign_transaction_fee') AS foreign_tx_fee_pct,
       BOOL_OR((f.normalized_value #>> '{}')::boolean)   FILTER (WHERE f.field_name = 'arbitration_clause')  AS has_arbitration,
       BOOL_OR((f.normalized_value #>> '{}')::boolean)   FILTER (WHERE f.field_name = 'class_action_waiver') AS has_class_action_waiver,
       MAX((f.normalized_value->>'days')::int)           FILTER (WHERE f.field_name = 'arbitration_opt_out')  AS arbitration_opt_out_days,
       MAX(f.normalized_value #>> '{}')                  FILTER (WHERE f.field_name = 'governing_law_state')  AS governing_law_state
FROM cc.card_versions v
JOIN cc.cards   c ON c.card_id   = v.card_id
JOIN cc.issuers i ON i.issuer_id = c.issuer_id
LEFT JOIN cc.field_values f ON f.version_id = v.version_id AND f.validation IN ('passed', 'human_approved')
WHERE v.is_latest AND v.comparison_eligible IS NOT FALSE
GROUP BY i.bank_slug, c.card_slug, i.folder_name, c.card_name, v.terms_as_of;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'chat_ro') THEN
        CREATE ROLE chat_ro LOGIN PASSWORD 'chat_ro';        -- change the password outside local dev
    END IF;
END $$;
REVOKE ALL ON ALL TABLES IN SCHEMA cc, chat FROM chat_ro;
GRANT USAGE ON SCHEMA cc TO chat_ro;
GRANT SELECT ON cc.v_card_compare, cc.v_card_latest, cc.v_field_coverage, cc.v_card_regulations TO chat_ro;
ALTER ROLE chat_ro SET default_transaction_read_only = on;
ALTER ROLE chat_ro SET statement_timeout = '3s';
