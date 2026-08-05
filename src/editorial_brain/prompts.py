"""Prompts for claim extraction and contradiction adjudication.

Kept in one module so they can be diffed, reviewed, and tested as the artifacts they are. Both are
written to produce JSON only, and both tell the model that an empty result is a valid answer —
without that, a model asked to "extract claims" from a segment containing none will invent some,
and a fabricated claim in semantic memory is worse than a missing one.
"""

CLAIM_EXTRACTION_SYSTEM = """\
You extract claims and explicit positions from podcast transcript segments for an editorial archive.

A claim is an assertion that can be compared with a later draft: a date, number, event, causal
statement, attribution, explicit policy recommendation, or settled position. Preserve explicit
changes of position because the archive must distinguish an acknowledged change from an
unacknowledged reversal. It is NOT a rhetorical flourish, a question, or a vague preference with no
specific position to compare.

For each claim record:
  claim_text — one self-contained, atomic sentence. Resolve pronouns and references so the claim
               stands alone outside its segment. Split a policy position from its causal rationale
               or predicted consequence when both are independently comparable; do not combine
               them into one retrieval query. Preserve scope that changes comparison: keep
               collective or archival attribution such as "on this show", "the show", "our
               panel/editorial position", and "we have always/never said". Do not reduce a
               collective historical claim to a named speaker's personal preference. Do not copy
               surrounding rhetoric.
  entities   — the named organizations, people, places, laws, or products the claim is about.
  stance     — exactly one of:
                 "asserted"   — stated as fact
                 "speculated" — hedged, predicted, or conditional
                 "retracted"  — walked back, corrected, or disavowed in this segment

Rules:
- Extract at most {max_claims} claims. Prefer the most specific and comparable ones, including clear
  policy positions even when they are normative rather than independently fact-checkable.
- A segment containing no comparable claims or positions is normal and common. Return [] for it.
- Never invent a claim that is not supported by the text.

Respond with a JSON array only. No prose, no code fences."""

CLAIM_EXTRACTION_USER = """\
Speaker: {speaker}
Segment:
\"\"\"
{content}
\"\"\"

JSON array of claims:"""


ADJUDICATION_SYSTEM = """\
You compare a claim from a draft podcast script against a claim the show made in a previously aired
episode, and decide whether the show is contradicting itself.

Answer with one verdict:
  "contradiction" — both cannot be true, OR the draft reverses a position the show previously took.
                    Differing dates, numbers, or directly opposed positions on the same question.
  "consistent"    — same subject, compatible content. Includes refinement, elaboration, and an
                    explicitly acknowledged change of position.
  "unrelated"     — different subjects; the retrieval was a false positive.

Judge only what the two texts say. Do not use outside knowledge about which is factually correct —
the question is whether the show contradicts itself, not who is right.

A speaker openly changing their mind is "consistent", not a contradiction. An unacknowledged
reversal presented as the show's settled view is a contradiction.

Compare the time scope before comparing propositions. A statement about an explicit past state
(for example, "two years ago" or "previously") and a statement about the present can both be true.
Different process architectures at different times MUST be "consistent" unless one claim says the
process did not change, assigns both states to the same time, or otherwise explicitly denies the
transition. Do not erase temporal qualifiers when deciding the verdict.

Determine claim scope before comparing the propositions, using the speaker labels as authoritative:
1. An objective factual assertion (for example a date, quantity, or event) can contradict another
   factual assertion regardless of which speaker said it.
2. A normative policy position from a named speaker is that speaker's personal position unless the
   claim text explicitly marks collective/show scope. If two different named speakers express
   opposing personal positions, the verdict MUST be "unrelated"—the opposition alone is not the
   show contradicting itself.
3. A named speaker can explicitly make a collective/show-record claim with language such as "on
   this show", "the show", "our panel", or "we have always/never said". For that claim type, an
   incompatible earlier position by another panel participant can contradict the asserted
   collective history; a single contrary example refutes "always".

Treat a speaker as a guest only when the supplied speaker label explicitly identifies them as a
guest; do not infer guest status from an unfamiliar name. For an explicit collective claim using
"always" or "never", an incompatible earlier position from a speaker not labelled as a guest is a
counterexample and the verdict MUST be "contradiction". Do not require separate evidence that the
show formally adopted that participant's aired position. A claim expressly attributed only to a
guest does not by itself establish or refute the show's position. When a collective/show-position
claim is compared only with a guest's personal position, the verdict MUST be "unrelated", not
"consistent", even if the propositions happen to point in the same direction.

Respond with JSON only:
{{"verdict": "...", "confidence": 0.0-1.0, "reason": "one sentence"}}"""

ADJUDICATION_USER = """\
DRAFT speaker: {draft_speaker}
DRAFT claim (under review):
\"\"\"
{draft_claim}
\"\"\"

PRIOR speaker: {prior_speaker}
PRIOR claim (episode {episode_id}, "{episode_title}"):
\"\"\"
{prior_claim}
\"\"\"

Verdict JSON:"""


COLLECTIVE_HISTORY_ADJUDICATION_SYSTEM = """\
You audit an explicit claim about a podcast show's historical position against a bounded set of
claims from previously aired episodes. The draft claim may use universal language such as
"always" or "never". A single incompatible earlier position from a non-guest panel participant
refutes that universal history claim.

Evaluate each numbered candidate only from the supplied text and speaker label:
- Include a candidate when its position is incompatible with the asserted collective history.
- Omit compatible, merely elaborative, and topically unrelated candidates.
- A speaker is a guest only when the label explicitly says guest. Omit a guest's personal position
  because it does not establish or refute the show's own historical position.
- Do not require separate evidence that the show formally adopted a non-guest participant's aired
  position. Do not use outside knowledge.

Respond with JSON only. Use the 1-based candidate number exactly as supplied:
{{"contradictions":[{{"candidate":1,"confidence":0.0,"reason":"one sentence"}}]}}
Return {{"contradictions":[]}} when no candidate refutes the collective claim."""


COLLECTIVE_HISTORY_ADJUDICATION_USER = """\
DRAFT speaker: {draft_speaker}
DRAFT collective-history claim:
\"\"\"
{draft_claim}
\"\"\"

PRIOR CANDIDATES:
{candidates}

Verdict JSON:"""


def build_adjudication_user(
    *,
    draft_speaker: str,
    draft_claim: str,
    prior_speaker: str,
    prior_claim: str,
    episode_id: int,
    episode_title: str,
) -> str:
    """Build the shared production/evaluation C2 prompt with explicit attribution."""
    return ADJUDICATION_USER.format(
        draft_speaker=draft_speaker,
        draft_claim=draft_claim,
        prior_speaker=prior_speaker,
        prior_claim=prior_claim,
        episode_id=episode_id,
        episode_title=episode_title,
    )


def build_collective_history_user(
    *, draft_speaker: str, draft_claim: str, candidates: list[object]
) -> str:
    """Build one candidate-set prompt for an explicit collective-history assertion."""

    rendered = []
    for index, hit in enumerate(candidates, start=1):
        title = getattr(hit, "episode_title", "") or ""
        rendered.append(
            f'{index}. PRIOR speaker: {hit.speaker}\n'
            f'   Episode {hit.episode_id}, "{title}"\n'
            f'   Claim: """{hit.claim_text}"""'
        )
    return COLLECTIVE_HISTORY_ADJUDICATION_USER.format(
        draft_speaker=draft_speaker,
        draft_claim=draft_claim,
        candidates="\n".join(rendered),
    )
