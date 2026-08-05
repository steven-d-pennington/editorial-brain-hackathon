-- The Editorial Brain — CockroachDB schema (PRD §6)
-- Task S0-06. Apply with: make schema   (or: psql "$DATABASE_URL" -f infra/schema.sql)
--
-- Idempotent: safe to re-run. Every statement is IF NOT EXISTS.
--
-- Vector dimension is 1024 per ADR-002 (Titan Text Embeddings V2). If ADR-002 is revised to a
-- model with a different dimension, these columns must be altered and the corpus re-ingested —
-- vectors from different models are not comparable.
--
-- NOTE ON VECTOR INDEXES: CockroachDB's vector index support requires a recent cluster version and
-- has shipped behind a preview gate in some releases. If the CREATE VECTOR INDEX statements below
-- fail, check the cluster version first (SELECT version();) and the current docs for whether a
-- cluster setting is required to enable the feature. Everything else in this file works regardless.

-- ---------------------------------------------------------------------------
-- Episodic memory: what was said, by whom, in what order
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS episodes (
  episode_id    INT PRIMARY KEY,
  show          STRING NOT NULL,          -- 'TSL' | 'SFH' | 'SAMPLE'
  title         STRING NOT NULL,
  air_date      DATE,
  script_s3_key STRING NOT NULL,
  runtime_min   DECIMAL,
  ingested_at   TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS segments (
  segment_id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  episode_id INT NOT NULL REFERENCES episodes ON DELETE CASCADE,
  speaker    STRING NOT NULL,
  seq        INT NOT NULL,
  content    STRING NOT NULL,
  embedding  VECTOR(1024) NOT NULL,
  UNIQUE (episode_id, seq)
);

-- Continuity search (C1) is nearest-neighbour over segment embeddings. This index is the
-- "Distributed Vector Indexing" CockroachDB tool claimed for hackathon compliance (PRD §3).
CREATE VECTOR INDEX IF NOT EXISTS seg_embed_idx ON segments (embedding);

-- ---------------------------------------------------------------------------
-- Semantic memory: what the show believes, and who believes it
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS claims (
  claim_id        UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  segment_id      UUID NOT NULL REFERENCES segments ON DELETE CASCADE,
  claim_text      STRING NOT NULL,
  claim_embedding VECTOR(1024) NOT NULL,
  entities        STRING[],
  stance          STRING NOT NULL,        -- asserted|speculated|retracted
  verified        BOOL DEFAULT false,
  source_url      STRING
);

CREATE VECTOR INDEX IF NOT EXISTS claim_embed_idx ON claims (claim_embedding);

CREATE TABLE IF NOT EXISTS panelist_positions (
  panelist         STRING NOT NULL,
  topic            STRING NOT NULL,
  position_summary STRING NOT NULL,
  first_episode    INT,
  last_episode     INT,
  updated_at       TIMESTAMPTZ DEFAULT now(),
  PRIMARY KEY (panelist, topic)
);

-- ---------------------------------------------------------------------------
-- Procedural memory: the rules, and where the agent got to
-- ---------------------------------------------------------------------------

-- `pattern` and `detector` are an ADR-005 addition to the PRD §6 shape. Without them the rule set is
-- data in name only -- the text would live in the database while the behaviour stayed hardcoded.
--   detector NULL  -> `pattern` is a regex; the match IS the cited span.
--   detector SET   -> named aggregate detector in code; `pattern` carries its parameter.
CREATE TABLE IF NOT EXISTS style_rules (
  rule_id           INT PRIMARY KEY,
  rule_text         STRING NOT NULL,
  severity          STRING NOT NULL,      -- error|warn|info
  example_violation STRING,
  pattern           STRING,
  detector          STRING
);

-- For clusters created from the Sprint 0 schema, before ADR-005.
ALTER TABLE style_rules ADD COLUMN IF NOT EXISTS pattern STRING;
ALTER TABLE style_rules ADD COLUMN IF NOT EXISTS detector STRING;

CREATE TABLE IF NOT EXISTS review_runs (
  run_id       UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  episode_ref  STRING NOT NULL,           -- draft identifier
  started_at   TIMESTAMPTZ DEFAULT now(),
  updated_at   TIMESTAMPTZ,
  status       STRING NOT NULL,           -- pending|running|complete|failed
  checks_state JSONB NOT NULL,            -- per-check progress cursor (ADR-003)
  findings     JSONB                      -- array of finding objects
);

-- Resume path (FR10): find the interrupted run for a draft without a full scan.
CREATE INDEX IF NOT EXISTS review_runs_ref_status_idx ON review_runs (episode_ref, status);

CREATE TABLE IF NOT EXISTS agent_audit_log (
  log_id UUID DEFAULT gen_random_uuid() PRIMARY KEY,
  run_id UUID,
  ts     TIMESTAMPTZ DEFAULT now(),
  actor  STRING NOT NULL,                 -- ingest|review-agent|mcp
  action STRING NOT NULL,
  model  STRING,
  detail JSONB
);

-- Audit queries are "what happened during this run, in order" (PRD §9, demo closes on this).
CREATE INDEX IF NOT EXISTS agent_audit_log_run_ts_idx ON agent_audit_log (run_id, ts);
