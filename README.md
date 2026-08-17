# Editorial Brain

Editorial Brain is an auditable editorial-memory system for shows with a long archive. It checks a
new script against prior episodes for repeated coverage, contradictions, and house-style problems,
then lets a reviewer inspect the evidence behind each finding.

**Live synthetic demo:** https://dfydhi6j6o27w.cloudfront.net/

The public demo contains only invented episodes and drafts. It exposes no arbitrary upload, prompt,
or public write path.

## What to try

1. Open the completed example and select a finding.
2. Compare the finding with its cited prior episode, segment, and available audit context.
3. Optionally sign in with the judge credentials supplied through the hackathon testing
   instructions. Your browser session receives one complete, immutable script from a 12-script
   synthetic library.
4. Run that assigned script once, watch the bounded workflow progress, then open the newly produced
   review beside the earlier examples. The global campaign stops after 30 accepted executions.

The checks shown in the demo are:

- **C1 — continuity:** finds prior coverage that the new script may need to acknowledge.
- **C2 — contradiction:** retrieves prior claims and asks whether the new claim conflicts with
  them, while preserving speaker attribution and citations.
- **C4 — house style:** applies deterministic editorial rules and cites the exact rule and text.

## Why CockroachDB is load-bearing

Editorial Brain stores three kinds of memory in CockroachDB:

| Memory | Tables | Purpose |
| --- | --- | --- |
| Episodic | `episodes`, `segments` | What aired, when, and who said it |
| Semantic | `claims`, `panelist_positions` | Searchable claims and attributed positions |
| Procedural | `style_rules`, `review_runs`, audit records | How reviews are performed and what happened |

Distributed vector indexes (`seg_embed_idx` and `claim_embed_idx`) retrieve relevant prior
coverage. Structured SQL filters then preserve episode and speaker context. The CockroachDB Cloud
Managed MCP integration provides a separate read-only way to ask useful archive questions; it is
not used as an administrative back door.

See [Architecture](docs/ARCHITECTURE.md) for the end-to-end boundary and
[Evaluation](docs/EVALUATION.md) for the compact proof summary.

## Architecture at a glance

```mermaid
flowchart LR
    A["Synthetic or private episode scripts"] --> B["Ingest Lambda"]
    B --> C["Bedrock embeddings and claim extraction"]
    C --> D["CockroachDB editorial memory"]
    E["New draft"] --> F["Review Lambda: C1, C2, C4"]
    D --> F
    F --> G["Review run and report"]
    G --> H["Read-only report API"]
    H --> I["CloudFront static UI"]
    J["Authenticated assigned-sample launcher"] --> F
```

The initial AWS design deliberately stays outside a VPC and has no NAT gateway. Private S3
buckets, least-privilege IAM roles, Secrets Manager, bounded Lambda concurrency, retention rules,
an integrity-checked synthetic registry, one execution per visitor capability, and an atomic
30-execution campaign cap constrain the demo surface.

## Proof at a glance

- Synthetic archive: **9 episodes, 117 segments, and 115 extracted claims**.
- Embeddings: Amazon Titan Text Embeddings V2, 1,024 dimensions.
- Ten-query retrieval benchmark: **hit@1 0.80, hit@5 1.00, MRR 0.875**.
- Local validation: **480 automated tests**, corpus dry run, registry integrity checks, and
  CloudFormation lint.
- Public workflow: completed reference reports plus one of 12 assigned immutable scripts running
  through the live workflow. One campaign run and its idempotent retry have been verified end to
  end; the counter is hard-capped at 30 accepted executions.

These numbers describe the named synthetic evaluation, not general production accuracy. The
finding trace is intentionally labeled partial where ordered candidate sets, reviewer lifecycle,
or producing-code revision are not yet persisted. See [Evaluation](docs/EVALUATION.md) for exact
scope and limitations.

## Run locally

Prerequisites: Python 3.12 and GNU Make. The Windows example also uses
[uv](https://docs.astral.sh/uv/). Local validation makes no AWS, CockroachDB, or model calls.

### Windows PowerShell

```powershell
uv venv --python 3.12 .venv
uv pip install --python .venv -r src/requirements-dev.txt
make validate-local PYTHON=.venv/Scripts/python.exe
make demo PYTHON=.venv/Scripts/python.exe
```

Then open http://127.0.0.1:4173/.

### macOS or Linux

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r src/requirements-dev.txt
make validate-local PYTHON=.venv/bin/python
make demo PYTHON=.venv/bin/python
```

The local demo replays synthetic fixtures; it does not call AWS, CockroachDB, or a model. Live
retrieval evaluation requires a separately provisioned CockroachDB connection:

```bash
make retrieval-check DATABASE_URL='postgresql://...'
```

Never commit that connection string.

## Repository map

- `src/editorial_brain/` — ingestion, retrieval, review checks, audit, and report projection
- `ui/` — framework-free static review and assigned-sample interface
- `infra/` — CloudFormation for the data, compute, public-read, and authenticated-demo stages
- `sample-corpus/` — fully synthetic public episodes, drafts, rules, and retrieval queries
- `scripts/` — local ingestion, evaluation, build, demo, and deployment-support commands
- `tests/` — unit, contract, infrastructure, and workflow tests
- `docs/` — curated architecture, evaluation, and security-facing documentation

## Boundaries and disclosure

- The public repository contains only synthetic editorial material. Real TSL/SFH episodes,
  unpublished drafts, credentials, cloud identifiers, and private operational evidence are not
  included.
- The style checklist predates the hackathon and is disclosed as owner-authored editorial material;
  the application implementation was created during the submission period.
- Product direction, editorial workflow, and final decisions are Steven Pennington's. OpenAI Codex
  and Claude were used as development and research tools.
- The anonymous site is a demonstration surface, not a general-purpose public ingestion service.

Security boundaries and reporting guidance are in [SECURITY.md](SECURITY.md). The code is released
under the [MIT License](LICENSE); runtime dependency licenses and redistribution notices are listed
in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
