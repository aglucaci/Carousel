"""Scientific question tracking: ``scientific_evidence_update`` events (plan task 42; a research feature, off by default).

With ``question_tracking: true``, a radar's ``research_question`` is compared
with what each **new publication** (task 21's event) reports finding. When a
finding from the paper's grounded extraction names enough of the question's
terms, the run gets one event for that paper, with the authors' own sentence
quoted and its section.

**What it does not say.** The event means "this new paper reports something on
your question's subject". It does not say whether the finding supports,
contradicts, or answers the question: stance and contradiction labels are
deliberately excluded (spec §13).

**The rule** (:data:`QUESTION_VERSION`) is lexical, so a reader can check it:

- the question's terms are its content words, lightly stemmed, without
  question words and generic research words (:func:`question_terms`);
- a finding's quote must name at least :data:`MIN_IN_QUOTE` of them, and the
  quote and the paper's title together at least half (at most
  :data:`MAX_NEEDED`; a long question is not expected to be covered whole).

Synonyms are therefore missed; the matched terms are part of the evidence.

**Reproducible.** The scan stores, with the run, the question and which stored
extraction of each recommended paper it read (:func:`question_inputs`).
:func:`question_events_for_run` is computed from those stored rows only, so it
gives the same events again later, whatever the radar's question is by then
and whatever else has been extracted. Only the local rule-based extraction of
public text is read: text a user supplied never reaches an event.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence

from carousel.core.text import search_tokens
from carousel.intelligence.events import events_for_run
from carousel.summarization.grounding import verify_quote

QUESTION_VERSION = "question-1"
EVENT_TYPE = "scientific_evidence_update"
MIN_IN_QUOTE = 2
MAX_NEEDED = 4
MAX_FINDINGS = 3

_GENERIC = frozenset(search_tokens(
    "what which who whom whose when where why how whether do does did done can could will would shall should may might must "
    "have has had be been being was were am there here it they them we us our you your i me my any some all most more less "
    "much many few other another each every either both not no than then so such but if about against across over under "
    "out up down new novel current currently recent recently best better good important matter matters play role affect "
    "affects cause causes change changes influence effect effects find findings finding result results method methods "
    "approach approaches study studies research evidence question data analysis paper papers work show shows shown "
    "possible potential different main key make makes need needs help helps improve explain understand know known"))


def question_terms(question: str) -> List[str]:
    """The question's content words (stemmed), in order, each once."""
    return list(dict.fromkeys(t for t in search_tokens(question) if t not in _GENERIC and (len(t) > 1 or t.isdigit())))


def terms_needed(terms: Sequence[str]) -> int:
    """How many of the question's terms a finding and its paper's title must name together."""
    return min(len(terms), MAX_NEEDED, max(MIN_IN_QUOTE, math.ceil(len(terms) / 2)))


def match(terms: Sequence[str], quote: str, title: Optional[str]) -> Optional[Dict[str, List[str]]]:
    """Which terms the quote names (and the title adds), or None when that is too few to address the question."""
    if not terms:
        return None
    q, t = set(search_tokens(quote)), set(search_tokens(title))
    in_quote = [x for x in terms if x in q]
    in_title = [x for x in terms if x in t and x not in q]
    if len(in_quote) < min(MIN_IN_QUOTE, len(terms)) or len(in_quote) + len(in_title) < terms_needed(terms):
        return None
    return {"in_quote": in_quote, "in_title": in_title}


def question_inputs(store: Any, question: str, paper_ids: Sequence[str]) -> Dict[str, Any]:
    """What a run's question events are derived from: the question, and the extraction of each paper (by its key)."""
    from carousel.summarization import RuleBasedProvider
    from carousel.summarization.extract import gather
    from carousel.summarization.schema import SCHEMA_VERSION, input_hash

    provider = RuleBasedProvider()
    refs = {}
    for pid in paper_ids:
        digest = input_hash(gather(store, pid)["passages"])
        if store.get_extraction(pid, provider.name, provider.model_version, SCHEMA_VERSION, digest) is not None:
            refs[pid] = {"provider": provider.name, "model_version": provider.model_version,
                         "schema_version": SCHEMA_VERSION, "input_sha256": digest}
    return {"version": QUESTION_VERSION, "question": " ".join(question.split()), "extractions": refs}


def question_events_for_run(store: Any, run_id: str) -> List[Dict[str, Any]]:
    """The run's ``scientific_evidence_update`` events, from stored rows only (none when tracking was off)."""
    run = store.get_run(run_id)
    if run is None:
        raise KeyError(run_id)
    inputs: Mapping[str, Any] = (run.get("ranking") or {}).get("question_tracking") or {}
    terms = question_terms(inputs.get("question") or "")
    if not terms:
        return []
    refs = {store.resolve(pid): ref for pid, ref in inputs["extractions"].items()}
    out = []
    for pub in events_for_run(store, run_id):
        ref = refs.get(pub["paper_id"]) if pub["type"] == "new_publication" else None
        e = store.get_extraction(pub["paper_id"], ref["provider"], ref["model_version"], ref["schema_version"],
                                 ref["input_sha256"]) if ref else None
        if e is None or e.private:
            continue
        passages = {p.id: p for p in e.passages}
        findings = []
        for claim in e.fields["findings"].claims:
            for ev in claim.evidence:
                found = match(terms, ev.quote, pub["title"])
                if found and verify_quote(ev.passage_id, ev.quote, passages):
                    findings.append({"text": claim.text, "quote": ev.quote, "passage_id": ev.passage_id,
                                     "section": passages[ev.passage_id].section, **found})
                    break
        if not findings:
            continue
        findings.sort(key=lambda f: -len(f["in_quote"]))  # stable: the paper's own order within ties
        key = json.dumps([EVENT_TYPE, run["radar_id"], run_id, pub["paper_id"]])
        out.append({
            "event_id": "ev_" + hashlib.sha256(key.encode()).hexdigest()[:16], "type": EVENT_TYPE, "kind": None,
            "radar_id": run["radar_id"], "run_id": run_id, "paper_id": pub["paper_id"], "date": pub["date"],
            "events_version": QUESTION_VERSION, "title": pub["title"],
            "evidence": {
                "run_id": run_id, "new_publication_event": pub["event_id"], "question": inputs["question"],
                "question_terms": terms, "terms_needed": terms_needed(terms), "findings": findings[:MAX_FINDINGS],
                "extraction": dict(ref), "coverage": e.coverage.scope, "doi": pub["evidence"].get("doi"),
                "rule": "a new publication whose reported finding names the question's terms; not whether it supports, "
                        "contradicts, or answers the question",
            },
        })
    return out


__all__ = ["EVENT_TYPE", "QUESTION_VERSION", "match", "question_events_for_run", "question_inputs", "question_terms",
           "terms_needed"]
