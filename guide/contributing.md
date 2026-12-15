# Contributing

Issues and pull requests are welcome on [GitHub](https://github.com/aglucaci/Carousel). Install the development tools, then run the tests:

```bash ci="pip install -e"
pip install -e ".[dev,server,trends]"
```

```bash ci="python -m pytest -q"
python -m pytest -q
```

Tests never use the network. Those that need Postgres are skipped unless `CAROUSEL_TEST_DATABASE_URL` names a disposable
database, which they **wipe**. [`CAROUSEL_PLAN.md`](https://github.com/aglucaci/Carousel/blob/main/CAROUSEL_PLAN.md) holds the
roadmap, and a "done when" check for each task.

## Add a source

A connector turns a query into records, and reports honestly what it did not get. This one is complete, and reads a made-up JSON
feed:

```python
import json

from carousel import Radar
from carousel.connectors import Connector, HttpClient, Request, Response, SearchResult
from carousel.connectors.base import Transport
from carousel.core.paper import SourceRecord


class FeedConnector(Connector):
    name = "pubmed"  # stands in for a source the config already knows
    version = "0.1.0"

    def search(self, query):
        before = self._snapshot_stats()
        request = Request.build("https://feed.example/papers", {"q": " OR ".join(query.terms), "from": query.start, "to": query.end})
        data = self.client.get(request).json()
        rows = data["papers"][: query.max_results]
        records = [SourceRecord(source=self.name, source_id=r["id"], title=r["title"], abstract=r["abstract"],
                                dates={"published": r["date"]}) for r in rows]
        cut = len(rows) < data["total"]
        return SearchResult(records=records, coverage=self._coverage(
            query, before, native_query=request.key(), date_field="published", total_available=data["total"],
            retrieved=len(records), truncated=cut, truncation_reason="max_results" if cut else None, pages=1))

    def fetch(self, ids):
        raise NotImplementedError("look papers up by this source's own IDs")


class FakeFeed(Transport):
    """Answers without the network, as tests do."""

    def send(self, request):
        paper = {"id": "1", "title": "Phage therapy in practice", "abstract": "A trial of phage therapy.",
                 "date": dict(request.params)["to"]}
        return Response(200, json.dumps({"total": 1, "papers": [paper]}).encode())


radar = Radar(topic="phage therapy", sources=["pubmed"], store="feed.db")
results = radar.scan(connectors={"pubmed": FeedConnector(HttpClient(FakeFeed()))}, embedder="hashing")
assert len(results) == 1 and results.coverage[0]["status"] == "ok"
```

To add it for real:

1. Put it in `src/carousel/connectors/`, add its name to `Source` in `core/config.py`, and register it in `CONNECTORS`.
2. Send every request through `HttpClient`, which adds caching, pacing, retries, and a budget. Set its pace to the source's published limit.
3. Pass keys only as `secret_params` or `secret_headers`. They are sent, but never cached, recorded, or logged.
4. Report every cut in the coverage. Never return a partial result as if it were complete.
5. Keep the source's dates apart (published, first online, indexed). "New" depends on them.

The [connector interface](python.md#writing-a-connector) lists the models. Check the source's terms of use first.

## Record a fixture

Tests replay recorded answers from real sources. A request that wasn't recorded fails the test, which is how we notice a changed query.

1. Add your recording to `tests/fixtures/http/record_fixtures.py`. Use a tiny query: a few results, small pages.
2. Run the script with your recording's name. It needs the network, and calls the live source.
3. Open the JSON, and check it holds no keys or personal data before you commit it.
4. Replay it in a test with `ReplayTransport`.

To add requests to an existing fixture, wrap the live transport in `ExtendingTransport`. It keeps the old answers, so other tests
don't move.

## Change the ranking

Old runs must stay explainable, so a change in behaviour is a new version:

1. Raise `RANKING_VERSION` in `src/carousel/ranking/ranker.py`, and add a line to the version history at the top of that file. Say which radars rank as before.
2. Never use anything first seen after a paper. `check_no_leakage` guards novelty; a new input needs a test like it.
3. If an explanation gains or changes a reason, raise `EXPLANATION_VERSION` too. An explanation may only say what the run stored.
4. Keep it repeatable: the same stored input gives the same order, with ties broken by ID.
5. Add it to the changelog under **Results**.

The same goes for topics, trends, checks, and events: each has its own version constant.

## Change the database

Add a migration in `src/carousel/database/migrations/versions/`, with a working downgrade. Never edit one that has been merged.

## Change the docs

Guides are in `guide/`. The reference pages are generated from docstrings, help texts, and field descriptions, so fix those
instead. Build the pages, and check for anything undocumented, with:

```bash
python scripts/build_docs.py --out site
```

Every code block in a guide runs in the tests (`tests/test_docs.py`), in page order, with the sources faked. After changing the API, refresh its
contract:

```bash
carousel api openapi --out openapi/carousel-v1.json
```

The site is rebuilt every day. Changes appear on the next run of the radar workflow.

## Pull requests

Keep them to one change, with a test. Add a line to `CHANGELOG.md` if users would notice. Example radars must pass
`carousel validate`.
