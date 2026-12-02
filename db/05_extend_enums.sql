-- The extraction JSON tags deterministic, rule-derived fields (card type, market scope, submission id) as RULE.
-- The pipeline schema has no such approach tag; add it (idempotent). Must run before any data is loaded.
ALTER TYPE cc.approach_tag ADD VALUE IF NOT EXISTS 'RULE';
