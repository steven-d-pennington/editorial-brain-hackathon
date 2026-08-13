# Sample corpus

Nine synthetic aired episodes of a fictional podcast, one frozen completed-example draft, and 12
immutable live-demo review drafts with deliberately planted errors. This exists so a judge can
reproduce the demo without access to the owner's real archive.

**The real *Synthetic Lens* / *Systems for Humans* corpus is never committed to this repository.**
Everything here is invented: the show, the panelists, the port statistics, the case law, all of it.
Any resemblance to real people or real episodes is unintentional. See
[`docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md) for the public/private data boundary.

```
episodes/     1001-1009 — the archive the agent remembers
drafts/       1010-draft.md — frozen example; 1011-1022 — live-demo review variants
demo/stage-f-scenarios.json — exact 12-script registry, versions, digests, and expected memory
demo/stage-f-review-runs.json — local sanitized replay templates; not live review proof
PLANTED-ERRORS.md           — ground truth: what a correct review must flag, and what it must not
retrieval-queries.json      — known-answer queries for the retrieval quality harness
```

## The show

**Parallax** (`show: SAMPLE`) — a weekly roundtable on technology and society.

| Speaker | Role | Consistent position |
|---|---|---|
| **Maya Ortiz** | Host | Moderates, presses for specifics, rarely takes a side |
| **Theo Lindqvist** | Economist | Techno-optimist; institutional-design lens; *changes his mind on air in 1007* |
| **Priya Raman** | Security researcher | Skeptic; provenance, audit trails, adversarial evaluation |
| **Cal Whitfield** | Labor & policy | Field reporting; distributional consequences; the person in the workflow |

These positions are what check C3 (character consistency) is measured against, and they are why the
planted C3 error is detectable at all.

## Script format

The parser (`src/editorial_brain/script_parser.py`) expects:

```markdown
---
episode_id: 1004
show: SAMPLE
title: The Rotterdam Problem
air_date: 2026-02-04
runtime_min: 44
---

## Cold open

**MAYA ORTIZ:** Speech goes here. A turn continues across
wrapped lines until the next speaker.

**PRIYA RAMAN:** Next turn.
```

- Front matter: `episode_id`, `show`, `title` required; `air_date` (ISO) and `runtime_min` optional.
- A turn starts at `**NAME:**` or a bare all-caps `NAME:`.
- Markdown headings, horizontal rules, and standalone `[stage directions]` are dropped — they are
  structure, not speech, and embedding them adds noise that matches across every episode.

## Continuity threads planted in the archive

These make the corpus behave like a real archive rather than nine unrelated conversations, and they
give C1/C2 something non-trivial to work with:

- **The audit thread** (1001 → 1002 → 1007): adversarial evaluation is raised, becomes a mandatory-
  audit argument, and Theo eventually concedes. The draft contradicts the settled position.
- **The Rotterdam thread** (1004 → 1009): the case study, then its generalization to quiet
  attrition. The draft re-tells 1004 as new.
- **The provenance thread** (1002 → 1005 → 1008): audit scope, synthetic data laundering,
  documentation nobody reads. The draft has Priya abandon it.

## Using it

```bash
# Ingest the nine episodes into CockroachDB (drafts are NOT ingested)
make ingest-sample DATABASE_URL='postgresql://...'

# Verify retrieval quality against the known-answer set (S0-13)
make retrieval-check DATABASE_URL='postgresql://...'
```

Every file under `drafts/` is deliberately excluded from ingest: each is review input, and ingesting
one would let it match itself. The deployed campaign may upload only the registry's 12 public
synthetic drafts to the private scripts bucket; browser callers never choose an object key.
