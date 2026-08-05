"""CockroachDB access layer.

Two things here are load-bearing for the product:

1. **Idempotent re-ingest (FR5).** `replace_episode` deletes an episode's segments and writes the
   new ones inside one transaction. Re-running ingest is therefore safe by construction, not by
   convention — there is no window in which an episode exists with half its segments.

2. **Vector search.** Segment retrieval is a nearest-neighbour query against the vector index
   declared in infra/schema.sql, which is the CockroachDB "Distributed Vector Indexing" tool the
   submission claims (PRD §3).

`psycopg` is imported lazily so the pure-logic modules stay importable — and testable — without a
database driver installed.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence
from urllib.parse import parse_qsl, urlsplit

from .chunking import SegmentDraft
from .claims import ExtractedClaim
from .script_parser import EpisodeMeta

log = logging.getLogger(__name__)

# L2 distance. Titan v2 returns normalized vectors (ADR-002), so L2 ranking and cosine ranking
# agree; this is stated rather than assumed because it stops being true if the model changes.
VECTOR_DISTANCE_OP = "<->"
COCKROACH_CLOUD_CA_BUNDLE = Path(__file__).with_name("certs") / "cockroach-cloud-ca.crt"


class DatabaseError(Exception):
    """Wraps driver-level failures with context about what we were doing."""


def format_vector(values: Sequence[float]) -> str:
    """Render a vector in the literal form CockroachDB parses: '[0.1,0.2,...]'."""
    return "[" + ",".join(repr(float(v)) for v in values) + "]"


def connect(dsn: str) -> Any:
    """Open a connection. Caller owns closing it."""
    try:
        import psycopg  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover - environment problem, not logic
        raise DatabaseError(
            f"psycopg import failed: {exc}. Install src/requirements.txt, or run `make build`."
        ) from exc

    try:
        return psycopg.connect(
            dsn,
            application_name="editorial-brain",
            **_root_cert_options(dsn),
        )
    except Exception as exc:  # noqa: BLE001
        raise DatabaseError(f"could not connect to CockroachDB: {exc}") from exc


def _root_cert_options(dsn: str) -> dict[str, str]:
    """Use packaged public roots when a verifying URL does not name another CA bundle."""
    try:
        query = dict(parse_qsl(urlsplit(dsn).query, keep_blank_values=True))
    except ValueError:
        return {}
    if query.get("sslmode") in {"verify-ca", "verify-full"} and not query.get("sslrootcert"):
        return {"sslrootcert": str(COCKROACH_CLOUD_CA_BUNDLE)}
    return {}


@dataclass(frozen=True)
class PendingClaim:
    """A claim awaiting insert, bound to its segment by position rather than by id.

    Segment ids do not exist until the segments are written, and claims must land in the same
    transaction (FR5), so the link is carried as an index into the segment list.
    """

    segment_index: int
    claim: ExtractedClaim
    embedding: Sequence[float]


@dataclass(frozen=True)
class StyleRule:
    """A C4 rule as stored. Detection mode is decided by `detector` (ADR-005)."""

    rule_id: int
    rule_text: str
    severity: str
    example_violation: str | None = None
    pattern: str | None = None
    detector: str | None = None


@dataclass
class ReviewRun:
    """A review's persisted state — the procedural memory that makes runs resumable (FR10)."""

    run_id: str
    episode_ref: str
    status: str
    checks_state: dict[str, Any] = field(default_factory=dict)
    findings: list[dict[str, Any]] = field(default_factory=list)
    resumed: bool = False


@dataclass(frozen=True)
class ClaimHit:
    """A nearest-neighbour result over semantic memory, with its provenance."""

    claim_id: str
    segment_id: str
    episode_id: int
    episode_title: str | None
    speaker: str
    claim_text: str
    stance: str
    distance: float

    @property
    def similarity(self) -> float:
        return 1.0 - (self.distance**2) / 2.0


@dataclass(frozen=True)
class SegmentHit:
    """One nearest-neighbour result, with enough context to become a finding citation."""

    segment_id: str
    episode_id: int
    speaker: str
    seq: int
    content: str
    distance: float
    episode_title: str | None = None

    @property
    def similarity(self) -> float:
        """Map L2 distance on normalized vectors to a 0..1-ish similarity for reporting.

        For unit vectors, ||a-b||^2 = 2 - 2*cos, so cos = 1 - d^2/2. Findings cite this number
        (PRD §6 finding shape), so it must mean something specific rather than being an arbitrary
        monotonic transform.
        """
        return 1.0 - (self.distance**2) / 2.0


class CockroachRepository:
    """Everything ingest and the retrieval harness need from the database."""

    def __init__(self, conn: Any) -> None:
        self.conn = conn

    # --- writes -------------------------------------------------------------

    def replace_episode(
        self,
        meta: EpisodeMeta,
        script_key: str,
        segments: Sequence[SegmentDraft],
        embeddings: Sequence[Sequence[float]],
        claims: Sequence[PendingClaim] = (),
    ) -> int:
        """Upsert the episode and atomically replace all of its segments and claims (FR5).

        Returns the number of segments written. Claims cascade-delete with their segments, so a
        re-ingest correctly discards stale claim rows too — but they are inserted here, in the same
        transaction, so an episode is never briefly present with its old claims and new segments.

        Segment ids are generated client-side rather than by the column default: the claims inserted
        below need to reference them, and reading them back with RETURNING would mean either a
        round trip per row or a second statement that could observe a different set.
        """
        if len(segments) != len(embeddings):
            raise DatabaseError(
                f"segment/embedding count mismatch: {len(segments)} vs {len(embeddings)}"
            )

        segment_ids = [str(uuid.uuid4()) for _ in segments]
        for pending in claims:
            if not 0 <= pending.segment_index < len(segments):
                raise DatabaseError(
                    f"claim references segment index {pending.segment_index}, "
                    f"but the episode has {len(segments)} segments"
                )

        with self.conn.transaction():
            with self.conn.cursor() as cur:
                cur.execute(
                    """
                    UPSERT INTO episodes
                        (episode_id, show, title, air_date, script_s3_key, runtime_min, ingested_at)
                    VALUES (%s, %s, %s, %s, %s, %s, now())
                    """,
                    (
                        meta.episode_id,
                        meta.show,
                        meta.title,
                        meta.air_date,
                        script_key,
                        meta.runtime_min,
                    ),
                )

                # Delete-then-insert rather than upsert-by-seq: a re-ingest with different chunking
                # produces a different number of segments, and leftovers from the longer previous
                # run would otherwise survive as orphans.
                cur.execute("DELETE FROM segments WHERE episode_id = %s", (meta.episode_id,))

                cur.executemany(
                    """
                    INSERT INTO segments (segment_id, episode_id, speaker, seq, content, embedding)
                    VALUES (%s, %s, %s, %s, %s, %s::VECTOR)
                    """,
                    [
                        (sid, meta.episode_id, s.speaker, s.seq, s.content, format_vector(e))
                        for sid, s, e in zip(segment_ids, segments, embeddings)
                    ],
                )

                if claims:
                    cur.executemany(
                        """
                        INSERT INTO claims
                            (segment_id, claim_text, claim_embedding, entities, stance)
                        VALUES (%s, %s, %s::VECTOR, %s, %s)
                        """,
                        [
                            (
                                segment_ids[p.segment_index],
                                p.claim.claim_text,
                                format_vector(p.embedding),
                                list(p.claim.entities),
                                p.claim.stance,
                            )
                            for p in claims
                        ],
                    )

        return len(segments)

    def write_audit(
        self,
        actor: str,
        action: str,
        model: str | None = None,
        detail: dict[str, Any] | None = None,
        run_id: str | None = None,
    ) -> None:
        """Append to the audit trail (FR9). Never raises — losing an audit row must not fail a run."""
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO agent_audit_log (run_id, actor, action, model, detail)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (run_id, actor, action, model, json.dumps(detail or {})),
                )
        except Exception as exc:  # noqa: BLE001
            log.warning("audit write failed: %s", exc)

    # --- reads --------------------------------------------------------------

    def count_segments(self, episode_id: int) -> int:
        with self.conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM segments WHERE episode_id = %s", (episode_id,))
            row = cur.fetchone()
            return int(row[0]) if row else 0

    def corpus_stats(self) -> dict[str, int]:
        with self.conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM episodes")
            episodes = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM segments")
            segments = int(cur.fetchone()[0])
        return {"episodes": episodes, "segments": segments}

    def search_segments(
        self,
        embedding: Sequence[float],
        limit: int = 5,
        exclude_episode_ids: Iterable[int] = (),
    ) -> list[SegmentHit]:
        """Nearest-neighbour search over the segment vector index.

        `exclude_episode_ids` keeps a draft from matching itself once the draft has been ingested,
        and lets the retrieval harness ask "find this from everything *except* its own episode".
        """
        excluded = list(exclude_episode_ids)
        where = "WHERE s.episode_id <> ALL(%s)" if excluded else ""
        params: list[Any] = [format_vector(embedding)]
        if excluded:
            params.append(excluded)
        params.append(limit)

        sql = f"""
            SELECT s.segment_id, s.episode_id, s.speaker, s.seq, s.content,
                   s.embedding {VECTOR_DISTANCE_OP} %s::VECTOR AS distance,
                   e.title
            FROM segments AS s
            JOIN episodes AS e ON e.episode_id = s.episode_id
            {where}
            ORDER BY distance
            LIMIT %s
        """
        # The distance expression is the first parameter, so it must be bound before the exclusion
        # list — hence params being assembled in that order above.
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return [
                SegmentHit(
                    segment_id=str(r[0]),
                    episode_id=int(r[1]),
                    speaker=r[2],
                    seq=int(r[3]),
                    content=r[4],
                    distance=float(r[5]),
                    episode_title=r[6],
                )
                for r in cur.fetchall()
            ]

    def search_claims(
        self,
        embedding: Sequence[float],
        limit: int = 5,
        exclude_episode_ids: Iterable[int] = (),
    ) -> list[ClaimHit]:
        """Nearest-neighbour search over semantic memory, for check C2.

        Retracted claims are excluded: a claim the show already walked back on air is not something
        a new draft can contradict, and flagging it would tell the editor to reinstate an error.
        """
        excluded = list(exclude_episode_ids)
        where = "WHERE c.stance <> 'retracted'"
        params: list[Any] = [format_vector(embedding)]
        if excluded:
            where += " AND s.episode_id <> ALL(%s)"
            params.append(excluded)
        params.append(limit)

        sql = f"""
            SELECT c.claim_id, c.segment_id, s.episode_id, e.title, s.speaker,
                   c.claim_text, c.stance,
                   c.claim_embedding {VECTOR_DISTANCE_OP} %s::VECTOR AS distance
            FROM claims AS c
            JOIN segments AS s ON s.segment_id = c.segment_id
            JOIN episodes  AS e ON e.episode_id = s.episode_id
            {where}
            ORDER BY distance
            LIMIT %s
        """
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return [
                ClaimHit(
                    claim_id=str(r[0]),
                    segment_id=str(r[1]),
                    episode_id=int(r[2]),
                    episode_title=r[3],
                    speaker=r[4],
                    claim_text=r[5],
                    stance=r[6],
                    distance=float(r[7]),
                )
                for r in cur.fetchall()
            ]

    def get_style_rules(self) -> list[StyleRule]:
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT rule_id, rule_text, severity, example_violation, pattern, detector
                FROM style_rules ORDER BY rule_id
                """
            )
            return [
                StyleRule(
                    rule_id=int(r[0]),
                    rule_text=r[1],
                    severity=r[2],
                    example_violation=r[3],
                    pattern=r[4],
                    detector=r[5],
                )
                for r in cur.fetchall()
            ]

    def count_claims(self, episode_id: int | None = None) -> int:
        with self.conn.cursor() as cur:
            if episode_id is None:
                cur.execute("SELECT count(*) FROM claims")
            else:
                cur.execute(
                    """
                    SELECT count(*) FROM claims AS c
                    JOIN segments AS s ON s.segment_id = c.segment_id
                    WHERE s.episode_id = %s
                    """,
                    (episode_id,),
                )
            return int(cur.fetchone()[0])

    # --- review run state (FR10) --------------------------------------------

    def create_or_resume_run(self, episode_ref: str, initial_state: dict[str, Any]) -> ReviewRun:
        """Return the interrupted run for this draft, or start a fresh one.

        Reclaiming a run left in `running` by a hard kill is what makes the demo work without manual
        cleanup (ADR-003): the process dies, the row stays `running`, and the next invocation adopts
        it and continues from its cursor.
        """
        with self.conn.cursor() as cur:
            cur.execute(
                """
                SELECT run_id, status, checks_state, findings
                FROM review_runs
                WHERE episode_ref = %s AND status IN ('pending', 'running')
                ORDER BY started_at DESC
                LIMIT 1
                """,
                (episode_ref,),
            )
            row = cur.fetchone()
            if row:
                return ReviewRun(
                    run_id=str(row[0]),
                    episode_ref=episode_ref,
                    status=row[1],
                    checks_state=_as_json(row[2], {}),
                    findings=_as_json(row[3], []),
                    resumed=True,
                )

            cur.execute(
                """
                INSERT INTO review_runs (episode_ref, status, checks_state, findings, updated_at)
                VALUES (%s, 'running', %s, '[]'::JSONB, now())
                RETURNING run_id
                """,
                (episode_ref, json.dumps(initial_state)),
            )
            run_id = str(cur.fetchone()[0])
        self.conn.commit()
        return ReviewRun(
            run_id=run_id,
            episode_ref=episode_ref,
            status="running",
            checks_state=initial_state,
            findings=[],
        )

    def checkpoint(
        self,
        run_id: str,
        checks_state: dict[str, Any],
        new_findings: Sequence[dict[str, Any]] = (),
        status: str = "running",
    ) -> None:
        """Append findings and advance the cursor in ONE statement, then commit.

        This single statement is the whole resumability guarantee (FR10, ADR-003). If findings were
        appended by one statement and the cursor advanced by another, a crash between them would
        either duplicate findings on resume or lose them. Because they move together and the commit
        is immediate, the persisted cursor always describes exactly the work whose findings are
        already stored.
        """
        with self.conn.cursor() as cur:
            cur.execute(
                """
                UPDATE review_runs
                SET findings     = COALESCE(findings, '[]'::JSONB) || %s::JSONB,
                    checks_state = %s::JSONB,
                    status       = %s,
                    updated_at   = now()
                WHERE run_id = %s
                """,
                (json.dumps(list(new_findings)), json.dumps(checks_state), status, run_id),
            )
        self.conn.commit()

    def complete_run(
        self,
        run_id: str,
        checks_state: dict[str, Any],
        findings: Sequence[dict[str, Any]],
    ) -> None:
        """Persist the final consolidated report and commit pending terminal audit rows atomically."""
        with self.conn.cursor() as cur:
            cur.execute(
                """
                UPDATE review_runs
                SET findings     = %s::JSONB,
                    checks_state = %s::JSONB,
                    status       = 'complete',
                    updated_at   = now()
                WHERE run_id = %s
                """,
                (json.dumps(list(findings)), json.dumps(checks_state), run_id),
            )
        self.conn.commit()

    def get_run(self, run_id: str) -> ReviewRun | None:
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT run_id, episode_ref, status, checks_state, findings FROM review_runs WHERE run_id = %s",
                (run_id,),
            )
            row = cur.fetchone()
        if not row:
            return None
        return ReviewRun(
            run_id=str(row[0]),
            episode_ref=row[1],
            status=row[2],
            checks_state=_as_json(row[3], {}),
            findings=_as_json(row[4], []),
        )


def _as_json(value: Any, default: Any) -> Any:
    """Drivers may hand back JSONB already decoded or as text. Accept either."""
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default
