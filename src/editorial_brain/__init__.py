"""The Editorial Brain — persistent editorial memory for a long-running podcast.

Sprint 0 ships the ingest half of the system: script parsing, chunking, Bedrock embeddings, and
idempotent writes into CockroachDB. The review agent (claim extraction, checks C1-C4) is Sprint 1.
"""

__version__ = "0.1.0"
