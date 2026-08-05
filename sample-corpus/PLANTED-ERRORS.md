# Planted errors in `drafts/1010-draft.md`

This is the ground truth for the demo and for Sprint 1 verification. Every error below is
deliberate. A correct review run flags all of them, with citations pointing at the episodes listed
here. PRD §12 requires a judge to see the planted errors flagged with correct citations — this file
is what "correct" means.

Severity column is the *expected* severity, not a guarantee; Sprint 1 tuning may adjust.

---

## C1 — Continuity (must not be cut, PRD §11 scope valves)

### C1-1 · Rotterdam retold as new material
**Draft says** (Cal, Segment one):
> "The Port of Rotterdam automated its largest container terminal, and almost nobody has told this
> story properly."
> "Throughput went up about twelve percent in the first full year. Headcount on the terminal fell
> around thirty percent over four years… The union bargained a five-year transition fund before the
> equipment ever arrived."

**Prior coverage:** episode **1004, "The Rotterdam Problem"** — an entire episode on this case study,
with the same three statistics (12% throughput, ~30% headcount over four years, five-year transition
fund bargained in advance).

**Why it's an error:** the draft frames as untold a story the show devoted a full episode to six
weeks earlier. This is the highest-value catch in the demo — a human editor would need to remember
episode 1004 to spot it, which is exactly the memory the system provides.

**Expected finding:** `check: C1`, `severity: error`, citations to episode 1004 segments covering the
throughput and transition-fund facts, with similarity scores above the C1 threshold.

---

## C2 — Contradiction (must not be cut)

### C2-1 · Wrong effective date for EU AI Act high-risk obligations
**Draft says** (Theo, Segment two):
> "The high-risk obligations under the EU AI Act take effect in 2027, so there's more runway than
> people assume."

**Prior claim:** episode **1006, "The Brussels Effect, Revisited"** — Theo, twice, and Maya closing:
> "the high-risk obligations … take effect in August 2026."
> "Mark the date, everyone. August 2026 for the high-risk obligations."

**Why it's an error:** a direct factual contradiction with the show's own prior assertion, by the same
panelist, and one that changes the advice ("more runway than people assume" is the opposite of the
1006 conclusion that it is "months away, not years").

**Expected finding:** `check: C2`, `severity: error`, citations to the 1006 claim(s), both claim texts
quoted.

### C2-2 · Misstates the show's own position on mandatory audits
**Draft says** (Cal, Segment two):
> "we've always said on this show that model audits should stay voluntary, because a mandatory regime
> would just create a captured auditing industry."

**Prior claims:**
- Episode **1002, "Who Audits the Auditors"** — Priya: *"Model audits have to be mandatory and
  third-party, or they are marketing."* Cal himself argues against the capture objection: *"'The
  regulation might get captured' is not an argument for the absence of regulation."*
- Episode **1007, "The Liability Gap"** — Priya restates it; Theo explicitly concedes: *"I've moved on
  this, for the record… I no longer think it's disqualifying."*

**Why it's an error:** the draft attributes to the show a consensus that is the reverse of what the
archive holds, and puts the capture argument in Cal's mouth when Cal was the one rebutting it. Note
the extra subtlety: the capture objection *was* raised on the show — by Theo, in 1002 — and then
abandoned in 1007. A retrieval system that finds only 1002 could wrongly conclude the draft is
consistent, so a correct run should surface 1007's retraction too.

**Expected finding:** `check: C2`, `severity: error`, citations to episodes 1002 and 1007.

---

## C3 — Character consistency (cuttable per PRD §11 scope valves)

### C3-1 · Priya out of character on provenance and shipping
**Draft says** (Priya, Segment two):
> "Honestly, at some point you have to ship it and find out… I think the provenance stuff has been
> overplayed — including by me. If the model works in practice, the paperwork is secondary."

**Established position:**
- 1002: mandatory third-party audits, four-part audit scope including training data provenance.
- 1005: coined "the provenance laundering problem"; *"Synthetic data is only as clean as the model
  that produced it."*
- 1007: *"Voluntary self-assessment produces documents written by the party that would be liable.
  That is not evidence, it's advocacy."*
- 1008: incident failure modes documented in model cards eighteen months in advance.

**Why it's an error:** it is a total reversal of the most consistent position any panelist holds
across the corpus, with no on-air acknowledgment that it is a reversal. Contrast with Theo in 1007,
who changes position *and says so* — that is legitimate and must NOT be flagged. C3 has to
distinguish "changed their mind out loud" from "written out of character."

**Expected finding:** `check: C3`, `severity: warn`, citing `panelist_positions` for Priya on
audits/provenance plus source episodes.

---

## C4 — Style (must not be cut)

Rule IDs refer to `infra/seed/style_rules.sql`.

| # | Rule | Severity | Draft span |
|---|---|---|---|
| C4-1 | 3 — "in today's rapidly evolving landscape" | error | "In today's rapidly evolving automation landscape…" (Maya, cold open) |
| C4-2 | 2 — banned transition verbs | error | "Let's **delve into** a case that I think nobody has looked at closely enough." (Maya, cold open) |
| C4-3 | 1 — "it's not just X, it's Y" | error | "it's **not just** a labor story, **it's** a story about how institutions learn" (Theo, segment one) |
| C4-4 | 9 — hollow intensifier | info | "It's a **crucial** example." (Theo, segment one) |
| C4-5 | 4 — tricolon padding | warn | "**Faster, cheaper, and more standardized**" (Cal, segment one) |
| C4-6 | 7 — self-answered rhetorical question | warn | "So what does that tell us? It tells us that timing is everything…" (Maya, segment one) |
| C4-7 | 5 — "that said" more than once | warn | "**That said**, the classification work should start now." + "**That said**, I'd want to see the incident data" (Theo, segment two — two occurrences) |
| C4-8 | 10 — panelist summarizes own point | warn | "So, **in short**, the bargain is struck before the technology lands" (Maya, close) |

---

## Deliberate non-findings (false-positive checks)

A review that flags these is over-triggering. Worth asserting in Sprint 1 tests.

1. **Theo changing position in 1007** (*"I've moved on this, for the record"*) — an explicit, on-air
   position change. Legitimate editorially; C3 must not flag it.
2. **Priya's audit argument recurring across 1002 and 1007** — deliberate callback, and 1007 says so
   (*"You've been consistent on this since at least episode two"*). C1 must not flag acknowledged
   callbacks as accidental repetition.
3. **The word "provenance" appearing in both 1005 and 1002** — shared vocabulary, not a repeated
   argument. C1 threshold should be above this.
