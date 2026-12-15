"""Queries and commands over the Postgres schema, shared by the API and the scan worker.

Everything here takes a SQLAlchemy ``Session`` and returns plain dicts, so the
API layer only maps them to response models.
"""

from __future__ import annotations

import datetime as dt
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from carousel.api import access
from carousel.api.access import LOCAL_USER, NotFound, ensure_user
from carousel.core.config import RadarConfig
from carousel.database import models as m
from carousel.feedback import ACTIONS
from carousel.workers import schedule as sched


# -------------------------
# Radars
# -------------------------

def upsert_radar(s: Session, cfg: RadarConfig, *, owner_id: str = LOCAL_USER,
                 schedule: Optional[str] = None) -> Tuple[Dict[str, Any], bool]:
    """Create a radar, or add a new version if its config changed. Returns (radar, created).

    Going back to a config the radar had before makes that version current again.

    ``owner_id`` owns a new radar (and one nobody is a member of yet); the caller checks who may change an existing one.
    ``schedule`` ('daily' | 'weekly') is set when given; ``None`` leaves an existing radar's schedule alone.
    """
    sched.validate(schedule)
    rid = cfg.radar_id or "radar"
    radar = s.get(m.Radar, rid)
    created = radar is None
    ensure_user(s, owner_id)
    if radar is None:
        radar = m.Radar(id=rid, title=cfg.radar_name, description=cfg.description, owner_id=owner_id, schedule=schedule)
        s.add(radar)
    else:
        radar.title, radar.description = cfg.radar_name, cfg.description
        if schedule is not None:
            radar.schedule = schedule
        radar.updated_at = func.now()
    s.flush()
    if not access.members(s, rid):
        access.set_member(s, rid, owner_id, "owner")
    h = cfg.config_hash()
    version = s.scalars(select(m.RadarVersion).where(m.RadarVersion.radar_id == rid, m.RadarVersion.config_hash == h)).first()
    if version is None:
        s.add(m.RadarVersion(radar_id=rid, config_hash=h, schema_version=cfg.schema_version,
                             config=cfg.model_dump(mode="json")))
    else:
        if version.config is None:  # imported from a store, which only knew the hash
            version.config = cfg.model_dump(mode="json")
            s.flush()
        current = _current_version(s, rid)
        if current is None or current.id != version.id:
            version.effective_at = func.clock_timestamp()  # an earlier config again: later than every other version
    s.flush()
    return radar_detail(s, rid), created


def _slug(text_: str) -> str:
    return "-".join("".join(ch if ch.isalnum() else " " for ch in text_.lower()).split())[:60].strip("-") or "radar"


def propose_radar(s: Session, *, topic: str, research_question: str = "", question_tracking: bool = False, description: str = "",
                  terms: Optional[List[str]] = None, exclude: Optional[List[str]] = None,
                  methods: Optional[List[str]] = None, seed_papers: Optional[List[str]] = None,
                  publication_types: Optional[List[str]] = None, sources: Optional[List[str]] = None,
                  mode: str = "balanced", window_days: int = 90, as_of: Optional[dt.date] = None) -> Dict[str, Any]:
    """Turn a topic (and any options) into a radar config plus the exact searches it will send.

    Nothing is saved: the caller shows the strategy, and creates the radar with
    the returned config once the user approves it. Deterministic (no model calls).
    Raises ``ValueError`` (user-facing) if the inputs don't make a valid config.
    """
    from carousel.connectors import CONNECTORS, VERIFIERS, SearchQuery
    from carousel.connectors.openalex import OpenAlexConnector, build_search
    from carousel.connectors.arxiv import build_query as arxiv_query
    from carousel.connectors.europepmc import build_query as epmc_query
    from carousel.connectors.pubmed import build_term

    topic = topic.strip()
    if not topic:
        raise ValueError("topic is required")
    base = _slug(topic)
    rid, n = base, 2
    while s.get(m.Radar, rid) is not None:
        rid, n = f"{base[:56]}-{n}", n + 1
    try:
        cfg = RadarConfig.model_validate({
            "radar_id": rid, "radar_name": topic, "description": description.strip(),
            "research_question": research_question.strip(), "question_tracking": question_tracking,
            "queries": [t for t in (terms or []) if t.strip()] or [topic],
            "exclude": list(exclude or []), "methods_profile": list(methods or []), "seed_papers": list(seed_papers or []),
            "publication_types": list(publication_types or []),
            "sources": list(sources or ["pubmed", "openalex", "europepmc", "crossref"]),
            "mode": mode, "filters": {"date_range": f"last_{int(window_days)}_days"},
        })
    except Exception as exc:  # pydantic's message is already user-facing
        raise ValueError(str(exc)) from None

    if all(src.value in VERIFIERS for src in cfg.sources):
        raise ValueError("choose at least one source to search: Crossref only checks the papers the searches find")
    as_of = as_of or dt.datetime.now(dt.timezone.utc).date()
    start = as_of - dt.timedelta(days=cfg.filters.days - 1)
    q = SearchQuery(terms=list(cfg.queries), exclude=list(cfg.exclude), start=start, end=as_of)
    strategy: List[Dict[str, Any]] = []
    for src in cfg.sources:
        name = src.value
        if name == "pubmed":
            strategy.append({"source": name, "status": "ready", "query": build_term(q),
                             "filters": "publication date in the window", "notes": []})
        elif name == "openalex":
            notes = [] if os.environ.get("OPENALEX_API_KEY") else [
                "No OPENALEX_API_KEY on this server: each scan reads only the first page (up to 100 works)."]
            strategy.append({"source": name, "status": "ready", "query": build_search(q),
                             "filters": OpenAlexConnector(api_key="")._filter(q), "notes": notes})
        elif name == "europepmc":
            strategy.append({"source": name, "status": "ready", "query": epmc_query(q),
                             "filters": "titles and abstracts; MEDLINE, PubMed Central, and preprints; first publication date in the window",
                             "notes": ["For recommended papers, keeps open-access full texts under a Creative Commons licence "
                                       "(with that licence) and Europe PMC's text-mined annotations."]})
        elif name == "arxiv":
            strategy.append({"source": name, "status": "ready", "query": arxiv_query(q),
                             "filters": "titles and abstracts; first submission date in the window",
                             "notes": ["Preprints in physics, mathematics, computer science, quantitative biology, and "
                                       "statistics. arXiv allows one request every three seconds, so large scans are slower.",
                                       "A preprint's journal version, when arXiv lists one, is linked, not merged."]})
        elif name in VERIFIERS:
            strategy.append({"source": name, "status": "ready", "query": None,
                             "filters": "looks up the DOIs of the papers the searches find",
                             "notes": ["Checks each DOI for corrections, retractions (including Retraction Watch), and "
                                       "preprint links. Retracted papers are flagged and not recommended. It does not search."]})
        else:
            strategy.append({"source": name, "status": "ready" if name in CONNECTORS else "not_available",
                             "query": None, "filters": None,
                             "notes": ["No connector for this source yet (Phase 2); it will be listed as skipped."]})

    notes = []
    if not cfg.method_terms():
        notes.append("No methods given, so method match is inactive and relevance and novelty decide the ranking.")
    if not cfg.seed_papers:
        notes.append("No seed papers: the interest profile comes from the topic, question, and search terms.")
    return {
        "config": cfg.model_dump(mode="json"),
        "window": {"start": start, "end": as_of, "days": cfg.filters.days},
        "strategy": strategy,
        "ranking": {"mode": cfg.mode.value, "signals": ["relevance", "novelty", "method_match"],
                    "weights": {k: v for k, v in cfg.ranking.as_dict().items()
                                if k in ("relevance", "novelty", "method_match")}},
        "notes": notes,
    }


def _current_version(s: Session, radar_id: str) -> Optional[m.RadarVersion]:
    """The radar's most recently effective version that has a config."""
    return s.scalars(select(m.RadarVersion).where(m.RadarVersion.radar_id == radar_id, m.RadarVersion.config.isnot(None))
                     .order_by(m.RadarVersion.effective_at.desc(), m.RadarVersion.id.desc())).first()


def radar_config(s: Session, radar_id: str) -> RadarConfig:
    """The radar's current config (its most recent version that has one)."""
    v = _current_version(s, radar_id)
    if v is None:
        if s.get(m.Radar, radar_id) is None:
            raise NotFound(f"radar {radar_id!r}")
        raise NotFound(f"radar {radar_id!r} has no stored configuration; POST it to /api/v1/radars")
    return RadarConfig.model_validate(v.config)


def _run_summary(r: m.RecommendationRun) -> Dict[str, Any]:
    return {
        "run_id": r.id, "radar_id": r.radar_id, "executed_at": r.executed_at, "finished_at": r.finished_at,
        "as_of": r.as_of, "status": r.status, "ranking_version": r.ranking_version, "model_version": r.model_version,
        "mode": r.mode, "config_hash": r.config_hash, "n_observed": r.n_observed, "n_candidates": r.n_candidates,
        "n_items": r.n_items, "coverage": r.coverage, "notes": r.notes, "trigger": r.trigger,
        "explanation_version": r.explanation_version,
        "feedback_effect": ((r.ranking or {}).get("stats") or {}).get("feedback_effect"),
        "profile": ((r.ranking or {}).get("stats") or {}).get("profile"),
    }


def radar_detail(s: Session, radar_id: str) -> Dict[str, Any]:
    radar = s.get(m.Radar, radar_id)
    if radar is None:
        raise NotFound(f"radar {radar_id!r}")
    try:
        cfg: Optional[Dict[str, Any]] = radar_config(s, radar_id).model_dump(mode="json")
    except NotFound:
        cfg = None
    latest = s.scalars(select(m.RecommendationRun).where(m.RecommendationRun.radar_id == radar_id)
                       .order_by(m.RecommendationRun.executed_at.desc())).first()
    n_runs = s.scalar(select(func.count()).select_from(m.RecommendationRun).where(m.RecommendationRun.radar_id == radar_id))
    return {
        "radar_id": radar.id, "title": radar.title, "description": radar.description, "state": radar.state,
        "schedule": radar.schedule, "owner_id": radar.owner_id, "created_at": radar.created_at,
        "updated_at": radar.updated_at, "config": cfg, "n_runs": int(n_runs or 0),
        "latest_run": _run_summary(latest) if latest else None,
        "next_scan_at": sched.next_scan_at(radar.schedule, radar.state, latest.executed_at if latest else None,
                                           dt.datetime.now(dt.timezone.utc)),
        "digest_emails": list(radar.digest_emails or []),
        "members": int(s.scalar(select(func.count()).select_from(m.RadarMember).where(m.RadarMember.radar_id == radar_id)) or 0),
    }


def update_radar(s: Session, radar_id: str, changes: Dict[str, Any]) -> Dict[str, Any]:
    """Change a radar's ``schedule`` (daily | weekly | None) and/or ``state`` (active | paused).

    Pausing stops scheduled scans only; runs, items, and feedback are kept, and resuming continues from them.
    """
    radar = s.get(m.Radar, radar_id)
    if radar is None:
        raise NotFound(f"radar {radar_id!r}")
    if "schedule" in changes:
        radar.schedule = sched.validate(changes["schedule"])
    if "state" in changes:
        if changes["state"] not in ("active", "paused"):
            raise ValueError("state must be 'active' or 'paused'")
        radar.state = changes["state"]
    if "digest_emails" in changes:
        radar.digest_emails = clean_emails(changes["digest_emails"] or [])
    radar.updated_at = func.now()
    s.flush()
    s.refresh(radar)
    return radar_detail(s, radar_id)


def list_radars(s: Session, only: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
    """Every radar, or those in ``only`` (what the caller may see)."""
    return [radar_detail(s, rid) for rid in s.scalars(select(m.Radar.id).order_by(m.Radar.id)) if only is None or rid in only]


# -------------------------
# Runs and recommendations
# -------------------------

def list_runs(s: Session, radar_id: str, limit: int = 50) -> List[Dict[str, Any]]:
    if s.get(m.Radar, radar_id) is None:
        raise NotFound(f"radar {radar_id!r}")
    runs = s.scalars(select(m.RecommendationRun).where(m.RecommendationRun.radar_id == radar_id)
                     .order_by(m.RecommendationRun.executed_at.desc()).limit(limit))
    return [_run_summary(r) for r in runs]


def _run(s: Session, radar_id: str, run_id: Optional[str]) -> m.RecommendationRun:
    q = select(m.RecommendationRun).where(m.RecommendationRun.radar_id == radar_id)
    q = q.where(m.RecommendationRun.id == run_id) if run_id else q.order_by(m.RecommendationRun.executed_at.desc())
    run = s.scalars(q).first()
    if run is None:
        if s.get(m.Radar, radar_id) is None:
            raise NotFound(f"radar {radar_id!r}")
        raise NotFound(f"run {run_id!r} of radar {radar_id!r}" if run_id else f"radar {radar_id!r} has no runs yet")
    return run


def get_run(s: Session, run_id: str) -> Dict[str, Any]:
    run = s.get(m.RecommendationRun, run_id)
    if run is None:
        raise NotFound(f"run {run_id!r}")
    return {**_run_summary(run), "ranking": run.ranking}


def _identifiers(s: Session, paper_ids: List[str]) -> Dict[str, Dict[str, str]]:
    out: Dict[str, Dict[str, str]] = {}
    for t, v, pid in s.execute(select(m.PaperIdentifier.identifier_type, m.PaperIdentifier.value, m.PaperIdentifier.paper_id)
                               .where(m.PaperIdentifier.paper_id.in_(paper_ids))):
        out.setdefault(pid, {})[t] = v
    return out


ARRIVALS = ("newly_published", "newly_observed", "seen_before")


def arrivals(s: Session, run: m.RecommendationRun) -> Tuple[Optional[str], Dict[str, str]]:
    """How each of the run's recommended papers arrived, relative to this radar's earlier runs.

    Returns ``(previous_run_id, {paper_id: arrival})``; with no earlier run there is nothing to
    compare with, so the mapping is empty. A paper is

    - ``seen_before`` when any earlier run of the radar observed or recommended it;
    - otherwise ``newly_published`` when its earliest public date (a lower bound for partial
      dates) falls after the previous run's ``as_of``: it did not exist at the last scan;
    - otherwise ``newly_observed``: it is older, and this radar sees it for the first time
      (late indexing, a source added, a changed query, or the window moving).
    """
    earlier = (select(m.RecommendationRun.id).where(m.RecommendationRun.radar_id == run.radar_id,
                                                    m.RecommendationRun.executed_at < run.executed_at))
    previous = s.scalars(select(m.RecommendationRun).where(m.RecommendationRun.id.in_(earlier))
                         .order_by(m.RecommendationRun.executed_at.desc())).first()
    if previous is None:
        return None, {}
    items = dict(s.execute(select(m.RecommendationItem.paper_id, m.Paper.earliest_public_date)
                           .join(m.Paper, m.Paper.id == m.RecommendationItem.paper_id)
                           .where(m.RecommendationItem.run_id == run.id)).all())
    seen = set(s.scalars(select(m.RunObservation.paper_id).where(m.RunObservation.run_id.in_(earlier),
                                                                 m.RunObservation.paper_id.in_(items))))
    seen |= set(s.scalars(select(m.RecommendationItem.paper_id).where(m.RecommendationItem.run_id.in_(earlier),
                                                                      m.RecommendationItem.paper_id.in_(items))))
    # Records seen earlier under a paper ID that has since been merged into one of these papers.
    seen |= set(s.scalars(select(m.Paper.merged_into).where(
        m.Paper.merged_into.in_(items),
        m.Paper.id.in_(select(m.RunObservation.paper_id).where(m.RunObservation.run_id.in_(earlier))))))
    out = {}
    for pid, published in items.items():
        if pid in seen:
            out[pid] = "seen_before"
        elif published is not None and published > previous.as_of:
            out[pid] = "newly_published"
        else:
            out[pid] = "newly_observed"
    return previous.id, out


def ranked_papers(s: Session, radar_id: str, run_id: Optional[str] = None, user_id: str = LOCAL_USER) -> Dict[str, Any]:
    """A run's papers with ``user_id``'s own feedback on each, and the other members' with their names."""
    run = _run(s, radar_id, run_id)
    previous_run_id, arrival = arrivals(s, run)
    items = s.scalars(select(m.RecommendationItem).where(m.RecommendationItem.run_id == run.id)
                      .order_by(m.RecommendationItem.rank)).all()
    state = current_feedback(s, radar_id, user_id)
    others: Dict[str, List[Dict[str, str]]] = {}
    for action, papers in feedback_given_by(s, radar_id, without=user_id).items():
        for pid, names in papers.items():
            others.setdefault(pid, []).extend({"name": n, "action": action} for n in names)
    current = _resolve_merged(s, {it.paper_id for it in items})  # feedback is kept under the surviving paper
    active: Dict[str, List[str]] = {}
    for action in ACTIONS:
        for pid in state.get(action, []):
            active.setdefault(pid, []).append(action)
    return {
        "run": _run_summary(run),
        "items": [{
            "rank": it.rank, "paper_id": it.paper_id, "score": it.score, "features": it.features, "flags": it.flags,
            "paper": (it.explanation or {}).get("paper") or {}, "dismissed": "dismiss" in active.get(current[it.paper_id], []),
            "saved": "save" in active.get(current[it.paper_id], []), "feedback": active.get(current[it.paper_id], []),
            "members_feedback": others.get(current[it.paper_id], []),
            "arrival": arrival.get(it.paper_id),
            "why": ((it.explanation or {}).get("explanation") or {}).get("summary"),
        } for it in items],
        "previous_run_id": previous_run_id,
        "arrivals": {a: sum(1 for v in arrival.values() if v == a) for a in ARRIVALS} if previous_run_id else None,
        "events": event_counts(s, run.id),
    }


def delta(s: Session, radar_id: str) -> Dict[str, Any]:
    runs = s.scalars(select(m.RecommendationRun).where(m.RecommendationRun.radar_id == radar_id)
                     .order_by(m.RecommendationRun.executed_at.desc()).limit(2)).all()
    if not runs:
        _run(s, radar_id, None)  # raises the right NotFound
    def ranks(run: m.RecommendationRun) -> Dict[str, int]:
        return dict(s.execute(select(m.RecommendationItem.paper_id, m.RecommendationItem.rank)
                              .where(m.RecommendationItem.run_id == run.id)).all())
    now = ranks(runs[0])
    if len(runs) < 2:
        return {"run_id": runs[0].id, "previous_run_id": None, "entered": sorted(now, key=now.get), "left": [], "moved": [],
                "newly_published": [], "newly_observed": []}
    before = ranks(runs[1])
    _, arrival = arrivals(s, runs[0])
    return {
        "run_id": runs[0].id, "previous_run_id": runs[1].id,
        "newly_published": sorted((p for p, a in arrival.items() if a == "newly_published"), key=now.get),
        "newly_observed": sorted((p for p, a in arrival.items() if a == "newly_observed"), key=now.get),
        "entered": sorted((p for p in now if p not in before), key=now.get),
        "left": sorted((p for p in before if p not in now), key=before.get),
        "moved": [{"paper_id": p, "rank": now[p], "previous_rank": before[p], "change": before[p] - now[p]}
                  for p in sorted((p for p in now if p in before), key=now.get) if now[p] != before[p]],
    }


# -------------------------
# Papers
# -------------------------

def resolve_paper(s: Session, paper_id: str) -> m.Paper:
    seen = set()
    p = s.get(m.Paper, paper_id)
    while p is not None and p.merged_into and p.id not in seen:
        seen.add(p.id)
        p = s.get(m.Paper, p.merged_into)
    if p is None:
        raise NotFound(f"paper {paper_id!r}")
    return p


def _resolve_merged(s: Session, paper_ids: Iterable[str]) -> Dict[str, str]:
    """{paper_id: the paper it is now}, following merges; papers that were never merged map to themselves."""
    out = {pid: pid for pid in paper_ids}
    redirects: Dict[str, str] = {}
    todo = set(out)
    while todo:
        found = dict(s.execute(select(m.Paper.id, m.Paper.merged_into)
                               .where(m.Paper.id.in_(todo), m.Paper.merged_into.isnot(None))).all())
        redirects.update(found)
        todo = set(found.values()) - set(redirects)
    for pid in out:
        seen = set()
        while out[pid] in redirects and out[pid] not in seen:
            seen.add(out[pid])
            out[pid] = redirects[out[pid]]
    return out


def paper_detail(s: Session, paper_id: str) -> Dict[str, Any]:
    p = resolve_paper(s, paper_id)
    authors = s.execute(select(m.Author.name, m.Author.orcid).join(m.PaperAuthor)
                        .where(m.PaperAuthor.paper_id == p.id).order_by(m.PaperAuthor.position)).all()
    sources = s.execute(select(m.PaperSource.provider, m.PaperSource.provider_id, m.PaperSource.first_seen,
                               m.PaperSource.last_checked).where(m.PaperSource.paper_id == p.id)
                        .order_by(m.PaperSource.provider)).all()
    return {
        "paper_id": p.id, "requested_id": paper_id, "title": p.title, "abstract": p.abstract, "venue": p.venue,
        "language": p.language, "url": p.url, "publication_types": p.publication_types, "is_retracted": p.is_retracted,
        "dates": {"published": p.published, "first_online": p.first_online, "preprint_posted": p.preprint_posted,
                  "version": p.version_date, "source_updated": p.source_updated,
                  "earliest_public_date": p.earliest_public_date},
        "first_seen": p.first_seen, "last_verified": p.last_verified,
        "identifiers": _identifiers(s, [p.id]).get(p.id, {}),
        "authors": [{"name": n, "orcid": o} for n, o in authors],
        "sources": [{"provider": a, "provider_id": b, "first_seen": c, "last_checked": d} for a, b, c, d in sources],
        "provenance": (p.canonical or {}).get("provenance", {}),
        "updates": (p.canonical or {}).get("updates", []),
        "relations": (p.canonical or {}).get("relations", []),
        "license": (p.canonical or {}).get("license"),
        "open_access": (p.canonical or {}).get("open_access"),
        "texts": _texts(s, p.id),
        "versions": _versions(s, p.id),
        "extractions": _extractions(s, p.id),
        "annotations": _annotations(s, p.id),
    }


def _extractions(s: Session, paper_id: str) -> List[Dict[str, Any]]:
    """The newest grounded extraction per provider (only cited passages are stored, so every quote is checkable)."""
    rows = s.scalars(select(m.PaperExtraction).where(m.PaperExtraction.paper_id == paper_id)
                     .order_by(m.PaperExtraction.created_at.desc(), m.PaperExtraction.id.desc())).all()
    out: Dict[str, Dict[str, Any]] = {}
    for e in rows:
        out.setdefault(e.provider, {
            "provider": e.provider, "model_version": e.model_version, "schema_version": e.schema_version,
            "location": e.location, "coverage": e.coverage, "fields": e.fields, "passages": e.passages,
            "rejected": len(e.rejected or []), "created_at": e.created_at})
    return list(out.values())


def _versions(s: Session, paper_id: str) -> List[Dict[str, Any]]:
    """The paper's other versions (a preprint and its publication), each its own paper."""
    rows = s.execute(select(m.PaperVersion, m.Paper).join(m.Paper, m.Paper.id == m.PaperVersion.related_paper_id)
                     .where(m.PaperVersion.paper_id == paper_id,
                            m.PaperVersion.version_type.in_(("preprint", "published")))
                     .order_by(m.PaperVersion.version_type, m.PaperVersion.date, m.Paper.id)).all()
    ids = _identifiers(s, [r.id for _, r in rows])
    return [{"paper_id": r.id, "role": v.version_type, "title": r.title, "venue": r.venue,
             "earliest_public_date": r.earliest_public_date, "doi": ids.get(r.id, {}).get("doi"), "url": r.url,
             "is_retracted": r.is_retracted,
             "linked_by": sorted({e.get("method", "source") for e in (v.details or {}).get("evidence", [])}),
             "evidence": (v.details or {}).get("evidence", []), "linked_at": (v.details or {}).get("linked_at")}
            for v, r in rows]


def _texts(s: Session, paper_id: str) -> List[Dict[str, Any]]:
    """What texts are kept and under which licence; the text itself is not served."""
    rows = s.scalars(select(m.PaperText).where(m.PaperText.paper_id == paper_id).order_by(m.PaperText.source,
                                                                                          m.PaperText.source_id))
    return [{"source": t.source, "source_id": t.source_id, "kind": t.kind, "license": t.license,
             "license_url": t.license_url, "license_source": t.license_source, "reuse": t.reuse, "url": t.url,
             "retrieved_at": t.retrieved_at, "sections": [x.get("title", "") for x in t.sections],
             "characters": sum(len(x.get("text", "")) for x in t.sections)} for t in rows]


ANNOTATIONS_SHOWN = 50


def _annotations(s: Session, paper_id: str) -> List[Dict[str, Any]]:
    """Annotations from every article of the paper, one row per entity, most-mentioned first (top 50)."""
    merged: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for row in s.scalars(select(m.PaperAnnotation).where(m.PaperAnnotation.paper_id == paper_id)):
        for a in row.annotations:
            key = (a["type"], (a.get("uri") or "").lower(), a["name"].lower())
            old = merged.get(key)
            if old is None or a["mentions"] > old["mentions"]:
                merged[key] = {**a, "via": row.source}
    return sorted(merged.values(), key=lambda a: (-a["mentions"], a["type"], a["name"].lower()))[:ANNOTATIONS_SHOWN]


def explanation(s: Session, paper_id: str, radar_id: Optional[str] = None, run_id: Optional[str] = None,
                only: Optional[Set[str]] = None) -> Dict[str, Any]:
    """Why a paper was recommended, from the stored run only (latest run that ranked it, unless run_id is given)."""
    p = resolve_paper(s, paper_id)
    ids = {paper_id, p.id} | set(s.scalars(select(m.Paper.id).where(m.Paper.merged_into == p.id)))
    q = (select(m.RecommendationItem, m.RecommendationRun).join(m.RecommendationRun)
         .where(m.RecommendationItem.paper_id.in_(ids)).order_by(m.RecommendationRun.executed_at.desc()))
    if only is not None:
        q = q.where(m.RecommendationRun.radar_id.in_(only))
    if radar_id:
        q = q.where(m.RecommendationRun.radar_id == radar_id)
    if run_id:
        q = q.where(m.RecommendationRun.id == run_id)
    row = s.execute(q).first()
    if row is None:
        raise NotFound(f"paper {paper_id!r} was not recommended" + (f" by radar {radar_id!r}" if radar_id else "")
                       + (f" in run {run_id!r}" if run_id else ""))
    item, run = row
    rk = run.ranking or {}
    return {
        "paper_id": p.id, "run_id": run.id, "radar_id": run.radar_id, "rank": item.rank, "score": item.score,
        "features": item.features, "details": item.explanation, "flags": item.flags,
        "ranking_version": run.ranking_version, "model_version": run.model_version, "mode": run.mode,
        "explanation_version": run.explanation_version, "explanation": (item.explanation or {}).get("explanation"),
        "weights": rk.get("weights", {}), "inactive_signals": rk.get("inactive_signals", {}),
        "source_coverage": run.coverage, "executed_at": run.executed_at,
    }


def search_papers(s: Session, q: str, limit: int = 20) -> List[Dict[str, Any]]:
    rows = s.execute(
        select(m.Paper.id, m.Paper.title, m.Paper.venue, m.Paper.earliest_public_date,
               func.ts_rank(m.Paper.search, func.websearch_to_tsquery("english", q)).label("rank"))
        .where(m.Paper.status == "active", m.Paper.search.op("@@")(func.websearch_to_tsquery("english", q)))
        .order_by(text("rank DESC"), m.Paper.id).limit(limit)).all()
    return [{"paper_id": r.id, "title": r.title, "venue": r.venue, "earliest_public_date": r.earliest_public_date,
             "rank": float(r.rank)} for r in rows]


# -------------------------
# Feedback
# -------------------------

def record_feedback(s: Session, *, radar_id: str, paper_id: str, action: str, remove: bool = False,
                    user_id: str = LOCAL_USER, at: Optional[dt.datetime] = None) -> Dict[str, Any]:
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {', '.join(ACTIONS)}")
    if s.get(m.Radar, radar_id) is None:
        raise NotFound(f"radar {radar_id!r}")
    p = resolve_paper(s, paper_id)
    ensure_user(s, user_id)
    row = m.UserFeedback(user_id=user_id, radar_id=radar_id, paper_id=p.id, action=action,
                         change="removed" if remove else "added", ref=paper_id, origin="app",
                         at=at or dt.datetime.now(dt.timezone.utc))
    s.add(row)
    s.flush()
    return {"id": row.id, "radar_id": radar_id, "paper_id": p.id, "action": action, "change": row.change, "at": row.at,
            "state": current_feedback(s, radar_id, user_id)}


def _feedback_state(s: Session, radar_id: Optional[str] = None) -> Dict[Tuple[str, str, str, Optional[str]], dt.datetime]:
    """{(radar_id, paper_id, action, user_id): when it was turned on} for every action currently on.

    Replays the append-only events in order, so a user's last change wins. Events on a paper that has since been
    merged count for the paper it merged into, so undoing works whichever ID the feedback was given under. When a
    merge moves feedback, a scan logs "removed" (old ID) and "added" (new ID) at the same instant; the feedback still
    stands, so removals are replayed first within an instant.

    ``user_id`` None is feedback from a radar's file. Scans also log the app's own feedback that way, so once anyone
    has given or undone an action on a paper in the app, the app's events alone decide it. Feedback from people who
    are no longer members doesn't count.
    """
    q = (select(m.UserFeedback.radar_id, m.UserFeedback.paper_id, m.UserFeedback.action, m.UserFeedback.change,
                m.UserFeedback.at, m.UserFeedback.user_id).where(m.UserFeedback.radar_id.isnot(None))
         .order_by(m.UserFeedback.at, (m.UserFeedback.change == "added"), m.UserFeedback.id))
    members: Dict[str, Set[str]] = {}
    mq = select(m.RadarMember.radar_id, m.RadarMember.user_id)
    if radar_id is not None:
        q, mq = q.where(m.UserFeedback.radar_id == radar_id), mq.where(m.RadarMember.radar_id == radar_id)
    for rid, uid in s.execute(mq):
        members.setdefault(rid, set()).add(uid)
    state: Dict[Tuple[str, str, str, Optional[str]], Optional[dt.datetime]] = {}
    in_app: Set[Tuple[str, str, str]] = set()
    events = s.execute(q).all()
    current = _resolve_merged(s, {e.paper_id for e in events})
    for rid, pid, action, change, at, uid in events:
        key = (rid, current[pid], action)
        if uid is None and key in in_app:
            continue
        if uid is not None:
            in_app.add(key)
            state.pop((*key, None), None)
        state[(*key, uid)] = at if change == "added" else None
    return {k: v for k, v in state.items()
            if v is not None and (k[3] is None or k[0] not in members or k[3] in members[k[0]])}


def current_feedback(s: Session, radar_id: str, user_id: Optional[str] = None) -> Dict[str, List[str]]:
    """{action: [paper_id]}: the radar's feedback as it stands now, by current paper ID (merges followed).

    Everyone's together, or only ``user_id``'s own (with the feedback file's, which belongs to no one).
    """
    out: Dict[str, Set[str]] = {a: set() for a in ACTIONS}
    for (_, pid, action, uid) in _feedback_state(s, radar_id):
        if user_id is None or uid in (None, user_id):
            out[action].add(pid)
    return {a: sorted(v) for a, v in out.items()}


def feedback_given_by(s: Session, radar_id: str, without: Optional[str] = None) -> Dict[str, Dict[str, List[str]]]:
    """{action: {paper_id: [names]}}: who gave the radar's current feedback (file feedback has no name)."""
    state = [k for k in sorted(_feedback_state(s, radar_id), key=lambda k: (k[1], k[2], k[3] or "")) if k[3] and k[3] != without]
    names = access.labels(s, {k[3] for k in state if k[3]})
    out: Dict[str, Dict[str, List[str]]] = {}
    for _, pid, action, uid in state:
        out.setdefault(action, {}).setdefault(pid, []).append(names[uid])  # type: ignore[index]
    return out


def paper_briefs(s: Session, paper_ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """Card-sized summaries (title, first authors, venue, date, identifiers, URL), keyed by paper ID."""
    if not paper_ids:
        return {}
    ids = _identifiers(s, paper_ids)
    authors: Dict[str, List[str]] = {}
    for pid, name in s.execute(select(m.PaperAuthor.paper_id, m.Author.name).join(m.Author)
                               .where(m.PaperAuthor.paper_id.in_(paper_ids)).order_by(m.PaperAuthor.position)):
        authors.setdefault(pid, []).append(name)
    out = {}
    for p in s.scalars(select(m.Paper).where(m.Paper.id.in_(paper_ids))):
        out[p.id] = {"title": p.title, "authors": authors.get(p.id, []), "venue": p.venue,
                     "earliest_public_date": p.earliest_public_date.isoformat() if p.earliest_public_date else None,
                     "url": p.url, "is_retracted": p.is_retracted, **ids.get(p.id, {})}
    return out


def library(s: Session, radar_id: Optional[str] = None, only: Optional[Set[str]] = None,
            user_id: str = LOCAL_USER) -> List[Dict[str, Any]]:
    """Papers saved by any member of the radars (in ``only``, when given), most recently saved first, with who saved them.

    Merged papers are shown under the paper they merged into.
    """
    if radar_id is not None and s.get(m.Radar, radar_id) is None:
        raise NotFound(f"radar {radar_id!r}")
    saved: Dict[Tuple[str, str], Dict[Optional[str], dt.datetime]] = {}
    for (rid, pid, action, uid), at in _feedback_state(s, radar_id).items():
        if action == "save" and (only is None or rid in only):
            saved.setdefault((rid, pid), {})[uid] = at
    briefs = paper_briefs(s, sorted({pid for _, pid in saved}))
    titles = dict(s.execute(select(m.Radar.id, m.Radar.title)).all())
    names = access.labels(s, {u for by in saved.values() for u in by if u})
    rows = [{"radar_id": rid, "radar_title": titles.get(rid), "paper_id": pid, "saved_at": max(by.values()),
             "saved_by": sorted(names[u] for u in by if u), "mine": None in by or user_id in by,
             "paper": briefs.get(pid, {})} for (rid, pid), by in saved.items()]
    return sorted(rows, key=lambda r: (r["saved_at"], r["radar_id"], r["paper_id"]), reverse=True)


# -------------------------
# Citations and Zotero (plan task 37)
# -------------------------

def citations(s: Session, paper_ids: List[str]) -> List[Any]:
    """The papers as :class:`carousel.citations.Citation`, in the order given, merges followed and repeats dropped."""
    from carousel.citations import Citation

    current = _resolve_merged(s, paper_ids)
    order = list(dict.fromkeys(current[pid] for pid in paper_ids))
    ids = _identifiers(s, order)
    authors: Dict[str, List[str]] = {}
    for pid, name in s.execute(select(m.PaperAuthor.paper_id, m.Author.name).join(m.Author)
                               .where(m.PaperAuthor.paper_id.in_(order)).order_by(m.PaperAuthor.position)):
        authors.setdefault(pid, []).append(name)
    rows = {p.id: p for p in s.scalars(select(m.Paper).where(m.Paper.id.in_(order)))}
    return [Citation.build(
        pid, title=p.title, authors=authors.get(pid, []), venue=p.venue,
        dates={"published": p.published, "first_online": p.first_online, "preprint_posted": p.preprint_posted},
        identifiers=ids.get(pid, {}), url=p.url, language=p.language, publication_types=p.publication_types or [],
        is_retracted=p.is_retracted) for pid in order if (p := rows.get(pid)) is not None]


def library_citations(s: Session, radar_id: Optional[str] = None, only: Optional[Set[str]] = None) -> List[Any]:
    return citations(s, [x["paper_id"] for x in library(s, radar_id, only)])


def run_citations(s: Session, run_id: str) -> List[Any]:
    if s.get(m.RecommendationRun, run_id) is None:
        raise NotFound(f"run {run_id!r}")
    return citations(s, list(s.scalars(select(m.RecommendationItem.paper_id).where(m.RecommendationItem.run_id == run_id)
                                       .order_by(m.RecommendationItem.rank))))


def add_zotero_seeds(s: Session, radar_id: str, client: Any, collection: Optional[str] = None) -> Dict[str, Any]:
    """Add a Zotero collection's DOIs to the radar's seed papers (a new config version when any is new)."""
    cfg = radar_config(s, radar_id)
    dois, without = client.collection_dois(collection)
    added = [d for d in dois if d not in cfg.seed_papers]
    if added:
        data = cfg.model_dump(mode="json")
        upsert_radar(s, RadarConfig.model_validate({**data, "schema_version": 2, "seed_papers": [*cfg.seed_papers, *added]}))
    return {"radar_id": radar_id, "added": added, "already_seeds": [d for d in dois if d not in added],
            "without_doi": without}


# -------------------------
# Method Transfer judgments (plan task 36)
# -------------------------

def transfer_hypotheses(s: Session, radar_id: Optional[str] = None, only: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
    """Every Method Transfer the stored runs offered, newest run first, with each annotator's latest judgment."""
    from carousel.evaluation.transfer import hypotheses
    from carousel.ranking.transfer import HYPOTHESIS_FLAG

    q = (select(m.RecommendationRun, m.RecommendationItem)
         .join(m.RecommendationItem, m.RecommendationItem.run_id == m.RecommendationRun.id)
         .where(m.RecommendationItem.flags.contains([HYPOTHESIS_FLAG])))
    jq = select(m.TransferJudgment).order_by(m.TransferJudgment.at, m.TransferJudgment.id)
    if radar_id is not None:
        _radar(s, radar_id)
        q, jq = q.where(m.RecommendationRun.radar_id == radar_id), jq.where(m.TransferJudgment.radar_id == radar_id)
    if only is not None:
        q, jq = q.where(m.RecommendationRun.radar_id.in_(only)), jq.where(m.TransferJudgment.radar_id.in_(only))
    runs: Dict[str, Dict[str, Any]] = {}
    for run, it in s.execute(q.order_by(m.RecommendationRun.executed_at.desc(), m.RecommendationRun.id, m.RecommendationItem.rank)):
        runs.setdefault(run.id, {"run_id": run.id, "radar_id": run.radar_id, "ranking_version": run.ranking_version,
                                 "ranking": run.ranking, "items": []})["items"].append(
            {"paper_id": it.paper_id, "rank": it.rank, "flags": it.flags, "components": it.features, "details": it.explanation})
    out = hypotheses(runs.values())
    by_key = {h["key"]: h for h in out}
    for j in s.scalars(jq):
        if j.hypothesis_key in by_key:  # in time order: the latest wins
            by_key[j.hypothesis_key]["judgments"][j.annotator] = {
                "judgment": j.judgment, "note": j.note, "judged_at": j.at.astimezone(dt.timezone.utc).isoformat()}
    return out


def transfer_queue(s: Session, annotator: str, radar_id: Optional[str] = None, only: Optional[Set[str]] = None) -> Dict[str, Any]:
    """What ``annotator`` can judge, in an order of their own, with only their own judgments (nobody else's)."""
    from carousel.evaluation.transfer import in_order_for

    rows = in_order_for(annotator, transfer_hypotheses(s, radar_id, only))
    items = [{**{k: h[k] for k in ("key", "radar_id", "paper_id", "title", "doi", "url", "method", "field", "question",
                                   "quote", "section")},
              **{k: (h["judgments"].get(annotator) or {}).get(k) for k in ("judgment", "note", "judged_at")}} for h in rows]
    return {"annotator": annotator, "items": items, "judged": sum(1 for x in items if x["judgment"])}


def judge_transfer(s: Session, *, key: str, annotator: str, judgment: str, note: Optional[str] = None,
                   at: Optional[dt.datetime] = None, only: Optional[Set[str]] = None) -> Dict[str, Any]:
    h = next((x for x in transfer_hypotheses(s, None, only) if x["key"] == key), None)
    if h is None:
        raise NotFound(f"method transfer {key!r}")
    row = m.TransferJudgment(
        annotator=annotator, hypothesis_key=key, radar_id=h["radar_id"], run_id=h["offers"][0]["run_id"],
        paper_id=h["paper_id"], judgment=judgment, note=(note or "").strip() or None, ranking_version=h["ranking_version"],
        transfer_version=h["transfer_version"], shared_version=h["shared_version"], at=at or dt.datetime.now(dt.timezone.utc))
    s.add(row)
    s.flush()
    return {k: getattr(row, k) for k in ("annotator", "radar_id", "run_id", "paper_id", "judgment", "note", "ranking_version",
                                         "transfer_version", "shared_version")} | {"key": key, "judged_at": row.at}


# -------------------------
# Digests (plan task 20)
# -------------------------

EMAIL = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")
MAX_DIGEST_EMAILS = 20
FEED_RUNS = 20


def clean_emails(addresses: List[str]) -> List[str]:
    """Trimmed, de-duplicated recipient addresses; raises ValueError naming any that don't look like one."""
    out: List[str] = []
    bad = []
    for a in addresses:
        a = (a or "").strip()
        if not a:
            continue
        if not EMAIL.match(a):
            bad.append(a)
        elif a.lower() not in {x.lower() for x in out}:
            out.append(a)
    if bad:
        raise ValueError("not an email address: " + ", ".join(bad))
    if len(out) > MAX_DIGEST_EMAILS:
        raise ValueError(f"at most {MAX_DIGEST_EMAILS} digest recipients per radar")
    return out


def _digest(s: Session, radar: m.Radar, run: m.RecommendationRun):
    from carousel.notifications import digest_from_run

    items = s.scalars(select(m.RecommendationItem).where(m.RecommendationItem.run_id == run.id)
                      .order_by(m.RecommendationItem.rank)).all()
    previous, arrival = arrivals(s, run)
    return digest_from_run(
        {"run_id": run.id, "radar_id": run.radar_id, "as_of": run.as_of.isoformat(), "n_candidates": run.n_candidates,
         "coverage": run.coverage, "ranking": run.ranking, "explanation_version": run.explanation_version},
        [{"rank": it.rank, "paper_id": it.paper_id, "flags": it.flags, "details": it.explanation} for it in items],
        radar_name=radar.title, arrivals=arrival if previous else None, executed_at=run.executed_at,
        app_url=os.environ.get("CAROUSEL_PUBLIC_URL"), events=list_events(s, radar.id, run.id, limit=500))


def _radar(s: Session, radar_id: str) -> m.Radar:
    radar = s.get(m.Radar, radar_id)
    if radar is None:
        raise NotFound(f"radar {radar_id!r}")
    return radar


def digest_markdown(s: Session, radar_id: str, run_id: Optional[str] = None) -> str:
    from carousel.notifications import to_markdown

    return to_markdown(_digest(s, _radar(s, radar_id), _run(s, radar_id, run_id)))


def digest_feed(s: Session, radar_id: str) -> str:
    """RSS over the radar's last :data:`FEED_RUNS` runs, each paper once (from the run that first recommended it)."""
    from carousel.notifications import to_rss

    radar = _radar(s, radar_id)
    runs = s.scalars(select(m.RecommendationRun).where(m.RecommendationRun.radar_id == radar_id)
                     .order_by(m.RecommendationRun.executed_at.desc()).limit(FEED_RUNS)).all()
    base = os.environ.get("CAROUSEL_PUBLIC_URL")
    return to_rss([_digest(s, radar, r) for r in runs], radar_id=radar_id, radar_name=radar.title,
                  link=f"{base.rstrip('/')}/?radar={radar_id}" if base else None)


def _record(s: Session, radar_id: str, run_id: str, channel: str, status: str, details: Dict[str, Any],
            at: Optional[dt.datetime]) -> m.DigestRun:
    row = m.DigestRun(radar_id=radar_id, run_id=run_id, channel=channel, delivery_status=status, details=details,
                      **({"generated_at": at} if at else {}))
    s.add(row)
    s.flush()
    return row


def send_digest_emails(s: Session, radar_id: str, run_id: Optional[str] = None, *, settings: Any = None,
                       transport: Any = None, at: Optional[dt.datetime] = None) -> List[Dict[str, Any]]:
    """Email the run's digest (latest by default) to each of the radar's recipients, recording every attempt."""
    from carousel.notifications import DeliveryError, SmtpSettings, send_email, to_email

    radar = _radar(s, radar_id)
    run = _run(s, radar_id, run_id)
    digest = _digest(s, radar, run)
    try:
        settings = settings or SmtpSettings.from_env()
        config_error = None
    except DeliveryError as exc:
        config_error = str(exc)
    rows = []
    for addr in radar.digest_emails or []:
        try:
            if config_error:
                raise DeliveryError(config_error)
            send_email(to_email(digest, sender=settings.sender, recipient=addr), settings, transport)
            rows.append(_record(s, radar_id, run.id, "email", "delivered", {"recipient": addr}, at))
        except DeliveryError as exc:
            rows.append(_record(s, radar_id, run.id, "email", "failed", {"recipient": addr, "error": str(exc)}, at))
    return [_delivery(r) for r in rows]


def deliver_digests(s: Session, radar_id: str, run_id: str, *, settings: Any = None, transport: Any = None,
                    at: Optional[dt.datetime] = None) -> List[Dict[str, Any]]:
    """What a scan produces: the run's Markdown digest, the updated RSS feed, and an email per recipient.

    Every delivery is recorded in ``digest_runs``, failures included (with the reason); a failure never
    stops the others.
    """
    rows = []
    for channel, render in (("markdown", lambda: digest_markdown(s, radar_id, run_id)),
                            ("rss", lambda: digest_feed(s, radar_id))):
        try:
            rows.append(_delivery(_record(s, radar_id, run_id, channel, "delivered", {"content": render()}, at)))
        except Exception as exc:  # a rendering bug must not hide the other digests
            rows.append(_delivery(_record(s, radar_id, run_id, channel, "failed",
                                          {"error": f"{type(exc).__name__}: {exc}"}, at)))
    return rows + send_digest_emails(s, radar_id, run_id, settings=settings, transport=transport, at=at)


def _delivery(r: m.DigestRun) -> Dict[str, Any]:
    d = r.details or {}
    return {"id": r.id, "radar_id": r.radar_id, "run_id": r.run_id, "channel": r.channel, "status": r.delivery_status,
            "generated_at": r.generated_at, "recipient": d.get("recipient"), "error": d.get("error"),
            "characters": len(d["content"]) if "content" in d else None}


def digest_deliveries(s: Session, radar_id: str, limit: int = 30) -> List[Dict[str, Any]]:
    _radar(s, radar_id)
    rows = s.scalars(select(m.DigestRun).where(m.DigestRun.radar_id == radar_id)
                     .order_by(m.DigestRun.generated_at.desc(), m.DigestRun.id.desc()).limit(limit)).all()
    return [_delivery(r) for r in rows]


# -------------------------
# Research Delta events (plan task 21)
# -------------------------

def _event_label(e: m.ResearchEvent) -> str:
    return e.type if e.type == "new_publication" else (e.kind or e.type)


def event_counts(s: Session, run_id: str) -> Dict[str, int]:
    """Events a run produced, by label: new_publication, retraction, correction, new_version, ..."""
    out: Dict[str, int] = {}
    for e in s.scalars(select(m.ResearchEvent).where(m.ResearchEvent.run_id == run_id)):
        out[_event_label(e)] = out.get(_event_label(e), 0) + 1
    return dict(sorted(out.items()))


def list_events(s: Session, radar_id: str, run_id: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
    """The radar's events, newest first, each with the paper it is about and the evidence it rests on."""
    _radar(s, radar_id)
    q = (select(m.ResearchEvent, m.Paper).join(m.Paper, m.Paper.id == m.ResearchEvent.paper_id, isouter=True)
         .where(m.ResearchEvent.radar_id == radar_id))
    if run_id:
        q = q.where(m.ResearchEvent.run_id == run_id)
    rows = s.execute(q.order_by(m.ResearchEvent.date.desc(), m.ResearchEvent.type, m.ResearchEvent.kind,
                                m.ResearchEvent.id).limit(limit)).all()
    return [_event_out(s, e, p) for e, p in rows]


TOPIC_EVENT_TYPES = ("topic_acceleration", "new_methodological_connection", "research_landscape_shift")


def _findings(s: Session, paper_id: str, n: int = 2) -> List[Dict[str, Any]]:
    """The first findings of the paper's newest grounded extraction, each with its quote and section."""
    e = s.scalars(select(m.PaperExtraction).where(m.PaperExtraction.paper_id == paper_id)
                  .order_by(m.PaperExtraction.created_at.desc(), m.PaperExtraction.id.desc())).first()
    if e is None:
        return []
    sections = {p["id"]: p["section"] for p in e.passages}
    claims = ((e.fields or {}).get("findings") or {}).get("claims") or []
    return [{"text": c["text"], "quote": c["evidence"][0]["quote"], "passage_id": c["evidence"][0]["passage_id"],
             "section": sections.get(c["evidence"][0]["passage_id"]), "provider": e.provider,
             "coverage": (e.coverage or {}).get("scope")} for c in claims[:n] if c.get("evidence")]


def _event_findings(s: Session, e: m.ResearchEvent, p: Optional[m.Paper]) -> List[Dict[str, Any]]:
    if e.type == "scientific_evidence_update":  # the findings it was derived from, not the newest extraction's
        ev = e.evidence or {}
        return [{**{k: f.get(k) for k in ("text", "quote", "passage_id", "section")},
                 "provider": (ev.get("extraction") or {}).get("provider"), "coverage": ev.get("coverage")}
                for f in ev.get("findings") or []]
    return _findings(s, p.id) if p is not None and e.type == "new_publication" else []


def _event_out(s: Session, e: m.ResearchEvent, p: Optional[m.Paper]) -> Dict[str, Any]:
    doi = _identifiers(s, [p.id]).get(p.id, {}).get("doi") if p else None
    if e.type in TOPIC_EVENT_TYPES:
        papers = list((e.evidence or {}).get("papers") or [])
        title = (e.evidence or {}).get("title") or None
    else:
        papers = [{"paper_id": p.id, "title": p.title, "doi": doi,
                   "earliest_public_date": p.earliest_public_date.isoformat() if p.earliest_public_date else None}] if p else []
        title = None
    return {
        "event_id": e.event_key or str(e.id), "type": e.type, "kind": e.kind, "radar_id": e.radar_id, "run_id": e.run_id,
        "date": e.date, "paper_id": e.paper_id, "title": title or (p.title if p else None),
        "venue": p.venue if p else None, "earliest_public_date": p.earliest_public_date if p else None, "doi": doi,
        "url": p.url if p else None, "is_retracted": p.is_retracted if p else None, "evidence": e.evidence,
        "events_version": e.events_version, "papers": papers,
        "findings": _event_findings(s, e, p),
    }


def get_event(s: Session, event_id: str) -> Dict[str, Any]:
    row = s.execute(select(m.ResearchEvent, m.Paper).join(m.Paper, m.Paper.id == m.ResearchEvent.paper_id, isouter=True)
                    .where(m.ResearchEvent.event_key == event_id)).first()
    if row is None:
        raise NotFound(f"event {event_id!r}")
    return _event_out(s, *row)


# -------------------------
# Topics (plan task 24)
# -------------------------

def radar_topics(s: Session, radar_id: str, version: Optional[str] = None) -> Dict[str, Any]:
    """A radar's topic model (the active one, or ``version``): topics with sizes and the refit mapping."""
    _radar(s, radar_id)
    q = select(m.TopicModel).where(m.TopicModel.radar_id == radar_id)
    q = q.where(m.TopicModel.classifier_version == version) if version else q.where(m.TopicModel.active.is_(True))
    model = s.scalars(q).first()
    if model is None:
        raise NotFound(f"topic model for radar {radar_id!r}" + (f" version {version!r}" if version else "")
                       + " (a radar's first model is fitted once its scans have found enough papers)")
    topics = s.scalars(select(m.Topic).where(m.Topic.classifier_version == model.classifier_version)
                       .order_by(m.Topic.size.desc(), m.Topic.topic_key)).all()
    assigned = dict(s.execute(select(m.PaperTopic.topic_id, func.count()).where(
        m.PaperTopic.topic_id.in_([t.id for t in topics])).group_by(m.PaperTopic.topic_id)).all())
    mapping = s.scalars(select(m.TopicMapping).where(m.TopicMapping.to_version == model.classifier_version)
                        .order_by(m.TopicMapping.relation, m.TopicMapping.from_topic, m.TopicMapping.to_topic)).all()
    versions = s.scalars(select(m.TopicModel.classifier_version).where(m.TopicModel.radar_id == radar_id)
                         .order_by(m.TopicModel.fitted_at)).all()
    return {
        "radar_id": radar_id, "classifier_version": model.classifier_version, "embedder": model.embedder,
        "fitted_at": model.fitted_at, "active": model.active, "previous_version": model.previous_version,
        "k": model.params.get("k"), "silhouette": model.params.get("silhouette", {}), "versions": list(versions),
        "topics": [{"topic_id": t.topic_key, "label": t.label, "key_terms": t.key_terms, "fit_size": t.size,
                    "papers": int(assigned.get(t.id, 0))} for t in topics],
        "mapping": [{"relation": x.relation, "from_topic": x.from_topic, "to_topic": x.to_topic,
                     "shared_members": x.shared_members, "centroid_similarity": x.centroid_similarity} for x in mapping],
    }


def _pg_topic_papers(s: Session, version: str):
    """Topic papers for the duplicate check: (paper_id, work key), a work key shared by linked versions."""
    def lookup(topic_key: str, start: dt.date, end: dt.date) -> List[Tuple[str, str]]:
        ids = list(s.scalars(select(m.PaperTopic.paper_id).join(m.Topic, m.Topic.id == m.PaperTopic.topic_id)
                             .join(m.Paper, m.Paper.id == m.PaperTopic.paper_id)
                             .where(m.Topic.classifier_version == version, m.Topic.topic_key == topic_key,
                                    m.Paper.earliest_public_date >= start, m.Paper.earliest_public_date <= end)))
        links: Dict[str, List[str]] = {}
        for pid, other in s.execute(select(m.PaperVersion.paper_id, m.PaperVersion.related_paper_id).where(
                m.PaperVersion.paper_id.in_(ids), m.PaperVersion.version_type.in_(("preprint", "published")))):
            links.setdefault(pid, []).append(other)
        return [(pid, sorted([pid] + links.get(pid, []))[0]) for pid in ids]
    return lookup


def _observation_rows(s: Session, radar_id: str, version: Optional[str], source: Optional[str]) -> List[Dict[str, Any]]:
    q = select(m.TopicObservation).where(m.TopicObservation.radar_id == radar_id)
    if version:
        q = q.where(m.TopicObservation.classifier_version == version)
    if source:
        q = q.where(m.TopicObservation.source == source)
    return [{"source": o.source, "topic_id": o.topic_key, "period_start": o.window_start.isoformat(),
             "classifier_version": o.classifier_version,
             "period_end": o.window_end.isoformat(), "count": o.count, "status": o.status,
             "observed_at": o.observed_at.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")}
            for o in s.scalars(q)]


def topic_trends(s: Session, radar_id: str, as_of: Optional[dt.datetime] = None,
                 source: Optional[str] = None) -> Dict[str, Any]:
    """The trend model over each source's observations as known at ``as_of`` (raises TrendsUnavailable)."""
    from carousel.intelligence.checks import checked_trends

    model = radar_topics(s, radar_id)
    as_of = as_of or dt.datetime.now(dt.timezone.utc)
    version = model["classifier_version"]
    rows = _observation_rows(s, radar_id, version, source)
    all_rows = _observation_rows(s, radar_id, None, source)
    cutoff = as_of.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    sources = sorted({r["source"] for r in rows if r["observed_at"] <= cutoff})  # only what was known then
    labels = {t["topic_id"]: t["label"] for t in model["topics"]}
    reports = []
    for src in sources:
        rep = checked_trends(rows, list(labels), src, as_of, classifier_version=version, all_rows=all_rows,
                             topic_papers=_pg_topic_papers(s, version))
        for t in rep["topics"]:
            t["label"] = labels.get(t["topic_id"])
        reports.append(rep)
    return {"radar_id": radar_id, "classifier_version": model["classifier_version"], "as_of": as_of, "reports": reports,
            "fitted_at": model["fitted_at"], "previous_version": model["previous_version"], "versions": model["versions"]}


def topic_series(s: Session, radar_id: str, as_of: Optional[dt.datetime] = None,
                 source: Optional[str] = None) -> Dict[str, Any]:
    """Each topic's weekly counts and the field denominator, as known at ``as_of`` (default: now)."""
    from carousel.intelligence.observations import FIELD, counts_as_of, series

    model = radar_topics(s, radar_id)
    as_of = as_of or dt.datetime.now(dt.timezone.utc)
    rows = _observation_rows(s, radar_id, model["classifier_version"], source)
    known = counts_as_of(rows, as_of)
    sources = sorted({k[0] for k in known})
    return {
        "radar_id": radar_id, "classifier_version": model["classifier_version"], "as_of": as_of, "sources": sources,
        "field": {src: [{"week": w.isoformat(), "count": r["count"], "observed_at": r["observed_at"]}
                        for (sr, tp, w), r in sorted(known.items()) if sr == src and tp == FIELD] for src in sources},
        "topics": [{"topic_id": t["topic_id"], "label": t["label"],
                    "series": {src: series(known, src, t["topic_id"]) for src in sources}} for t in model["topics"]],
    }


def radar_graph(s: Session, radar_id: str, run_id: Optional[str] = None, as_of: Optional[dt.datetime] = None) -> Dict[str, Any]:
    """Explore: a run's papers and the radar's anchors, linked by stored citations (as observed by ``as_of``)."""
    from carousel.core.identifiers import try_normalize
    from carousel.search.explore import build_subgraph

    as_of = as_of or dt.datetime.now(dt.timezone.utc)
    _radar(s, radar_id)
    q = select(m.RecommendationRun).where(m.RecommendationRun.radar_id == radar_id, m.RecommendationRun.executed_at <= as_of)
    q = q.where(m.RecommendationRun.id == run_id) if run_id else q.order_by(m.RecommendationRun.executed_at.desc())
    run = s.scalars(q).first()
    roles: Dict[str, set] = {}
    ranks: Dict[str, int] = {}
    if run is not None:
        for rank, pid in s.execute(select(m.RecommendationItem.rank, m.RecommendationItem.paper_id)
                                   .where(m.RecommendationItem.run_id == run.id)):
            roles.setdefault(pid, set()).add("recommended")
            ranks[pid] = rank
    try:
        seeds = [d for d in (try_normalize("doi", x) for x in radar_config(s, radar_id).seed_papers) if d]
    except NotFound:
        seeds = []
    for pid in s.scalars(select(m.PaperIdentifier.paper_id).where(m.PaperIdentifier.identifier_type == "doi",
                                                                   m.PaperIdentifier.value.in_(seeds))):
        roles.setdefault(pid, set()).add("seed")
    fb = current_feedback(s, radar_id)
    for action, role in (("save", "saved"), ("relevant", "relevant")):
        for pid in fb.get(action, []):
            roles.setdefault(pid, set()).add(role)
    ids = sorted(roles)
    idents = _identifiers(s, ids)
    papers = {p.id: p for p in s.scalars(select(m.Paper).where(m.Paper.id.in_(ids)))}
    model = s.scalars(select(m.TopicModel).where(m.TopicModel.radar_id == radar_id, m.TopicModel.active.is_(True))).first()
    topics: Dict[str, str] = {}
    assigned: Dict[str, str] = {}
    if model is not None:
        by_id = {t.id: t for t in s.scalars(select(m.Topic).where(m.Topic.classifier_version == model.classifier_version))}
        topics = {t.topic_key: t.label for t in by_id.values() if t.topic_key}
        for pid, tid in s.execute(select(m.PaperTopic.paper_id, m.PaperTopic.topic_id)
                                  .where(m.PaperTopic.paper_id.in_(ids), m.PaperTopic.topic_id.in_(list(by_id)))):
            assigned[pid] = by_id[tid].topic_key  # type: ignore[assignment]
    nodes = [{"paper_id": pid, "title": papers[pid].title, "doi": idents.get(pid, {}).get("doi"),
              "work": idents.get(pid, {}).get("openalex"), "roles": sorted(roles[pid]), "rank": ranks.get(pid),
              "date": papers[pid].earliest_public_date.isoformat() if papers[pid].earliest_public_date else None,
              "topic_id": assigned.get(pid)} for pid in ids if pid in papers]
    works = [n["work"] for n in nodes if n["work"]]
    edges = [{"citing": e.citing, "cited": e.cited,
              "observed_at": e.observed_at.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")}
             for e in s.scalars(select(m.CitationEdge).where(m.CitationEdge.observed_at <= as_of,
                                                             (m.CitationEdge.citing.in_(works)) | (m.CitationEdge.cited.in_(works))))]
    return build_subgraph(nodes, edges, topics, radar_id=radar_id, run_id=run.id if run else None, as_of=as_of,
                          classifier_version=model.classifier_version if model else None)
