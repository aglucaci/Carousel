"""Papers as citations: BibTeX, RIS, and CSL-JSON (plan task 37).

A :class:`Citation` holds what a reference manager needs, taken from a
canonical paper. The writers are deterministic: the same papers in the same
order give the same text.

- Only what the sources state is written; volume, issue, and pages are not
  collected, so they are absent rather than guessed.
- Abstracts are left out: exported files get shared, and abstracts are not
  ours to redistribute.
- A retracted paper says so in its note.
- Sources give author names as one string, so family and given names are split
  by rule (:func:`split_name`); groups and consortia are kept whole.
"""

from __future__ import annotations

import dataclasses
import html
import json
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from carousel.core.paper import CanonicalPaper
from carousel.core.text import STOPWORDS, normalize_text

FORMATS: Dict[str, Tuple[str, str]] = {
    "bibtex": ("bib", "application/x-bibtex"),
    "ris": ("ris", "application/x-research-info-systems"),
    "csl": ("json", "application/vnd.citationstyles.csl+json"),
}
"""Format name -> (file extension, media type)."""

PREPRINT_TYPES = frozenset({"preprint", "posted-content"})


@dataclasses.dataclass(frozen=True)
class Citation:
    paper_id: str
    title: Optional[str] = None
    authors: Tuple[str, ...] = ()
    venue: Optional[str] = None
    date: Optional[str] = None  # partial date: YYYY, YYYY-MM, or YYYY-MM-DD
    doi: Optional[str] = None
    pmid: Optional[str] = None
    pmcid: Optional[str] = None
    arxiv: Optional[str] = None
    url: Optional[str] = None
    language: Optional[str] = None
    preprint: bool = False
    retracted: bool = False

    @property
    def link(self) -> Optional[str]:
        return f"https://doi.org/{self.doi}" if self.doi else self.url

    @property
    def date_parts(self) -> List[int]:
        return [int(x) for x in self.date.split("-")] if self.date else []

    @classmethod
    def build(cls, paper_id: str, *, title: Optional[str], authors: Iterable[str], venue: Optional[str],
              dates: Mapping[str, Optional[str]], identifiers: Mapping[str, Optional[str]], url: Optional[str],
              language: Optional[str], publication_types: Iterable[str], is_retracted: bool) -> "Citation":
        preprint = any(str(t).strip().lower() in PREPRINT_TYPES for t in publication_types)
        order = ("preprint_posted", "first_online", "published") if preprint else \
                ("published", "first_online", "preprint_posted")
        return cls(
            paper_id=paper_id, title=_plain(title), authors=tuple(a for a in (_plain(x) for x in authors) if a),
            venue=_plain(venue), date=next((dates[k] for k in order if dates.get(k)), None),
            url=url, language=language, preprint=preprint, retracted=bool(is_retracted),
            **{k: identifiers.get(k) for k in ("doi", "pmid", "pmcid", "arxiv")})

    @classmethod
    def from_paper(cls, p: CanonicalPaper) -> "Citation":
        return cls.build(p.paper_id, title=p.title, authors=[a.name for a in p.authors], venue=p.venue,
                         dates=p.dates.model_dump(), identifiers=p.identifiers.model_dump(), url=p.url,
                         language=p.language, publication_types=p.publication_types, is_retracted=p.is_retracted)


_MARKUP = re.compile(r"</?[A-Za-z][^<>]*>")


def _plain(text: Optional[str]) -> Optional[str]:
    """One line of plain text: markup tags and entities resolved ("p < 0.05" is kept)."""
    if not text:
        return None
    return " ".join(html.unescape(_MARKUP.sub("", text)).split()) or None


# -------------------------
# Names
# -------------------------

_GROUP = re.compile(r"\b(consortium|group|network|collaborati(?:on|ve)|team|committee|project|initiative|society|"
                    r"association|investigators|organi[sz]ation|institute|university|centers?|centres?|program(?:me)?|"
                    r"study|alliance|foundation|agency|ministry|department)\b", re.I)
_SUFFIX = re.compile(r"^(jr|sr|ii|iii|iv)\.?$", re.I)
_INITIALS = re.compile(r"^[A-Z]{1,3}$")
_PARTICLES = frozenset("van von der den de del della di da dos du la le ten ter zu zur bin ibn al el af av".split())


def split_name(name: str) -> Dict[str, str]:
    """``{"family", "given"[, "suffix"]}`` for a person, ``{"literal"}`` for a group or a single name."""
    if "," in name:
        family, given = (x.strip() for x in name.split(",", 1))
        return {"family": family, "given": given} if family and given else {"literal": name}
    parts = name.split()
    if len(parts) < 2 or _GROUP.search(name):
        return {"literal": name}
    out: Dict[str, str] = {}
    if len(parts) > 2 and _SUFFIX.match(parts[-1]):
        out["suffix"] = parts.pop()
    if _INITIALS.match(parts[-1]) and not any(_INITIALS.match(p) or p.endswith(".") for p in parts[:-1]):
        return {"family": " ".join(parts[:-1]), "given": parts[-1], **out}  # "Smith JA"
    i = len(parts) - 1
    while i > 1 and parts[i - 1] in _PARTICLES:
        i -= 1
    return {"family": " ".join(parts[i:]), "given": " ".join(parts[:i]), **out}


# -------------------------
# BibTeX
# -------------------------

_BIB = {"\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_",
        "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}


def _bib(text: str) -> str:
    return "".join(_BIB.get(ch, ch) for ch in text)


def _bib_name(name: str) -> str:
    n = split_name(name)
    if "literal" in n:
        return "{" + _bib(n["literal"]) + "}"
    return ", ".join(_bib(x) for x in (n["family"], n.get("suffix"), n["given"]) if x)


def _keys(cites: Sequence[Citation]) -> List[str]:
    """Readable keys (``smith2026antigenic``), made unique by appending b, c, ... in order."""
    used: set = set()
    out = []
    for c in cites:
        n = split_name(c.authors[0]) if c.authors else {}
        who = normalize_text(n.get("family") or n.get("literal") or "anon").replace(" ", "")[:24] or "anon"
        word = next((w for w in normalize_text(c.title).split() if w not in STOPWORDS and len(w) > 2), "")
        base = f"{who}{(c.date or '')[:4]}{word}"
        key, i = base, 1
        while key in used:
            i += 1
            key = f"{base}{chr(96 + i)}" if i <= 26 else f"{base}-{i}"
        used.add(key)
        out.append(key)
    return out


def to_bibtex(cites: Sequence[Citation]) -> str:
    entries = []
    for key, c in zip(_keys(cites), cites):
        parts = c.date.split("-") if c.date else []
        notes = (["Retracted"] if c.retracted else []) + (["Preprint"] if c.preprint else []) \
            + ([f"PMID: {c.pmid}"] if c.pmid else []) + ([f"PMCID: {c.pmcid}"] if c.pmcid else [])
        fields = [
            ("title", "{" + _bib(c.title) + "}" if c.title else None),  # inner braces keep the capitalization
            ("author", " and ".join(_bib_name(a) for a in c.authors) or None),
            ("howpublished" if c.preprint else "journal", _bib(c.venue) if c.venue else None),
            ("year", parts[0] if parts else None),
            ("month", str(int(parts[1])) if len(parts) > 1 else None),
            ("doi", c.doi),  # doi, eprint, and url are read verbatim by BibTeX styles: not escaped
            ("eprint", c.arxiv), ("archiveprefix", "arXiv" if c.arxiv else None),
            ("url", c.link), ("note", "; ".join(notes) or None),
        ]
        body = "".join(f"  {k} = {{{v}}},\n" for k, v in fields if v)
        entries.append(f"@{'misc' if c.preprint else 'article'}{{{key},\n{body}}}\n")
    return "\n".join(entries)


# -------------------------
# RIS
# -------------------------

def to_ris(cites: Sequence[Citation]) -> str:
    out: List[str] = []
    for c in cites:
        rows: List[Tuple[str, Optional[str]]] = [("TY", "UNPB" if c.preprint else "JOUR"), ("ID", c.paper_id), ("TI", c.title)]
        for a in c.authors:
            n = split_name(a)
            rows.append(("AU", n.get("literal") or ", ".join(x for x in (n["family"], n["given"], n.get("suffix")) if x)))
        parts = c.date.split("-") if c.date else []
        rows += [("PB" if c.preprint else "JO", c.venue), ("PY", parts[0] if parts else None),
                 ("DA", "/".join(parts) if len(parts) > 1 else None), ("DO", c.doi), ("UR", c.link), ("LA", c.language)]
        rows += [("N1", n) for n in (("Retracted" if c.retracted else None), ("Preprint" if c.preprint else None),
                                     (f"PMID: {c.pmid}" if c.pmid else None), (f"PMCID: {c.pmcid}" if c.pmcid else None)) if n]
        out += [f"{tag}  - {value}" for tag, value in rows if value] + ["ER  - ", ""]
    return "\n".join(out)


# -------------------------
# CSL-JSON
# -------------------------

def to_csl(cites: Sequence[Citation]) -> List[Dict[str, Any]]:
    rows = []
    for c in cites:
        row = {
            "id": c.paper_id, "type": "article" if c.preprint else "article-journal", "title": c.title,
            "author": [split_name(a) for a in c.authors] or None,
            "publisher" if c.preprint else "container-title": c.venue,
            "genre": "preprint" if c.preprint else None,
            "issued": {"date-parts": [c.date_parts]} if c.date else None,
            "DOI": c.doi, "PMID": c.pmid, "PMCID": c.pmcid, "number": f"arXiv:{c.arxiv}" if c.arxiv else None,
            "URL": c.link, "language": c.language, "note": "Retracted" if c.retracted else None,
        }
        rows.append({k: v for k, v in row.items() if v})
    return rows


def render(cites: Sequence[Citation], fmt: str) -> str:
    """The citations as text in ``bibtex``, ``ris``, or ``csl`` (CSL-JSON)."""
    if fmt == "bibtex":
        return to_bibtex(cites)
    if fmt == "ris":
        return to_ris(cites)
    if fmt == "csl":
        return json.dumps(to_csl(cites), indent=2, ensure_ascii=False) + "\n"
    raise ValueError(f"unknown citation format {fmt!r} (expected {', '.join(FORMATS)})")


__all__ = ["Citation", "FORMATS", "render", "split_name", "to_bibtex", "to_csl", "to_ris"]
