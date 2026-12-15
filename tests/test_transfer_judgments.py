"""Method Transfer judgments (plan task 36, Study C).

``fixtures/transfer_judgments.json`` is a synthetic set small enough to work out by hand: two runs, six transfers (h1
offered by both runs, h6 unjudged), two judges. The expected numbers below are that arithmetic.
"""

import contextlib
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path

from carousel import Radar, cli
from carousel.core.config import RadarConfig
from carousel.database import PaperStore
from carousel.evaluation.transfer import (
    JudgmentError, cohen_kappa, evaluate, hypotheses, load, report_markdown, to_dataset, to_sheet)
from test_api import URL, ApiTestCase
from test_transfer import EMB, RADAR, SCAN, build

FIXTURE = Path(__file__).parent / "fixtures" / "transfer_judgments.json"


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main([str(a) for a in argv])
    return code, out.getvalue(), err.getvalue()


class MetricTests(unittest.TestCase):
    def test_precision_and_agreement_by_hand(self) -> None:
        r = evaluate(load([FIXTURE]))
        (v,) = r["versions"]
        self.assertEqual((v["ranking_version"], v["transfer_version"], v["runs"], v["offered"], v["judged"]),
                         ("0.3.0", "transfer-1", 2, 6, 5))
        # run_a: h1 1, h2 1/2, h3 0, h4 1/2 (strict); run_b: h1 1, h5 0, and h6 is not judged.
        self.assertEqual(v["precision"]["strict"], {"1": 1.0, "3": 0.5, "5": 0.5, "10": 0.5})
        self.assertAlmostEqual(v["precision"]["lenient"]["3"], (2 / 3 + 3 / 4) / 2)
        self.assertEqual(v["precision"]["lenient"]["5"], 0.75)
        self.assertEqual(v["by_judge"]["ann"]["strict"]["5"], 0.5)
        (a,) = r["agreement"]
        self.assertEqual((a["judges"], a["items"], a["agreement"]), (["ann", "ben"], 5, 0.4))
        self.assertAlmostEqual(a["kappa"], (0.4 - 0.32) / (1 - 0.32))
        self.assertAlmostEqual(a["kappa_positive"], (0.8 - 0.56) / (1 - 0.56))
        self.assertEqual(a["table"]["plausible"]["useful"], 1)

    def test_kappa_edges(self) -> None:
        self.assertIsNone(cohen_kappa([]))
        self.assertIsNone(cohen_kappa([("useful", "useful")] * 5))  # no variation: undefined, not perfect
        self.assertEqual(cohen_kappa([("a", "a"), ("b", "b")]), 1.0)
        self.assertEqual(cohen_kappa([("a", "b"), ("b", "a")]), -1.0)

    def test_versions_are_not_mixed(self) -> None:
        rows = load([FIXTURE])
        rows[0]["ranking_version"] = "0.4.0"
        self.assertEqual([(v["ranking_version"], v["offered"]) for v in evaluate(rows)["versions"]], [("0.3.0", 5), ("0.4.0", 1)])

    def test_cli(self) -> None:
        code, out, _ = run_cli("eval", "transfer", FIXTURE)
        self.assertEqual(code, 0)
        self.assertIn("| All judges: useful | 100% | 50% | 50% | 50% |", out)
        self.assertIn("| ann and ben | 5 | 40% | 0.12 | 0.55 |", out)
        self.assertIn("5 of 6 transfers judged", out)
        self.assertIn("fewer than 20", out)
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(run_cli("eval", "transfer", FIXTURE, "--out", Path(d) / "r.v1")[0], 0)
            self.assertEqual(json.loads((Path(d) / "r.v1.json").read_text())["judges"], ["ann", "ben"])
            bad = Path(d) / "bad.json"
            bad.write_text("{}")
            self.assertEqual(run_cli("eval", "transfer", bad)[0], 1)
        self.assertIn("No judgments yet", report_markdown(evaluate([])))

    def test_sheets_round_trip_and_bad_input(self) -> None:
        rows = load([FIXTURE])
        rows[0]["title"] = '=HYPERLINK("http://x")'
        with tempfile.TemporaryDirectory() as d:
            paths = []
            for who in ("ann", "ben"):
                text = to_sheet(rows, who)
                self.assertNotIn({"ann": "\nben,", "ben": "\nann,"}[who], text)  # judges never see each other's answers
                self.assertNotIn("discovery", text)  # nor the score, which would bias them
                self.assertNotIn('\n=HYPER', text.replace('"=', "\n="))
                paths.append(Path(d) / f"{who}.csv")
                paths[-1].write_text(text, encoding="utf-8-sig")
            self.assertEqual(evaluate(load(paths)), evaluate(load([FIXTURE])))
            self.assertEqual(evaluate(load([*paths, FIXTURE])), evaluate(load([FIXTURE])))  # the same judgments twice
            order = [[r["key"] for r in csv.DictReader(io.StringIO(to_sheet(rows, w)))] for w in ("ann", "ben")]
            self.assertNotEqual(*order)
            text = paths[0].read_text(encoding="utf-8")
            for broken, message in ((text.replace(",useful,", ",great,"), "expected useful"),
                                    (text.replace("run_a:2", "oops"), "offers column"), ("a,b\n1,2\n", "not a judgment sheet")):
                paths[0].write_text(broken, encoding="utf-8")
                with self.assertRaisesRegex(JudgmentError, message):
                    load(paths)
            paths[0].write_text(text.replace(",useful,", ",Not a transfer,"), encoding="utf-8")
            with self.assertRaisesRegex(JudgmentError, "two different judgments"):
                load([paths[0], FIXTURE])


class OfferedTests(unittest.TestCase):
    def test_sheets_from_a_store(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "s.db"
            ids = build(db)
            res = Radar(RadarConfig.model_validate(RADAR)).scan(as_of=SCAN.date(), observed_at=SCAN, store=db, connectors={},
                                                                embedder=EMB, top_n=25)
            code, _, _ = run_cli("eval", "transfer-sheet", "--store", db, "--annotator", "A B", "--annotator", "C", "--out", Path(d) / "t")
            self.assertEqual(code, 0)
            rows = load([Path(d) / "t-A-B.csv", Path(d) / "t-C.csv"])
            self.assertEqual({h["paper_id"] for h in rows}, set(ids["transfers"]))
            self.assertEqual(sorted(o["position"] for h in rows for o in h["offers"]), [1, 2])
            self.assertEqual({(h["ranking_version"], h["transfer_version"]) for h in rows}, {("0.4.0", "transfer-1")})
            self.assertTrue(all(h["shared_version"] for h in rows))
            # A sheet that may hold judgments is never overwritten.
            self.assertEqual(run_cli("eval", "transfer-sheet", "--store", db, "--annotator", "C", "--out", Path(d) / "t")[0], 1)
            with PaperStore(db) as st:
                run = st.get_run(res.run_id)
            (a, b) = (hypotheses([run]), hypotheses([run, {**run, "run_id": "run_later"}]))
            self.assertEqual([h["key"] for h in a], [h["key"] for h in b])  # the same hypothesis again: judged once
            self.assertEqual(len(b[0]["offers"]), 2)
            self.assertNotIn("quote", json.dumps(to_dataset(a)))


class JudgmentApiTests(ApiTestCase):
    def test_queue_judge_export(self) -> None:
        from carousel.database import importer, postgres

        with tempfile.TemporaryDirectory() as d:
            build(Path(d) / "s.db")
            Radar(RadarConfig.model_validate(RADAR)).scan(as_of=SCAN.date(), observed_at=SCAN, store=Path(d) / "s.db",
                                                          connectors={}, embedder=EMB, top_n=25)
            engine = postgres.engine(URL)
            importer.import_store(Path(d) / "s.db", engine)
            engine.dispose()
        q = self.get("/transfers/queue", annotator="ann", radar_id="escape").json()
        self.assertEqual((len(q["items"]), q["judged"]), (2, 0))
        self.assertNotIn("discovery", q["items"][0])  # the score would bias a judge
        one, two = (x["key"] for x in q["items"])
        for who, key, label in (("ann", one, "useful"), ("ann", two, "plausible"), ("ben", one, "useful"), ("ann", two, "not_a_transfer")):
            r = self.post("/transfers/judgments", {"key": key, "annotator": who, "judgment": label, "note": " why "})
            self.assertEqual(r.status_code, 201, r.text)
        j = r.json()
        self.assertEqual((j["ranking_version"], j["transfer_version"], j["note"]), ("0.4.0", "transfer-1", "why"))
        self.assertTrue(j["shared_version"])
        ben = self.get("/transfers/queue", annotator="ben").json()
        self.assertEqual((ben["judged"], {x["key"]: x["judgment"] for x in ben["items"]}), (1, {one: "useful", two: None}))
        sheet = list(csv.DictReader(io.StringIO(self.get("/transfers/sheet.csv", annotator="ben").text)))
        self.assertEqual({r["key"]: (r["annotator"], r["judgment"]) for r in sheet}, {one: ("ben", "useful"), two: ("ben", "")})
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "j.json"
            p.write_text(self.get("/transfers/judgments.json").text)
            rep = evaluate(load([p]))
        self.assertEqual(rep["counts"], {"ann": {"useful": 1, "plausible": 0, "not_a_transfer": 1},  # the latest counts
                                         "ben": {"useful": 1, "plausible": 0, "not_a_transfer": 0}})
        self.assertEqual(rep["agreement"][0]["items"], 1)
        for body, code in (({"key": "hy_x", "annotator": "a", "judgment": "useful"}, 404),
                           ({"key": one, "annotator": " ", "judgment": "useful"}, 422),
                           ({"key": one, "annotator": "a", "judgment": "great"}, 422)):
            self.assertEqual(self.post("/transfers/judgments", body).status_code, code)


del ApiTestCase  # imported for its setup only: don't collect it here

if __name__ == "__main__":
    unittest.main()
