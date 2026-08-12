# Architecture

## Product boundary

Editorial Brain turns an editorial archive into searchable memory, evaluates a new draft against
that memory, and presents findings with inspectable evidence. The public deployment is deliberately
narrow: anonymous users may read allowlisted synthetic reports, and an authenticated judge session
may launch one assigned script from an integrity-checked 12-script synthetic registry. An atomic
campaign counter stops after 30 accepted executions. There is no public arbitrary upload, prompt,
SQL, or report write path.

```mermaid
flowchart TB
    subgraph ingest["Ingestion"]
        S3["Private scripts bucket"] --> IL["Ingest Lambda"]
        IL --> BE["Bedrock Titan embeddings"]
        IL --> CE["Bedrock claim extraction"]
    end

    subgraph memory["CockroachDB editorial memory"]
        EP["Episodes and segments"]
        CL["Claims and panelist positions"]
        PR["Style rules, review runs, audit"]
        VX["Distributed vector indexes"]
    end

    BE --> EP
    CE --> CL
    EP --- VX
    CL --- VX

    D["New draft"] --> RL["Review Lambda"]
    memory --> RL
    RL --> C1["C1 continuity"]
    RL --> C2["C2 contradiction"]
    RL --> C4["C4 house style"]
    C1 --> RR["Review run and report"]
    C2 --> RR
    C4 --> RR
    RR --> RA["GET-only report Lambda"]
    RA --> UI["CloudFront static UI"]

    AU["Cognito-authenticated judge"] --> PA["API Gateway assigned-sample adapter"]
    PA --> DJ["DynamoDB visitor idempotency, cap, and job state"]
    DJ --> RL
```

## Memory model

- **Episodic memory** stores each episode, speaker turn, timestamp, and segment text. It answers
  “when did we cover this?” and supplies exact citations.
- **Semantic memory** stores embedded segments and attributed claims. Distributed vector indexes
  find paraphrased prior coverage; SQL filters and joins restore speaker, episode, and chronology.
- **Procedural memory** stores deterministic style rules, review progress, findings, and safe model
  audit events. It makes the process resumable and exposes what evidence is actually available.

CockroachDB is therefore in the critical path rather than serving as a passive results store. The
review cannot perform C1 or C2 without its vector and relational memory.

## Review path

1. The draft is parsed into bounded passages.
2. C1 embeds each substantial passage and retrieves prior segments from `seg_embed_idx`.
3. C2 extracts attributed draft claims, retrieves prior claims from `claim_embed_idx`, then uses a
   text model to adjudicate plausible conflicts with speaker and episode context preserved.
4. C4 applies deterministic style rules to the exact draft text.
5. Each stage checkpoints its state so a retry can resume without duplicating completed findings.
6. The report projection returns only allowlisted, redacted fields to the browser.

Model access is isolated behind interfaces and audit hooks. The deployed configuration uses Amazon
Titan Text Embeddings V2 for embeddings and Bedrock-hosted Anthropic models for extraction,
adjudication, and synthesis. Exact availability and inference-profile identifiers are deployment
configuration, not hard-coded proof of general availability.

## Finding traceability

The target is an inspectable chain from every finding to:

- the exact draft segment and cited archive segment or deterministic rule;
- the retrieval/model selection context that is safely available;
- model/provider, policy or prompt version, timestamp, and safe configuration;
- reviewer disposition and resolution context;
- producing code revision and redacted audit evidence.

The current implementation exposes citations, selected-source context, run configuration, and safe
audit information where recorded. It does **not** claim complete traceability: ordered candidate
sets, explicit selection rationale, reviewer accepted/dismissed/resolved transitions, and producing
revision are still partial or planned. The UI groups those honest gaps as additional audit details
instead of inventing evidence or presenting the review as broken.

## AWS and security boundary

- Regional resources use `us-west-2`.
- The initial serverless design has no VPC and no NAT gateway.
- Script, artifact, and UI buckets block public S3 access. CloudFront uses origin access control.
- Database URLs live in Secrets Manager and are consumed by narrowly scoped roles.
- Lambda concurrency, timeouts, log retention, dead-letter queues, and object lifecycle policies
  bound cost and failure retention.
- The anonymous report API supports only safe reads of frozen synthetic run IDs.
- The producer API requires Cognito authentication and accepts only the server assignment for the
  opaque browser-session visitor capability. DynamoDB atomically enforces one job per visitor and a
  hard 30-execution campaign cap; the browser cannot submit script text, object paths, prompts, or
  model configuration.
- Real editorial material uses a private ingestion boundary and is never part of the public demo.

The four CloudFormation templates separate data, compute, anonymous report, and authenticated demo
stages so each cost and exposure boundary can be reviewed independently.
