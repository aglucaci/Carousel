"""Study C: expert judgments of Method Transfers (plan task 36).

A **hypothesis** is one thing Method Transfer offered: a paper, the radar's method it uses, the field it is in, and the
radar's question, as made by one ranking version, transfer rule, and shared topic map (:func:`hypotheses`). The same
hypothesis offered by several runs is judged once and counts in each of them.

**Judgments** (:data:`JUDGMENTS`), each with an optional note:

``useful``          the judge would follow this up for the radar's question
``plausible``       the method could apply, but it is not worth following up, or the paper doesn't say enough
``not_a_transfer``  it doesn't apply, the paper doesn't really use the method, or it isn't another field

Judges work separately: a sheet or review queue shows a judge their own judgments only, in an order of their own.

**Metrics** (:func:`evaluate`):

- **precision at K**, per ranking version: for each run, the share of its top K transfers (by discovery score) judged
  positive, averaged over runs. *Strict* counts ``useful``; *lenient* counts ``useful`` and ``plausible``. With several
  judges, a transfer counts as the share of its judges who were positive. A run that offered fewer than K is measured on
  what it offered. Transfers nobody judged are left out and reported as coverage, never counted as misses;
- **agreement**, for each pair of judges on what both judged: the share of identical judgments and **Cohen's κ**, over
  the three categories and over positive (lenient) or not. κ is undefined, not 1, when both judges always gave one
  same answer.

A file is JSON (every judge, identifiers and labels only: no quotes or abstracts) or a CSV sheet (one judge).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

from carousel.ranking.transfer import HYPOTHESIS_FLAG

FORMAT = "carousel-transfer-judgments-1"
TRANSFER_EVAL_VERSION = "transfer-eval-1"
JUDGMENTS = ("useful", "plausible", "not_a_transfer")
STRICT, LENIENT = frozenset({"useful"}), frozenset({"useful", "plausible"})
KS = (1, 3, 5, 10)
MIN_KAPPA_ITEMS = 20  # below this, the report says κ is too uncertain to read much into

_IDENTITY = ("radar_id", "paper_id", "method", "field_topic", "question", "ranking_version", "transfer_version",
             "shared_version")
_FIELDS = ("key", *_IDENTITY, "doi", "title", "field", "distance", "discovery")
SHEET_COLUMNS = ("annotator", "judgment", "note", "title", "doi", "method", "field", "question", "quote", "key", "radar_id",
                 "paper_id", "field_topic", "ranking_version", "transfer_version", "shared_version",
                 "offers")


class JudgmentError(ValueError):
    """A judgment file can't be read as it is (the message says where)."""


# -------------------------
# What was offered
# -------------------------

def hypotheses(runs: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Every distinct hypothesis the runs offered, each with its ``offers``: the run and its position by discovery.

    A run holds ``run_id``, ``radar_id``, ``ranking_version``, ``ranking`` (with ``stats.transfer``), and ``items``
    (``paper_id``, ``rank``, ``flags``, ``components``, ``details``), as the engine stores it.
    """
    out: Dict[str, Dict[str, Any]] = {}
    for run in runs:
        made_by = ((run.get("ranking") or {}).get("stats") or {}).get("transfer") or {}
        offered = [it for it in run["items"] if HYPOTHESIS_FLAG in (it.get("flags") or [])]
        offered.sort(key=lambda it: (-(it["components"].get("discovery") or 0.0), it["rank"]))
        for position, it in enumerate(offered, 1):
            t, paper = it["details"]["transfer"], it["details"].get("paper") or {}
            h = {"radar_id": run["radar_id"], "paper_id": it["paper_id"], "method": t["method"],
                 "field_topic": t.get("field_topic"), "question": t.get("question") or "",
                 "ranking_version": run["ranking_version"], "transfer_version": made_by.get("transfer_version") or "",
                 "shared_version": made_by.get("shared_version") or ""}
            key = "hy_" + hashlib.sha256(json.dumps([h[k] for k in _IDENTITY]).encode()).hexdigest()[:16]
            row = out.setdefault(key, {
                "key": key, **h, "doi": paper.get("doi"), "title": paper.get("title"), "url": paper.get("url"),
                "field": t.get("field"), "distance": t.get("distance"), "discovery": it["components"].get("discovery"),
                "quote": t.get("quote"), "section": t.get("section"), "offers": [], "judgments": {}})
            row["offers"].append({"run_id": run["run_id"], "position": position})
    return list(out.values())


def in_order_for(annotator: str, rows: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """A fixed order that differs between judges and says nothing about the ranking."""
    return sorted(rows, key=lambda h: hashlib.sha256(f"{annotator}|{h['key']}".encode()).hexdigest())


# -------------------------
# Files
# -------------------------

def to_dataset(rows: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
    """The JSON form: identifiers, versions, and every judge's labels (no quotes)."""
    return {"format": FORMAT, "hypotheses": [{**{k: h.get(k) for k in _FIELDS}, "offers": h["offers"],
                                              "judgments": h["judgments"]}
                                             for h in sorted(rows, key=lambda h: h["key"])]}


def _cell(value: Any) -> str:
    """Text a spreadsheet won't run as a formula."""
    s = "" if value is None else str(value)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def to_sheet(rows: Iterable[Dict[str, Any]], annotator: str) -> str:
    """A CSV sheet for one judge: their own judgments filled in, nobody else's shown."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, SHEET_COLUMNS, lineterminator="\n")
    w.writeheader()
    for h in in_order_for(annotator, rows):
        mine = h["judgments"].get(annotator) or {}
        w.writerow({k: _cell(v) for k, v in {
            **{k: h.get(k) for k in SHEET_COLUMNS}, "annotator": annotator, "judgment": mine.get("judgment"),
            "note": mine.get("note"), "offers": ";".join(f"{o['run_id']}:{o['position']}" for o in h["offers"])}.items()})
    return buf.getvalue()


def _read_sheet(text: str, where: str) -> List[Dict[str, Any]]:
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    missing = [c for c in ("annotator", "judgment", "key", "offers", "ranking_version") if c not in (reader.fieldnames or [])]
    if missing:
        raise JudgmentError(f"{where}: not a judgment sheet (no column {', '.join(missing)})")
    rows = []
    for n, raw in enumerate(reader, 2):
        r = {k: (v[1:] if v[:1] == "'" and v[1:2] in ("=", "+", "-", "@") else v) for k, v in raw.items() if k and v is not None}
        judgment = (r.get("judgment") or "").strip().lower().replace(" ", "_").replace("-", "_")
        who = (r.get("annotator") or "").strip()
        if judgment and not who:
            raise JudgmentError(f"{where}, row {n}: a judgment without an annotator")
        try:
            offers = [{"run_id": a, "position": int(b)} for a, b in (o.rsplit(":", 1) for o in r["offers"].split(";"))]
        except (ValueError, KeyError):
            raise JudgmentError(f"{where}, row {n}: the offers column was changed") from None
        rows.append({**{k: r.get(k) or None for k in _FIELDS}, "offers": offers,
                     "judgments": {who: {"judgment": judgment, "note": (r.get("note") or "").strip() or None}} if judgment else {}})
    return rows


def load(paths: Sequence[Union[str, Path]]) -> List[Dict[str, Any]]:
    """The hypotheses and judgments of one or more files, combined. A judge who contradicts themself is an error."""
    out: Dict[str, Dict[str, Any]] = {}
    for path in paths:
        p = Path(path)
        text = p.read_text(encoding="utf-8")
        if p.suffix.lower() == ".csv":
            rows = _read_sheet(text, p.name)
        else:
            try:
                data = json.loads(text)
            except ValueError as exc:
                raise JudgmentError(f"{p.name}: not JSON ({exc})") from None
            if not isinstance(data, dict) or data.get("format") != FORMAT:
                raise JudgmentError(f"{p.name}: not a {FORMAT} file")
            rows = data["hypotheses"]
        for h in rows:
            known = out.setdefault(h["key"], {**h, "offers": [], "judgments": {}})
            known["offers"] += [o for o in h["offers"] if o not in known["offers"]]
            for who, j in h["judgments"].items():
                if j.get("judgment") not in JUDGMENTS:
                    raise JudgmentError(f"{p.name}: {who} judged {h.get('title') or h['key']!r} {j.get('judgment')!r}; "
                                        f"expected {', '.join(JUDGMENTS)}")
                if who in known["judgments"] and known["judgments"][who]["judgment"] != j["judgment"]:
                    raise JudgmentError(f"{p.name}: {who} has two different judgments of {h.get('title') or h['key']!r}")
                known["judgments"][who] = dict(j)
    return list(out.values())


# -------------------------
# Metrics
# -------------------------

def cohen_kappa(pairs: Sequence[Tuple[Any, Any]]) -> Optional[float]:
    """Cohen's κ of two judges' labels; None without items, or when chance agreement is already complete."""
    n = len(pairs)
    if not n:
        return None
    observed = sum(a == b for a, b in pairs) / n
    labels = {x for p in pairs for x in p}
    chance = sum(sum(a == x for a, _ in pairs) * sum(b == x for _, b in pairs) for x in labels) / n ** 2
    return None if chance == 1 else (observed - chance) / (1 - chance)


def _precision(rows: Sequence[Mapping[str, Any]], k: int, positive: frozenset, judge: Optional[str] = None) -> Optional[float]:
    by_run: Dict[str, List[float]] = {}
    for h in rows:
        labels = [j["judgment"] for who, j in h["judgments"].items() if judge is None or who == judge]
        if not labels:
            continue
        value = sum(x in positive for x in labels) / len(labels)
        for o in h["offers"]:
            if o["position"] <= k:
                by_run.setdefault(o["run_id"], []).append(value)
    means = [sum(v) / len(v) for v in by_run.values()]
    return sum(means) / len(means) if means else None


def evaluate(rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Precision at K per ranking and transfer version, and agreement between every pair of judges."""
    judges = sorted({who for h in rows for who in h["judgments"]})
    groups: Dict[Tuple[str, str], List[Mapping[str, Any]]] = {}
    for h in rows:
        groups.setdefault((h.get("ranking_version") or "", h.get("transfer_version") or ""), []).append(h)
    versions = []
    for (ranking, transfer), hs in sorted(groups.items()):
        versions.append({
            "ranking_version": ranking, "transfer_version": transfer,
            "shared_versions": sorted({h.get("shared_version") or "" for h in hs}),
            "runs": len({o["run_id"] for h in hs for o in h["offers"]}), "offered": len(hs),
            "judged": sum(1 for h in hs if h["judgments"]),
            "precision": {name: {str(k): _precision(hs, k, pos) for k in KS}
                          for name, pos in (("strict", STRICT), ("lenient", LENIENT))},
            "by_judge": {who: {name: {str(k): _precision(hs, k, pos, who) for k in KS}
                               for name, pos in (("strict", STRICT), ("lenient", LENIENT))} for who in judges},
        })
    agreement = []
    for i, a in enumerate(judges):
        for b in judges[i + 1:]:
            pairs = [(h["judgments"][a]["judgment"], h["judgments"][b]["judgment"]) for h in rows
                     if a in h["judgments"] and b in h["judgments"]]
            agreement.append({
                "judges": [a, b], "items": len(pairs),
                "agreement": sum(x == y for x, y in pairs) / len(pairs) if pairs else None,
                "kappa": cohen_kappa(pairs), "kappa_positive": cohen_kappa([(x in LENIENT, y in LENIENT) for x, y in pairs]),
                "table": {x: {y: sum(p == (x, y) for p in pairs) for y in JUDGMENTS} for x in JUDGMENTS}})
    counts = {who: {j: sum(1 for h in rows if (h["judgments"].get(who) or {}).get("judgment") == j) for j in JUDGMENTS}
              for who in judges}
    return {"eval_version": TRANSFER_EVAL_VERSION, "judges": judges, "counts": counts, "versions": versions,
            "agreement": agreement}


def report_markdown(report: Mapping[str, Any]) -> str:
    def f(x: Optional[float], pct: bool = False) -> str:
        return "—" if x is None else (f"{100 * x:.0f}%" if pct else f"{x:.2f}")

    def esc(x: str) -> str:
        return x.replace("|", "\\|")

    lines = ["# Study C: expert judgment of method transfers", "", f"Evaluator {report['eval_version']}.", ""]
    if not report["judges"]:
        return "\n".join(lines + ["No judgments yet.", ""])
    lines += ["| Judge | " + " | ".join(j.replace("_", " ").capitalize() for j in JUDGMENTS) + " |", "| --- |" + " --- |" * 3]
    lines += [f"| {esc(who)} | " + " | ".join(str(c[j]) for j in JUDGMENTS) + " |" for who, c in report["counts"].items()]
    for v in report["versions"]:
        lines += ["", f"## Ranking {v['ranking_version']}, {v['transfer_version']}", "",
                  f"{v['judged']} of {v['offered']} transfers judged, from {v['runs']} run(s); shared topic map "
                  f"{', '.join(v['shared_versions'])}.", "", "| | " + " | ".join(f"P@{k}" for k in KS) + " |",
                  "| --- |" + " --- |" * len(KS)]
        for who, p in [("All judges", v["precision"]), *((esc(w), p) for w, p in v["by_judge"].items())]:
            for name, label in (("strict", "useful"), ("lenient", "useful or plausible")):
                lines.append(f"| {who}: {label} | " + " | ".join(f(p[name][str(k)], True) for k in KS) + " |")
    lines += ["", "## Agreement", ""]
    if not report["agreement"]:
        lines += ["One judge so far: agreement needs a second.", ""]
    else:
        lines += ["| Judges | Both judged | Same judgment | Cohen's κ | κ, positive or not |", "| --- | --- | --- | --- | --- |"]
        for a in report["agreement"]:
            lines.append(f"| {esc(' and '.join(a['judges']))} | {a['items']} | {f(a['agreement'], True)} | {f(a['kappa'])} | "
                         f"{f(a['kappa_positive'])} |")
        if any(a["items"] < MIN_KAPPA_ITEMS for a in report["agreement"]):
            lines += ["", f"With fewer than {MIN_KAPPA_ITEMS} shared items, κ is very uncertain."]
        lines.append("")
    lines += ["Precision is averaged over runs, on judged transfers only. “—” means not defined: nothing judged, or κ when "
              "both judges always gave the same single answer.", ""]
    return "\n".join(lines)


def write_report(report: Mapping[str, Any], out: Union[str, Path]) -> List[Path]:
    md, js = Path(f"{out}.md"), Path(f"{out}.json")
    md.write_text(report_markdown(report), encoding="utf-8")
    js.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return [md, js]


__all__ = ["FORMAT", "JUDGMENTS", "JudgmentError", "cohen_kappa", "evaluate", "hypotheses", "in_order_for", "load",
           "report_markdown", "to_dataset", "to_sheet", "write_report"]
