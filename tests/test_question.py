"""Scientific question tracking (plan task 42): events from stored findings only, quoted, and off by default."""

import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from carousel import Radar
from carousel.core.config import RadarConfig
from carousel.database import PaperStore
from carousel.intelligence.question import match, question_events_for_run, question_terms, terms_needed
from carousel.notifications.digest import digest_from_run, to_markdown
from carousel.summarization import RuleBasedProvider, extract_paper
from carousel.summarization.passages import normalized
from test_events import Scripted, rec

UTC = dt.timezone.utc
QUESTION = "Which influenza lineages escape current vaccines?"
BASE = {"radar_id": "drift", "radar_name": "Drift", "sources": ["pubmed"], "queries": ["antigenic drift"],
        "filters": {"date_range": "last_30_days"}, "research_question": QUESTION}
HIT = "We found that two H3N2 lineages escape neutralization by the 2026 vaccine."


def scan(d, cfg, abstract=HIT):
    """A baseline scan, then one with a paper on the question and one that is not."""
    src, db = Scripted(), Path(d) / "s.db"
    radar = Radar(RadarConfig.model_validate(cfg), store=db, feedback_path=Path(d) / "f.yml")
    old, off = rec("1", "in clade 2a", "2026-11-01"), rec("3", "in swine", "2026-11-12")
    hit = rec("2", "of influenza", "2026-11-15").model_copy(update={"abstract": "Background is known. " + abstract})
    off = off.model_copy(update={"abstract": "We found that temperature alters replication in cell culture."})
    for day, records in ((10, [old]), (20, [old, hit, off])):
        src.records = records
        res = radar.scan(as_of=dt.date(2026, 11, day), observed_at=dt.datetime(2026, 11, day, 6, tzinfo=UTC),
                         connectors={"pubmed": src}, embedder="hashing", top_n=10)
    return db, res


def tracked(st, run_id=None):
    return [e for e in st.events(run_id=run_id) if e["type"] == "scientific_evidence_update"]


class MatchTests(unittest.TestCase):
    def test_terms_and_rule(self) -> None:
        self.assertEqual(question_terms(QUESTION), ["influenza", "lineage", "escape", "vaccine"])
        self.assertEqual(question_terms("What new methods and findings matter?"), [])
        terms = question_terms(QUESTION)
        self.assertEqual(terms_needed(terms), 2)
        self.assertEqual(match(terms, "Two lineages escape.", "Influenza"), {"in_quote": ["lineage", "escape"], "in_title": ["influenza"]})
        self.assertIsNone(match(terms, "One lineage grew.", "Influenza vaccine escape"))  # the finding itself must be on it
        self.assertEqual(terms_needed([str(i) for i in range(30)]), 4)

    def test_config(self) -> None:
        plain = RadarConfig.model_validate(BASE)
        self.assertFalse(plain.question_tracking)
        # A radar that doesn't use the feature keeps the hash it had before the field existed.
        old = {k: v for k, v in plain.model_dump(mode="json").items() if k != "question_tracking"}
        import hashlib

        want = hashlib.sha256(json.dumps(old, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:12]
        self.assertEqual(plain.config_hash(), want)
        self.assertNotEqual(RadarConfig.model_validate({**BASE, "question_tracking": True}).config_hash(), want)
        for q in ("", "What is new?"):
            with self.assertRaisesRegex(ValueError, "research_question"):
                RadarConfig.model_validate({**BASE, "research_question": q, "question_tracking": True})


class ScanTests(unittest.TestCase):
    def test_event_quotes_the_paper(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            db, res = scan(d, {**BASE, "question_tracking": True})
            with PaperStore(db) as st:
                (e,) = tracked(st)
                self.assertEqual(e["paper_id"], st.find_source("pubmed", "2").paper_id)
                f = e["evidence"]["findings"][0]
                self.assertEqual((e["evidence"]["question"], f["section"] != ""), (QUESTION, True))
                self.assertIn(normalized(f["quote"]).strip(" ."), normalized(st.get(e["paper_id"]).abstract))
                self.assertEqual(f["in_quote"], ["lineage", "escape", "vaccine"])
                self.assertIn("not whether it supports", e["evidence"]["rule"])
                run = st.get_run(res.run_id)
                text = to_markdown(digest_from_run(run, run["items"], radar_name="Drift", arrivals=None,
                                                   executed_at=dt.datetime(2026, 11, 20, tzinfo=UTC), events=st.events(run_id=res.run_id)))
                self.assertIn("## New findings on your question", text)
                self.assertIn("lineages escape neutralization", text)

    def test_recomputed_identically_whatever_happened_since(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            db, res = scan(d, {**BASE, "question_tracking": True})
            with PaperStore(db) as st:
                before = tracked(st)
                pid = before[0]["paper_id"]
                # Later: the same text is extracted again, and text the user supplied is read (private).
                extract_paper(st, pid, RuleBasedProvider(), refresh=True)
                extract_paper(st, pid, RuleBasedProvider(), user_text="We found that SECRET influenza lineages escape the vaccine.")
                st.db.execute("DELETE FROM research_events WHERE type = 'scientific_evidence_update'")
                again = [e for r in st.list_runs("drift") for e in question_events_for_run(st, r["run_id"])]
                self.assertEqual(again, [{k: e[k] for k in again[0]} for e in before])
                self.assertNotIn("SECRET", json.dumps(again))

    def test_served_by_the_api(self) -> None:
        import os

        url = os.environ.get("CAROUSEL_TEST_DATABASE_URL")
        if not url:
            self.skipTest("set CAROUSEL_TEST_DATABASE_URL")
        from sqlalchemy.orm import Session

        from carousel.api import schemas, services
        from carousel.database import importer, postgres

        postgres.downgrade(url)
        postgres.upgrade(url)
        engine = postgres.engine(url)
        self.addCleanup(engine.dispose)
        with tempfile.TemporaryDirectory() as d:
            db, _ = scan(d, {**BASE, "question_tracking": True})
            importer.import_store(db, engine)
        with Session(engine) as s:
            (e,) = [x for x in services.list_events(s, "drift") if x["type"] == "scientific_evidence_update"]
            out = schemas.EventOut.model_validate(services.get_event(s, e["event_id"]))
        self.assertIn("lineages escape", out.findings[0]["quote"])
        self.assertEqual((out.findings[0]["provider"], len(out.papers)), ("rules", 1))

    def test_off_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            db, res = scan(d, BASE)
            with PaperStore(db) as st:
                self.assertEqual(tracked(st), [])
                self.assertEqual(question_events_for_run(st, res.run_id), [])
                self.assertTrue(st.events())  # the other events are as before
                self.assertNotIn("question_tracking", st.get_run(res.run_id)["ranking"])

    def test_no_event_without_a_finding_on_the_question(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            db, _ = scan(d, {**BASE, "question_tracking": True}, abstract="We found that lineage A spread quickly in spring.")
            with PaperStore(db) as st:
                self.assertEqual(tracked(st), [])


if __name__ == "__main__":
    unittest.main()
