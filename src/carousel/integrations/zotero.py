"""Zotero: send saved papers to a library or collection, and read a collection as seed papers (plan task 37).

One way (plan decision 9): CAROUSEL adds items to Zotero and puts existing
ones in the chosen collection. It never deletes an item, removes one from a
collection, or changes an item's own fields.

**No duplicates.** A push first reads the library's items and matches each
paper by DOI, PubMed ID, arXiv ID, or the CAROUSEL ID kept in an item's Extra
field; only papers without a match are created. Writes carry the library
version that was read (``If-Unmodified-Since-Version``), so if anything
changed in between, Zotero refuses them (412), and the library is read and
matched again. That also makes it safe to repeat a request whose answer was lost.

**The key** is read from the environment (``ZOTERO_API_KEY``) and sent only as
a request header marked secret, which fixtures, caches, and error messages
leave out. It is never stored.

``ZOTERO_LIBRARY`` is ``users/<userID>`` or ``groups/<groupID>``; the numeric
user ID is shown at https://www.zotero.org/settings/keys.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from carousel.citations import Citation, split_name
from carousel.connectors.base import ConnectorError, HttpClient, Request, Response
from carousel.core.identifiers import try_normalize

API = "https://api.zotero.org"
PAGE = 100       # most items per read
BATCH = 50       # most items per write
MAX_ATTEMPTS = 3  # reads of the library when it keeps changing during a push

_LIBRARY = re.compile(r"^(users|groups)/\d+$")
_KEY = re.compile(r"^[A-Z0-9]{8}$")


class ZoteroError(RuntimeError):
    """Zotero is not set up, or refused a request (the message never contains the key)."""


class ZoteroNotConfigured(ZoteroError):
    pass


@dataclasses.dataclass(frozen=True)
class ZoteroSettings:
    api_key: str = dataclasses.field(repr=False)
    library: str
    collection: Optional[str] = None

    def __post_init__(self) -> None:
        if not _LIBRARY.match(self.library):
            raise ZoteroNotConfigured("ZOTERO_LIBRARY must be users/<userID> or groups/<groupID> (numbers, not names)")
        check_collection(self.collection)

    @classmethod
    def from_env(cls) -> "ZoteroSettings":
        key, library = (os.environ.get(k, "").strip() for k in ("ZOTERO_API_KEY", "ZOTERO_LIBRARY"))
        missing = [k for k, v in (("ZOTERO_API_KEY", key), ("ZOTERO_LIBRARY", library)) if not v]
        if missing:
            raise ZoteroNotConfigured(f"Zotero is not set up: set {' and '.join(missing)} in the server's environment")
        return cls(key, library, os.environ.get("ZOTERO_COLLECTION", "").strip() or None)


def check_collection(key: Optional[str]) -> Optional[str]:
    """A collection key as Zotero writes them (it is part of a URL, so nothing else is let through)."""
    if key is not None and not _KEY.match(key):
        raise ZoteroError(f"{key!r} is not a Zotero collection key: 8 letters and digits, the end of the collection's "
                          "web address")
    return key


@dataclasses.dataclass
class PushResult:
    library: str
    collection: Optional[str]
    created: List[str] = dataclasses.field(default_factory=list)         # paper IDs
    added_to_collection: List[str] = dataclasses.field(default_factory=list)
    already_there: List[str] = dataclasses.field(default_factory=list)
    failed: List[Dict[str, str]] = dataclasses.field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


def _norm(scheme: str, value: Any) -> Optional[str]:
    v = try_normalize(scheme, str(value)) if value else None
    return f"{scheme}:{v}" if v else None


def citation_keys(c: Citation) -> Set[str]:
    keys = {f"carousel:{c.paper_id}", _norm("doi", c.doi), _norm("pmid", c.pmid), _norm("arxiv", c.arxiv)}
    return {k for k in keys if k}


_EXTRA = re.compile(r"^\s*(CAROUSEL ID|DOI|PMID|arXiv)\s*:\s*(\S+)", re.I | re.M)


def item_keys(data: Mapping[str, Any]) -> Set[str]:
    """What identifies a Zotero item: its DOI and PMID fields, and identifiers written in Extra or Archive ID."""
    keys = {_norm("doi", data.get("DOI")), _norm("pmid", data.get("PMID"))}
    archive = str(data.get("archiveID") or "")
    if archive.lower().startswith("arxiv:"):
        keys.add(_norm("arxiv", archive[6:]))
    for name, value in _EXTRA.findall(str(data.get("extra") or "")):
        keys.add(f"carousel:{value}" if name.lower() == "carousel id" else _norm(name.lower(), value))
    return {k for k in keys if k}


def to_item(c: Citation, collection: Optional[str] = None) -> Dict[str, Any]:
    """A new Zotero item (``journalArticle`` or ``preprint``) with fields those types have."""
    creators = []
    for a in c.authors:
        n = split_name(a)
        creators.append({"creatorType": "author", "name": n["literal"]} if "literal" in n else
                        {"creatorType": "author", "lastName": n["family"],
                         "firstName": " ".join(x for x in (n["given"], n.get("suffix")) if x)})
    extra = [f"CAROUSEL ID: {c.paper_id}"]
    item: Dict[str, Any] = {
        "itemType": "preprint" if c.preprint else "journalArticle", "title": c.title or c.paper_id, "creators": creators,
        "date": c.date or "", "DOI": c.doi or "", "url": c.link or "", "language": c.language or "",
        "collections": [collection] if collection else [],
    }
    if c.preprint:
        item["repository"] = c.venue or ""
        item["archiveID"] = f"arXiv:{c.arxiv}" if c.arxiv else ""
        extra += [f"{k}: {v}" for k, v in (("PMID", c.pmid), ("PMCID", c.pmcid)) if v]
    else:
        item.update(publicationTitle=c.venue or "", PMID=c.pmid or "", PMCID=c.pmcid or "")
        extra += [f"arXiv: {c.arxiv}"] if c.arxiv else []
    if c.retracted:
        extra.append("Retracted when added by CAROUSEL")
    item["extra"] = "\n".join(extra)
    return item


class ZoteroClient:
    def __init__(self, settings: ZoteroSettings, http: Optional[HttpClient] = None) -> None:
        self.settings = settings
        self.http = http or HttpClient()

    def _send(self, path: str, params: Optional[Mapping[str, Any]] = None, *, body: Any = None,
              version: Optional[str] = None) -> Response:
        headers = {"Zotero-API-Version": "3", "If-Unmodified-Since-Version": version}
        req = Request.build(f"{API}/{self.settings.library}/{path}", params, headers,
                            secret_headers={"Zotero-API-Key": self.settings.api_key},
                            method="GET" if body is None else "POST",
                            json_body=None if body is None else json.dumps(body, ensure_ascii=False, sort_keys=True))
        try:
            return self.http.get(req)
        except ConnectorError as exc:
            if exc.status == 403:
                raise ZoteroError(f"Zotero refused access to {self.settings.library}: the key needs "
                                  f"{'write' if body is not None else 'read'} permission for that library") from None
            if exc.status == 404:
                raise ZoteroError(f"Zotero has no {path.split('/items')[0]} in {self.settings.library}") from None
            if exc.status == 409:
                raise ZoteroError("the Zotero library is locked by another change; try again shortly") from None
            raise

    def items(self, collection: Optional[str] = None) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        """Every top-level item (of the library, or of a collection) and the library version first read."""
        path = f"collections/{check_collection(collection)}/items/top" if collection else "items/top"
        out: List[Dict[str, Any]] = []
        version = None
        while True:
            r = self._send(path, {"format": "json", "limit": PAGE, "start": len(out)})
            version = version or r.header("last-modified-version")
            page = r.json()
            out += page
            if len(page) < PAGE:
                return [x["data"] for x in out], version

    def push(self, cites: Iterable[Citation], collection: Optional[str] = None) -> PushResult:
        """Make sure every paper is in the library (and the collection); create only what is missing."""
        collection = check_collection(collection or self.settings.collection)
        todo = list({c.paper_id: c for c in cites}.values())
        result = PushResult(self.settings.library, collection)
        if not todo:
            return result
        if collection:
            self._send(f"collections/{collection}")  # a clear error before anything is written
        for attempt in range(MAX_ATTEMPTS):
            items, version = self.items()
            try:
                self._push_once(todo, items, version, collection, result)
                return result
            except ConnectorError as exc:
                if exc.status != 412:
                    raise
            done = {*result.created, *result.added_to_collection, *(f["paper_id"] for f in result.failed)}
            todo = [c for c in todo if c.paper_id not in done]
            result.already_there = []  # matched again against what the library holds now
        raise ZoteroError("the Zotero library kept changing while papers were being added; "
                          f"{len(result.created)} were added. Run it again to add the rest (nothing is duplicated)")

    def _push_once(self, todo: Sequence[Citation], items: Sequence[Mapping[str, Any]], version: Optional[str],
                   collection: Optional[str], result: PushResult) -> None:
        index: Dict[str, Mapping[str, Any]] = {}
        for data in items:
            for k in item_keys(data):
                index.setdefault(k, data)
        writes: List[Tuple[str, List[str], Dict[str, Any]]] = []
        queued: Dict[str, None] = {}
        for c in todo:
            keys = citation_keys(c)
            data = next((index[k] for k in sorted(keys) if k in index), None)
            if data is None:
                if keys & queued.keys():  # the same work twice in one push
                    result.already_there.append(c.paper_id)
                    continue
                queued.update(dict.fromkeys(keys))
                writes.append((c.paper_id, result.created, to_item(c, collection)))
            elif collection and collection not in data.get("collections", []):
                writes.append((c.paper_id, result.added_to_collection, {
                    "key": data["key"], "version": data["version"],
                    "collections": [*data.get("collections", []), collection]}))  # only this property changes
            else:
                result.already_there.append(c.paper_id)
        for i in range(0, len(writes), BATCH):
            batch = writes[i:i + BATCH]
            r = self._send("items", body=[w[2] for w in batch], version=version)
            version = r.header("last-modified-version") or version
            failed = r.json().get("failed") or {}
            for n, (pid, done, _) in enumerate(batch):
                error = failed.get(str(n))
                if error:
                    result.failed.append({"paper_id": pid, "error": str(error.get("message") or error.get("code"))})
                else:
                    done.append(pid)

    def collection_dois(self, collection: Optional[str] = None) -> Tuple[List[str], List[str]]:
        """``(DOIs, titles of items without one)`` in a collection, for a radar's ``seed_papers``."""
        collection = collection or self.settings.collection
        if not collection:
            raise ZoteroError("name the Zotero collection to read seed papers from")
        dois: Dict[str, None] = {}
        without = []
        for data in self.items(collection)[0]:
            if data.get("itemType") in ("attachment", "note", "annotation"):
                continue
            doi = next((k[4:] for k in sorted(item_keys(data)) if k.startswith("doi:")), None)
            if doi:
                dois[doi] = None
            else:
                without.append(str(data.get("title") or data.get("key")))
        return list(dois), without


__all__ = ["PushResult", "ZoteroClient", "ZoteroError", "ZoteroNotConfigured", "ZoteroSettings", "check_collection",
           "item_keys", "to_item"]
