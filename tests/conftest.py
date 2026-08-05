"""Test configuration and doubles.

Everything under test is importable without boto3, psycopg, or AWS credentials — that is a design
constraint, not a coincidence. The pure logic is where the bugs live, and it should be testable in a
second on a laptop with no cloud account.

Two of the doubles here do real work rather than returning canned answers, which is what lets the
review agent be tested end to end:

* `BagOfWordsEmbedder` produces vectors whose cosine similarity tracks actual word overlap, so
  "these two passages cover the same ground" is a property the tests can observe rather than assert
  by fiat.
* `SemanticRepository` implements the same interface as `CockroachRepository`, including
  nearest-neighbour search and the atomic checkpoint semantics that resumability depends on.

What they cannot test is whether the *production* thresholds are right — that needs real embeddings
and is what ADR-004's tuning procedure is for. Tests that depend on a threshold say so and set their
own.
"""

from __future__ import annotations

import hashlib
import math
import re
import sys
from pathlib import Path
from typing import Any, Sequence

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from editorial_brain.claims import ExtractedClaim  # noqa: E402
from editorial_brain.config import Config  # noqa: E402
from editorial_brain.db import ClaimHit, SegmentHit, StyleRule  # noqa: E402
from editorial_brain.llm import LLMResponse  # noqa: E402
from editorial_brain.script_parser import EpisodeMeta  # noqa: E402

SAMPLE_EPISODES = REPO_ROOT / "sample-corpus" / "episodes"
SAMPLE_DRAFTS = REPO_ROOT / "sample-corpus" / "drafts"
STYLE_RULES_SQL = REPO_ROOT / "infra" / "seed" / "style_rules.sql"


# --- embedders --------------------------------------------------------------


class FakeEmbedder:
    """Deterministic hash-based embedder.

    Identical text embeds identically (which is what makes the idempotency test mean something) and
    different text embeds differently. Similarity between different texts is meaningless — use
    BagOfWordsEmbedder when the test cares about retrieval.
    """

    def __init__(self, dim: int = 8) -> None:
        self.dim = dim
        self.calls: list[list[str]] = []

    def _vector(self, text: str) -> list[float]:
        seed = int(hashlib.md5(text.encode()).hexdigest()[:12], 16)
        return [((seed >> (i * 3)) % 100) / 100.0 for i in range(self.dim)]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [self._vector(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


_STOPWORDS = frozenset(
    """the a an and or but if then than that this these those is are was were be been being
    it its of to in on at by for with from as we you they he she i my our your their there here
    what which who whom how why when where not no yes do does did done have has had will would
    can could should about into over under more most less least very just only also so such
    because while during before after up down out off again further too any all both each few
    other some own same s t don now""".split()
)


class BagOfWordsEmbedder:
    """Hashed bag-of-words with L2 normalization — similarity tracks real word overlap.

    Not a language model: it has no notion of synonymy, so a paraphrase sharing no vocabulary scores
    near zero. That limitation is why retrieval-quality *tuning* needs real embeddings (ADR-002,
    S0-13). What it is good for is proving that the retrieval plumbing ranks a genuine repeat above
    unrelated material, which is a claim about the code rather than about the model.
    """

    def __init__(self, dim: int = 512) -> None:
        self.dim = dim

    def _vector(self, text: str) -> list[float]:
        counts: dict[int, float] = {}
        for token in re.findall(r"[a-z0-9']+", text.lower()):
            if len(token) < 3 or token in _STOPWORDS:
                continue
            idx = int(hashlib.md5(token.encode()).hexdigest()[:8], 16) % self.dim
            counts[idx] = counts.get(idx, 0.0) + 1.0

        vector = [0.0] * self.dim
        for idx, count in counts.items():
            # Sublinear scaling: a word used five times should not outweigh five distinct words.
            vector[idx] = 1.0 + math.log(count)

        norm = math.sqrt(sum(v * v for v in vector))
        if norm == 0.0:
            # An all-stopword segment. Return a unit vector nothing else matches.
            vector[0] = 1.0
            return vector
        return [v / norm for v in vector]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


def l2_distance(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


# --- LLM doubles ------------------------------------------------------------


class FakeLLM:
    """An LLM whose answers come from a dispatch function over the prompt."""

    def __init__(self, responder) -> None:
        self.responder = responder
        self.calls: list[tuple[str, str]] = []

    def complete(self, prompt: str, *, system: str | None = None, max_tokens: int = 2048, action: str = "llm_call") -> LLMResponse:
        self.calls.append((action, prompt))
        return LLMResponse(
            text=self.responder(prompt, action), model="fake-model",
            input_tokens=10, output_tokens=5, latency_ms=1.0,
        )

    def complete_json(self, prompt: str, *, system: str | None = None, max_tokens: int = 2048, action: str = "llm_call"):
        from editorial_brain.llm import extract_json

        response = self.complete(prompt, system=system, max_tokens=max_tokens, action=action)
        return extract_json(response.text), response


class SentenceClaimExtractor:
    """Stand-in for the FR4 extraction model.

    Treats sentences containing a number or a stance verb as claims. Crude, deterministic, and
    enough to populate semantic memory with the specific assertions the C2 tests turn on — notably
    the effective-date claims that the planted contradiction targets.
    """

    _CLAIMY = re.compile(
        r"\d|\b(?:must|should|have to|has to|is|are|was|were|take effect|rose|fell|went up)\b",
        re.IGNORECASE,
    )

    def __init__(self, max_claims: int = 5) -> None:
        self.max_claims = max_claims

    def extract(self, content: str, speaker: str) -> list[ExtractedClaim]:
        claims = []
        for sentence in re.split(r"(?<=[.!?])\s+", content):
            sentence = sentence.strip()
            if len(sentence) < 25 or not self._CLAIMY.search(sentence):
                continue
            claims.append(ExtractedClaim(claim_text=sentence, entities=[], stance="asserted"))
            if len(claims) >= self.max_claims:
                break
        return claims


# --- repository -------------------------------------------------------------


class InMemoryRepository:
    """Repository fake mirroring the replace-then-insert semantics of FR5."""

    def __init__(self) -> None:
        self.episodes: dict[int, dict[str, Any]] = {}
        self.segments: dict[int, list[tuple[str, int, str, Sequence[float]]]] = {}
        self.claims: dict[int, list[Any]] = {}
        self.audit: list[dict[str, Any]] = []

    def count_segments(self, episode_id: int) -> int:
        return len(self.segments.get(episode_id, []))

    def count_claims(self, episode_id: int | None = None) -> int:
        if episode_id is None:
            return sum(len(v) for v in self.claims.values())
        return len(self.claims.get(episode_id, []))

    def replace_episode(self, meta: EpisodeMeta, script_key, segments, embeddings, claims=()) -> int:
        if len(segments) != len(embeddings):
            raise AssertionError("segment/embedding count mismatch")
        self.episodes[meta.episode_id] = {"meta": meta, "script_key": script_key}
        # Wholesale replacement — the same contract the SQL transaction provides.
        self.segments[meta.episode_id] = [
            (s.speaker, s.seq, s.content, e) for s, e in zip(segments, embeddings)
        ]
        self.claims[meta.episode_id] = list(claims)
        return len(segments)

    def write_audit(self, actor, action, model=None, detail=None, run_id=None) -> None:
        self.audit.append(
            {"actor": actor, "action": action, "model": model, "detail": detail or {}, "run_id": run_id}
        )

    def total_segments(self) -> int:
        return sum(len(v) for v in self.segments.values())

    def corpus_stats(self) -> dict[str, int]:
        return {"episodes": len(self.episodes), "segments": self.total_segments()}


class SemanticRepository(InMemoryRepository):
    """In-memory repository with real nearest-neighbour search and run state.

    Implements the parts of `CockroachRepository` the review agent uses, with the same semantics —
    including `checkpoint` appending findings and advancing the cursor as one indivisible step, which
    is the property the resumability tests exercise.
    """

    def __init__(self, style_rules: list[StyleRule] | None = None) -> None:
        super().__init__()
        self.style_rules = style_rules or []
        self.runs: dict[str, dict[str, Any]] = {}
        self.checkpoints = 0
        self._next_run = 1

    # --- search ---

    def _segment_rows(self):
        for episode_id, rows in self.segments.items():
            title = self.episodes[episode_id]["meta"].title
            for index, (speaker, seq, content, vector) in enumerate(rows):
                yield episode_id, title, index, speaker, seq, content, vector

    def search_segments(self, embedding, limit=5, exclude_episode_ids=()):
        excluded = set(exclude_episode_ids)
        scored = [
            SegmentHit(
                segment_id=f"{episode_id}:{index}",
                episode_id=episode_id,
                speaker=speaker,
                seq=seq,
                content=content,
                distance=l2_distance(embedding, vector),
                episode_title=title,
            )
            for episode_id, title, index, speaker, seq, content, vector in self._segment_rows()
            if episode_id not in excluded
        ]
        return sorted(scored, key=lambda h: h.distance)[:limit]

    def search_claims(self, embedding, limit=5, exclude_episode_ids=()):
        excluded = set(exclude_episode_ids)
        hits = []
        for episode_id, pending_claims in self.claims.items():
            if episode_id in excluded:
                continue
            title = self.episodes[episode_id]["meta"].title
            rows = self.segments[episode_id]
            for index, pending in enumerate(pending_claims):
                if pending.claim.stance == "retracted":
                    continue  # matches the SQL: a retracted claim cannot be contradicted
                speaker = rows[pending.segment_index][0]
                hits.append(
                    ClaimHit(
                        claim_id=f"{episode_id}:c{index}",
                        segment_id=f"{episode_id}:{pending.segment_index}",
                        episode_id=episode_id,
                        episode_title=title,
                        speaker=speaker,
                        claim_text=pending.claim.claim_text,
                        stance=pending.claim.stance,
                        distance=l2_distance(embedding, pending.embedding),
                    )
                )
        return sorted(hits, key=lambda h: h.distance)[:limit]

    def get_style_rules(self) -> list[StyleRule]:
        return list(self.style_rules)

    # --- run state ---

    def create_or_resume_run(self, episode_ref: str, initial_state: dict[str, Any]):
        from editorial_brain.db import ReviewRun

        for run_id, run in self.runs.items():
            if run["episode_ref"] == episode_ref and run["status"] in ("pending", "running"):
                return ReviewRun(
                    run_id=run_id,
                    episode_ref=episode_ref,
                    status=run["status"],
                    checks_state=dict(run["checks_state"]),
                    findings=list(run["findings"]),
                    resumed=True,
                )

        run_id = f"run-{self._next_run}"
        self._next_run += 1
        self.runs[run_id] = {
            "episode_ref": episode_ref,
            "status": "running",
            "checks_state": dict(initial_state),
            "findings": [],
        }
        return ReviewRun(
            run_id=run_id, episode_ref=episode_ref, status="running",
            checks_state=dict(initial_state), findings=[],
        )

    def checkpoint(self, run_id, checks_state, new_findings=(), status="running") -> None:
        run = self.runs[run_id]
        run["findings"].extend(list(new_findings))
        run["checks_state"] = dict(checks_state)
        run["status"] = status
        self.checkpoints += 1

    def complete_run(self, run_id, checks_state, findings) -> None:
        run = self.runs[run_id]
        run["findings"] = list(findings)
        run["checks_state"] = dict(checks_state)
        run["status"] = "complete"
        self.checkpoints += 1

    def get_run(self, run_id: str):
        from editorial_brain.db import ReviewRun

        run = self.runs.get(run_id)
        if not run:
            return None
        return ReviewRun(
            run_id=run_id, episode_ref=run["episode_ref"], status=run["status"],
            checks_state=dict(run["checks_state"]), findings=list(run["findings"]),
        )


# --- style rules from the real seed file ------------------------------------


def _split_top_level(text: str, sep: str) -> list[str]:
    """Split on `sep` at paren depth 0, respecting SQL single-quoted strings ('' escapes a quote)."""
    parts, current, depth, in_string = [], [], 0, False
    i = 0
    while i < len(text):
        ch = text[i]
        if in_string:
            if ch == "'":
                if i + 1 < len(text) and text[i + 1] == "'":
                    current.append("''")
                    i += 2
                    continue
                in_string = False
            current.append(ch)
        elif ch == "'":
            in_string = True
            current.append(ch)
        elif ch == "(":
            depth += 1
            current.append(ch)
        elif ch == ")":
            depth -= 1
            current.append(ch)
        elif ch == sep and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
        i += 1
    parts.append("".join(current))
    return parts


def _strip_sql_comments(text: str) -> str:
    """Remove `-- ...` line comments, leaving string literals alone.

    Necessary, not cosmetic: a comment containing a comma or a paren desynchronizes the top-level
    splitter below, which silently drops the rule that follows it.
    """
    out, in_string, i = [], False, 0
    while i < len(text):
        ch = text[i]
        if in_string:
            if ch == "'":
                if i + 1 < len(text) and text[i + 1] == "'":
                    out.append("''")
                    i += 2
                    continue
                in_string = False
            out.append(ch)
        elif ch == "'":
            in_string = True
            out.append(ch)
        elif ch == "-" and text[i : i + 2] == "--":
            newline = text.find("\n", i)
            if newline == -1:
                break
            i = newline
            continue
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _sql_value(raw: str):
    raw = raw.strip()
    if raw.upper() == "NULL":
        return None
    if raw.startswith("'") and raw.endswith("'"):
        return raw[1:-1].replace("''", "'")
    return int(raw)


def load_seed_style_rules() -> list[StyleRule]:
    """Parse `infra/seed/style_rules.sql` into StyleRule objects.

    The tests run against the *real* seed file rather than a copy, so a regex that does not match
    what it claims to match fails here rather than in production. That is the whole reason C4's
    patterns live in data: they need to be verifiable independently of the code that applies them.
    """
    sql = _strip_sql_comments(STYLE_RULES_SQL.read_text(encoding="utf-8"))
    body = sql.split("VALUES", 1)[1].rsplit(";", 1)[0]

    rules = []
    for chunk in _split_top_level(body, ","):
        chunk = chunk.strip()
        if not chunk.startswith("("):
            continue
        values = [_sql_value(v) for v in _split_top_level(chunk[1:-1], ",")]
        rules.append(
            StyleRule(
                rule_id=values[0], rule_text=values[1], severity=values[2],
                example_violation=values[3], pattern=values[4], detector=values[5],
            )
        )

    # A parser that silently drops a rule would make C4's tests pass while checking less than they
    # claim — the exact failure this helper hit during development.
    if len(rules) != len(set(r.rule_id for r in rules)) or not rules:
        raise AssertionError(f"style rule seed parsed badly: {[r.rule_id for r in rules]}")
    return rules


# --- fixtures ---------------------------------------------------------------


@pytest.fixture
def config() -> Config:
    return Config(embed_dim=8, chunk_max_tokens=120, chunk_overlap_tokens=20)


@pytest.fixture
def embedder() -> FakeEmbedder:
    return FakeEmbedder(dim=8)


@pytest.fixture
def repo() -> InMemoryRepository:
    return InMemoryRepository()


@pytest.fixture
def style_rules() -> list[StyleRule]:
    return load_seed_style_rules()


@pytest.fixture
def sample_episode_paths() -> list[Path]:
    return sorted(SAMPLE_EPISODES.glob("*.md"))


@pytest.fixture
def draft_text() -> str:
    return (SAMPLE_DRAFTS / "1010-draft.md").read_text(encoding="utf-8")
