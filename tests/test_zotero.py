"""Citation export and Zotero (plan task 37). No network: a fake Zotero keeps items and versions as the API does."""

import contextlib
import datetime as dt
import io
import json
import logging
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import bibtexparser
import rispy

from carousel import cli
from carousel.citations import Citation, render, split_name, to_csl
from carousel.connectors import ConnectorError, HttpClient, RecordingTransport, Response
from carousel.connectors.base import Transport
from carousel.core.config import load_radar
from carousel.core.paper import CanonicalPaper, SourceRecord
from carousel.database import PaperStore
from carousel.integrations.zotero import ZoteroClient, ZoteroError, ZoteroNotConfigured, ZoteroSettings, to_item
from carousel.integrations.zotero_seeds import add_seed_papers

KEY = "fakeZoteroKey0123456789ab"
COLL = "ABCD2345"
NOW = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)


def paper(n, **kw):
    rec = SourceRecord(**{"source": "pubmed", "source_id": str(n), "identifiers": {"pmid": str(n), "doi": f"10.5555/p_{n}"},
                          "title": f"Paper {n}", "authors": [{"name": "Ana Silva"}], "venue": "Virus Evolution",
                          "dates": {"published": "2026-11-03"}, "first_seen": NOW, "last_verified": NOW, **kw})
    return CanonicalPaper.from_records(f"cp_{n}", [rec])


ARTICLE = Citation.from_paper(paper(
    1, title="Escape & drift of <i>H3N2</i>: 50% {more} at p < 0.05", venue="Virus & Evolution",
    authors=[{"name": "Ana M. van der Berg"}, {"name": "Smith JA"}, {"name": "WHO Flu Consortium"}, {"name": "José Núñez Jr."}]))
PREPRINT = Citation.from_paper(paper(
    2, title="Antigenic maps", identifiers={"arxiv": "2611.01234"}, publication_types=["preprint"], venue="arXiv",
    dates={"preprint_posted": "2026-11"}))
RETRACTED = Citation.from_paper(paper(3, is_retracted=True, title="Antigenic maps", dates={"published": "2026"}))


class FakeZotero(Transport):
    """The parts of the Zotero Web API v3 a push and an import use, with library versions and 412s."""

    def __init__(self, items=(), collections=(COLL,)):
        self.version = 10
        self.items = {}
        self.collections = set(collections)
        self.requests = []
        self.before_write = None  # called once before the next write (another client changing the library)
        self.lose_answer = False  # apply the next write, then answer 503
        for data in items:
            self.add(dict(data))

    def add(self, data):
        self.version += 1
        key = data.get("key") or f"ITEM{len(self.items):04d}"
        self.items[key] = {"collections": [], **self.items.get(key, {}), **data, "key": key, "version": self.version}
        return key

    def send(self, request):
        self.requests.append(request)
        head = {"last-modified-version": str(self.version)}
        if dict(request.secret_headers).get("Zotero-API-Key") != KEY:
            return Response(403, b"Forbidden", head)
        path = re.sub(r"^https://api.zotero.org/users/42/", "", request.url)
        if request.method == "GET":
            c = re.match(r"collections/(\w+)", path)
            if c and c.group(1) not in self.collections:
                return Response(404, b"Collection not found", head)
            if c and not path.endswith("/items/top"):
                return Response(200, b"{}", head)
            rows = [x for x in self.items.values() if not c or c.group(1) in x["collections"]]
            p = dict(request.params)
            rows = rows[int(p["start"]):int(p["start"]) + int(p["limit"])]
            return Response(200, json.dumps([{"key": x["key"], "data": x} for x in rows]).encode(), head)
        if self.before_write:
            self.before_write()
            self.before_write = None
        if int(dict(request.headers)["If-Unmodified-Since-Version"]) != self.version:
            return Response(412, b"Library has been modified since specified version", head)
        ok, failed = {}, {}
        for i, data in enumerate(json.loads(request.body())):
            if data.get("title") == "Refuse me":
                failed[str(i)] = {"code": 400, "message": "'title' is refused"}
            else:
                ok[str(i)] = self.add(data)
        if self.lose_answer:
            self.lose_answer = False
            return Response(503, b"")
        return Response(200, json.dumps({"success": ok, "failed": failed}).encode(),
                        {"last-modified-version": str(self.version)})


def client(fake, collection=COLL, key=KEY):
    return ZoteroClient(ZoteroSettings(key, "users/42", collection), HttpClient(fake, sleep=lambda s: None))


class CitationTests(unittest.TestCase):
    def test_names(self) -> None:
        for name, want in {
            "Ana M. van der Berg": {"family": "van der Berg", "given": "Ana M."},
            "Smith JA": {"family": "Smith", "given": "JA"}, "J. A. Smith": {"family": "Smith", "given": "J. A."},
            "Martin Luther King Jr.": {"family": "King", "given": "Martin Luther", "suffix": "Jr."},
            "WHO Flu Consortium": {"literal": "WHO Flu Consortium"}, "Plato": {"literal": "Plato"},
            "Silva, Ana": {"family": "Silva", "given": "Ana"},
        }.items():
            self.assertEqual(split_name(name), want)

    def test_bibtex_round_trip(self) -> None:
        db = bibtexparser.loads(render([ARTICLE, PREPRINT, RETRACTED], "bibtex"))
        self.assertEqual(len(db.entries), 3)
        a, p, r = db.entries
        self.assertEqual((a["ENTRYTYPE"], a["year"], a["month"], a["doi"]), ("article", "2026", "11", "10.5555/p_1"))
        self.assertEqual(a["title"], r"{Escape \& drift of H3N2: 50\% \{more\} at p < 0.05}")
        self.assertEqual(a["author"].split(" and "), ["van der Berg, Ana M.", "Smith, JA", "{WHO Flu Consortium}", "Núñez, Jr., José"])
        self.assertEqual((p["ENTRYTYPE"], p["eprint"], p["archiveprefix"], p["note"]), ("misc", "2611.01234", "arXiv", "Preprint"))
        self.assertIn("Retracted", r["note"])
        self.assertEqual((p["ID"], r["ID"]), ("silva2026antigenic", "silva2026antigenicb"))

    def test_ris_round_trip(self) -> None:
        a, p, r = rispy.loads(render([ARTICLE, PREPRINT, RETRACTED], "ris"))
        self.assertEqual((a["type_of_reference"], a["title"], a["doi"], a["year"]),
                         ("JOUR", "Escape & drift of H3N2: 50% {more} at p < 0.05", "10.5555/p_1", "2026"))
        self.assertEqual(a["authors"], ["van der Berg, Ana M.", "Smith, JA", "WHO Flu Consortium", "Núñez, José, Jr."])
        self.assertEqual(p["type_of_reference"], "UNPB")
        self.assertIn("Retracted", r["notes"])

    def test_csl(self) -> None:
        a, p, r = json.loads(render([ARTICLE, PREPRINT, RETRACTED], "csl"))
        self.assertEqual((a["type"], a["container-title"], a["issued"]), ("article-journal", "Virus & Evolution", {"date-parts": [[2026, 11, 3]]}))
        self.assertEqual((p["type"], p["genre"], p["publisher"]), ("article", "preprint", "arXiv"))
        self.assertEqual(r["note"], "Retracted")
        self.assertEqual(to_csl([]), [])
        with self.assertRaises(ValueError):
            render([], "endnote")


class ZoteroTests(unittest.TestCase):
    def test_push_twice_creates_no_duplicates(self) -> None:
        z = FakeZotero()
        first = client(z).push([ARTICLE, PREPRINT, RETRACTED, ARTICLE])
        self.assertEqual((first.created, first.failed), (["cp_1", "cp_2", "cp_3"], []))
        self.assertEqual({tuple(x["collections"]) for x in z.items.values()}, {(COLL,)})
        before = json.dumps(z.items, sort_keys=True)
        again = client(z).push([ARTICLE, PREPRINT, RETRACTED])
        self.assertEqual((again.created, again.already_there), ([], ["cp_1", "cp_2", "cp_3"]))
        self.assertEqual(json.dumps(z.items, sort_keys=True), before)

    def test_papers_already_in_zotero_are_matched_and_kept(self) -> None:
        mine = {"itemType": "journalArticle", "title": "My own title", "DOI": "https://doi.org/10.5555/P_1",
                "collections": ["MINE2345"], "tags": [{"tag": "read"}]}
        z = FakeZotero([mine, {"itemType": "preprint", "title": "x", "archiveID": "arXiv:2611.01234v2", "collections": [COLL]}])
        r = client(z).push([ARTICLE, PREPRINT])
        self.assertEqual((r.created, r.added_to_collection, r.already_there), ([], ["cp_1"], ["cp_2"]))
        item = z.items["ITEM0000"]
        self.assertEqual((item["title"], item["tags"], item["collections"]), ("My own title", [{"tag": "read"}], ["MINE2345", COLL]))

    def test_large_library_and_batches(self) -> None:
        z = FakeZotero([{"itemType": "note", "title": f"n{i}"} for i in range(230)])
        cites = [Citation.from_paper(paper(i)) for i in range(1, 121)]
        self.assertEqual(len(client(z).push(cites).created), 120)
        self.assertEqual([len(json.loads(r.body())) for r in z.requests if r.method == "POST"], [50, 50, 20])
        self.assertEqual(len(client(z).push(cites).already_there), 120)

    def test_concurrent_change_and_lost_answer(self) -> None:
        z = FakeZotero()
        z.before_write = lambda: z.add({"itemType": "journalArticle", "title": "t", "DOI": "10.5555/p_1", "collections": [COLL]})
        r = client(z).push([ARTICLE, PREPRINT])  # someone adds the article while we push
        self.assertEqual((r.created, r.already_there, len(z.items)), (["cp_2"], ["cp_1"], 2))
        z = FakeZotero()
        z.lose_answer = True  # the write worked but we never heard: the retry must not add it again
        client(z).push([ARTICLE, PREPRINT])
        self.assertEqual(len(z.items), 2)

    def test_refused_item_is_reported_and_others_are_added(self) -> None:
        r = client(FakeZotero()).push([Citation.from_paper(paper(8, title="Refuse me")), ARTICLE])
        self.assertEqual((r.created, r.failed), (["cp_1"], [{"paper_id": "cp_8", "error": "'title' is refused"}]))

    def test_errors_are_clear_and_nothing_is_written(self) -> None:
        z = FakeZotero()
        with self.assertRaisesRegex(ZoteroError, "no collections/ZZZZ9999"):
            client(z, "ZZZZ9999").push([ARTICLE])
        self.assertEqual(z.items, {})
        with self.assertRaisesRegex(ZoteroError, "permission"):
            client(z, key="wrong").push([ARTICLE])
        for bad in ("../../keys", "abcd2345", "A"):
            with self.assertRaises(ZoteroError):
                client(z).push([ARTICLE], bad)
        with self.assertRaises(ZoteroNotConfigured):
            ZoteroSettings(KEY, "users/me")
        with mock.patch.dict(os.environ, {"ZOTERO_API_KEY": KEY, "ZOTERO_LIBRARY": ""}):
            with self.assertRaisesRegex(ZoteroNotConfigured, "set ZOTERO_LIBRARY"):
                ZoteroSettings.from_env()

    def test_key_never_appears_in_fixtures_logs_or_errors(self) -> None:
        logs = io.StringIO()
        handler = logging.StreamHandler(logs)
        logging.getLogger().addHandler(handler)
        logging.getLogger().setLevel(logging.DEBUG)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        self.addCleanup(logging.getLogger().setLevel, logging.WARNING)
        with tempfile.TemporaryDirectory() as d:
            rec = RecordingTransport(FakeZotero(), Path(d) / "zotero.json")
            c = ZoteroClient(ZoteroSettings(KEY, "users/42", COLL), HttpClient(rec, sleep=lambda s: None))
            c.push([ARTICLE, PREPRINT])
            seen = rec.save().read_text()
        seen += repr(c.settings) + repr(rec.inner.requests) + logs.getvalue()

        class Down(Transport):
            def send(self, request):
                return Response(500, b"oops")

        with self.assertRaises(ConnectorError) as ctx:
            ZoteroClient(c.settings, HttpClient(Down(), sleep=lambda s: None)).push([ARTICLE])
        self.assertNotIn(KEY, seen + str(ctx.exception) + repr(ctx.exception))
        for p in (Path(__file__).parent / "fixtures").rglob("*.json"):
            self.assertNotIn("zotero-api-key", p.read_text(encoding="utf-8").lower())

    def test_item_fields(self) -> None:
        a, p = to_item(ARTICLE, COLL), to_item(PREPRINT)
        self.assertEqual((a["itemType"], a["PMID"], a["publicationTitle"]), ("journalArticle", "1", "Virus & Evolution"))
        self.assertEqual(a["creators"][2], {"creatorType": "author", "name": "WHO Flu Consortium"})
        self.assertEqual((p["itemType"], p["repository"], p["archiveID"], p["collections"]), ("preprint", "arXiv", "arXiv:2611.01234", []))
        self.assertNotIn("PMID", p)  # Zotero's preprint type has no such field and would refuse the item
        self.assertIn("Retracted", to_item(RETRACTED)["extra"])


class SeedTests(unittest.TestCase):
    BASE = 'radar_name: R   # keep me\nsources: [pubmed]\nqueries: ["drift"]\n'

    def test_collection_dois(self) -> None:
        z = FakeZotero([{"itemType": "journalArticle", "DOI": "10.5555/A", "collections": [COLL]},
                        {"itemType": "report", "title": "No DOI", "collections": [COLL]},
                        {"itemType": "preprint", "extra": "DOI: 10.5555/b", "collections": [COLL]},
                        {"itemType": "note", "collections": [COLL]}, {"itemType": "book", "DOI": "10.5555/other"}])
        self.assertEqual(client(z).collection_dois(), (["10.5555/a", "10.5555/b"], ["No DOI"]))

    def test_yaml_is_edited_in_place(self) -> None:
        for block in ("", 'seed_papers: ["10.5555/a"]  # mine\nmode: focused\n', "seed_papers: []\n",
                      "seed_papers:\n  - 10.5555/a  # mine\nmode: focused\n", "seed_papers:\n- 10.5555/a"):
            with self.subTest(block), tempfile.TemporaryDirectory() as d:
                p = Path(d) / "r.yml"
                p.write_text(self.BASE + block)
                had = load_radar(p).seed_papers
                self.assertEqual(add_seed_papers(p, ["10.5555/a", "10.5555/b"]), [x for x in ("10.5555/a", "10.5555/b") if x not in had])
                self.assertEqual(load_radar(p).seed_papers, ["10.5555/a", "10.5555/b"])
                self.assertEqual("# mine" in block, "# mine" in p.read_text())
                self.assertIn("# keep me", p.read_text())
                self.assertEqual(add_seed_papers(p, ["10.5555/a"]), [])


class CliTests(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_library_and_zotero(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            db, yml = str(Path(d) / "s.db"), Path(d) / "r.yml"
            yml.write_text(SeedTests.BASE)
            with PaperStore(db) as st:
                pid = st.observe(SourceRecord(source="pubmed", source_id="5", identifiers={"pmid": "5", "doi": "10.5555/five"},
                                              title="Saved one"), NOW).paper.paper_id
                st.sync_feedback("r", {(pid, "save"): pid}, NOW)
            code, out, _ = self.run_cli("library", "--store", db, "--format", "bibtex")
            self.assertEqual((code, bibtexparser.loads(out).entries[0]["doi"]), (0, "10.5555/five"))
            self.assertIn("0 saved", self.run_cli("library", "--store", db, "--radar", "other")[1])
            with mock.patch.dict(os.environ, {"ZOTERO_API_KEY": "", "ZOTERO_LIBRARY": ""}):
                code, _, err = self.run_cli("zotero", "push", "--store", db)
                self.assertEqual(code, 1)
                self.assertIn("ZOTERO_API_KEY and ZOTERO_LIBRARY", err)
            z = FakeZotero([{"itemType": "journalArticle", "DOI": "10.5555/seed", "collections": [COLL]}])
            env = {"ZOTERO_API_KEY": KEY, "ZOTERO_LIBRARY": "users/42", "ZOTERO_COLLECTION": COLL}
            with mock.patch.dict(os.environ, env), mock.patch("carousel.connectors.base.UrllibTransport", lambda: z):
                self.assertEqual(self.run_cli("zotero", "seeds", "--write", str(yml))[0], 0)
                self.assertIn("1 added", self.run_cli("zotero", "push", "--store", db)[1])
                self.assertIn("0 added, 0 put in the collection, 1 already there", self.run_cli("zotero", "push", "--store", db)[1])
            self.assertEqual(load_radar(yml).seed_papers, ["10.5555/seed"])


if __name__ == "__main__":
    unittest.main()
