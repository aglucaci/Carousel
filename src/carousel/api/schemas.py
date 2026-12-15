"""Request and response models for the v1 API (they define the OpenAPI schema)."""

from __future__ import annotations

import datetime as dt
from typing import Annotated, Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class _Out(BaseModel):
    model_config = ConfigDict(extra="ignore")


class RadarIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    config: Dict[str, Any] = Field(description="A radar config, as in a radar YAML file (validated as RadarConfig)")
    schedule: Optional[Literal["daily", "weekly"]] = Field(
        None, description="Scan automatically once per UTC day or week (`carousel scheduler`); omit for manual only")


class RadarPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schedule: Optional[Literal["daily", "weekly"]] = Field(
        None, description="daily | weekly, or null for manual scans only. Omit to leave unchanged")
    state: Optional[Literal["active", "paused"]] = Field(
        None, description="paused stops scheduled scans and keeps all history; manual scans still work")
    digest_emails: Optional[List[str]] = Field(
        None, description="Addresses that get each run's digest by email (replaces the list; [] to stop)")


class RunSummary(_Out):
    run_id: str
    radar_id: str
    executed_at: dt.datetime
    finished_at: Optional[dt.datetime] = None
    as_of: dt.date
    status: str
    ranking_version: str
    model_version: Optional[str] = None
    mode: str
    config_hash: str
    n_observed: int
    n_candidates: int
    n_items: int
    coverage: List[Dict[str, Any]] = Field(description="What each source returned for this run, and what it did not")
    notes: List[str] = []
    trigger: Optional[Literal["manual", "scheduled"]] = Field(
        None, description="What started the run; null for runs from the CLI or imported history")
    explanation_version: Optional[str] = Field(
        None, description="Version of the explanations stored with this run's items; null: recorded before versioning")
    feedback_effect: Optional[Dict[str, Any]] = Field(
        None, description="What the radar's feedback changed in this run, against the same run ranked without it: "
                          "entered / left (paper IDs), moved_up / moved_down (counts), profile_shift. Null without "
                          "feedback")
    profile: Optional[Dict[str, Any]] = Field(None, description="The interest profile used: seeds and feedback counts, "
                                                                "and how far feedback moved it (shift)")


class RunDetail(RunSummary):
    ranking: Dict[str, Any] = Field(description="Weights, active and inactive signals, window, and ranking statistics")


Role = Literal["viewer", "editor", "owner"]


class MeOut(_Out):
    user_id: str
    name: str
    multi_user: bool = Field(description="Whether this server has several users (radars are then private to their members)")


class MemberIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Role = Field(description="viewer: read; editor: also scan, change, and give feedback; owner: also share")


class MemberOut(_Out):
    user_id: str
    name: str
    role: Role
    added_at: dt.datetime


class MemberFeedback(_Out):
    name: str
    action: str


class RadarOut(_Out):
    radar_id: str
    title: str
    description: str
    state: str
    schedule: Optional[str] = None
    owner_id: Optional[str] = None
    created_at: dt.datetime
    updated_at: dt.datetime
    config: Optional[Dict[str, Any]] = None
    n_runs: int
    latest_run: Optional[RunSummary] = None
    digest_emails: List[str] = Field([], description="Addresses that get each run's digest by email")
    members: int = Field(0, description="How many people can see it")
    role: Optional[Role] = Field(None, description="Yours")
    next_scan_at: Optional[dt.datetime] = Field(
        None, description="When the scheduler will next scan this radar (now, if due); null if manual or paused")


class ProposalIn(BaseModel):
    """What a user tells a new radar; everything but the topic is optional (progressive disclosure)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    topic: str = Field(min_length=2, max_length=200, description="What to watch, in plain words; also the radar name")
    research_question: str = Field("", max_length=1000)
    question_tracking: bool = Field(False, description="Research feature: report new publications whose findings "
                                                       "are on the research question")
    description: str = Field("", max_length=2000)
    terms: List[str] = Field([], description="Search terms; default: the topic itself")
    exclude: List[str] = []
    methods: List[str] = Field([], description="Methods, assays, data types to match")
    seed_papers: List[str] = Field([], description="DOIs of papers that define the radar")
    publication_types: List[str] = []
    sources: List[str] = Field(["pubmed", "openalex", "europepmc", "crossref"],
                               description="crossref verifies the DOIs the other sources find")
    mode: Literal["focused", "balanced", "exploratory"] = "balanced"
    window_days: int = Field(90, ge=1, le=3650)


class StrategyStep(_Out):
    source: str
    status: str = Field(description="ready | not_available")
    query: Optional[str] = Field(None, description="The exact query this source will receive")
    filters: Optional[str] = None
    notes: List[str] = []


class ProposalOut(_Out):
    config: Dict[str, Any] = Field(description="The radar config to create (POST /radars) once approved")
    window: Dict[str, Any]
    strategy: List[StrategyStep]
    ranking: Dict[str, Any]
    notes: List[str]


class ScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    top_n: int = Field(25, ge=1, le=200)
    max_results: int = Field(200, ge=1, le=2000)
    mode: Optional[Literal["focused", "balanced", "exploratory"]] = None
    as_of: Optional[dt.date] = Field(None, description="End of the date window (default: today, UTC); for replays")


class JobOut(_Out):
    job_id: str
    radar_id: Optional[str] = None
    status: str = Field(description="queued | started | finished | failed | ...")
    run_id: Optional[str] = Field(None, description="Set when the scan has finished")
    error: Optional[str] = None
    enqueued_at: Optional[dt.datetime] = None
    started_at: Optional[dt.datetime] = None
    ended_at: Optional[dt.datetime] = None
    status_url: str


class RankedItem(_Out):
    rank: int
    paper_id: str
    score: float
    features: Dict[str, Optional[float]] = Field(description="relevance, novelty, method_match (0-1)")
    flags: List[str]
    paper: Dict[str, Any] = Field(description="Title, authors, venue, date, identifiers, URL")
    dismissed: bool = Field(description="Dismissed since this run (feedback applies from the next run)")
    saved: bool = Field(False, description="In the radar's saved list now")
    feedback: List[str] = Field([], description="Your feedback actions currently on for this paper in this radar")
    members_feedback: List[MemberFeedback] = Field([], description="The other members' feedback on it")
    arrival: Optional[Literal["newly_published", "newly_observed", "seen_before"]] = Field(
        None, description="Relative to the radar's earlier runs: published since the previous scan, older but "
                          "seen by this radar for the first time, or seen before. Null on a radar's first run")
    why: Optional[str] = Field(None, description="One-line summary of the stored explanation (null before versioning)")


class RankedPapersOut(_Out):
    run: RunSummary
    items: List[RankedItem]
    previous_run_id: Optional[str] = Field(None, description="The run before this one, which arrivals compare with")
    arrivals: Optional[Dict[str, int]] = Field(None, description="Count of items per arrival; null on the first run")
    events: Dict[str, int] = Field({}, description="Research Delta events this run produced, by label "
                                                    "(new_publication, retraction, correction, new_version, ...)")


class Moved(_Out):
    paper_id: str
    rank: int
    previous_rank: int
    change: int


class DeltaOut(_Out):
    run_id: str
    previous_run_id: Optional[str] = None
    entered: List[str]
    left: List[str]
    moved: List[Moved]
    newly_published: List[str] = Field([], description="Recommended papers published after the previous run's as_of")
    newly_observed: List[str] = Field([], description="Recommended papers older than that, new to this radar")


class PaperOut(_Out):
    paper_id: str
    requested_id: str = Field(description="The ID asked for; differs from paper_id when that paper was merged")
    title: Optional[str] = None
    abstract: Optional[str] = None
    venue: Optional[str] = None
    language: Optional[str] = None
    url: Optional[str] = None
    publication_types: List[str]
    is_retracted: bool
    dates: Dict[str, Any]
    first_seen: Optional[dt.datetime] = None
    last_verified: Optional[dt.datetime] = None
    identifiers: Dict[str, str]
    authors: List[Dict[str, Optional[str]]]
    sources: List[Dict[str, Any]]
    provenance: Dict[str, Any] = Field(description="Which source record each field came from")
    updates: List[Dict[str, Any]] = Field([], description="Corrections, retractions, expressions of concern, ... "
                                          "(type, notice_doi, date, asserted_by, via)")
    relations: List[Dict[str, Any]] = Field([], description="Links to other works, e.g. has-preprint / is-preprint-of")
    license: Optional[str] = Field(None, description="The article's licence as its sources state it (normalized)")
    open_access: Optional[bool] = None
    extractions: List[Dict[str, Any]] = Field(
        [], description="Grounded extractions, newest per provider: coverage (abstract_only | full_text, with a "
                        "statement), fields (status, claims each citing passages with verbatim quotes), the cited "
                        "passages, and how many claims the grounding check dropped")
    versions: List[Dict[str, Any]] = Field([], description="Other versions of this work, each its own paper: role "
                                                         "(preprint | published), paper_id, title, venue, "
                                                         "earliest_public_date, doi, linked_by (crossref, europepmc, "
                                                         "manual), evidence")
    texts: List[Dict[str, Any]] = Field([], description="Full texts kept, each with its own licence (license, "
                                        "license_source: text | metadata, reuse), section titles, and length. "
                                        "The text itself is not served")
    annotations: List[Dict[str, Any]] = Field([], description="Text-mined entities (type, name, uri, mentions, "
                                              "sections), most-mentioned first, top 50")


class SearchHit(_Out):
    paper_id: str
    title: Optional[str] = None
    venue: Optional[str] = None
    earliest_public_date: Optional[dt.date] = None
    rank: float


class ExplanationOut(_Out):
    paper_id: str
    run_id: str
    radar_id: str
    rank: int
    score: float
    features: Dict[str, Optional[float]]
    details: Dict[str, Any] = Field(description="How it was found, matched terms and methods, similarity, novelty, sources")
    flags: List[str]
    ranking_version: str
    model_version: Optional[str] = None
    mode: str
    explanation_version: Optional[str] = Field(None, description="Null: recorded before explanations were versioned")
    explanation: Optional[Dict[str, Any]] = Field(
        None, description="The explanation stored with the recommendation: version, summary, and reasons (kind, "
                          "text, share of the score). Never regenerated")
    weights: Dict[str, float]
    inactive_signals: Dict[str, str]
    source_coverage: List[Dict[str, Any]]
    executed_at: dt.datetime


class FeedbackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    radar_id: str
    paper_id: str
    action: Literal["save", "dismiss", "relevant", "irrelevant"]
    remove: bool = Field(False, description="Undo this action")


class FeedbackOut(_Out):
    id: int
    radar_id: str
    paper_id: str
    action: str
    change: str
    at: dt.datetime
    state: Dict[str, List[str]] = Field(description="Your current feedback in this radar, applied on its next scan")


class LibraryItem(_Out):
    radar_id: str
    radar_title: Optional[str] = None
    paper_id: str
    saved_at: dt.datetime = Field(description="The latest save, when several members saved it")
    saved_by: List[str] = Field([], description="Names of the members who saved it")
    mine: bool = Field(True, description="Whether you saved it")
    paper: Dict[str, Any]


class ZoteroStatus(_Out):
    configured: bool = Field(description="Whether this server has a Zotero key and library (the key is never returned)")
    library: Optional[str] = Field(None, description="users/<ID> or groups/<ID>")
    collection: Optional[str] = Field(None, description="The default collection's key")
    reason: Optional[str] = Field(None, description="What is missing, when not configured")


class ZoteroPushIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    radar_id: Optional[str] = Field(None, description="Only papers saved in this radar (default: all saved papers)")
    collection: Optional[str] = Field(None, description="Zotero collection key (default: the server's, or the library itself)")


class ZoteroPushOut(_Out):
    library: str
    collection: Optional[str] = None
    created: List[str] = Field(description="Paper IDs added to Zotero")
    added_to_collection: List[str] = Field(description="Already in the Zotero library; now also in the collection")
    already_there: List[str]
    failed: List[Dict[str, str]] = Field(description="Papers Zotero refused, each with its error")


class ZoteroSeedsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    collection: Optional[str] = Field(None, description="Zotero collection key (default: the server's)")


class ZoteroSeedsOut(_Out):
    radar_id: str
    added: List[str] = Field(description="DOIs added to the radar's seed papers")
    already_seeds: List[str]
    without_doi: List[str] = Field(description="Titles of items without a DOI, which cannot be seed papers")


Annotator = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[\w .'-]+$")]
TransferLabel = Literal["useful", "plausible", "not_a_transfer"]


class TransferJudgmentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(description="The hypothesis, from the review queue")
    annotator: Optional[Annotator] = Field(None, description="Who is judging: a name or initials, the same each time. "
                                                             "With several users, it is always the signed-in user")
    judgment: TransferLabel = Field(description="useful: worth following up for the question; plausible: could apply; "
                                                "not_a_transfer: doesn't apply, doesn't use the method, or isn't another field")
    note: Optional[str] = Field(None, max_length=2000)


class TransferJudgmentOut(_Out):
    key: str
    annotator: str
    radar_id: str
    run_id: str
    paper_id: str
    judgment: TransferLabel
    note: Optional[str] = None
    judged_at: dt.datetime
    ranking_version: str = Field(description="The versions that made the hypothesis judged")
    transfer_version: str
    shared_version: str


class TransferQueueItem(_Out):
    key: str
    radar_id: str
    paper_id: str
    title: Optional[str] = None
    doi: Optional[str] = None
    url: Optional[str] = None
    method: str
    field: Optional[str] = None
    question: str
    quote: Optional[str] = None
    section: Optional[str] = None
    judgment: Optional[TransferLabel] = Field(None, description="This annotator's own latest judgment")
    note: Optional[str] = None
    judged_at: Optional[dt.datetime] = None


class TransferQueueOut(_Out):
    annotator: str
    items: List[TransferQueueItem] = Field(description="In a fixed order per annotator, unrelated to the ranking")
    judged: int


class Health(_Out):
    status: str
    version: str
    database: str
    queue: str


class DigestDelivery(_Out):
    id: int
    radar_id: str
    run_id: Optional[str] = None
    channel: Literal["email", "rss", "markdown"]
    status: Literal["delivered", "failed"]
    generated_at: dt.datetime
    recipient: Optional[str] = Field(None, description="Email deliveries: the address")
    error: Optional[str] = Field(None, description="Why a delivery failed")
    characters: Optional[int] = Field(None, description="Markdown and RSS: size of what was produced")


class EventOut(_Out):
    event_id: str
    type: Literal["new_publication", "publication_revision", "topic_acceleration", "new_methodological_connection",
                  "research_landscape_shift", "scientific_evidence_update"]
    kind: Optional[str] = Field(None, description="Revisions: retraction, correction, expression_of_concern, "
                                                  "new_version, or another update type; connections: the method term; "
                                                  "landscape shifts: split, merge, new, or retired")
    radar_id: str
    run_id: Optional[str] = None
    date: dt.date = Field(description="The day the run that found it started")
    paper_id: Optional[str] = None
    title: Optional[str] = None
    venue: Optional[str] = None
    earliest_public_date: Optional[dt.date] = None
    doi: Optional[str] = None
    url: Optional[str] = None
    is_retracted: Optional[bool] = None
    evidence: Dict[str, Any] = Field(description="What the event rests on: runs, window, notice, version link; for topic "
                                                 "events the counts, model, checks, and mapping")
    events_version: Optional[str] = None
    papers: List[Dict[str, Any]] = Field([], description="The publications the event rests on (at least one)")
    findings: List[Dict[str, Any]] = Field([], description="New publications and evidence updates: findings from the grounded extraction, "
                                                           "each with its quote")


class TopicOut(_Out):
    topic_id: str = Field(description="The topic's lineage ID: unchanged across refits while the topic is the same")
    label: str
    key_terms: List[str]
    fit_size: Optional[int] = Field(None, description="Papers in the topic when the model was fitted")
    papers: int = Field(description="Papers assigned to it now (fit members and later assignments)")


class TopicModelOut(_Out):
    radar_id: str
    classifier_version: str
    embedder: str
    fitted_at: dt.datetime
    active: bool
    previous_version: Optional[str] = None
    k: Optional[int] = None
    silhouette: Dict[str, float] = Field({}, description="Mean silhouette per k tried when choosing the number of topics")
    versions: List[str] = Field(description="All of this radar's topic model versions, oldest first")
    topics: List[TopicOut]
    mapping: List[Dict[str, Any]] = Field(description="How these topics relate to the previous version's: same, split, "
                                                      "merge, new, retired")


class TopicSeriesOut(_Out):
    radar_id: str
    classifier_version: str
    as_of: dt.datetime = Field(description="Counts are what was known at this time: no later observation is used")
    sources: List[str]
    field: Dict[str, List[Dict[str, Any]]] = Field(description="Per source: the radar field's weekly count (denominator)")
    topics: List[Dict[str, Any]] = Field(description="Per topic and source: weekly count, denominator, share, and when "
                                                     "that count was observed")


class GraphNodeOut(_Out):
    paper_id: str
    title: Optional[str] = None
    doi: Optional[str] = None
    date: Optional[str] = None
    roles: List[str] = Field(description="Why it is in the graph: seed, saved, relevant, recommended (in the run)")
    rank: Optional[int] = Field(None, description="Its rank in the run, if recommended")
    topic_id: Optional[str] = None
    topic_label: Optional[str] = None
    citation_data: bool = Field(description="Whether its reference list has been read (OpenAlex)")
    links: int


class GraphLinkOut(_Out):
    kind: str = Field(description="citation (source cites target) or shared_references (undirected)")
    source: str
    target: str
    observed_at: Optional[str] = Field(None, description="citation: when the edge was first observed")
    shared: Optional[int] = Field(None, description="shared_references: how many references the two papers share")


class GraphOut(_Out):
    radar_id: str
    run_id: Optional[str] = None
    as_of: str = Field(description="Only citation edges observed by this time are used")
    graph_version: str
    classifier_version: Optional[str] = None
    nodes: List[GraphNodeOut]
    links: List[GraphLinkOut]
    topics: List[Dict[str, Any]] = Field(description="Topics with how many of the nodes are in each; label null: unassigned")
    stats: Dict[str, Any]


class TopicTrendsOut(_Out):
    radar_id: str
    classifier_version: str
    fitted_at: Optional[dt.datetime] = Field(None, description="When this topic model was fitted (a version boundary)")
    previous_version: Optional[str] = None
    versions: List[str] = []
    as_of: dt.datetime = Field(description="Only observations made by this time are used")
    reports: List[Dict[str, Any]] = Field(description="Per source: trend_model_version, the criteria, and per topic the "
                                                      "rate ratio with its interval, p and BH q values, recent and "
                                                      "expected counts, whether it is flagged, and which criteria failed")
