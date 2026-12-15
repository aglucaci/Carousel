"""Collaborative radars (plan task 38): users, membership, per-user feedback, and member-weighted ranking.

Done when: no read or write across radars without membership, on every route (:class:`IsolationTests` walks the app's
own route table, so a route added later fails here until it is covered); a migration keeps single-user installs working.
"""

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from carousel import cli
from carousel.core.config import RadarConfig
from carousel.core.paper import SourceRecord
from carousel.database.local import PaperStore
from carousel.feedback import Feedback, FeedbackError, resolve
from test_api import RADAR, SCAN, URL, ApiTestCase

try:
    from fastapi.routing import APIRoute
    from sqlalchemy import func, insert, select, text
    from sqlalchemy.orm import Session

    from carousel.api import access, services
    from carousel.database import models as m
    from carousel.database import postgres
except ImportError:
    pass

PREFIX = "/api/v1"


class WeightTests(unittest.TestCase):
    def test_one_member_one_count(self) -> None:
        fb = Feedback({"p": ("save", "relevant"), "q": ("save", "irrelevant"), "r": ("save",)},
                      given_by={("p", "save"): ("Ana", "Ben"), ("p", "relevant"): ("Ana",), ("q", "save"): ("Ana",),
                                ("q", "irrelevant"): ("Ben", "Cy")})
        self.assertEqual(fb.weight("p", ("save", "relevant")), 2)  # Ana saved and marked it: still one Ana
        self.assertEqual((fb.weight("q", ("save", "relevant")), fb.weight("q", ("irrelevant",))), (1, 2))
        self.assertEqual(fb.weight("r", ("save",)), 1)  # from a file: no name, counted once
        self.assertEqual(fb.counts()["Ana"], {"positive": 2, "negative": 0})
        self.assertEqual(Feedback({"p": ("save",)}).weight("p", ("save",)), 1)

    def test_members_may_disagree_but_one_person_may_not(self) -> None:
        with tempfile.TemporaryDirectory() as d, PaperStore(Path(d) / "s.db") as st:
            pid = st.observe(SourceRecord(source="pubmed", source_id="1", title="A paper")).paper.paper_id
            data = {"relevant": [pid], "irrelevant": [pid]}
            with self.assertRaises(FeedbackError):
                resolve(st, data)
            fb, _ = resolve(st, data, given_by={"relevant": {pid: ["Ana"]}, "irrelevant": {pid: ["Ben"]}})
            self.assertEqual((fb.positive, fb.negative), ([pid], [pid]))


class SharedCase(ApiTestCase):
    """Ana, Ben, and Eve have tokens; Ana owns the radar ``escape``, with one scan."""

    def setUp(self) -> None:
        super().setUp()
        self.db = Session(self.app.state.engine)
        self.tokens = {u: access.add_user(self.db, u, n) for u, n in (("ana", "Ana"), ("ben", "Ben"), ("eve", None))}
        self.db.commit()
        self.as_("ana")
        self.assertEqual(self.post("/radars", {"config": RADAR}).status_code, 201)
        self.run_id = self.scan()
        self.top = [x["paper_id"] for x in self.get("/radars/escape/papers").json()["items"]]

    def tearDown(self) -> None:
        self.db.close()
        super().tearDown()

    def as_(self, user) -> None:
        self.auth = {"Authorization": f"Bearer {self.tokens[user]}"} if user else {}

    def call(self, method, path, body=None, **params):
        return self.client.request(method, PREFIX + path, json=body, params=params, headers=self.auth)

    def get(self, path, **params):
        return self.call("GET", path, **params)

    def share(self, user, role):
        self.as_("ana")
        r = self.call("PUT", f"/radars/escape/members/{user}", {"role": role})
        self.assertEqual(r.status_code, 200, r.text)


class IsolationTests(SharedCase):
    BODIES = {
        ("POST", "/radars/{radar_id}/runs"): SCAN, ("PATCH", "/radars/{radar_id}"): {"schedule": "daily"},
        ("PUT", "/radars/{radar_id}/members/{user_id}"): {"role": "owner"},
    }

    def setUp(self) -> None:
        super().setUp()
        self.assertEqual(self.post("/feedback", {"radar_id": "escape", "paper_id": self.top[0], "action": "save"}).status_code, 201)
        self.db.execute(insert(m.ResearchEvent).values(
            event_key="ev_1", radar_id="escape", run_id=self.run_id, type="new_publication", paper_id=self.top[0],
            date=func.current_date()))
        self.db.commit()
        self.job_id = self.post("/radars/escape/runs", SCAN).json()["job_id"]
        self.ids = {"radar_id": "escape", "user_id": "ana", "run_id": self.run_id, "event_id": "ev_1", "job_id": self.job_id,
                    "paper_id": self.top[0]}

    def routes(self):
        for r in self.app.routes:
            if isinstance(r, APIRoute):
                for method in r.methods:
                    yield method, r.path.removeprefix(PREFIX), {p.name for p in r.dependant.query_params}

    def counts(self):
        self.db.rollback()
        return {t.name: self.db.scalar(select(func.count()).select_from(t)) for t in m.Base.metadata.sorted_tables}

    def test_every_route_needs_a_token(self) -> None:
        for auth in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "Basic %%%"}):
            self.auth = auth
            for method, path, _ in self.routes():
                r = self.call(method, path.format(**self.ids), self.BODIES.get((method, path)))
                self.assertEqual(r.status_code, 200 if path == "/health" else 401, f"{method} {path}")

    def test_no_route_lets_a_stranger_in(self) -> None:
        self.as_("eve")
        before = self.counts()
        fb = {"radar_id": "escape", "paper_id": self.top[0], "action": "dismiss"}
        # Routes that don't name the radar in their path: (body, what a stranger gets).
        other = {
            ("GET", "/health"): (None, None), ("GET", "/me"): (None, None),
            ("GET", "/integrations/zotero"): (None, None),
            ("POST", "/radars/proposal"): ({"topic": "immune escape"}, None),
            ("GET", "/papers"): (None, None), ("GET", "/papers/{paper_id}"): (None, None),  # public records, no radar in them
            ("GET", "/radars"): (None, []), ("GET", "/library"): (None, []), ("GET", "/library/citations"): (None, ""),
            ("GET", "/transfers/judgments.json"): (None, {"format": "carousel-transfer-judgments-1", "hypotheses": []}),
            ("GET", "/transfers/queue"): (None, {"annotator": "eve", "items": [], "judged": 0}),
            ("GET", "/transfers/sheet.csv"): (None, None),
            ("POST", "/radars"): ({"config": RADAR}, 409), ("POST", "/feedback"): (fb, 404),
            ("POST", "/library/zotero"): ({"radar_id": "escape"}, 404),
            ("POST", "/transfers/judgments"): ({"key": "hy_x", "judgment": "useful"}, 404),
            ("GET", "/runs/{run_id}"): (None, 404), ("GET", "/runs/{run_id}/citations"): (None, 404),
            ("GET", "/events/{event_id}"): (None, 404), ("GET", "/jobs/{job_id}"): (None, 404),
            ("GET", "/papers/{paper_id}/explanation"): (None, 404),
        }
        seen = set()
        for method, path, query in self.routes():
            key = (method, path)
            if "{radar_id}" in path:
                body = self.BODIES.get(key)
                r = self.call(method, path.format(**self.ids), body)
                missing = self.call(method, path.format(**{**self.ids, "radar_id": "nope"}), body)
                self.assertEqual((r.status_code, missing.status_code), (404, 404), f"{key}: {r.text}")
                self.assertEqual(r.json()["detail"].replace("escape", "nope"), missing.json()["detail"], key)  # can't be told apart
                continue
            self.assertIn(key, other, "a new route: say what someone who isn't a member gets from it")
            seen.add(key)
            body, want = other[key]
            r = self.call(method, path.format(**self.ids), body, **({"q": "immune"} if path == "/papers" else {}))
            if isinstance(want, int):
                self.assertEqual(r.status_code, want, f"{key}: {r.text}")
            else:
                self.assertEqual(r.status_code, 200, f"{key}: {r.text}")
                if want is not None:
                    self.assertEqual(r.json() if want != "" else r.text.strip(), want, key)
            if path not in ("/papers", "/papers/{paper_id}", "/radars", "/radars/proposal"):
                self.assertNotIn("Escape radar", r.text, key)
            if "radar_id" in query:
                self.assertEqual(self.call(method, path.format(**self.ids), body, radar_id="escape").status_code, 404, key)
        self.assertEqual(seen, set(other))
        self.assertEqual(self.counts(), before)  # and nothing was written

    def test_the_same_routes_open_to_a_member(self) -> None:
        self.share("ben", "viewer")
        self.as_("ben")
        for path in ("/radars/escape", "/radars/escape/papers", f"/runs/{self.run_id}", f"/runs/{self.run_id}/citations",
                     "/events/ev_1", f"/jobs/{self.job_id}", f"/papers/{self.top[0]}/explanation", "/radars/escape/feed.xml"):
            self.assertEqual(self.get(path).status_code, 200, path)
        self.assertEqual([r["role"] for r in self.get("/radars").json()], ["viewer"])
        self.assertEqual(len(self.get("/library").json()), 1)

    def test_a_viewer_changes_nothing(self) -> None:
        self.share("ben", "viewer")
        self.as_("ben")
        before = self.counts()
        for method, path, _ in self.routes():
            if method != "GET" and "{radar_id}" in path:
                r = self.call(method, path.format(**self.ids), self.BODIES.get((method, path)))
                self.assertEqual(r.status_code, 403, f"{method} {path}: {r.text}")
        self.assertEqual(self.post("/feedback", {"radar_id": "escape", "paper_id": self.top[0], "action": "save"}).status_code, 403)
        self.assertEqual(self.post("/radars", {"config": RADAR}).status_code, 403)
        self.assertEqual(self.get("/transfers/judgments.json", radar_id="escape").status_code, 403)  # would show other judges'
        self.assertEqual(self.counts(), before)

    def test_zotero_is_one_users(self) -> None:
        self.as_("ana")
        self.assertFalse(self.get("/integrations/zotero").json()["configured"])
        self.assertEqual(self.post("/library/zotero", {}).status_code, 503)
        self.assertEqual(self.post("/radars/escape/seed-papers/zotero", {}).status_code, 503)

    def test_old_server_token_and_revoked_tokens_are_refused(self) -> None:
        self.app.state.settings.api_token = "old-shared-token"
        self.auth = {"Authorization": "Bearer old-shared-token"}
        self.assertEqual(self.get("/radars").status_code, 401)
        for u in self.tokens:
            access.revoke_tokens(self.db, u)
        self.db.commit()
        for auth in ("ana", None):  # with every token revoked the server stays closed
            self.as_(auth)
            self.assertEqual(self.get("/radars").status_code, 401)

    def test_feed_readers_can_use_basic_auth(self) -> None:
        self.auth = {}
        r = self.client.get(f"{PREFIX}/radars/escape/feed.xml", auth=("ana", self.tokens["ana"]))
        self.assertEqual(r.status_code, 200)


class SharingTests(SharedCase):
    def feedback(self, user, pid, action, remove=False):
        self.as_(user)
        r = self.post("/feedback", {"radar_id": "escape", "paper_id": pid, "action": action, "remove": remove})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["state"]

    def card(self, user, pid):
        self.as_(user)
        return next(x for x in self.get("/radars/escape/papers", run_id=self.run_id).json()["items"] if x["paper_id"] == pid)

    def test_feedback_is_each_persons_own_and_shown_with_names(self) -> None:
        self.share("ben", "editor")
        a, b = self.top[:2]
        self.feedback("ana", a, "save")
        self.assertEqual(self.feedback("ben", b, "dismiss"), {"save": [], "dismiss": [b], "relevant": [], "irrelevant": []})
        ben = self.card("ben", a)
        self.assertEqual((ben["saved"], ben["members_feedback"]), (False, [{"name": "Ana", "action": "save"}]))
        self.assertFalse(self.card("ana", b)["dismissed"])
        self.feedback("ben", a, "save")
        [item] = self.get("/library").json()
        self.assertEqual((item["saved_by"], item["mine"]), (["Ana", "Ben"], True))
        self.feedback("ben", a, "save", remove=True)  # Ben's undo leaves Ana's
        [item] = self.get("/library").json()
        self.assertEqual((item["saved_by"], item["mine"]), (["Ana"], False))

    def test_every_member_counts_once_and_the_explanation_says_so(self) -> None:
        self.share("ben", "editor")
        a, b, c = self.top[:3]
        self.feedback("ana", a, "relevant")
        self.feedback("ben", a, "irrelevant")  # they disagree: the scan must still run
        self.feedback("ana", b, "save")
        self.feedback("ben", b, "save")
        run2 = self.scan()
        got = self.get("/radars/escape/papers", run_id=run2).json()
        self.assertEqual(got["run"]["profile"]["feedback_members"],
                         {"Ana": {"positive": 2, "negative": 0}, "Ben": {"positive": 1, "negative": 1}})
        self.assertFalse({a, b} & {x["paper_id"] for x in got["items"]})
        why = self.get(f"/papers/{c}/explanation", run_id=run2).json()
        self.assertEqual(why["explanation_version"], "4")
        text_ = " ".join(r["text"] for r in why["explanation"]["reasons"] if r["kind"] == "feedback")
        self.assertIn("The members' feedback", text_)
        self.assertIn("Each member's judgment of a paper counts once: Ana 2 saved or relevant, 0 not relevant; "
                      "Ben 1 saved or relevant, 1 not relevant.", text_)
        self.assertNotIn("Your feedback", text_)

    def test_undoing_survives_scans(self) -> None:
        """A scan logs the app's feedback in the store, which is imported back: that copy must not outlive the original."""
        a = self.top[0]
        self.feedback("ana", a, "save")
        self.scan()
        self.assertTrue(self.db.scalar(select(func.count()).select_from(m.UserFeedback).where(m.UserFeedback.user_id.is_(None))))
        self.assertEqual(self.feedback("ana", a, "save", remove=True)["save"], [])
        self.scan()
        self.db.rollback()
        self.assertEqual(services.current_feedback(self.db, "escape")["save"], [])

    def test_leaving_ends_access_and_influence(self) -> None:
        self.share("ben", "editor")
        self.feedback("ben", self.top[0], "save")
        r = self.call("DELETE", "/radars/escape/members/ben")
        self.assertEqual((r.status_code, r.json()), (200, []))
        self.assertEqual(self.get("/radars/escape").status_code, 404)
        self.as_("ana")
        self.assertEqual(self.get("/library").json(), [])
        self.db.rollback()
        self.assertEqual(services.current_feedback(self.db, "escape")["save"], [])
        self.assertEqual(self.db.scalar(select(func.count()).select_from(m.UserFeedback)), 1)  # the history is kept

    def test_a_radar_always_has_an_owner(self) -> None:
        self.as_("ana")
        self.assertEqual(self.call("DELETE", "/radars/escape/members/ana").status_code, 409)
        self.assertEqual(self.call("PUT", "/radars/escape/members/ana", {"role": "viewer"}).status_code, 409)
        self.assertEqual(self.call("PUT", "/radars/escape/members/nobody", {"role": "viewer"}).status_code, 404)
        self.share("ben", "owner")
        self.assertEqual(self.call("DELETE", "/radars/escape/members/ana").status_code, 200)
        self.as_("ben")
        self.assertEqual([x["user_id"] for x in self.get("/radars/escape/members").json()], ["ben"])

    def test_editors_cannot_share_or_remove(self) -> None:
        self.share("ben", "editor")
        self.as_("ben")
        self.assertEqual(self.call("PUT", "/radars/escape/members/eve", {"role": "viewer"}).status_code, 403)
        self.assertEqual(self.call("PUT", "/radars/escape/members/ben", {"role": "owner"}).status_code, 403)
        self.assertEqual(self.call("DELETE", "/radars/escape/members/ana").status_code, 403)


class SingleUserTests(ApiTestCase):
    def test_migration_gives_existing_radars_to_the_local_user(self) -> None:
        postgres.downgrade(URL, "0012")
        engine = postgres.engine(URL)
        try:
            with engine.begin() as c:
                c.execute(text("INSERT INTO radars (id, title) VALUES ('old', 'Old radar')"))
            postgres.upgrade(URL)
            self.assertEqual(self.get("/me").json(), {"user_id": "local", "name": "local", "multi_user": False})
            [r] = self.get("/radars").json()  # no token needed, as before
            self.assertEqual((r["radar_id"], r["role"], r["members"]), ("old", "owner", 1))
            with mock.patch.dict(os.environ, {"CAROUSEL_DATABASE_URL": URL}):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(cli.main(["users", "token", "local"]), 0)
                    self.assertEqual(cli.main(["users", "add", "Bad Name"]), 1)
                    self.assertEqual(cli.main(["users", "grant", "old", "nobody"]), 1)
                    self.assertEqual(cli.main(["users", "list"]), 0)
            self.assertIn("every request needs a user's token", err.getvalue())
            token = out.getvalue().splitlines()[1]
            self.assertEqual(self.get("/radars").status_code, 401)
            r = self.client.get(f"{PREFIX}/radars", headers={"Authorization": f"Bearer {token}"})
            self.assertEqual([x["radar_id"] for x in r.json()], ["old"])
            with engine.connect() as c:
                self.assertNotIn(token, repr(c.execute(text("SELECT * FROM user_tokens")).all()))  # only its hash is kept
        finally:
            engine.dispose()
            postgres.upgrade(URL)


del ApiTestCase  # imported for its setup only: don't collect it here

if __name__ == "__main__":
    unittest.main()
