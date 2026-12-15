"""Local paper store (SQLite, stdlib only).

The Phase 1A store behind ``carousel scan`` and the Actions demo. It keeps:

- every source record ever observed, with ``first_seen`` / ``last_verified``
  and ``content_changed_at`` (when the source last said something different);
- an identifier index, where each normalized identifier belongs to exactly one
  paper;
- the canonical paper derived from each paper's source records;
- a **review queue** of possible duplicates, and a **merge log** of every
  merge and split, so deduplication is reviewable and reversible;
- **version links** between a preprint and its journal article: two papers
  that stay separate and point at each other (plan task 18).

How a newly observed record finds its paper (plan task 6):

1. Its own ``(source, source_id)`` if seen before.
2. Exact identifiers, in priority order: DOI, PMID, PMCID, OpenAlex, arXiv.
   A match on a weaker identifier is refused when the DOIs disagree; the
   pair goes to review instead.
3. Cautious title/author/year matching (:mod:`carousel.ingestion.dedup`)
   against papers sharing title words. Only a pair that passes every gate is
   merged automatically; plausible pairs go to review.
4. Otherwise it becomes a new paper.

A record whose identifiers point at two different papers never merges them;
the conflict is logged and queued. In Phase 1B the same entities move to
Postgres.

Usage::

    with PaperStore("carousel.db") as store:
        obs = store.observe(record, observed_at=now)
        store.review_queue()                 # pending possible duplicates
        store.merge_papers(keep, other)      # reviewer says: same work
        store.mark_distinct(a, b)            # reviewer says: different works
        store.split("openalex", "W123")      # undo a wrong merge
        store.link_versions(preprint, article)    # reviewer says: preprint and its publication
        store.version_links(paper_id)        # the paper's other versions
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import json
import math
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple, Union

from carousel.core.identifiers import normalize
from carousel.core.paper import CanonicalPaper, SourceRecord, paper_id_for
from carousel.ingestion.dedup import MatchDecision, best_match, title_tokens

if TYPE_CHECKING:
    from carousel.core.fulltext import Annotation, PaperText
    from carousel.intelligence.topics import TopicModel
    from carousel.summarization.schema import Extraction

STORE_SCHEMA_VERSION = 12

_DDL = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS papers (
    paper_id      TEXT PRIMARY KEY,
    first_seen    TEXT NOT NULL,
    last_verified TEXT NOT NULL,
    title         TEXT,
    canonical     TEXT NOT NULL,           -- CanonicalPaper JSON (derived; rebuilt on every change)
    merged_into   TEXT                     -- set when this paper was merged into another (a redirect)
);
CREATE TABLE IF NOT EXISTS source_records (
    source             TEXT NOT NULL,
    source_id          TEXT NOT NULL,
    paper_id           TEXT NOT NULL REFERENCES papers(paper_id),
    content_sha256     TEXT NOT NULL,
    first_seen         TEXT NOT NULL,
    last_verified      TEXT NOT NULL,
    content_changed_at TEXT NOT NULL,
    record             TEXT NOT NULL,      -- SourceRecord JSON
    PRIMARY KEY (source, source_id)
);
CREATE INDEX IF NOT EXISTS source_records_paper ON source_records(paper_id);
CREATE TABLE IF NOT EXISTS identifiers (
    scheme   TEXT NOT NULL,
    value    TEXT NOT NULL,
    paper_id TEXT NOT NULL REFERENCES papers(paper_id),
    PRIMARY KEY (scheme, value)
);
CREATE INDEX IF NOT EXISTS identifiers_paper ON identifiers(paper_id);
CREATE TABLE IF NOT EXISTS identifier_conflicts (
    scheme              TEXT NOT NULL,
    value               TEXT NOT NULL,
    owner_paper_id      TEXT NOT NULL,     -- paper the identifier already belongs to
    claimed_by_paper_id TEXT NOT NULL,     -- paper the new record was attached to
    source              TEXT NOT NULL,
    source_id           TEXT NOT NULL,
    observed_at         TEXT NOT NULL,
    PRIMARY KEY (scheme, value, claimed_by_paper_id, source, source_id)
);
CREATE TABLE IF NOT EXISTS title_tokens (    -- candidate blocking for fuzzy dedup
    token    TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    PRIMARY KEY (token, paper_id)
);
CREATE INDEX IF NOT EXISTS title_tokens_paper ON title_tokens(paper_id);
CREATE TABLE IF NOT EXISTS review_queue (
    paper_a     TEXT NOT NULL,             -- paper_a < paper_b
    paper_b     TEXT NOT NULL,
    kind        TEXT NOT NULL,             -- fuzzy | identifier_conflict
    score       REAL,
    reasons     TEXT NOT NULL,             -- JSON list
    features    TEXT NOT NULL,             -- JSON object
    status      TEXT NOT NULL,             -- pending | merged | distinct | linked | superseded
    created_at  TEXT NOT NULL,
    decided_at  TEXT,
    note        TEXT,
    PRIMARY KEY (paper_a, paper_b)
);
CREATE TABLE IF NOT EXISTS embeddings (      -- one vector per (paper, model_version); see search/embeddings.py
    paper_id      TEXT NOT NULL,
    model_version TEXT NOT NULL,
    text_sha256   TEXT NOT NULL,           -- hash of the embedded text (recipe-versioned)
    dim           INTEGER NOT NULL,
    vector        BLOB NOT NULL,           -- little-endian float32
    created_at    TEXT NOT NULL,
    PRIMARY KEY (paper_id, model_version)
);
CREATE TABLE IF NOT EXISTS recommendation_runs (   -- one row per scan (spec §8 recommendation_runs)
    run_id             TEXT PRIMARY KEY,
    radar_id           TEXT NOT NULL,
    radar_name         TEXT NOT NULL,
    config_hash        TEXT NOT NULL,
    as_of              TEXT NOT NULL,          -- date the window ends
    started_at         TEXT NOT NULL,
    finished_at        TEXT NOT NULL,
    status             TEXT NOT NULL,          -- ok | partial (a source failed or was skipped)
    ranking_version    TEXT NOT NULL,
    candidates_version TEXT NOT NULL,
    model_version      TEXT,
    mode               TEXT NOT NULL,
    n_observed         INTEGER NOT NULL,
    n_candidates       INTEGER NOT NULL,
    n_items            INTEGER NOT NULL,
    coverage           TEXT NOT NULL,          -- JSON list, one entry per source
    ranking            TEXT NOT NULL,          -- JSON: weights, signals, stats
    notes              TEXT NOT NULL,          -- JSON list of warnings
    explanation_version TEXT                   -- version of the stored explanations (NULL: before versioning)
);
CREATE INDEX IF NOT EXISTS runs_radar ON recommendation_runs(radar_id, started_at);
CREATE TABLE IF NOT EXISTS recommendation_items (  -- spec §8 recommendation_items
    run_id     TEXT NOT NULL REFERENCES recommendation_runs(run_id),
    rank       INTEGER NOT NULL,
    paper_id   TEXT NOT NULL,
    score      REAL NOT NULL,
    mmr        REAL NOT NULL,
    components TEXT NOT NULL,                  -- JSON
    details    TEXT NOT NULL,                  -- JSON (features behind "Why this paper?")
    flags      TEXT NOT NULL,                  -- JSON list
    PRIMARY KEY (run_id, rank)
);
CREATE INDEX IF NOT EXISTS items_paper ON recommendation_items(paper_id);
CREATE TABLE IF NOT EXISTS run_observations (      -- which source records each run saw
    run_id    TEXT NOT NULL,
    source    TEXT NOT NULL,
    source_id TEXT NOT NULL,
    paper_id  TEXT NOT NULL,
    status    TEXT NOT NULL,                   -- Observation.status at the time
    PRIMARY KEY (run_id, source, source_id)
);
CREATE TABLE IF NOT EXISTS feedback_state (        -- current feedback per radar (mirrors the feedback file)
    radar_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    action   TEXT NOT NULL,                    -- save | dismiss | relevant | irrelevant
    ref      TEXT NOT NULL,                    -- as written in the file (paper_id, doi:..., pmid:...)
    since    TEXT NOT NULL,
    PRIMARY KEY (radar_id, paper_id, action)
);
CREATE TABLE IF NOT EXISTS feedback_events (       -- append-only history of feedback changes
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    radar_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    action   TEXT NOT NULL,
    change   TEXT NOT NULL,                    -- added | removed
    ref      TEXT NOT NULL,
    at       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_texts (            -- full texts kept under a reusable licence (Europe PMC)
    source         TEXT NOT NULL,
    source_id      TEXT NOT NULL,                -- e.g. PMC13778503
    kind           TEXT NOT NULL,                -- full_text
    paper_id       TEXT NOT NULL,                -- resolved through merges on read
    format         TEXT NOT NULL,
    license        TEXT,                         -- normalized, e.g. cc-by-4.0
    license_url    TEXT,
    license_source TEXT NOT NULL,                -- text | metadata
    reuse          TEXT NOT NULL,                -- open | noncommercial | no_derivatives | restricted | unknown
    url            TEXT,
    sha256         TEXT NOT NULL,
    sections       TEXT NOT NULL,                -- JSON [{title, text}]
    retrieved_at   TEXT NOT NULL,
    PRIMARY KEY (source, source_id, kind)
);
CREATE TABLE IF NOT EXISTS text_checks (            -- full texts looked for, kept or not (so they aren't re-fetched)
    source     TEXT NOT NULL,
    source_id  TEXT NOT NULL,
    outcome    TEXT NOT NULL,                    -- kept | not_reusable
    checked_at TEXT NOT NULL,
    PRIMARY KEY (source, source_id)
);
CREATE TABLE IF NOT EXISTS paper_annotations (      -- text-mined entities per article (Europe PMC)
    source       TEXT NOT NULL,
    article_id   TEXT NOT NULL,                  -- MED:123 | PMC:PMC456 | PPR:PPR789
    paper_id     TEXT NOT NULL,
    annotations  TEXT NOT NULL,                  -- JSON [Annotation]
    retrieved_at TEXT NOT NULL,
    PRIMARY KEY (source, article_id)
);
CREATE TABLE IF NOT EXISTS paper_links (           -- a preprint and its journal article: linked, never merged
    preprint_id  TEXT NOT NULL,                  -- paper IDs as linked; resolved through merges on read
    published_id TEXT NOT NULL,
    evidence     TEXT NOT NULL,                  -- JSON [{method, relation, scheme, value, asserted_by, paper_id}]
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (preprint_id, published_id)
);
CREATE TABLE IF NOT EXISTS link_checks (            -- linked works looked up at their source, found or not
    scheme     TEXT NOT NULL,                    -- doi | europepmc
    value      TEXT NOT NULL,
    outcome    TEXT NOT NULL,                    -- found | not_found
    checked_at TEXT NOT NULL,
    PRIMARY KEY (scheme, value)
);
CREATE TABLE IF NOT EXISTS run_paper_states (       -- per run: the state of every paper the radar watches
    run_id   TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    state    TEXT NOT NULL,                      -- JSON {title, doi, retracted, notices, versions}
    PRIMARY KEY (run_id, paper_id)
);
CREATE TABLE IF NOT EXISTS research_events (         -- Research Delta events, derived from stored runs
    event_id       TEXT PRIMARY KEY,
    radar_id       TEXT NOT NULL,
    run_id         TEXT NOT NULL,
    type           TEXT NOT NULL,                -- new_publication | publication_revision
    kind           TEXT,                         -- revisions: retraction | correction | new_version | ...
    paper_id       TEXT NOT NULL,
    date           TEXT NOT NULL,
    title          TEXT,
    evidence       TEXT NOT NULL,                -- JSON: the runs, notices, and links it rests on
    events_version TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS research_events_radar ON research_events(radar_id, date);
CREATE TABLE IF NOT EXISTS paper_extractions (       -- grounded extractions, cached per paper, model, schema, input
    paper_id        TEXT NOT NULL,                -- resolved through merges on read
    provider        TEXT NOT NULL,                -- rules | anthropic | ...
    requested_model TEXT NOT NULL,                -- the model asked for (the cache key)
    model_version   TEXT NOT NULL,                -- the model that answered (differs after a fallback)
    schema_version  TEXT NOT NULL,
    input_sha256    TEXT NOT NULL,
    private         INTEGER NOT NULL,             -- 1 when it read text the user supplied (never exported)
    extraction      TEXT NOT NULL,                -- JSON (carousel.summarization.schema.Extraction)
    created_at      TEXT NOT NULL,
    PRIMARY KEY (paper_id, provider, requested_model, schema_version, input_sha256)
);
CREATE TABLE IF NOT EXISTS model_consents (          -- consent to send a class of text to an external model provider
    provider   TEXT NOT NULL,
    text_class TEXT NOT NULL,                     -- public | private
    granted_at TEXT NOT NULL,
    note       TEXT,
    revoked_at TEXT,
    PRIMARY KEY (provider, text_class)
);
CREATE TABLE IF NOT EXISTS topic_models (            -- one per fit: a versioned classifier per radar
    classifier_version TEXT PRIMARY KEY,
    radar_id           TEXT NOT NULL,
    embedder           TEXT NOT NULL,
    params             TEXT NOT NULL,             -- JSON (k, seed, thresholds, silhouette per k)
    fitted_at          TEXT NOT NULL,
    previous_version   TEXT,
    active             INTEGER NOT NULL           -- 1 for the radar's current model
);
CREATE TABLE IF NOT EXISTS topics (
    classifier_version TEXT NOT NULL,
    topic_id           TEXT NOT NULL,             -- lineage: the same ID across refits while the topic is the same
    label              TEXT NOT NULL,
    key_terms          TEXT NOT NULL,             -- JSON list
    centroid           BLOB NOT NULL,             -- little-endian float32
    size               INTEGER NOT NULL,
    threshold          REAL NOT NULL,
    PRIMARY KEY (classifier_version, topic_id)
);
CREATE TABLE IF NOT EXISTS paper_topics (
    classifier_version TEXT NOT NULL,
    paper_id           TEXT NOT NULL,
    topic_id           TEXT,                      -- NULL: unassigned (below every topic's threshold)
    confidence         REAL NOT NULL,             -- cosine similarity to the topic's centroid
    origin             TEXT NOT NULL,             -- fit | assigned
    assigned_at        TEXT NOT NULL,
    PRIMARY KEY (classifier_version, paper_id)
);
CREATE INDEX IF NOT EXISTS paper_topics_topic ON paper_topics(classifier_version, topic_id);
CREATE TABLE IF NOT EXISTS topic_mappings (          -- how a refit's topics relate to the previous version's
    from_version        TEXT NOT NULL,
    to_version          TEXT NOT NULL,
    relation            TEXT NOT NULL,            -- same | split | merge | new | retired
    from_topic          TEXT,
    to_topic            TEXT,
    shared_members      INTEGER NOT NULL,
    centroid_similarity REAL
);
CREATE TABLE IF NOT EXISTS topic_observations (      -- append-only weekly counts from the sources (task 25)
    radar_id           TEXT NOT NULL,
    classifier_version TEXT NOT NULL,             -- the topic model whose key terms built the query
    topic_id           TEXT NOT NULL,             -- a topic's lineage ID, or __field__ for the denominator
    source             TEXT NOT NULL,
    period_start       TEXT NOT NULL,             -- ISO week, Monday
    period_end         TEXT NOT NULL,             -- Sunday
    count              INTEGER,                   -- NULL when the request failed
    status             TEXT NOT NULL,             -- ok | error
    query              TEXT,                      -- exactly as sent
    cost               REAL NOT NULL,
    error              TEXT,
    observed_at        TEXT NOT NULL,
    PRIMARY KEY (radar_id, classifier_version, topic_id, source, period_start, observed_at)
);
CREATE INDEX IF NOT EXISTS topic_observations_radar ON topic_observations(radar_id, source, period_start);
CREATE TABLE IF NOT EXISTS citation_edges (          -- append-only: a citation as first observed (task 32)
    citing      TEXT NOT NULL,                  -- OpenAlex work ID
    cited       TEXT NOT NULL,
    source      TEXT NOT NULL,
    observed_at TEXT NOT NULL,                  -- the first time it was seen; never updated
    PRIMARY KEY (citing, cited, source)
);
CREATE INDEX IF NOT EXISTS citation_edges_cited ON citation_edges(cited);
CREATE TABLE IF NOT EXISTS reference_lists (         -- append-only: when a work's whole reference list was read
    work_id     TEXT NOT NULL,
    source      TEXT NOT NULL,
    n_refs      INTEGER NOT NULL,
    observed_at TEXT NOT NULL,
    PRIMARY KEY (work_id, source, observed_at)
);
CREATE TABLE IF NOT EXISTS merge_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    at        TEXT NOT NULL,
    action    TEXT NOT NULL,               -- merge | split
    survivor  TEXT NOT NULL,               -- merge: kept paper;  split: paper the record left
    other     TEXT NOT NULL,               -- merge: absorbed paper; split: new paper
    method    TEXT NOT NULL,               -- auto_fuzzy | manual
    score     REAL,
    detail    TEXT NOT NULL                -- JSON
);
"""


class StoreError(RuntimeError):
    pass


@dataclasses.dataclass(frozen=True)
class Conflict:
    scheme: str
    value: str
    owner_paper_id: str
    claimed_by_paper_id: str
    source: str
    source_id: str
    observed_at: str


@dataclasses.dataclass(frozen=True)
class ReviewItem:
    paper_a: str
    paper_b: str
    kind: str
    score: Optional[float]
    reasons: Tuple[str, ...]
    features: Dict[str, Any]
    status: str
    created_at: str
    decided_at: Optional[str]
    note: Optional[str]
    title_a: Optional[str] = None
    title_b: Optional[str] = None


@dataclasses.dataclass(frozen=True)
class Observation:
    """Result of :meth:`PaperStore.observe`.

    ``status`` is one of:

    - ``new_paper``: no known paper matched; a new one was created.
    - ``new_source``: an existing paper gained a record from this source
      (``match`` says how: ``identifier`` or ``fuzzy``).
    - ``updated``: a known source record now says something different.
    - ``unchanged``: a known source record was re-verified with the same content.
    - ``stale``: the observation is older than the stored one (e.g. a replay);
      only ``first_seen`` may move earlier, and content is not overwritten.

    ``queued`` lists the paper pairs this observation added to the review queue.
    """

    paper: CanonicalPaper
    status: str
    conflicts: Tuple[Conflict, ...] = ()
    match: Optional[str] = None
    queued: Tuple[Tuple[str, str], ...] = ()


def _iso(t: dt.datetime) -> str:
    if t.tzinfo is None:
        raise ValueError("observation times must be timezone-aware")
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse(s: str) -> dt.datetime:
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=dt.timezone.utc)


def _pair(a: str, b: str) -> Tuple[str, str]:
    return (a, b) if a < b else (b, a)


class PaperStore:
    def __init__(self, path: Union[str, Path] = ":memory:") -> None:
        self.path = str(path)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        with self.db:
            row = None
            if self.db.execute("SELECT name FROM sqlite_master WHERE name = 'meta'").fetchone():
                row = self.db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
            version = int(row["value"]) if row else None
            if version is not None and version > STORE_SCHEMA_VERSION:
                raise StoreError(
                    f"{self.path} uses store schema {version}, but this CAROUSEL only knows "
                    f"schema {STORE_SCHEMA_VERSION}; upgrade CAROUSEL"
                )
            if version == 1:
                self._migrate_v1()
            self.db.executescript(_DDL)
            run_cols = {r["name"] for r in self.db.execute("PRAGMA table_info(recommendation_runs)")}
            if "explanation_version" not in run_cols:  # v6 -> v7
                self.db.execute("ALTER TABLE recommendation_runs ADD COLUMN explanation_version TEXT")
            self.db.execute("CREATE INDEX IF NOT EXISTS papers_merged_into ON papers(merged_into)")
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(STORE_SCHEMA_VERSION),))

    def _migrate_v1(self) -> None:
        """v1 -> v2: redirects for merged papers, title-token index, review queue, merge log."""
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(papers)")}
        if "merged_into" not in cols:
            self.db.execute("ALTER TABLE papers ADD COLUMN merged_into TEXT")
        self.db.executescript(_DDL)
        for r in self.db.execute("SELECT paper_id, title FROM papers").fetchall():
            self._index_title(r["paper_id"], r["title"])

    # ---- lifecycle ----

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "PaperStore":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---- observing records ----

    def observe(self, record: SourceRecord, observed_at: Optional[dt.datetime] = None) -> Observation:
        """Record that ``record`` was seen at ``observed_at`` (default: now) and update its paper."""
        now = _iso(observed_at or dt.datetime.now(dt.timezone.utc))
        record = record.model_copy(update={"first_seen": None, "last_verified": None})
        source, source_id = record.key
        content = record.content_sha256()
        match: Optional[str] = None
        queued: List[Tuple[str, str]] = []

        with self.db:
            row = self.db.execute(
                "SELECT * FROM source_records WHERE source = ? AND source_id = ?", (source, source_id)
            ).fetchone()

            conflicts: List[Conflict] = []
            if row is not None:
                paper_id = row["paper_id"]
                first_seen = min(row["first_seen"], now)
                if now < row["last_verified"]:
                    status = "stale"
                    stored = SourceRecord.model_validate_json(row["record"])
                    self._write_record(stored, paper_id, row["content_sha256"], first_seen, row["last_verified"], row["content_changed_at"])
                else:
                    changed = content != row["content_sha256"]
                    status = "updated" if changed else "unchanged"
                    changed_at = now if changed else row["content_changed_at"]
                    self._write_record(record, paper_id, content, first_seen, now, changed_at)
                    if changed:
                        conflicts = self._index_identifiers(record, paper_id, now)
            else:
                owners = self._owners(record)
                doi_clash = None
                if owners and owners[0][0] != "doi" and record.identifiers.doi:
                    owner_dois = self._identifier_values(owners[0][2], "doi")
                    if owner_dois and record.identifiers.doi not in owner_dois:
                        doi_clash = owners[0]
                if owners and doi_clash is None:
                    paper_id = owners[0][2]
                    status, match = "new_source", "identifier"
                else:
                    paper_id = self._new_paper(record, now)
                    status = "new_paper"
                self._write_record(record, paper_id, content, now, now, now)
                conflicts = self._index_identifiers(record, paper_id, now)
                if doi_clash is not None:
                    queued.append(self._enqueue(paper_id, doi_clash[2], "identifier_conflict", None,
                                                (f"doi_disagrees_with_matching_{doi_clash[0]}",),
                                                {"scheme": doi_clash[0], "value": doi_clash[1],
                                                 "doi": record.identifiers.doi}, now))
                elif status == "new_paper":
                    paper_id, fuzzy_queued, merged = self._fuzzy(paper_id, now)
                    queued.extend(fuzzy_queued)
                    if merged:
                        status, match = "new_source", "fuzzy"
            for c in conflicts:
                queued.append(self._enqueue(c.owner_paper_id, c.claimed_by_paper_id, "identifier_conflict", None,
                                            ("record_claims_identifier_of_other_paper",),
                                            {"scheme": c.scheme, "value": c.value, "source": c.source,
                                             "source_id": c.source_id}, now))

            paper = self._rebuild(paper_id)
        return Observation(paper=paper, status=status, conflicts=tuple(conflicts), match=match,
                           queued=tuple(q for q in queued if q))

    def observe_many(self, records: Sequence[SourceRecord], observed_at: Optional[dt.datetime] = None) -> List[Observation]:
        at = observed_at or dt.datetime.now(dt.timezone.utc)
        return [self.observe(r, at) for r in records]

    def _new_paper(self, record: SourceRecord, now: str) -> str:
        paper_id = paper_id_for(record)
        if self.db.execute("SELECT 1 FROM papers WHERE paper_id = ?", (paper_id,)).fetchone():
            paper_id = self._fresh_id(record)
        self.db.execute(
            "INSERT INTO papers (paper_id, first_seen, last_verified, canonical) VALUES (?, ?, ?, '{}')",
            (paper_id, now, now),
        )
        return paper_id

    def _fresh_id(self, record: SourceRecord) -> str:
        n = 1
        while True:
            pid = "cp_" + hashlib.sha256(f"{record.source.value}:{record.source_id}:{n}".encode()).hexdigest()[:16]
            if not self.db.execute("SELECT 1 FROM papers WHERE paper_id = ?", (pid,)).fetchone():
                return pid
            n += 1

    def _fuzzy(self, paper_id: str, now: str) -> Tuple[str, List[Tuple[str, str]], bool]:
        """Compare a new paper against title-similar papers. Returns (paper_id, queued pairs, merged?)."""
        paper = self._rebuild(paper_id)
        decided = self._decided_pairs(paper_id)
        matches = [(c, d) for c, d in best_match(paper, self._candidates(paper_id, paper.title))
                   if _pair(paper_id, c.paper_id) not in decided]
        queued: List[Tuple[str, str]] = []
        if matches and matches[0][1].is_merge:
            target, decision = matches[0]
            self._merge(target.paper_id, paper_id, "auto_fuzzy", decision, now)
            return target.paper_id, queued, True
        for cand, decision in matches:
            queued.append(self._enqueue(paper_id, cand.paper_id, "fuzzy", decision.score, decision.reasons,
                                        decision.features, now))
        return paper_id, queued, False

    def _candidates(self, paper_id: str, title: Optional[str], limit: int = 50) -> List[CanonicalPaper]:
        toks = title_tokens(title)
        if len(toks) < 3:
            return []
        need = max(2, math.ceil(len(toks) * 0.5))
        marks = ",".join("?" * len(toks))
        rows = self.db.execute(
            f"""SELECT t.paper_id, COUNT(*) AS c FROM title_tokens t
                JOIN papers p ON p.paper_id = t.paper_id AND p.merged_into IS NULL
                WHERE t.token IN ({marks}) AND t.paper_id != ?
                GROUP BY t.paper_id HAVING c >= ? ORDER BY c DESC, t.paper_id LIMIT ?""",
            (*toks, paper_id, need, limit),
        ).fetchall()
        return [p for p in (self.get(r["paper_id"]) for r in rows) if p is not None]

    def _owners(self, record: SourceRecord) -> List[Tuple[str, str, str]]:
        """(scheme, value, paper_id) for each of the record's identifiers already in the store, priority order."""
        out = []
        for scheme, value in record.identifiers.items():
            hit = self.db.execute("SELECT paper_id FROM identifiers WHERE scheme = ? AND value = ?", (scheme, value)).fetchone()
            if hit:
                out.append((scheme, value, hit["paper_id"]))
        return out

    def _identifier_values(self, paper_id: str, scheme: str) -> set:
        rows = self.db.execute("SELECT record FROM source_records WHERE paper_id = ?", (paper_id,)).fetchall()
        recs = [SourceRecord.model_validate_json(r["record"]) for r in rows]
        return {v for r in recs for v in [getattr(r.identifiers, scheme)] if v}

    def _index_identifiers(self, record: SourceRecord, paper_id: str, now: str) -> List[Conflict]:
        conflicts = []
        for scheme, value in record.identifiers.items():
            self.db.execute("INSERT OR IGNORE INTO identifiers VALUES (?, ?, ?)", (scheme, value, paper_id))
            owner = self.db.execute(
                "SELECT paper_id FROM identifiers WHERE scheme = ? AND value = ?", (scheme, value)
            ).fetchone()["paper_id"]
            if owner != paper_id:
                c = Conflict(scheme, value, owner, paper_id, record.source.value, record.source_id, now)
                self.db.execute(
                    "INSERT OR IGNORE INTO identifier_conflicts VALUES (?, ?, ?, ?, ?, ?, ?)", dataclasses.astuple(c)
                )
                conflicts.append(c)
        return conflicts

    def _write_record(
        self, record: SourceRecord, paper_id: str, content: str, first_seen: str, last_verified: str, changed_at: str
    ) -> None:
        stored = record.model_copy(update={"first_seen": _parse(first_seen), "last_verified": _parse(last_verified)})
        self.db.execute(
            "INSERT OR REPLACE INTO source_records VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (record.source.value, record.source_id, paper_id, content, first_seen, last_verified, changed_at,
             stored.model_dump_json(exclude_none=True)),
        )

    def _records(self, paper_id: str) -> List[SourceRecord]:
        rows = self.db.execute(
            "SELECT record FROM source_records WHERE paper_id = ? ORDER BY source, source_id", (paper_id,)
        ).fetchall()
        return [SourceRecord.model_validate_json(r["record"]) for r in rows]

    def _index_title(self, paper_id: str, title: Optional[str]) -> None:
        self.db.execute("DELETE FROM title_tokens WHERE paper_id = ?", (paper_id,))
        self.db.executemany("INSERT OR IGNORE INTO title_tokens VALUES (?, ?)", [(t, paper_id) for t in title_tokens(title)])

    def _rebuild(self, paper_id: str) -> CanonicalPaper:
        paper = CanonicalPaper.from_records(paper_id, self._records(paper_id))
        self.db.execute(
            "UPDATE papers SET first_seen = ?, last_verified = ?, title = ?, canonical = ? WHERE paper_id = ?",
            (_iso(paper.first_seen), _iso(paper.last_verified), paper.title,
             paper.model_dump_json(exclude={"sources"}, exclude_none=True), paper_id),
        )
        self._index_title(paper_id, paper.title)
        return paper

    # ---- review queue ----

    def _enqueue(self, a: str, b: str, kind: str, score: Optional[float], reasons: Sequence[str],
                 features: Dict[str, Any], now: str) -> Tuple[str, str]:
        """Add a pending pair unless the pair was already queued or decided. Returns the pair."""
        pa, pb = _pair(a, b)
        self.db.execute(
            "INSERT OR IGNORE INTO review_queue VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, NULL, NULL)",
            (pa, pb, kind, score, json.dumps(list(reasons)), json.dumps(features, sort_keys=True), now),
        )
        return pa, pb

    def _decided_pairs(self, paper_id: str) -> set:
        rows = self.db.execute(
            "SELECT paper_a, paper_b FROM review_queue WHERE status != 'pending' AND (paper_a = ? OR paper_b = ?)",
            (paper_id, paper_id),
        ).fetchall()
        return {(r["paper_a"], r["paper_b"]) for r in rows}

    def review_queue(self, status: Optional[str] = "pending") -> List[ReviewItem]:
        sql = """SELECT q.*, pa.title AS title_a, pb.title AS title_b FROM review_queue q
                 LEFT JOIN papers pa ON pa.paper_id = q.paper_a LEFT JOIN papers pb ON pb.paper_id = q.paper_b"""
        args: Tuple[Any, ...] = ()
        if status is not None:
            sql += " WHERE q.status = ?"
            args = (status,)
        sql += " ORDER BY q.created_at, q.score DESC, q.paper_a, q.paper_b"
        return [
            ReviewItem(r["paper_a"], r["paper_b"], r["kind"], r["score"], tuple(json.loads(r["reasons"])),
                       json.loads(r["features"]), r["status"], r["created_at"], r["decided_at"], r["note"],
                       r["title_a"], r["title_b"])
            for r in self.db.execute(sql, args).fetchall()
        ]

    def _decide(self, a: str, b: str, status: str, note: Optional[str], now: str, kind: str = "manual") -> None:
        pa, pb = _pair(a, b)
        self.db.execute(
            "INSERT OR IGNORE INTO review_queue VALUES (?, ?, ?, NULL, '[]', '{}', 'pending', ?, NULL, NULL)",
            (pa, pb, kind, now),
        )
        self.db.execute(
            "UPDATE review_queue SET status = ?, decided_at = ?, note = COALESCE(?, note) WHERE paper_a = ? AND paper_b = ?",
            (status, now, note, pa, pb),
        )

    def mark_distinct(self, a: str, b: str, note: Optional[str] = None, at: Optional[dt.datetime] = None) -> None:
        """Reviewer decision: different works. The pair is never merged automatically or re-queued."""
        a, b = self.resolve(a), self.resolve(b)
        if a == b:
            raise StoreError(f"{a} and {b} are the same paper; use split() to separate a source record")
        with self.db:
            self._decide(a, b, "distinct", note, _iso(at or dt.datetime.now(dt.timezone.utc)))

    # ---- version links (preprint <-> journal article) ----

    def _aliases(self, paper_id: str) -> List[str]:
        """The paper and every paper merged into it (merge redirects are kept flat)."""
        rows = self.db.execute("SELECT paper_id FROM papers WHERE merged_into = ?", (paper_id,)).fetchall()
        return [paper_id] + [r["paper_id"] for r in rows]

    def _link_rows(self, paper_id: str) -> List[sqlite3.Row]:
        ids = self._aliases(paper_id)
        marks = ",".join("?" * len(ids))
        return self.db.execute(
            f"SELECT * FROM paper_links WHERE preprint_id IN ({marks}) OR published_id IN ({marks})", (*ids, *ids)
        ).fetchall()

    def _link(self, preprint: str, published: str, evidence: Dict[str, Any], now: str, manual: bool,
              note: Optional[str] = None) -> str:
        """Record a version link. Returns linked | confirmed | same_paper | distinct (a reviewer said no)."""
        pre, pub = self.resolve(preprint), self.resolve(published)
        if pre == pub:
            if manual:
                raise StoreError(f"{preprint} and {published} are the same paper; split it first")
            return "same_paper"
        pa, pb = _pair(pre, pub)
        decided = self.db.execute("SELECT status FROM review_queue WHERE paper_a = ? AND paper_b = ?", (pa, pb)).fetchone()
        if not manual and decided is not None and decided["status"] == "distinct":
            return "distinct"
        existing = [r for r in self._link_rows(pre)
                    if {self.resolve(r["preprint_id"]), self.resolve(r["published_id"])} == {pre, pub}]
        if existing and not any(self.resolve(r["preprint_id"]) == pre for r in existing):
            if not manual:
                return "distinct"  # the stored link says the roles are the other way round; leave it to a reviewer
            self.db.executemany("DELETE FROM paper_links WHERE preprint_id = ? AND published_id = ?",
                                [(r["preprint_id"], r["published_id"]) for r in existing])
            existing = []
        if existing:
            row = existing[0]
            old = json.loads(row["evidence"])
            if evidence in old:
                return "confirmed"
            self.db.execute("UPDATE paper_links SET evidence = ?, updated_at = ? WHERE preprint_id = ? AND published_id = ?",
                            (json.dumps(old + [evidence], sort_keys=True), now, row["preprint_id"], row["published_id"]))
            status = "confirmed"
        else:
            self.db.execute("INSERT INTO paper_links VALUES (?, ?, ?, ?, ?)",
                            (pre, pub, json.dumps([evidence], sort_keys=True), now, now))
            status = "linked"
        self._decide(pre, pub, "linked", note, now, kind="manual" if manual else "version_link")
        return status

    def link_asserted(self, preprint: str, published: str, evidence: Dict[str, Any], at: dt.datetime) -> str:
        """A source says ``preprint`` was published as ``published``. Never overrides a reviewer's "distinct".

        Returns ``linked`` (new), ``confirmed`` (already linked; the evidence is added), ``same_paper``, or
        ``distinct`` (a reviewer separated the pair, or the stored link has the roles the other way round).
        """
        with self.db:
            return self._link(preprint, published, evidence, _iso(at), manual=False)

    def link_versions(self, preprint: str, published: str, note: Optional[str] = None,
                      at: Optional[dt.datetime] = None) -> str:
        """Reviewer decision: ``preprint`` is a preprint of ``published``. The papers stay separate."""
        evidence = {"method": "manual", **({"note": note} if note else {})}
        with self.db:
            return self._link(preprint, published, evidence, _iso(at or dt.datetime.now(dt.timezone.utc)),
                              manual=True, note=note)

    def unlink_versions(self, a: str, b: str, note: Optional[str] = None, at: Optional[dt.datetime] = None) -> int:
        """Reviewer decision: not versions of one work. Removes the link; sources can't relink the pair."""
        a, b = self.resolve(a), self.resolve(b)
        if a == b:
            raise StoreError(f"{a} and {b} are the same paper")
        with self.db:
            rows = [r for r in self._link_rows(a) if {self.resolve(r["preprint_id"]), self.resolve(r["published_id"])} == {a, b}]
            self.db.executemany("DELETE FROM paper_links WHERE preprint_id = ? AND published_id = ?",
                                [(r["preprint_id"], r["published_id"]) for r in rows])
            self._decide(a, b, "distinct", note, _iso(at or dt.datetime.now(dt.timezone.utc)))
            return len(rows)

    def version_links(self, paper_id: str) -> List[Dict[str, Any]]:
        """The paper's other versions: ``{paper_id, role, evidence, linked_at}``, role being the *other* paper's
        (``preprint`` or ``published``). Each linked paper keeps its own record; nothing is merged."""
        me = self.resolve(paper_id)
        out: Dict[str, Dict[str, Any]] = {}
        for r in self._link_rows(me):
            pre, pub = self.resolve(r["preprint_id"]), self.resolve(r["published_id"])
            if pre == pub:  # merged since (a reviewer decided they are one work)
                continue
            other, role = (pub, "published") if pre == me else (pre, "preprint")
            entry = out.setdefault(other, {"paper_id": other, "role": role, "evidence": [], "linked_at": r["created_at"]})
            entry["evidence"].extend(e for e in json.loads(r["evidence"]) if e not in entry["evidence"])
            entry["linked_at"] = min(entry["linked_at"], r["created_at"])
        return sorted(out.values(), key=lambda x: (x["role"], x["linked_at"], x["paper_id"]))

    def all_version_links(self) -> List[Tuple[str, str, List[Dict[str, Any]], str, str]]:
        """Every link as (preprint, published, evidence, created_at, updated_at), resolved through merges."""
        out = []
        for r in self.db.execute("SELECT * FROM paper_links ORDER BY created_at, preprint_id, published_id"):
            pre, pub = self.resolve(r["preprint_id"]), self.resolve(r["published_id"])
            if pre != pub:
                out.append((pre, pub, json.loads(r["evidence"]), r["created_at"], r["updated_at"]))
        return out

    def mark_link_checked(self, scheme: str, value: str, outcome: str, at: dt.datetime) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO link_checks VALUES (?, ?, ?, ?)", (scheme, value, outcome, _iso(at)))

    def link_checked_at(self, scheme: str, value: str) -> Optional[dt.datetime]:
        row = self.db.execute("SELECT checked_at FROM link_checks WHERE scheme = ? AND value = ?", (scheme, value)).fetchone()
        return _parse(row["checked_at"]) if row else None

    # ---- merge / split ----

    def merge_papers(self, keep: str, other: str, note: Optional[str] = None,
                     at: Optional[dt.datetime] = None) -> CanonicalPaper:
        """Reviewer decision: same work. ``other``'s source records move to ``keep``; ``other`` becomes a redirect."""
        keep, other = self.resolve(keep), self.resolve(other)
        now = _iso(at or dt.datetime.now(dt.timezone.utc))
        with self.db:
            self._merge(keep, other, "manual", None, now, note)
            return self._rebuild(keep)

    def _merge(self, keep: str, other: str, method: str, decision: Optional[MatchDecision], now: str,
               note: Optional[str] = None) -> None:
        if keep == other:
            raise StoreError(f"cannot merge {keep} into itself")
        for pid in (keep, other):
            row = self.db.execute("SELECT merged_into FROM papers WHERE paper_id = ?", (pid,)).fetchone()
            if row is None:
                raise StoreError(f"unknown paper {pid}")
            if row["merged_into"]:
                raise StoreError(f"{pid} was already merged into {row['merged_into']}")
        self.db.execute("UPDATE source_records SET paper_id = ? WHERE paper_id = ?", (keep, other))
        self.db.execute("UPDATE identifiers SET paper_id = ? WHERE paper_id = ?", (keep, other))
        self.db.execute("DELETE FROM title_tokens WHERE paper_id = ?", (other,))
        self.db.execute("DELETE FROM embeddings WHERE paper_id = ?", (other,))
        self.db.execute("UPDATE papers SET merged_into = ? WHERE paper_id = ? OR merged_into = ?", (keep, other, other))
        self._decide(keep, other, "merged", note, now, kind="fuzzy" if decision else "manual")
        self.db.execute(
            """UPDATE review_queue SET status = 'superseded', decided_at = ?
               WHERE status = 'pending' AND (paper_a = ? OR paper_b = ?)""",
            (now, other, other),
        )
        detail = {"reasons": list(decision.reasons), "features": decision.features} if decision else {}
        if note:
            detail["note"] = note
        self.db.execute(
            "INSERT INTO merge_log (at, action, survivor, other, method, score, detail) VALUES (?, 'merge', ?, ?, ?, ?, ?)",
            (now, keep, other, method, decision.score if decision else None, json.dumps(detail, sort_keys=True)),
        )
        self._rebuild(keep)

    def split(self, source: str, source_id: str, note: Optional[str] = None,
              at: Optional[dt.datetime] = None) -> Tuple[CanonicalPaper, CanonicalPaper]:
        """Undo a wrong merge: move one source record out to a paper of its own, and mark the pair distinct.

        Returns ``(paper_it_left, new_paper)``.
        """
        now = _iso(at or dt.datetime.now(dt.timezone.utc))
        with self.db:
            row = self.db.execute(
                "SELECT paper_id, record FROM source_records WHERE source = ? AND source_id = ?", (source, source_id)
            ).fetchone()
            if row is None:
                raise StoreError(f"unknown source record {source}:{source_id}")
            old = row["paper_id"]
            others = [r for r in self._records(old) if r.key != (source, source_id)]
            if not others:
                raise StoreError(f"{source}:{source_id} is the only record of {old}; nothing to split")
            record = SourceRecord.model_validate_json(row["record"])

            new_id = paper_id_for(record)
            existing = self.db.execute("SELECT merged_into FROM papers WHERE paper_id = ?", (new_id,)).fetchone()
            if existing is not None and existing["merged_into"]:
                self.db.execute("UPDATE papers SET merged_into = NULL WHERE paper_id = ?", (new_id,))
            elif existing is not None:
                new_id = self._fresh_id(record)
                existing = None
            if existing is None:
                self.db.execute(
                    "INSERT INTO papers (paper_id, first_seen, last_verified, canonical) VALUES (?, ?, ?, '{}')",
                    (new_id, now, now),
                )
            self.db.execute("UPDATE source_records SET paper_id = ? WHERE source = ? AND source_id = ?",
                            (new_id, source, source_id))
            kept = {(s, v) for r in others for s, v in r.identifiers.items()}
            for scheme, value in record.identifiers.items():
                if (scheme, value) not in kept:
                    self.db.execute("UPDATE identifiers SET paper_id = ? WHERE scheme = ? AND value = ? AND paper_id = ?",
                                    (new_id, scheme, value, old))
            self._decide(old, new_id, "distinct", note, now)
            self.db.execute(
                "INSERT INTO merge_log (at, action, survivor, other, method, score, detail) VALUES (?, 'split', ?, ?, 'manual', NULL, ?)",
                (now, old, new_id, json.dumps({"source": source, "source_id": source_id, "note": note}, sort_keys=True)),
            )
            return self._rebuild(old), self._rebuild(new_id)

    # ---- embeddings ----

    def get_embeddings(self, paper_ids: Sequence[str], model_version: str) -> Dict[str, Tuple[str, List[float]]]:
        """{paper_id: (text_sha256, vector)} for the papers that have one under ``model_version``."""
        from carousel.search.embeddings import unpack

        out: Dict[str, Tuple[str, List[float]]] = {}
        ids = list(paper_ids)
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            rows = self.db.execute(
                f"SELECT paper_id, text_sha256, vector FROM embeddings WHERE model_version = ? "
                f"AND paper_id IN ({','.join('?' * len(chunk))})",
                (model_version, *chunk),
            ).fetchall()
            out.update({r["paper_id"]: (r["text_sha256"], unpack(r["vector"])) for r in rows})
        return out

    def put_embeddings(self, rows: Sequence[Tuple[str, str, Sequence[float]]], model_version: str,
                       at: Optional[dt.datetime] = None) -> None:
        """Store ``(paper_id, text_sha256, vector)`` rows, replacing any older vector for the same model."""
        from carousel.search.embeddings import pack

        now = _iso(at or dt.datetime.now(dt.timezone.utc))
        with self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO embeddings VALUES (?, ?, ?, ?, ?, ?)",
                [(pid, model_version, h, len(v), pack(v), now) for pid, h, v in rows],
            )

    # ---- runs ----

    def save_run(self, run: Dict[str, Any], items: Sequence[Dict[str, Any]],
                 observations: Sequence[Tuple[str, str, str, str]]) -> None:
        """Persist one scan: run metadata, ranked items, and the (source, source_id, paper_id, status) it observed."""
        j = lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False)  # noqa: E731
        with self.db:
            self.db.execute(
                """INSERT INTO recommendation_runs (run_id, radar_id, radar_name, config_hash, as_of, started_at,
                   finished_at, status, ranking_version, candidates_version, model_version, mode, n_observed,
                   n_candidates, n_items, coverage, ranking, notes, explanation_version)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (run["run_id"], run["radar_id"], run["radar_name"], run["config_hash"], run["as_of"],
                 run["started_at"], run["finished_at"], run["status"], run["ranking_version"],
                 run["candidates_version"], run.get("model_version"), run["mode"], run["n_observed"],
                 run["n_candidates"], len(items), j(run["coverage"]), j(run["ranking"]), j(run.get("notes", [])),
                 run.get("explanation_version")),
            )
            self.db.executemany(
                "INSERT INTO recommendation_items VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(run["run_id"], it["rank"], it["paper_id"], it["score"], it["mmr"], j(it["components"]),
                  j(it["details"]), j(it["flags"])) for it in items],
            )
            self.db.executemany("INSERT OR IGNORE INTO run_observations VALUES (?, ?, ?, ?, ?)",
                                [(run["run_id"], *o) for o in observations])

    def _run_row(self, r: sqlite3.Row) -> Dict[str, Any]:
        d = dict(r)
        for k in ("coverage", "ranking", "notes"):
            d[k] = json.loads(d[k])
        return d

    def list_runs(self, radar_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Runs, oldest first, without items."""
        sql, args = "SELECT * FROM recommendation_runs", ()
        if radar_id:
            sql, args = sql + " WHERE radar_id = ?", (radar_id,)
        return [self._run_row(r) for r in self.db.execute(sql + " ORDER BY started_at, run_id", args)]

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        row = self.db.execute("SELECT * FROM recommendation_runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        run = self._run_row(row)
        run["items"] = [
            {**dict(r), "components": json.loads(r["components"]), "details": json.loads(r["details"]),
             "flags": json.loads(r["flags"])}
            for r in self.db.execute("SELECT * FROM recommendation_items WHERE run_id = ? ORDER BY rank", (run_id,))
        ]
        for it in run["items"]:
            it.pop("run_id", None)
        run["observations"] = [tuple(r) for r in self.db.execute(
            "SELECT source, source_id, paper_id, status FROM run_observations WHERE run_id = ? ORDER BY source, source_id",
            (run_id,))]
        return run

    def previous_run_id(self, radar_id: str, before: str) -> Optional[str]:
        """The latest run of ``radar_id`` that started before ``before`` (ISO timestamp)."""
        row = self.db.execute(
            "SELECT run_id FROM recommendation_runs WHERE radar_id = ? AND started_at < ? ORDER BY started_at DESC, run_id DESC LIMIT 1",
            (radar_id, before),
        ).fetchone()
        return row["run_id"] if row else None

    # ---- feedback ----

    def sync_feedback(self, radar_id: str, state: Dict[Tuple[str, str], str],
                      at: Optional[dt.datetime] = None) -> Tuple[int, int]:
        """Make the stored feedback for ``radar_id`` equal ``state`` ({(paper_id, action): ref}); log the changes.

        Returns (added, removed).
        """
        now = _iso(at or dt.datetime.now(dt.timezone.utc))
        with self.db:
            current = {(r["paper_id"], r["action"]): r["ref"] for r in
                       self.db.execute("SELECT * FROM feedback_state WHERE radar_id = ?", (radar_id,))}
            added = [k for k in state if k not in current]
            removed = [k for k in current if k not in state]
            for pid, action in added:
                self.db.execute("INSERT INTO feedback_state VALUES (?, ?, ?, ?, ?)", (radar_id, pid, action, state[(pid, action)], now))
                self.db.execute("INSERT INTO feedback_events (radar_id, paper_id, action, change, ref, at) VALUES (?, ?, ?, 'added', ?, ?)",
                                (radar_id, pid, action, state[(pid, action)], now))
            for pid, action in removed:
                self.db.execute("DELETE FROM feedback_state WHERE radar_id = ? AND paper_id = ? AND action = ?", (radar_id, pid, action))
                self.db.execute("INSERT INTO feedback_events (radar_id, paper_id, action, change, ref, at) VALUES (?, ?, ?, 'removed', ?, ?)",
                                (radar_id, pid, action, current[(pid, action)], now))
        return len(added), len(removed)

    def saved_papers(self, radar_id: Optional[str] = None) -> List[str]:
        """Papers saved in a radar (or any radar) as of its last scan, by current ID, most recently saved first."""
        rows = self.db.execute("SELECT paper_id FROM feedback_state WHERE action = 'save' AND (? IS NULL OR radar_id = ?) "
                               "ORDER BY since DESC, paper_id", (radar_id, radar_id))
        return list(dict.fromkeys(self.resolve(r["paper_id"]) for r in rows))

    def feedback_events(self, radar_id: str) -> List[Dict[str, Any]]:
        return [dict(r) for r in self.db.execute("SELECT * FROM feedback_events WHERE radar_id = ? ORDER BY id", (radar_id,))]

    def merge_log(self) -> List[Dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM merge_log ORDER BY id").fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]

    # ---- Research Delta: watched-paper snapshots and events ----

    def save_paper_states(self, run_id: str, states: Dict[str, Dict[str, Any]]) -> None:
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO run_paper_states VALUES (?, ?, ?)",
                                [(run_id, pid, json.dumps(st, sort_keys=True, ensure_ascii=False))
                                 for pid, st in sorted(states.items())])

    def paper_states(self, run_id: str) -> Dict[str, Dict[str, Any]]:
        """The run's snapshot, keyed by the paper ID as it is now (following merges)."""
        rows = self.db.execute("SELECT paper_id, state FROM run_paper_states WHERE run_id = ? ORDER BY paper_id", (run_id,))
        return {self.resolve(r["paper_id"]): json.loads(r["state"]) for r in rows}

    def save_events(self, events: Sequence[Dict[str, Any]]) -> None:
        with self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO research_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(e["event_id"], e["radar_id"], e["run_id"], e["type"], e.get("kind"), e["paper_id"], e["date"],
                  e.get("title"), json.dumps(e["evidence"], sort_keys=True, ensure_ascii=False), e["events_version"])
                 for e in events])

    def events(self, radar_id: Optional[str] = None, run_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Stored events, newest first (by date, then type, kind, and paper)."""
        sql, args = "SELECT * FROM research_events WHERE 1 = 1", []
        if radar_id:
            sql, args = sql + " AND radar_id = ?", args + [radar_id]
        if run_id:
            sql, args = sql + " AND run_id = ?", args + [run_id]
        rows = self.db.execute(sql + " ORDER BY date DESC, type, kind, paper_id, event_id", args)
        return [{**dict(r), "evidence": json.loads(r["evidence"])} for r in rows]

    # ---- grounded extraction (cache) and consent to external models ----

    def save_extraction(self, extraction: "Extraction", requested_model: Optional[str] = None) -> None:
        e = extraction
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO paper_extractions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (self.resolve(e.paper_id), e.provider, requested_model or e.model_version, e.model_version,
                 e.schema_version, e.input_sha256, int(e.private), e.model_dump_json(), e.created_at or _iso(
                     dt.datetime.now(dt.timezone.utc))))

    def get_extraction(self, paper_id: str, provider: str, model: str, schema_version: str,
                       input_sha256: str) -> Optional["Extraction"]:
        from carousel.summarization.schema import Extraction

        ids = self._aliases(self.resolve(paper_id))
        marks = ",".join("?" * len(ids))
        row = self.db.execute(
            f"""SELECT extraction FROM paper_extractions WHERE paper_id IN ({marks}) AND provider = ?
                AND (requested_model = ? OR model_version = ?) AND schema_version = ? AND input_sha256 = ?
                ORDER BY created_at DESC LIMIT 1""",
            (*ids, provider, model, model, schema_version, input_sha256)).fetchone()
        return Extraction.model_validate_json(row["extraction"]) if row else None

    def extractions(self, paper_id: Optional[str] = None, include_private: bool = True) -> List["Extraction"]:
        """Stored extractions (all, or one paper's), newest first."""
        from carousel.summarization.schema import Extraction

        sql, args = "SELECT * FROM paper_extractions", []
        if paper_id is not None:
            ids = self._aliases(self.resolve(paper_id))
            sql += f" WHERE paper_id IN ({','.join('?' * len(ids))})"
            args = list(ids)
        rows = self.db.execute(sql + " ORDER BY created_at DESC, provider", args).fetchall()
        out = [Extraction.model_validate_json(r["extraction"]) for r in rows if include_private or not r["private"]]
        return [e.model_copy(update={"paper_id": self.resolve(e.paper_id)}) for e in out]

    def grant_consent(self, provider: str, text_classes: Sequence[str], note: Optional[str] = None,
                      at: Optional[dt.datetime] = None) -> None:
        bad = [c for c in text_classes if c not in ("public", "private")]
        if bad:
            raise StoreError(f"unknown text class {', '.join(bad)} (expected public or private)")
        with self.db:
            for c in text_classes:
                self.db.execute("INSERT OR REPLACE INTO model_consents VALUES (?, ?, ?, ?, NULL)",
                                (provider, c, _iso(at or dt.datetime.now(dt.timezone.utc)), note))

    def revoke_consent(self, provider: str, text_classes: Sequence[str] = ("public", "private"),
                       at: Optional[dt.datetime] = None) -> int:
        with self.db:
            cur = self.db.executemany(
                "UPDATE model_consents SET revoked_at = ? WHERE provider = ? AND text_class = ? AND revoked_at IS NULL",
                [(_iso(at or dt.datetime.now(dt.timezone.utc)), provider, c) for c in text_classes])
            return cur.rowcount

    def has_consent(self, provider: str, text_class: str) -> bool:
        return self.db.execute("SELECT 1 FROM model_consents WHERE provider = ? AND text_class = ? AND revoked_at IS NULL",
                               (provider, text_class)).fetchone() is not None

    def consents(self) -> List[Dict[str, Any]]:
        return [dict(r) for r in self.db.execute("SELECT * FROM model_consents ORDER BY provider, text_class")]

    # ---- topics (versioned classifiers per radar) ----

    def radar_paper_ids(self, radar_id: str) -> List[str]:
        """Papers this radar's runs observed or recommended, most recently observed first (resolved)."""
        rows = self.db.execute(
            """SELECT o.paper_id AS paper_id, MAX(r.started_at) AS last FROM run_observations o
               JOIN recommendation_runs r ON r.run_id = o.run_id WHERE r.radar_id = ? GROUP BY o.paper_id
               UNION ALL
               SELECT i.paper_id AS paper_id, MAX(r.started_at) AS last FROM recommendation_items i
               JOIN recommendation_runs r ON r.run_id = i.run_id WHERE r.radar_id = ? GROUP BY i.paper_id""",
            (radar_id, radar_id)).fetchall()
        last: Dict[str, str] = {}
        for r in rows:
            pid = self.resolve(r["paper_id"])
            last[pid] = max(last.get(pid, ""), r["last"])
        return sorted(last, key=lambda p: (last[p], p), reverse=True)

    def save_topic_model(self, model: "TopicModel", at: Optional[dt.datetime] = None) -> None:
        """Store a fitted model as the radar's active one (earlier versions are kept, inactive)."""
        from carousel.search.embeddings import pack

        now = _iso(at or dt.datetime.now(dt.timezone.utc))
        with self.db:
            self.db.execute("UPDATE topic_models SET active = 0 WHERE radar_id = ?", (model.radar_id,))
            self.db.execute("INSERT OR REPLACE INTO topic_models VALUES (?, ?, ?, ?, ?, ?, 1)",
                            (model.classifier_version, model.radar_id, model.embedder,
                             json.dumps(model.params, sort_keys=True), model.fitted_at, model.previous_version))
            self.db.executemany("INSERT OR REPLACE INTO topics VALUES (?, ?, ?, ?, ?, ?, ?)",
                                [(model.classifier_version, t.topic_id, t.label, json.dumps(t.key_terms),
                                  pack(t.centroid), t.size, t.threshold) for t in model.topics])
            self.db.executemany("INSERT OR REPLACE INTO paper_topics VALUES (?, ?, ?, ?, 'fit', ?)",
                                [(model.classifier_version, pid, tid, model.confidence.get(pid, 0.0), now)
                                 for pid, tid in sorted(model.members.items())])
            self.db.executemany(
                "INSERT INTO topic_mappings VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(model.previous_version, model.classifier_version, m["relation"], m["from_topic"], m["to_topic"],
                  m["shared_members"], m["centroid_similarity"]) for m in model.mapping])

    def topic_model(self, classifier_version: str) -> Optional["TopicModel"]:
        from carousel.intelligence.topics import Topic, TopicModel
        from carousel.search.embeddings import unpack

        row = self.db.execute("SELECT * FROM topic_models WHERE classifier_version = ?", (classifier_version,)).fetchone()
        if row is None:
            return None
        topics = [Topic(topic_id=r["topic_id"], label=r["label"], key_terms=json.loads(r["key_terms"]),
                        centroid=unpack(r["centroid"]), size=r["size"], threshold=r["threshold"])
                  for r in self.db.execute("SELECT * FROM topics WHERE classifier_version = ? ORDER BY size DESC, topic_id",
                                           (classifier_version,))]
        fit_rows = self.db.execute("SELECT paper_id, topic_id, confidence FROM paper_topics WHERE classifier_version = ? "
                                   "AND origin = 'fit'", (classifier_version,)).fetchall()
        mapping = [dict(r) for r in self.db.execute(
            "SELECT relation, from_topic, to_topic, shared_members, centroid_similarity FROM topic_mappings "
            "WHERE to_version = ? ORDER BY relation, from_topic, to_topic", (classifier_version,))]
        return TopicModel(classifier_version=row["classifier_version"], radar_id=row["radar_id"], embedder=row["embedder"],
                          params=json.loads(row["params"]), topics=topics,
                          members={r["paper_id"]: r["topic_id"] for r in fit_rows},
                          confidence={r["paper_id"]: r["confidence"] for r in fit_rows},
                          fitted_at=row["fitted_at"], previous_version=row["previous_version"], mapping=mapping)

    def active_topic_model(self, radar_id: str) -> Optional["TopicModel"]:
        row = self.db.execute("SELECT classifier_version FROM topic_models WHERE radar_id = ? AND active = 1",
                              (radar_id,)).fetchone()
        return self.topic_model(row["classifier_version"]) if row else None

    def topic_models(self, radar_id: Optional[str] = None) -> List[Dict[str, Any]]:
        sql, args = "SELECT * FROM topic_models", ()
        if radar_id:
            sql, args = sql + " WHERE radar_id = ?", (radar_id,)
        return [{**dict(r), "params": json.loads(r["params"])} for r in self.db.execute(sql + " ORDER BY fitted_at", args)]

    def assign_topics(self, classifier_version: str, rows: Sequence[Tuple[str, Optional[str], float]],
                      at: Optional[dt.datetime] = None) -> int:
        """Record assignments [(paper_id, topic_id or None, similarity)]; a paper already placed keeps its place."""
        now = _iso(at or dt.datetime.now(dt.timezone.utc))
        with self.db:
            cur = self.db.executemany("INSERT OR IGNORE INTO paper_topics VALUES (?, ?, ?, ?, 'assigned', ?)",
                                      [(classifier_version, self.resolve(p), t, c, now) for p, t, c in rows])
            return cur.rowcount

    def paper_topics(self, classifier_version: str) -> Dict[str, Dict[str, Any]]:
        """{paper_id: {topic_id, confidence, origin, assigned_at}} under one model (paper IDs resolved)."""
        return {self.resolve(r["paper_id"]): {"topic_id": r["topic_id"], "confidence": r["confidence"],
                                              "origin": r["origin"], "assigned_at": r["assigned_at"]}
                for r in self.db.execute("SELECT * FROM paper_topics WHERE classifier_version = ? ORDER BY paper_id",
                                         (classifier_version,))}

    # ---- topic observations (append-only) ----

    def save_topic_observations(self, radar_id: str, classifier_version: str, week: Tuple[dt.date, dt.date],
                                rows: Sequence[Dict[str, Any]], observed_at: str) -> None:
        """Append one week's counts; an observation is never updated (re-observing adds rows)."""
        with self.db:
            self.db.executemany(
                "INSERT INTO topic_observations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(radar_id, classifier_version, r["topic_id"], r["source"], week[0].isoformat(), week[1].isoformat(),
                  r["count"], r["status"], r["query"], r["cost"], r["error"], observed_at) for r in rows])

    def topic_observations(self, radar_id: str, classifier_version: Optional[str] = None,
                           source: Optional[str] = None) -> List[Dict[str, Any]]:
        sql, args = "SELECT * FROM topic_observations WHERE radar_id = ?", [radar_id]
        if classifier_version:
            sql, args = sql + " AND classifier_version = ?", args + [classifier_version]
        if source:
            sql, args = sql + " AND source = ?", args + [source]
        return [dict(r) for r in self.db.execute(sql + " ORDER BY period_start, source, topic_id, observed_at", args)]

    # ---- citation graph (append-only) ----

    def save_citations(self, references: Mapping[str, Sequence[str]], observed_at: str, source: str = "openalex",
                       edges: Sequence[Tuple[str, str]] = ()) -> int:
        """Record whole reference lists (``{work: [cited works]}``) and any single ``edges``; an edge keeps the time it
        was first observed. Returns how many edges were new."""
        rows = [(w, c) for w, cited in references.items() for c in cited] + list(edges)
        with self.db:
            before = self.db.total_changes
            self.db.executemany("INSERT OR IGNORE INTO citation_edges VALUES (?, ?, ?, ?)",
                                [(a, b, source, observed_at) for a, b in rows])
            new = self.db.total_changes - before
            self.db.executemany("INSERT OR IGNORE INTO reference_lists VALUES (?, ?, ?, ?)",
                                [(w, source, len(cited), observed_at) for w, cited in references.items()])
        return new

    def edges_as_of(self, at: str, works: Optional[Iterable[str]] = None) -> List[Dict[str, str]]:
        """Citation edges observed at or before ``at`` (ISO time), optionally only those touching ``works``."""
        rows = [dict(r) for r in self.db.execute(
            "SELECT * FROM citation_edges WHERE observed_at <= ? ORDER BY citing, cited, source", (at,))]
        if works is not None:
            w = set(works)
            rows = [r for r in rows if r["citing"] in w or r["cited"] in w]
        return rows

    def reference_lists_as_of(self, at: str) -> Dict[str, str]:
        """{work: first time its reference list was read}, for reads at or before ``at``."""
        return {r["work_id"]: r["first"] for r in self.db.execute(
            "SELECT work_id, MIN(observed_at) AS first FROM reference_lists WHERE observed_at <= ? GROUP BY work_id", (at,))}

    # ---- reads ----

    def resolve(self, paper_id: str) -> str:
        """Follow merge redirects to the paper that now holds this paper's records."""
        seen = set()
        while True:
            row = self.db.execute("SELECT merged_into FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
            if row is None:
                raise StoreError(f"unknown paper {paper_id}")
            if not row["merged_into"] or paper_id in seen:
                return paper_id
            seen.add(paper_id)
            paper_id = row["merged_into"]

    def get(self, paper_id: str) -> Optional[CanonicalPaper]:
        """The paper, following merge redirects (so an old ID still finds its paper)."""
        try:
            paper_id = self.resolve(paper_id)
        except StoreError:
            return None
        records = self._records(paper_id)
        return CanonicalPaper.from_records(paper_id, records) if records else None

    def find(self, scheme: str, value: str) -> Optional[CanonicalPaper]:
        """Look a paper up by any identifier, in any accepted spelling."""
        row = self.db.execute(
            "SELECT paper_id FROM identifiers WHERE scheme = ? AND value = ?", (scheme, normalize(scheme, value))
        ).fetchone()
        return self.get(row["paper_id"]) if row else None

    def find_source(self, source: str, source_id: str) -> Optional[CanonicalPaper]:
        row = self.db.execute(
            "SELECT paper_id FROM source_records WHERE source = ? AND source_id = ?", (source, source_id)
        ).fetchone()
        return self.get(row["paper_id"]) if row else None

    def paper_ids(self, seen_since: Optional[dt.datetime] = None) -> List[str]:
        """Active (not merged-away) papers, oldest first."""
        sql = "SELECT paper_id FROM papers WHERE merged_into IS NULL"
        args: Tuple[Any, ...] = ()
        if seen_since is not None:
            sql += " AND first_seen >= ?"
            args = (_iso(seen_since),)
        return [r["paper_id"] for r in self.db.execute(sql + " ORDER BY first_seen, paper_id", args)]

    def papers(self, seen_since: Optional[dt.datetime] = None) -> Iterator[CanonicalPaper]:
        for pid in self.paper_ids(seen_since):
            paper = self.get(pid)
            if paper is not None:
                yield paper

    # ---- texts and annotations (Europe PMC) ----

    def save_text(self, paper_id: str, text: "PaperText") -> None:
        """Keep a full text with its licence (replaces an earlier copy of the same text)."""
        sections = json.dumps([s.model_dump() for s in text.sections], ensure_ascii=False)
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO paper_texts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (text.source, text.source_id, text.kind, self.resolve(paper_id), text.format, text.license,
                 text.license_url, text.license_source, text.reuse, text.url, text.sha256(), sections,
                 _iso(text.retrieved_at)),
            )

    def _owned_rows(self, table: str, paper_id: str) -> List[sqlite3.Row]:
        target = self.resolve(paper_id)
        rows = self.db.execute(f"SELECT * FROM {table} ORDER BY source, {'source_id' if table == 'paper_texts' else 'article_id'}")
        return [r for r in rows if self.resolve(r["paper_id"]) == target]

    def texts(self, paper_id: str) -> List["PaperText"]:
        from carousel.core.fulltext import PaperText

        return [PaperText(source=r["source"], source_id=r["source_id"], kind=r["kind"], format=r["format"],
                          license=r["license"], license_url=r["license_url"], license_source=r["license_source"],
                          reuse=r["reuse"], url=r["url"], sections=json.loads(r["sections"]),
                          retrieved_at=_parse(r["retrieved_at"]))
                for r in self._owned_rows("paper_texts", paper_id)]

    def mark_text_checked(self, source: str, source_id: str, outcome: str, at: dt.datetime) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO text_checks VALUES (?, ?, ?, ?)", (source, source_id, outcome, _iso(at)))

    def text_checked_at(self, source: str, source_id: str) -> Optional[dt.datetime]:
        row = self.db.execute("SELECT checked_at FROM text_checks WHERE source = ? AND source_id = ?",
                              (source, source_id)).fetchone()
        return _parse(row["checked_at"]) if row else None

    def has_text(self, source: str, source_id: str, kind: str = "full_text") -> bool:
        return self.db.execute("SELECT 1 FROM paper_texts WHERE source = ? AND source_id = ? AND kind = ?",
                               (source, source_id, kind)).fetchone() is not None

    def save_annotations(self, paper_id: str, source: str, article_id: str, annotations: Sequence["Annotation"],
                         retrieved_at: dt.datetime) -> None:
        data = json.dumps([a.model_dump(exclude_none=True) for a in annotations], ensure_ascii=False)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO paper_annotations VALUES (?, ?, ?, ?, ?)",
                            (source, article_id, self.resolve(paper_id), data, _iso(retrieved_at)))

    def annotations(self, paper_id: str) -> List["Annotation"]:
        """Every source's annotations for the paper, one row per entity, most-mentioned first."""
        from carousel.core.fulltext import Annotation, annotation_key

        merged: Dict[Tuple[str, str, str], Annotation] = {}
        for r in self._owned_rows("paper_annotations", paper_id):
            for a in (Annotation(**x) for x in json.loads(r["annotations"])):
                k = annotation_key(a)
                if k in merged:  # the same paper through two articles (e.g. MED and PMC)
                    old = merged[k]
                    a = old.model_copy(update={"mentions": max(old.mentions, a.mentions),
                                               "sections": list(dict.fromkeys(old.sections + a.sections))})
                merged[k] = a
        return sorted(merged.values(), key=lambda x: (-x.mentions, x.type, x.name.lower()))

    def annotations_retrieved_at(self, source: str, article_id: str) -> Optional[dt.datetime]:
        row = self.db.execute("SELECT retrieved_at FROM paper_annotations WHERE source = ? AND article_id = ?",
                              (source, article_id)).fetchone()
        return _parse(row["retrieved_at"]) if row else None

    def conflicts(self) -> List[Conflict]:
        rows = self.db.execute("SELECT * FROM identifier_conflicts ORDER BY observed_at, scheme, value")
        return [Conflict(*tuple(r)) for r in rows]

    def stats(self) -> dict:
        q = lambda sql: self.db.execute(sql).fetchone()[0]  # noqa: E731
        by_source = dict(self.db.execute("SELECT source, COUNT(*) FROM source_records GROUP BY source ORDER BY source").fetchall())
        return {
            "papers": q("SELECT COUNT(*) FROM papers WHERE merged_into IS NULL"),
            "merged_away": q("SELECT COUNT(*) FROM papers WHERE merged_into IS NOT NULL"),
            "source_records": q("SELECT COUNT(*) FROM source_records"),
            "identifiers": q("SELECT COUNT(*) FROM identifiers"),
            "conflicts": q("SELECT COUNT(*) FROM identifier_conflicts"),
            "review_pending": q("SELECT COUNT(*) FROM review_queue WHERE status = 'pending'"),
            "version_links": q("SELECT COUNT(*) FROM paper_links"),
            "events": q("SELECT COUNT(*) FROM research_events"),
            "extractions": q("SELECT COUNT(*) FROM paper_extractions"),
            "topic_models": q("SELECT COUNT(*) FROM topic_models"),
            "topic_observations": q("SELECT COUNT(*) FROM topic_observations"),
            "citation_edges": q("SELECT COUNT(*) FROM citation_edges"),
            "runs": q("SELECT COUNT(*) FROM recommendation_runs"),
            "embeddings": dict(self.db.execute(
                "SELECT model_version, COUNT(*) FROM embeddings GROUP BY model_version ORDER BY model_version").fetchall()),
            "by_source": by_source,
        }


__all__ = ["Conflict", "Observation", "PaperStore", "ReviewItem", "StoreError", "STORE_SCHEMA_VERSION"]
