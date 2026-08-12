# Evaluation and proof summary

This is the compact public proof index. It distinguishes measured behavior from source-only or
planned behavior and avoids publishing credentials, cloud identifiers, private corpus content, or
raw operational logs.

## Measured synthetic results

| Area | Result | Scope |
| --- | --- | --- |
| Archive ingestion | 9 episodes, 117 segments, 115 claims | Synthetic corpus only |
| Vector retrieval | hit@1 0.80, hit@5 1.00, MRR 0.875 | Ten paraphrased known-answer queries; Titan V2, 1,024 dimensions |
| Distributed indexes | `seg_embed_idx` and `claim_embed_idx` present and used | CockroachDB Cloud synthetic schema |
| Automated validation | 480 tests pass; 9 episodes/117 segments dry-run; 12-script registry integrity; four CloudFormation templates lint | Local, no cloud calls |
| Live Stage F campaign | One accepted execution plus one idempotent retry produced one complete cited finding; counter 1/30 at verification | One of 12 immutable synthetic assignments; not a claim about all 12 outcomes |

Retrieval acceptance gates in `scripts/retrieval_check.py` are hit@1 >= 0.50, hit@5 >= 0.80, MRR
>= 0.60, with every planted continuity query present in the top five. The measured run exceeded all
four gates. This is a small known-answer regression set, not a claim of general editorial accuracy.

## CockroachDB Cloud Managed MCP

The managed MCP integration was exercised with a read-only database identity on the synthetic
archive. The proof set included three useful archive questions and a query combining vector
similarity with structured episode/speaker filtering. The identity could read the curated editorial
schema and was denied access outside its grants. No write capability is needed for the MCP story.

That demonstrates a second, agent-friendly interface to the same memory layer. It does not replace
the product's retrieval code and is not counted merely because a connection succeeded.

## End-to-end workflow

The public site presents accumulated, intentionally different synthetic runs:

- completed examples that are useful without authentication; and
- one complete immutable script assigned from a 12-script registry to each authenticated browser
  session, progressing through input verification, parsing, continuity retrieval, contradiction
  adjudication, house-style checks, and report publication.

The browser polls safe job status and then reads the finished report through a GET-only API. The
write methods on the anonymous report surface return `405`. Replaying the same authenticated
assignment is idempotent. DynamoDB atomically enforces one execution per visitor capability and a
global cap of 30 accepted executions rather than creating an unbounded stream of work.

## What source proves locally

Run `make validate-local` to execute the unit and contract tests, parse/chunk the synthetic corpus,
and lint all CloudFormation templates. Run `make demo` to exercise the browser UI and locked fixture
replay without AWS, CockroachDB, or model calls.

Source and local fixtures support reviewability, but they are not substitutes for a live deployed
check. The public demo URL in the README is the anonymous product proof; deployment evidence is kept
separately from this curated source repository so operational identifiers and failed-attempt logs do
not become public.

## Honest limitations

- All public data is synthetic; results have not been validated as a general quality benchmark.
- The anonymous surface cannot ingest arbitrary material or accept arbitrary prompts.
- Finding traceability is partial where candidate rankings, selection rationale, reviewer lifecycle,
  or producing revision were not persisted. Those gaps are grouped honestly under additional audit
  details rather than fabricated or promoted as errors.
- The current demo proves a bounded workflow, not multi-tenant authorization, billing, or production
  data-retention policy.
- Model behavior and availability can change; exact deployed model identifiers must be verified in
  the target AWS account and region.
