"""Makes every Python process started by a documentation example work without the network.

``tests/test_docs.py`` puts this folder on ``PYTHONPATH``, so Python runs it at startup, in the real ``carousel`` command
as well. Literature sources answer with made-up papers dated inside the window asked for; any other request to the outside fails.
"""

import datetime as dt

from carousel import connectors
from carousel.connectors import base
from carousel.core.paper import SourceRecord

THEMES = ("phage receptor binding and bacterial resistance", "viral spike evolution and antibody escape",
          "wastewater sequencing for outbreak surveillance")
FAR = "coral reef fish migration under warming oceans"  # a distant field that uses a method: a Method Transfer


class Offline(base.Transport):
    def __init__(self, timeout: float = 0.0) -> None:
        pass

    def send(self, request: base.Request) -> base.Response:
        raise AssertionError(f"a documentation example used the network: {request.key()}")


class Made(base.Connector):
    version = "docs"

    def __init__(self, *_: object, **__: object) -> None:
        super().__init__(base.HttpClient(Offline()))

    def search(self, query: base.SearchQuery) -> base.SearchResult:
        before = self._snapshot_stats()
        days = (query.end - query.start).days + 1
        records = [SourceRecord(source=self.name, source_id=str(1000 + i), title=f"{THEMES[i % 3].capitalize()}, study {i}",
                                abstract=f"We study {THEMES[i % 3]}. Cohort {i} used deep mutational scanning." if i % 2 else f"A report on {THEMES[i % 3]}.",
                                dates={"published": (query.end - dt.timedelta(days=i % days)).isoformat()})
                   for i in range(min(60, query.max_results))]
        records += [SourceRecord(source=self.name, source_id=str(2000 + i), title=f"{FAR.capitalize()}, survey {i}",
                                 abstract=f"We follow {FAR}. Survey {i} used phylodynamics of reef fish.",
                                 dates={"published": query.end.isoformat()}) for i in range(5)]
        return base.SearchResult(records=records, coverage=self._coverage(
            query, before, native_query=" OR ".join(query.terms), date_field="published", total_available=len(records),
            retrieved=len(records), truncated=False, pages=1))

    def fetch(self, ids):
        return []

    def count(self, query: base.SearchQuery) -> base.CountResult:
        n = 200 + query.start.toordinal() // 7 % 5
        return self._count_result(query, self._snapshot_stats(), "made up", "published", n // 5 if query.require else n)


base.UrllibTransport = Offline
for _name in list(connectors.CONNECTORS):
    connectors.CONNECTORS[_name] = type(f"Made_{_name}", (Made,), {"name": _name})
connectors.PubMedConnector = connectors.CONNECTORS["pubmed"]
