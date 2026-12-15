"""
carousel command-line interface.

    carousel validate RADAR.yml [RADAR.yml ...]   # check configs; exit 1 if any are invalid
    carousel show RADAR.yml [--format json|yaml]  # print the resolved config (defaults filled in)

    carousel review list STORE.db [--status pending|merged|distinct|all] [--format text|json]
    carousel review merge STORE.db KEEP_ID OTHER_ID [--note TEXT]    # same work
    carousel review distinct STORE.db ID_A ID_B [--note TEXT]        # different works
    carousel review split STORE.db SOURCE SOURCE_ID [--note TEXT]    # undo a wrong merge
    carousel digest RADAR_ID [--store S] [--run RUN] [--format markdown|rss|email] [--to ADDRESS]
    carousel extract PAPER_ID [--store S] [--provider rules|anthropic] [--text FILE] [--format text|json]
    carousel consent list|grant|revoke [PROVIDER] [--text public|private] [--store S]
    carousel topics list|fit|papers RADAR_ID [--store S] [--k K] [--topic TOPIC_ID]
    carousel topics observe RADAR_ID --config RADAR.yml [--weeks N] [--budget N]   # weekly counts per topic
    carousel topics trends RADAR_ID [--source S] [--as-of ISO]   # needs the [trends] extra
    carousel topics events RADAR_ID --config RADAR.yml [--as-of ISO]   # derive and store topic events
    carousel topicmap fit|list [--store S] [--k K]          # the topic map shared across radars
    carousel topicmap crosswalk RADAR_ID [--store S]         # a radar's topics on the shared map
    carousel topicmap distance A B [--radar RADAR_ID] [--store S]   # field distance of papers or topics
    carousel eval delta BENCHMARK.yml [--out PREFIX] [--replay FIXTURE.json]   # Study C (needs [trends])
    carousel review link STORE.db PREPRINT_ID PUBLISHED_ID [--note TEXT]   # versions of one work, kept apart
    carousel review unlink STORE.db ID_A ID_B [--note TEXT]          # not versions of one work

    carousel scan RADAR.yml [--store carousel.db] [--as-of DATE] [--top N] [--mode M]
                  [--embedder auto|semantic|hashing|none] [--csv OUT.csv] [--json OUT.json]
    carousel runs [--store carousel.db] [--radar ID]                 # list stored runs
    carousel delta RADAR.yml [--store carousel.db]                   # latest run vs the one before
    carousel export RUN_ID (--csv OUT.csv | --json OUT.json) [--store carousel.db]
    carousel feedback RADAR.yml save|dismiss|relevant|irrelevant REF... [--undo]
    carousel site RUN.json... [--out docs]                           # static dashboard for GitHub Pages
    carousel db upgrade|current|downgrade [--url URL]                # Postgres migrations ([server] extra)
    carousel db import-store STORE.db | import-snapshots CHECKOUT    # copy Phase 1A data into Postgres
    carousel api serve [--host H --port P] | api openapi [--out F]   # REST API v1
    carousel worker [--burst]                                        # scan worker (RQ on Redis)
    carousel scheduler [--once] [--interval SECONDS]                 # enqueue daily/weekly radar scans
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from typing import List, Optional

import yaml

from carousel import __version__
from carousel.core.config import ConfigError, RadarConfig, load_radar


def _summary(cfg: RadarConfig) -> str:
    return (
        f"radar_id={cfg.radar_id} sources={','.join(s.value for s in cfg.sources)} "
        f"queries={len(cfg.queries)} signal_categories={len(cfg.signal_profile)} "
        f"window={cfg.filters.days}d hash={cfg.config_hash()}"
    )


def cmd_validate(args: argparse.Namespace) -> int:
    failed = 0
    ids: dict = {}
    for path in args.paths:
        try:
            cfg = load_radar(path)
        except ConfigError as exc:
            failed += 1
            print(f"FAIL {exc}", file=sys.stderr)
            continue
        if cfg.radar_id in ids:
            failed += 1
            print(f"FAIL {path}: radar_id {cfg.radar_id!r} is also used by {ids[cfg.radar_id]}", file=sys.stderr)
            continue
        ids[cfg.radar_id] = path
        print(f"ok   {path}  {_summary(cfg)}")
        if not args.quiet:
            for w in cfg.warnings():
                print(f"     warning: {w}")
    if len(args.paths) > 1:
        print(f"{len(args.paths) - failed}/{len(args.paths)} valid", file=sys.stderr if failed else sys.stdout)
    return 1 if failed else 0


def cmd_show(args: argparse.Namespace) -> int:
    try:
        cfg = load_radar(args.path)
    except ConfigError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    data = {"config_hash": cfg.config_hash(), **cfg.model_dump(mode="json")}
    if args.format == "json":
        print(json.dumps(data, indent=2))
    else:
        print(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), end="")
    return 0


def _open_store(path: str):
    from pathlib import Path

    from carousel.database import PaperStore

    if not Path(path).exists():
        raise FileNotFoundError(f"{path}: no such store")
    return PaperStore(path)


def cmd_review(args: argparse.Namespace) -> int:
    from carousel.database import StoreError

    try:
        store = _open_store(args.store)
    except (FileNotFoundError, StoreError) as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    try:
        with store:
            if args.action == "list":
                items = store.review_queue(None if args.status == "all" else args.status)
                if args.format == "json":
                    print(json.dumps([dataclasses.asdict(i) for i in items], indent=2))
                    return 0
                for i in items:
                    score = "  -  " if i.score is None else f"{i.score:.3f}"
                    print(f"[{i.status}] {i.kind} score={score} reasons={','.join(i.reasons)}")
                    print(f"    {i.paper_a}  {i.title_a or ''}")
                    print(f"    {i.paper_b}  {i.title_b or ''}")
                print(f"{len(items)} item(s)")
            elif args.action == "merge":
                paper = store.merge_papers(args.keep, args.other, note=args.note)
                print(f"merged {args.other} into {paper.paper_id} ({len(paper.sources)} source records)")
            elif args.action == "distinct":
                store.mark_distinct(args.a, args.b, note=args.note)
                print(f"marked {args.a} and {args.b} as different works")
            elif args.action == "split":
                left, new = store.split(args.source, args.source_id, note=args.note)
                print(f"split {args.source}:{args.source_id} out of {left.paper_id} into {new.paper_id}")
            elif args.action == "link":
                store.link_versions(args.preprint, args.published, note=args.note)
                print(f"linked preprint {args.preprint} to its publication {args.published} (both kept)")
            elif args.action == "unlink":
                n = store.unlink_versions(args.a, args.b, note=args.note)
                print(f"unlinked {args.a} and {args.b} ({n} link(s) removed); sources won't relink them")
    except StoreError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    return 0


def _load_radar_or_fail(path: str):
    from carousel.radar import Radar

    try:
        return Radar.from_yaml(path)
    except ConfigError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return None


def cmd_scan(args: argparse.Namespace) -> int:
    import datetime as dt

    from carousel.feedback import FeedbackError

    radar = _load_radar_or_fail(args.radar)
    if radar is None:
        return 1
    if args.feedback:
        from pathlib import Path

        radar.feedback_path = Path(args.feedback)
    try:
        res = radar.scan(
            store=args.store, as_of=dt.date.fromisoformat(args.as_of) if args.as_of else None, top_n=args.top,
            max_results=args.max_results, mode=args.mode, embedder=args.embedder,
        )
    except (FeedbackError, ValueError, ImportError) as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    if not args.quiet:
        print(res.summary(top=args.top))
    if args.csv:
        print(f"wrote {res.to_csv(args.csv)}")
    if args.json:
        res.to_json(args.json)
        print(f"wrote {args.json}")
    if args.digest_dir:
        from carousel.database import PaperStore

        with PaperStore(args.store) as store:
            for path in write_digests(store, radar.radar_id, radar.config.radar_name, res.run_id, args.digest_dir):
                print(f"wrote {path}")
    return 0


def _store_digest(store, run: dict, radar_name: str):
    import datetime as dt
    import os

    from carousel.notifications import arrivals_from_store, digest_from_run

    executed = dt.datetime.strptime(run["started_at"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=dt.timezone.utc)
    return digest_from_run(run, run["items"], radar_name=radar_name, arrivals=arrivals_from_store(store, run),
                           executed_at=executed, app_url=os.environ.get("CAROUSEL_PUBLIC_URL"),
                           events=store.events(run_id=run["run_id"]))


def write_digests(store, radar_id: str, radar_name: str, run_id: str, out_dir: str) -> list:
    """Write a run's Markdown digest and the radar's RSS feed (its last 20 runs) into ``out_dir``."""
    import os
    from pathlib import Path

    from carousel.notifications import to_markdown, to_rss

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    run = store.get_run(run_id)
    digest = _store_digest(store, run, radar_name)
    md = out / f"{radar_id}-{run['as_of']}-{run_id}.md"
    md.write_text(to_markdown(digest), encoding="utf-8")
    recent = [store.get_run(r["run_id"]) for r in store.list_runs(radar_id)[-20:]]
    feed = out / f"{radar_id}.xml"
    feed.write_text(to_rss([_store_digest(store, r, radar_name) for r in recent], radar_id=radar_id, radar_name=radar_name,
                           link=os.environ.get("CAROUSEL_PUBLIC_URL")), encoding="utf-8")
    return [md, feed]


def cmd_digest(args: argparse.Namespace) -> int:
    from carousel.database import StoreError
    from carousel.notifications import DeliveryError, SmtpSettings, send_email, to_email, to_markdown, to_rss

    try:
        store = _open_store(args.store)
    except (FileNotFoundError, StoreError) as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    with store:
        runs = store.list_runs(args.radar)
        if not runs:
            print(f"FAIL no runs for radar {args.radar!r} in {args.store}", file=sys.stderr)
            return 1
        run = store.get_run(args.run or runs[-1]["run_id"])
        if run is None or run["radar_id"] != args.radar:
            print(f"FAIL unknown run {args.run} for radar {args.radar!r}", file=sys.stderr)
            return 1
        name = args.name or run["radar_name"]
        if args.format == "rss":
            text = to_rss([_store_digest(store, store.get_run(r["run_id"]), name) for r in runs[-20:]],
                          radar_id=args.radar, radar_name=name)
        else:
            digest = _store_digest(store, run, name)
            text = to_markdown(digest)
    if args.format == "email":
        if not args.to:
            print("FAIL --to ADDRESS is required for --format email", file=sys.stderr)
            return 1
        failed = 0
        settings = SmtpSettings.from_env()
        for addr in args.to:
            try:
                send_email(to_email(digest, sender=settings.sender, recipient=addr), settings)
                print(f"sent to {addr}")
            except DeliveryError as exc:
                failed += 1
                print(f"FAIL {addr}: {exc}", file=sys.stderr)
        return 1 if failed else 0
    if args.out:
        from pathlib import Path

        Path(args.out).write_text(text, encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        sys.stdout.write(text)
    return 0


def _print_extraction(e) -> None:
    from carousel.summarization import FIELDS

    print(f"{e.paper_id}  {e.provider} {e.model_version} (schema {e.schema_version}, {e.location})")
    print(f"coverage: {e.coverage.scope}: {e.coverage.statement}")
    quotes = {p.id: p for p in e.passages}
    for name in FIELDS:
        f = e.fields[name]
        if not f.claims:
            print(f"\n{name}: not reported")
            continue
        print(f"\n{name}:")
        for c in f.claims:
            print(f"  - {c.text}")
            for ev in c.evidence:
                where = quotes[ev.passage_id].section if ev.passage_id in quotes else ""
                print(f"      [{ev.passage_id}{', ' + where if where else ''}] \u201c{ev.quote}\u201d")
    if e.rejected:
        print(f"\n{len(e.rejected)} claim(s) dropped by the grounding check:")
        for r in e.rejected[:10]:
            print(f"  - {r.field}: {r.reason}")


def cmd_extract(args: argparse.Namespace) -> int:
    from pathlib import Path

    from carousel.database import StoreError
    from carousel.summarization import ConsentRequired, ExtractionError, extract_paper, make_provider

    try:
        store = _open_store(args.store)
    except (FileNotFoundError, StoreError) as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    with store:
        try:
            provider = make_provider(args.provider, **({"model": args.model} if args.model else {}))
            text = Path(args.text).read_text(encoding="utf-8") if args.text else None
            e = extract_paper(store, args.paper_id, provider, user_text=text, refresh=args.refresh)
        except (StoreError, KeyError) as exc:
            print(f"FAIL unknown paper {exc}", file=sys.stderr)
            return 1
        except (ConsentRequired, ExtractionError, OSError) as exc:
            print(f"FAIL {exc}", file=sys.stderr)
            return 1
    if args.format == "json":
        print(e.model_dump_json(indent=2))
    else:
        _print_extraction(e)
    return 0


def cmd_consent(args: argparse.Namespace) -> int:
    from carousel.database import PaperStore, StoreError

    try:
        with PaperStore(args.store) as store:
            if args.action == "list":
                rows = store.consents()
                for r in rows:
                    state = f"revoked {r['revoked_at']}" if r["revoked_at"] else f"granted {r['granted_at']}"
                    print(f"{r['provider']:<12} {r['text_class']:<8} {state}" + (f"  ({r['note']})" if r["note"] else ""))
                if not rows:
                    print("no consents recorded: external extraction providers cannot run")
                return 0
            if not args.provider:
                print("FAIL name the provider, e.g. anthropic", file=sys.stderr)
                return 1
            classes = args.text or (["public"] if args.action == "grant" else ["public", "private"])
            if args.action == "grant":
                store.grant_consent(args.provider, classes, note=args.note)
                print(f"consent recorded: {', '.join(classes)} text may be sent to {args.provider}")
            else:
                store.revoke_consent(args.provider, classes)
                print(f"consent revoked: {', '.join(classes)} text will not be sent to {args.provider}")
    except StoreError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_topics(args: argparse.Namespace) -> int:
    import datetime as dt

    from carousel.database import StoreError
    from carousel.intelligence.topics import fit_radar
    from carousel.radar import make_embedder

    try:
        store = _open_store(args.store)
    except (FileNotFoundError, StoreError) as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    with store:
        if args.action == "fit":
            emb, notes = make_embedder(args.embedder)
            if emb is None:
                print("FAIL topics need embeddings (choose --embedder hashing or semantic)", file=sys.stderr)
                return 1
            try:
                now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                model, changed = fit_radar(store, args.radar, emb, now, k=args.k)
            except ValueError as exc:
                print(f"FAIL {exc}", file=sys.stderr)
                return 1
            for n in notes:
                print(f"note: {n}")
            if not changed:
                print(f"unchanged: {model.classifier_version} already fits these papers with these settings")
                return 0
            print(f"fitted {model.classifier_version}: {len(model.topics)} topics from "
                  f"{len(model.members)} papers ({model.embedder})")
            labels = {t.topic_id: t.label for t in model.topics}
            for m in model.mapping:
                print(f"  {m['relation']:<8} {m['from_topic'] or '':<14} -> {m['to_topic'] or '':<14} "
                      f"{labels.get(m['to_topic'] or '', '')}")
        model = store.active_topic_model(args.radar)
        if model is None:
            print(f"no topic model for radar {args.radar!r} yet (it is fitted after enough scans, or: carousel topics fit)")
            return 0 if args.action not in ("papers", "observe") else 1
        if args.action == "trends":
            from carousel.intelligence.checks import checked_trends, store_topic_papers
            from carousel.intelligence.trends import TrendsUnavailable

            rows = store.topic_observations(args.radar, model.classifier_version)
            as_of = dt.datetime.fromisoformat(args.as_of.replace("Z", "+00:00")) if args.as_of else dt.datetime.now(dt.timezone.utc)
            if as_of.tzinfo is None:
                as_of = as_of.replace(tzinfo=dt.timezone.utc)
            cutoff = as_of.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            sources = [args.source] if args.source else sorted({r["source"] for r in rows if r["observed_at"] <= cutoff})
            if not sources:
                print("no observations yet: carousel topics observe first")
                return 0
            labels = {t.topic_id: t.label for t in model.topics}
            try:
                all_rows = store.topic_observations(args.radar)
                for src in sources:
                    rep = checked_trends(rows, list(labels), src, as_of, classifier_version=model.classifier_version,
                                         all_rows=all_rows, topic_papers=store_topic_papers(store, model.classifier_version))
                    print(f"{src} ({rep['trend_model_version']}, {rep['checks_version']}, as of {rep['as_of']}; "
                          f"evaluated through {rep['evaluated_through']})")
                    for c in rep["checks"]:
                        if c["status"] == "fired":
                            print(f"  check fired: {c['check']}: {c['detail']}")
                    for t in sorted(rep["topics"], key=lambda x: (not x["flagged"], x.get("q_value") or 2)):
                        if t["status"] != "ok":
                            print(f"  {'':<7} {labels[t['topic_id']][:48]:<48}  {t['status']}")
                            continue
                        mark = "FLAGGED" if t["flagged"] else ""
                        print(f"  {mark:<7} {labels[t['topic_id']][:48]:<48}  x{t['rate_ratio']:.2f} "
                              f"[{t['ci_low']:.2f}, {t['ci_high']:.2f}] q={t['q_value']:.3f} "
                              f"{t['recent_count']} vs {t['expected_recent']:.0f} expected"
                              + (f"  ({', '.join(t['failed'])})" if t["failed"] else ""))
            except TrendsUnavailable as exc:
                print(f"FAIL {exc}", file=sys.stderr)
                return 1
            return 0
        if args.action == "events":
            from carousel.core.config import load_radar
            from carousel.intelligence.topic_events import derive_topic_events

            if not args.config:
                print("FAIL events needs the radar's config (its method terms): --config RADAR.yml", file=sys.stderr)
                return 1
            as_of = dt.datetime.fromisoformat(args.as_of.replace("Z", "+00:00")) if args.as_of else dt.datetime.now(dt.timezone.utc)
            if as_of.tzinfo is None:
                as_of = as_of.replace(tzinfo=dt.timezone.utc)
            runs = [r for r in store.list_runs(args.radar) if r["started_at"] <= as_of.strftime("%Y-%m-%dT%H:%M:%S.%fZ")]
            derived = derive_topic_events(store, load_radar(args.config), as_of, runs[-1]["run_id"] if runs else "")
            store.save_events(derived["events"])
            for e in derived["events"]:
                print(f"  {e['type']:<30} {e['title'][:60]:<60} ({len(e['evidence']['papers'])} papers)")
            for w in derived["withheld"]:
                print(f"  withheld {w['type']} ({w['reason']})")
            for n in derived["notes"]:
                print(f"note: {n}")
            print(f"{len(derived['events'])} topic event(s) stored")
            return 0
        if args.action == "observe":
            from carousel.connectors import CONNECTORS
            from carousel.core.config import load_radar
            from carousel.intelligence.observations import counting_connectors, observe

            if not args.config:
                print("FAIL observe needs the radar's config: --config RADAR.yml", file=sys.stderr)
                return 1
            cfg = load_radar(args.config)
            if cfg.radar_id != args.radar:
                print(f"FAIL {args.config} is radar {cfg.radar_id!r}, not {args.radar!r}", file=sys.stderr)
                return 1
            conns = counting_connectors([s.value for s in cfg.sources])
            stats = observe(store, cfg, model, conns, at=dt.datetime.now(dt.timezone.utc), weeks=args.weeks,
                            budget=args.budget)
            print(f"observed {stats['weeks']} week(s) from {', '.join(stats['sources']) or 'no counting source'}: "
                  f"{stats['ok']} counts, {stats['errors']} failed requests"
                  + (" (stopped at the request budget)" if stats["truncated"] else ""))
            return 0 if not stats["errors"] else 1
        if args.action == "list":
            placed = store.paper_topics(model.classifier_version)
            counts: dict = {}
            for v in placed.values():
                counts[v["topic_id"]] = counts.get(v["topic_id"], 0) + 1
            print(f"{model.classifier_version} ({model.embedder}, fitted {model.fitted_at}, k={model.params['k']})")
            for t in model.topics:
                print(f"  {t.topic_id}  {counts.get(t.topic_id, 0):>4} papers  {t.label}")
            print(f"  {'unassigned':<13}  {counts.get(None, 0):>4} papers")
        elif args.action == "papers":
            if not args.topic or model.topic(args.topic) is None:
                print(f"FAIL name a topic of {model.classifier_version} with --topic", file=sys.stderr)
                return 1
            rows = sorted(((v["confidence"], pid) for pid, v in store.paper_topics(model.classifier_version).items()
                           if v["topic_id"] == args.topic), reverse=True)
            for conf, pid in rows:
                p = store.get(pid)
                print(f"  {conf:.3f}  {pid}  {(p.title if p else '')[:100]}")
    return 0


def cmd_topicmap(args: argparse.Namespace) -> int:
    import datetime as dt

    from carousel.database import StoreError
    from carousel.intelligence.shared_topics import SHARED_MAP, crosswalk, field_distance, fit_shared
    from carousel.radar import make_embedder

    try:
        store = _open_store(args.store)
    except (FileNotFoundError, StoreError) as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    with store:
        if args.action == "fit":
            emb, notes = make_embedder(args.embedder)
            if emb is None:
                print("FAIL the topic map needs embeddings (choose --embedder hashing or semantic)", file=sys.stderr)
                return 1
            try:
                now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                model, changed = fit_shared(store, emb, now, k=args.k)
            except ValueError as exc:
                print(f"FAIL {exc}", file=sys.stderr)
                return 1
            for n in notes:
                print(f"note: {n}")
            if not changed:
                print(f"unchanged: {model.classifier_version} already fits these papers with these settings")
                return 0
            print(f"fitted {model.classifier_version}: {len(model.topics)} shared topics from {len(model.members)} papers "
                  f"({', '.join(f'{r}: {n}' for r, n in sorted(model.params['corpus_radars'].items()))})")
            for m in model.mapping:
                print(f"  {m['relation']:<8} {m['from_topic'] or '':<14} -> {m['to_topic'] or ''}")
        model = store.active_topic_model(SHARED_MAP)
        if model is None:
            print("no shared topic map yet: carousel topicmap fit")
            return 0 if args.action == "list" else 1
        if args.action == "list":
            counts: dict = {}
            for v in store.paper_topics(model.classifier_version).values():
                counts[v["topic_id"]] = counts.get(v["topic_id"], 0) + 1
            print(f"{model.classifier_version} ({model.embedder}, fitted {model.fitted_at}, k={model.params['k']})")
            for t in model.topics:
                print(f"  {t.topic_id}  {counts.get(t.topic_id, 0):>5} papers  {t.label}")
            print(f"  {'unassigned':<13}  {counts.get(None, 0):>5} papers")
        elif args.action == "crosswalk":
            if not args.a:
                print("FAIL name a radar: carousel topicmap crosswalk RADAR_ID", file=sys.stderr)
                return 1
            try:
                cw = crosswalk(store, args.a, model)
            except LookupError as exc:
                print(f"FAIL {exc}", file=sys.stderr)
                return 1
            print(f"{cw['classifier_version']} on {cw['shared_version']}")
            for r in cw["topics"]:
                print(f"  {r['radar_topic']}  {r['label']}  ->  {r['primary_label'] or '-'} ({r['relation']}; "
                      f"{r['placed']} of {r['members']} papers placed)")
        elif args.action == "distance":
            if not (args.a and args.b):
                print("FAIL name two papers or topics: carousel topicmap distance A B", file=sys.stderr)
                return 1
            try:
                d = field_distance(store, args.a, args.b, radar_id=args.radar, shared=model)
            except LookupError as exc:
                print(f"FAIL {exc}", file=sys.stderr)
                return 1
            if d["distance"] is None:
                print(f"FAIL no position on the shared map for {args.a if d['a']['shared_topic'] is None else args.b}",
                      file=sys.stderr)
                return 1
            print(f"{d['distance']:.3f}  {d['a']['label']} ({d['a']['basis']})  <->  {d['b']['label']} ({d['b']['basis']})")
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from carousel.connectors import CONNECTORS, HttpClient, ReplayTransport
    from carousel.evaluation.delta import evaluate_benchmark, load_benchmark, report_markdown, write_report
    from carousel.intelligence.trends import TrendsUnavailable

    try:
        bench = load_benchmark(args.benchmark)
    except (OSError, ValueError) as exc:
        print(f"FAIL {args.benchmark}: {exc}", file=sys.stderr)
        return 1
    if args.replay:
        transport = ReplayTransport(args.replay)
        counters = {}

        def counter_for(ep):
            if ep.source not in counters:
                cls = CONNECTORS[ep.source]
                kw = {"api_key": "", **({"date_field": "edat"} if ep.source == "pubmed" else {})} \
                    if ep.source in ("pubmed", "openalex") else {}
                counters[ep.source] = cls(HttpClient(transport, sleep=lambda s: None), **kw)
            return counters[ep.source]
    else:
        cache = {}

        def counter_for(ep):
            from carousel.intelligence.observations import counting_connectors

            return cache.setdefault(ep.source, counting_connectors([ep.source])[ep.source])
    try:
        report = evaluate_benchmark(bench, counter_for)
    except TrendsUnavailable as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    if args.out:
        for path in write_report(report, args.out):
            print(f"wrote {path}")
    else:
        print(report_markdown(report))
    return 0


def cmd_eval_transfer(args: argparse.Namespace) -> int:
    from carousel.evaluation.transfer import evaluate, load, report_markdown, write_report

    try:
        report = evaluate(load(args.judgments))
    except (OSError, ValueError) as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    if args.out:
        for path in write_report(report, args.out):
            print(f"wrote {path}")
    else:
        print(report_markdown(report))
    return 0


def cmd_eval_transfer_sheet(args: argparse.Namespace) -> int:
    from pathlib import Path

    from carousel.database import StoreError
    from carousel.evaluation.transfer import hypotheses, to_sheet

    try:
        store = _open_store(args.store)
    except (FileNotFoundError, StoreError) as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    with store:
        runs = sorted(store.list_runs(args.radar), key=lambda r: r["started_at"], reverse=True)
        rows = hypotheses(store.get_run(r["run_id"]) for r in runs)
    if not rows:
        print("FAIL no method transfers have been offered yet (they need methods_profile and carousel topicmap fit)", file=sys.stderr)
        return 1
    for who in args.annotator:
        path = Path(f"{args.out}-{'-'.join(who.split()).replace('/', '-')}.csv")
        if path.exists():
            print(f"FAIL {path} exists; it may hold judgments, so it is not replaced", file=sys.stderr)
            return 1
        path.write_text(to_sheet(rows, who), encoding="utf-8-sig")  # the mark makes spreadsheets read it as UTF-8
        print(f"wrote {path} ({len(rows)} to judge)")
    return 0


def cmd_runs(args: argparse.Namespace) -> int:
    from carousel.database import StoreError

    try:
        store = _open_store(args.store)
    except (FileNotFoundError, StoreError) as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    with store:
        runs = store.list_runs(args.radar)
    for r in runs:
        print(f"{r['run_id']}  {r['radar_id']:<20} as_of={r['as_of']}  started={r['started_at'][:19]}  "
              f"{r['status']:<7} items={r['n_items']:<3} ranking={r['ranking_version']} model={r['model_version'] or '-'}")
    print(f"{len(runs)} run(s)")
    return 0


def cmd_delta(args: argparse.Namespace) -> int:
    radar = _load_radar_or_fail(args.radar)
    if radar is None:
        return 1
    res = radar.results(store=args.store)
    if res is None:
        print(f"FAIL no runs of {radar.radar_id} in {args.store}", file=sys.stderr)
        return 1
    print(json.dumps(res.delta(), indent=2))
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    from carousel.database import StoreError
    from carousel.radar import ScanResults

    try:
        store = _open_store(args.store)
    except (FileNotFoundError, StoreError) as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    with store:
        run = store.get_run(args.run_id)
        if run is None:
            print(f"FAIL unknown run {args.run_id}", file=sys.stderr)
            return 1
        prev_id = store.previous_run_id(run["radar_id"], run["started_at"])
        res = ScanResults(run, store.get_run(prev_id) if prev_id else None)
        cites = _citations(store, [it["paper_id"] for it in run["items"]])
    for fmt in ("bibtex", "ris", "csl"):
        if getattr(args, fmt):
            _write_citations(cites, fmt, getattr(args, fmt))
    if args.csv:
        print(f"wrote {res.to_csv(args.csv)}")
    if args.json:
        res.to_json(args.json)
        print(f"wrote {args.json}")
    if not (args.csv or args.json or args.bibtex or args.ris or args.csl):
        print(res.to_json())
    return 0


def _citations(store, paper_ids):
    from carousel.citations import Citation

    ids = dict.fromkeys(store.resolve(pid) for pid in paper_ids)
    return [Citation.from_paper(p) for p in map(store.get, ids) if p is not None]


def _write_citations(cites, fmt: str, path: Optional[str]) -> None:
    from pathlib import Path

    from carousel.citations import render

    text = render(cites, fmt)
    if path:
        Path(path).write_text(text, encoding="utf-8")
        print(f"wrote {path} ({len(cites)} papers)")
    else:
        print(text, end="")


def cmd_library(args: argparse.Namespace) -> int:
    from carousel.database import StoreError

    try:
        store = _open_store(args.store)
    except (FileNotFoundError, StoreError) as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    with store:
        cites = _citations(store, store.saved_papers(args.radar))
    if args.format == "text":
        for c in cites:
            print(f"{c.paper_id}  {c.date or '-':<10}  {c.title or ''}")
        print(f"{len(cites)} saved paper(s), as of each radar's last scan")
    else:
        _write_citations(cites, args.format, args.out)
    return 0


def cmd_zotero(args: argparse.Namespace) -> int:
    from carousel.connectors import ConnectorError
    from carousel.database import StoreError
    from carousel.integrations.zotero import ZoteroClient, ZoteroError, ZoteroSettings
    from carousel.integrations.zotero_seeds import SeedsNotWritten, add_seed_papers

    try:
        client = ZoteroClient(ZoteroSettings.from_env())
        if args.action == "push":
            with _open_store(args.store) as store:
                cites = _citations(store, store.saved_papers(args.radar))
            r = client.push(cites, args.collection)
            print(f"{r.library}" + (f", collection {r.collection}" if r.collection else "") + f": {len(r.created)} added, "
                  f"{len(r.added_to_collection)} put in the collection, {len(r.already_there)} already there")
            for f in r.failed:
                print(f"FAIL {f['paper_id']}: {f['error']}", file=sys.stderr)
            return 1 if r.failed else 0
        dois, without = client.collection_dois(args.collection)
        for title in without:
            print(f"skipped (no DOI): {title}", file=sys.stderr)
        if not args.write:
            print("\n".join(dois))
            return 0
        added = add_seed_papers(args.write, dois)
        print(f"{len(added)} seed paper(s) added to {args.write}, {len(dois) - len(added)} already there")
    except (ZoteroError, ConnectorError, StoreError, SeedsNotWritten, OSError) as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_feedback(args: argparse.Namespace) -> int:
    from carousel import feedback as fb

    radar = _load_radar_or_fail(args.radar)
    if radar is None:
        return 1
    path = args.file or radar.feedback_path
    try:
        fb.update(path, args.action, args.refs, remove=args.undo, radar_id=radar.radar_id)
    except fb.FeedbackError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    verb = "removed from" if args.undo else "added to"
    print(f"{len(args.refs)} reference(s) {verb} `{args.action}` in {path}; applied on the next scan")
    return 0


def cmd_site(args: argparse.Namespace) -> int:
    from carousel import site

    try:
        written = site.build(args.runs, args.out)
    except (ValueError, OSError, KeyError) as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    print(f"wrote {len(written)} files to {args.out}")
    return 0


def cmd_db(args: argparse.Namespace) -> int:
    try:
        from carousel.database import importer, postgres
    except ImportError as exc:
        print(f'FAIL Postgres support needs the server extra: pip install "carousel-research[server]" ({exc})',
              file=sys.stderr)
        return 1
    try:
        if args.action == "upgrade":
            postgres.upgrade(args.url, args.revision)
            print(f"database at revision {postgres.current(args.url)}")
        elif args.action == "downgrade":
            postgres.downgrade(args.url, args.revision)
            print(f"database at revision {postgres.current(args.url) or 'base (empty)'}")
        elif args.action == "current":
            print(postgres.current(args.url) or "base (empty)")
        elif args.action == "import-store":
            counts = importer.import_store(args.store, postgres.engine(args.url))
            for table, n in counts.items():
                print(f"  {table:<22} {n}")
            print(f"imported {args.store}")
        elif args.action == "import-snapshots":
            results = importer.import_snapshots(args.root, postgres.engine(args.url), args.radar or None)
            for r in results:
                print(f"  {r.radar_id}: {r.snapshots}/{r.expected_snapshots} snapshots, {r.items}/{r.expected_items} items "
                      f"(+{r.inserted_snapshots} new, {r.linked_items} items linked to papers)")
            print("counts match")
    except (ValueError, importer.ImportCountMismatch) as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_users(args: argparse.Namespace) -> int:
    try:
        from sqlalchemy.orm import Session

        from carousel.api import access
        from carousel.database import postgres
    except ImportError as exc:
        print(f'FAIL users need the server extra: pip install "carousel-research[server]" ({exc})', file=sys.stderr)
        return 1
    try:
        engine = postgres.engine(args.url)
        with Session(engine) as s:
            if args.action == "list":
                for u in access.list_users(s):
                    print(f"{u['user_id']:<20} {u['name'] or '':<24} {u['tokens']} token(s)  {', '.join(u['radars'])}")
            elif args.action == "grant":
                access.set_member(s, args.radar, args.user, args.role)
                print(f"{args.user} is now {args.role} of {args.radar}")
            elif args.action == "revoke":
                print(f"revoked {access.revoke_tokens(s, args.user)} token(s) of {args.user}")
            else:
                first = not access.multi_user(s)
                token = access.add_user(s, args.user, args.name) if args.action == "add" else access.issue_token(s, args.user)
                print(f"token for {args.user} (shown only now; it works like a password):\n{token}")
                if first:
                    print("This server now has users: every request needs a user's token, CAROUSEL_API_TOKEN is no longer used, "
                          "and radars are private to their members. Existing radars belong to the user 'local' "
                          "(`carousel users token local`, or `carousel users grant RADAR USER --role owner`).", file=sys.stderr)
            orphans = access.memberless(s)
            s.commit()
        if orphans and args.action in ("add", "list"):
            print(f"no one can see: {', '.join(orphans)} (carousel users grant RADAR USER --role owner)", file=sys.stderr)
    except (ValueError, LookupError) as exc:
        print(f"FAIL {'not found: ' if isinstance(exc, LookupError) else ''}{exc}", file=sys.stderr)
        return 1
    return 0


def cmd_api(args: argparse.Namespace) -> int:
    try:
        from carousel.api.app import openapi_document
    except ImportError as exc:
        print(f'FAIL the API needs the server extra: pip install "carousel-research[server]" ({exc})', file=sys.stderr)
        return 1
    if args.action == "openapi":
        text = json.dumps(openapi_document(), indent=2, sort_keys=True) + "\n"
        if args.out:
            with open(args.out, "w", encoding="utf-8") as fh:
                fh.write(text)
            print(f"wrote {args.out}")
        else:
            print(text, end="")
        return 0
    import uvicorn

    from carousel.api.app import create_app

    try:
        app = create_app()
    except ValueError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    if not app.state.settings.api_token and args.host not in ("127.0.0.1", "localhost", "::1"):
        print("warning: CAROUSEL_API_TOKEN is not set: unless it has users (carousel users add), anyone who can reach this "
              "server can write to it",
              file=sys.stderr)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def cmd_worker(args: argparse.Namespace) -> int:
    try:
        from redis import Redis
        from rq import Queue, SimpleWorker, Worker

        from carousel.workers.scan import QUEUE
    except ImportError as exc:
        print(f'FAIL the worker needs the server extra: pip install "carousel-research[server]" ({exc})', file=sys.stderr)
        return 1
    import os

    conn = Redis.from_url(os.environ.get("CAROUSEL_REDIS_URL", "redis://localhost:6379/0"))
    # Forking after PyTorch is loaded is unreliable on macOS; run jobs in-process there.
    cls = SimpleWorker if (args.simple or sys.platform == "darwin") else Worker
    worker = cls([Queue(QUEUE, connection=conn)], connection=conn)
    worker.work(burst=args.burst)
    return 0


def cmd_scheduler(args: argparse.Namespace) -> int:
    try:
        from redis import Redis
        from rq import Queue
        from sqlalchemy.orm import sessionmaker

        from carousel.database import postgres
        from carousel.workers import schedule
        from carousel.workers.scan import QUEUE
    except ImportError as exc:
        print(f'FAIL the scheduler needs the server extra: pip install "carousel-research[server]" ({exc})', file=sys.stderr)
        return 1
    import logging
    import os

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    try:
        sessions = sessionmaker(postgres.engine())
    except ValueError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    queue = Queue(QUEUE, connection=Redis.from_url(os.environ.get("CAROUSEL_REDIS_URL", "redis://localhost:6379/0")))
    if args.once:
        jobs = schedule.tick(sessions, queue)
        print(f"enqueued {len(jobs)} scheduled scan(s)" + "".join(f"\n  {j.meta.get('radar_id')}  {j.id}" for j in jobs))
        return 0
    schedule.run_forever(sessions, queue, interval=args.interval)
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="carousel", description="CAROUSEL research radar tools.")
    ap.add_argument("--version", action="version", version=f"carousel {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    v = sub.add_parser("validate", help="Validate radar config files")
    v.add_argument("paths", nargs="+", metavar="RADAR.yml", help="Radar config files")
    v.add_argument("-q", "--quiet", action="store_true", help="Hide warnings")
    v.set_defaults(func=cmd_validate)

    s = sub.add_parser("show", help="Print a radar's resolved config")
    s.add_argument("path", metavar="RADAR.yml", help="A radar config file")
    s.add_argument("--format", choices=("yaml", "json"), default="yaml", help="Output format (default: yaml)")
    s.set_defaults(func=cmd_show)

    r = sub.add_parser("review", help="Review possible duplicate papers in a store")
    rs = r.add_subparsers(dest="action", required=True, metavar="ACTION")
    rl = rs.add_parser("list", help="List the review queue")
    rl.add_argument("store", metavar="STORE.db", help="Paper store (a carousel.db file)")
    rl.add_argument("--status", choices=("pending", "merged", "distinct", "linked", "superseded", "all"), default="pending",
                    help="Only pairs with this status (default: pending)")
    rl.add_argument("--format", choices=("text", "json"), default="text", help="Output format (default: text)")
    rm = rs.add_parser("merge", help="Same work: move OTHER's records into KEEP")
    rm.add_argument("store", metavar="STORE.db", help="Paper store (a carousel.db file)")
    rm.add_argument("keep", metavar="KEEP_ID", help="The paper to keep (paper_id)")
    rm.add_argument("other", metavar="OTHER_ID", help="The duplicate, whose records move to the kept paper")
    rd = rs.add_parser("distinct", help="Different works: never merge or re-queue this pair")
    rd.add_argument("store", metavar="STORE.db", help="Paper store (a carousel.db file)")
    rd.add_argument("a", metavar="ID_A", help="One paper of the pair (paper_id)")
    rd.add_argument("b", metavar="ID_B", help="The other paper (paper_id)")
    rp = rs.add_parser("split", help="Undo a wrong merge: give one source record its own paper")
    rp.add_argument("store", metavar="STORE.db", help="Paper store (a carousel.db file)")
    rp.add_argument("source", help="The record's source, for example pubmed")
    rp.add_argument("source_id", help="The record's ID in that source")
    rk = rs.add_parser("link", help="A preprint and its publication: link them, keeping both papers")
    rk.add_argument("store", metavar="STORE.db", help="Paper store (a carousel.db file)")
    rk.add_argument("preprint", metavar="PREPRINT_ID", help="The preprint's paper_id")
    rk.add_argument("published", metavar="PUBLISHED_ID", help="The published paper's paper_id")
    ru = rs.add_parser("unlink", help="Not versions of one work: remove the link; sources won't relink the pair")
    ru.add_argument("store", metavar="STORE.db", help="Paper store (a carousel.db file)")
    ru.add_argument("a", metavar="ID_A", help="One paper of the pair (paper_id)")
    ru.add_argument("b", metavar="ID_B", help="The other paper (paper_id)")
    for x in (rm, rd, rp, rk, ru):
        x.add_argument("--note", help="Why (kept in the queue and merge log)")
    r.set_defaults(func=cmd_review)

    sc = sub.add_parser("scan", help="Run a radar: query sources, dedup, rank, and save the run")
    sc.add_argument("radar", metavar="RADAR.yml", help="The radar's config file")
    sc.add_argument("--store", default="carousel.db", help="Paper store (default: carousel.db)")
    sc.add_argument("--as-of", help="End date of the window, YYYY-MM-DD (default: today, UTC)")
    sc.add_argument("--top", type=int, default=25, help="How many papers to recommend (default 25)")
    sc.add_argument("--max-results", type=int, default=200, help="Per-source result cap (default 200)")
    sc.add_argument("--mode", choices=("focused", "balanced", "exploratory"), help="Override the radar's mode")
    sc.add_argument("--embedder", choices=("auto", "semantic", "hashing", "none"), default="auto",
                    help="Embeddings: semantic (needs the [semantic] extra), hashing (a non-semantic fallback), auto (semantic "
                         "when installed; default), or none (words only)")
    sc.add_argument("--feedback", help="Feedback file (default: RADAR.feedback.yml next to the radar)")
    sc.add_argument("--csv", help="Also write the recommendations as CSV")
    sc.add_argument("--json", help="Also write the full run as JSON")
    sc.add_argument("--digest-dir", help="Also write the run's Markdown digest and the radar's RSS feed here")
    sc.add_argument("-q", "--quiet", action="store_true", help="Print only problems and the saved files")
    sc.set_defaults(func=cmd_scan)

    dg = sub.add_parser("digest", help="A run's digest as Markdown, the radar's RSS feed, or an email")
    dg.add_argument("radar", metavar="RADAR_ID", help="The radar's ID")
    dg.add_argument("--store", default="carousel.db", help="Paper store (default: carousel.db)")
    dg.add_argument("--run", help="Run ID (default: the radar's latest run)")
    dg.add_argument("--format", choices=("markdown", "rss", "email"), default="markdown",
                    help="markdown, rss, or email (default: markdown)")
    dg.add_argument("--name", help="Radar name to show (default: the name stored with the run)")
    dg.add_argument("--out", help="Write here instead of standard output (markdown, rss)")
    dg.add_argument("--to", action="append", metavar="ADDRESS", help="Email recipient (repeatable); needs CAROUSEL_SMTP_HOST")
    dg.set_defaults(func=cmd_digest)

    ex = sub.add_parser("extract", help="Grounded extraction of a paper: each claim quotes its passage")
    ex.add_argument("paper_id", metavar="PAPER_ID", help="The paper (cp_...)")
    ex.add_argument("--store", default="carousel.db", help="Paper store (default: carousel.db)")
    ex.add_argument("--provider", default="rules", help="rules (local, default) or anthropic (external; needs consent)")
    ex.add_argument("--model", help="Model for an external provider (anthropic: claude-opus-5-5)")
    ex.add_argument("--text", metavar="FILE", help="Read this text instead (private: never exported)")
    ex.add_argument("--refresh", action="store_true", help="Ignore the cache")
    ex.add_argument("--format", choices=("text", "json"), default="text", help="Output format (default: text)")
    ex.set_defaults(func=cmd_extract)

    co = sub.add_parser("consent", help="Consent to send text to an external model provider")
    co.add_argument("action", choices=("list", "grant", "revoke"), help="list consents, or grant or revoke one")
    co.add_argument("provider", nargs="?", help="e.g. anthropic")
    co.add_argument("--store", default="carousel.db", help="Paper store (default: carousel.db)")
    co.add_argument("--text", action="append", choices=("public", "private"),
                    help="Which text: public (abstracts, open full texts; the default to grant) or private (your text)")
    co.add_argument("--note", help="Why, or who agreed")
    co.set_defaults(func=cmd_consent)

    tp = sub.add_parser("topics", help="A radar's topics: list them, fit a new version, or list a topic's papers")
    tp.add_argument("action", choices=("list", "fit", "papers", "observe", "trends", "events"),
                    help="list, fit, or papers; observe counts weekly papers, trends tests them, events stores the topic events")
    tp.add_argument("radar", metavar="RADAR_ID", help="The radar's ID")
    tp.add_argument("--store", default="carousel.db", help="Paper store (default: carousel.db)")
    tp.add_argument("--k", type=int, help="fit: number of topics (default: chosen by silhouette)")
    tp.add_argument("--embedder", choices=("auto", "semantic", "hashing"), default="auto",
                    help="fit: embeddings to cluster (default: semantic when installed)")
    tp.add_argument("--topic", metavar="TOPIC_ID", help="papers: the topic")
    tp.add_argument("--config", metavar="RADAR.yml", help="observe: the radar's config (its queries are the field)")
    tp.add_argument("--weeks", type=int, default=16, help="observe: complete weeks to count, newest first (default 16)")
    tp.add_argument("--budget", type=int, default=400, help="observe: most count requests to send (default 400)")
    tp.add_argument("--source", help="trends: one source only (default: every observed source)")
    tp.add_argument("--as-of", help="trends: use only observations made by this time (ISO; default now)")
    tp.set_defaults(func=cmd_topics)

    tm = sub.add_parser("topicmap", help="The topic map shared across radars: fit, list, a radar's crosswalk, field distance")
    tm.add_argument("action", choices=("fit", "list", "crosswalk", "distance"),
                    help="fit or list the map; crosswalk places a radar's topics on it; distance compares two papers or topics")
    tm.add_argument("a", nargs="?", metavar="A", help="crosswalk: the radar; distance: a paper or topic ID")
    tm.add_argument("b", nargs="?", metavar="B", help="distance: the other paper or topic ID")
    tm.add_argument("--radar", help="distance: read A and B as this radar's topic IDs where they are")
    tm.add_argument("--store", default="carousel.db", help="Paper store (default: carousel.db)")
    tm.add_argument("--k", type=int, help="fit: number of shared topics (default: chosen by silhouette)")
    tm.add_argument("--embedder", choices=("auto", "semantic", "hashing"), default="auto",
                    help="fit: embeddings to cluster (default: semantic when installed)")
    tm.set_defaults(func=cmd_topicmap)

    ev = sub.add_parser("eval", help="Evaluation harnesses (Study C: carousel eval delta)")
    evs = ev.add_subparsers(dest="study", required=True, metavar="STUDY")
    ed = evs.add_parser("delta", help="Research Delta accuracy: replay a benchmark of annotated episodes")
    ed.add_argument("benchmark", metavar="BENCHMARK.yml", help="The benchmark's annotated episodes")
    ed.add_argument("--out", metavar="PREFIX", help="Write PREFIX.md and PREFIX.json (default: Markdown to stdout)")
    ed.add_argument("--replay", metavar="FIXTURE.json", help="Answer count requests from recorded HTTP (no network)")
    ed.set_defaults(func=cmd_eval)
    et = evs.add_parser("transfer", help="Method Transfer: precision at K and agreement from expert judgments")
    et.add_argument("judgments", nargs="+", metavar="FILE", help="The API's judgments.json, or annotators' filled-in CSV sheets")
    et.add_argument("--out", metavar="PREFIX", help="Write PREFIX.md and PREFIX.json (default: Markdown to stdout)")
    et.set_defaults(func=cmd_eval_transfer)
    es = evs.add_parser("transfer-sheet", help="Blank judgment sheets (CSV), one per annotator, from a store's runs")
    es.add_argument("--store", default="carousel.db", help="Paper store (default: carousel.db)")
    es.add_argument("--radar", metavar="RADAR_ID", help="Only this radar's transfers")
    es.add_argument("--annotator", action="append", required=True, metavar="NAME", help="Repeat for each annotator")
    es.add_argument("--out", metavar="PREFIX", default="transfers", help="Writes PREFIX-NAME.csv (default: transfers)")
    es.set_defaults(func=cmd_eval_transfer_sheet)

    ru = sub.add_parser("runs", help="List stored runs")
    ru.add_argument("--store", default="carousel.db", help="Paper store (default: carousel.db)")
    ru.add_argument("--radar", help="Only this radar_id")
    ru.set_defaults(func=cmd_runs)

    de = sub.add_parser("delta", help="What changed between a radar's latest run and the one before")
    de.add_argument("radar", metavar="RADAR.yml", help="The radar's config file")
    de.add_argument("--store", default="carousel.db", help="Paper store (default: carousel.db)")
    de.set_defaults(func=cmd_delta)

    ex = sub.add_parser("export", help="Export a stored run as CSV or JSON")
    ex.add_argument("run_id", metavar="RUN_ID", help="The run (run_..., from `carousel runs`)")
    ex.add_argument("--store", default="carousel.db", help="Paper store (default: carousel.db)")
    ex.add_argument("--csv", help="Write the recommendations as CSV")
    ex.add_argument("--json", help="Write the full run as JSON")
    ex.add_argument("--bibtex", metavar="FILE.bib", help="Write the recommendations as BibTeX")
    ex.add_argument("--ris", metavar="FILE.ris", help="Write the recommendations as RIS")
    ex.add_argument("--csl", metavar="FILE.json", help="CSL-JSON, for Zotero, Pandoc, and citeproc")
    ex.set_defaults(func=cmd_export)

    li = sub.add_parser("library", help="Saved papers, listed or as BibTeX, RIS, or CSL-JSON")
    li.add_argument("--store", default="carousel.db", help="Paper store (default: carousel.db)")
    li.add_argument("--radar", metavar="RADAR_ID", help="Only papers saved in this radar")
    li.add_argument("--format", choices=("text", "bibtex", "ris", "csl"), default="text",
                    help="text lists them; the others are citation files (default: text)")
    li.add_argument("--out", help="Write here instead of standard output (citation formats)")
    li.set_defaults(func=cmd_library)

    zo = sub.add_parser("zotero", help="Send saved papers to Zotero, or read a collection as seed papers; "
                                       "needs ZOTERO_API_KEY and ZOTERO_LIBRARY")
    zos = zo.add_subparsers(dest="action", required=True, metavar="ACTION")
    zp = zos.add_parser("push", help="Add saved papers to Zotero; papers already there are not added again")
    zp.add_argument("--store", default="carousel.db", help="Paper store (default: carousel.db)")
    zp.add_argument("--radar", metavar="RADAR_ID", help="Only papers saved in this radar")
    zp.add_argument("--collection", metavar="KEY", help="Collection key (default: $ZOTERO_COLLECTION, or the library itself)")
    zi = zos.add_parser("seeds", help="A collection's DOIs, for a radar's seed_papers")
    zi.add_argument("--collection", metavar="KEY", help="Collection key (default: $ZOTERO_COLLECTION)")
    zi.add_argument("--write", metavar="RADAR.yml", help="Add them to this radar's seed_papers (comments are kept)")
    zo.set_defaults(func=cmd_zotero)

    fe = sub.add_parser("feedback", help="Save, dismiss, or judge papers (edits the radar's feedback file)")
    fe.add_argument("radar", metavar="RADAR.yml", help="The radar's config file")
    fe.add_argument("action", choices=("save", "dismiss", "relevant", "irrelevant"),
                    help="save, dismiss, relevant, or irrelevant")
    fe.add_argument("refs", nargs="+", metavar="REF", help="paper_id (cp_...) or doi:/pmid:/pmcid:/openalex:/arxiv: ID")
    fe.add_argument("--undo", action="store_true", help="Remove the references instead")
    fe.add_argument("--file", help="Feedback file (default: RADAR.feedback.yml next to the radar)")
    fe.set_defaults(func=cmd_feedback)

    si = sub.add_parser("site", help="Build the static dashboard (GitHub Pages) from run exports")
    si.add_argument("runs", nargs="+", metavar="RUN.json", help="Exports from `carousel scan --json`")
    si.add_argument("--out", default="docs", help="Output directory, replaced entirely (default: docs)")
    si.set_defaults(func=cmd_site)

    db = sub.add_parser("db", help="Postgres (Phase 1B): migrations and imports; needs the [server] extra")
    dbs = db.add_subparsers(dest="action", required=True, metavar="ACTION")
    for name, help_ in (("upgrade", "Apply migrations (default: to head)"), ("downgrade", "Revert migrations (default: to base)"),
                        ("current", "Show the current migration revision")):
        x = dbs.add_parser(name, help=help_)
        x.add_argument("--url", help="Database URL (default: $CAROUSEL_DATABASE_URL)")
        if name != "current":
            x.add_argument("--revision", default="head" if name == "upgrade" else "base",
                           help=f"Alembic revision (default: {'head' if name == 'upgrade' else 'base'})")
    x = dbs.add_parser("import-store", help="Copy a Phase 1A SQLite store into Postgres (idempotent)")
    x.add_argument("store", metavar="STORE.db", help="Paper store (a carousel.db file)")
    x.add_argument("--url", help="Postgres URL (default: CAROUSEL_DATABASE_URL)")
    x = dbs.add_parser("import-snapshots", help="Import run snapshots from a checkout of the snapshots branch; verifies counts")
    x.add_argument("root", metavar="SNAPSHOTS_CHECKOUT", help="A checkout of the snapshots branch")
    x.add_argument("--radar", action="append", help="Only this radar_id (repeatable)")
    x.add_argument("--url", help="Postgres URL (default: CAROUSEL_DATABASE_URL)")
    db.set_defaults(func=cmd_db)

    us = sub.add_parser("users", help="Users of a shared server: add, issue and revoke tokens, put someone on a radar")
    uss = us.add_subparsers(dest="action", required=True, metavar="ACTION")
    for name, text_ in (("add", "Add (or rename) a user and print a token; the first one makes the server multi-user"),
                        ("token", "Print another token for a user (for example for 'local', who owns the existing radars)"),
                        ("revoke", "Revoke all of a user's tokens"), ("list", "Users, their active tokens, and their radars"),
                        ("grant", "Give a user a role on a radar, without being its owner")):
        up = uss.add_parser(name, help=text_)
        if name == "grant":
            up.add_argument("radar", metavar="RADAR_ID", help="The radar's ID")
        if name != "list":
            up.add_argument("user", metavar="USER_ID", help="The user's ID: lowercase letters, digits, - and _")
        if name == "add":
            up.add_argument("--name", help="The name other members see (default: the ID)")
        if name == "grant":
            up.add_argument("--role", choices=("viewer", "editor", "owner"), default="viewer",
                            help="viewer reads, editor also scans and gives feedback, owner also shares (default: viewer)")
        up.add_argument("--url", help="Postgres URL (default: CAROUSEL_DATABASE_URL)")
        up.set_defaults(func=cmd_users)
    api = sub.add_parser("api", help="REST API v1 (Phase 1B); needs the [server] extra")
    apis = api.add_subparsers(dest="action", required=True, metavar="ACTION")
    sv = apis.add_parser("serve", help="Run the API (uvicorn); configure with CAROUSEL_* environment variables")
    sv.add_argument("--host", default="127.0.0.1", help="Address to listen on (default 127.0.0.1: this computer only)")
    sv.add_argument("--port", type=int, default=8000, help="Port to listen on (default 8000)")
    op = apis.add_parser("openapi", help="Print or write the OpenAPI schema")
    op.add_argument("--out", help="Write to this file instead of stdout")
    api.set_defaults(func=cmd_api)

    wk = sub.add_parser("worker", help="Run the scan worker (RQ); run exactly one")
    wk.add_argument("--burst", action="store_true", help="Exit when the queue is empty")
    wk.add_argument("--simple", action="store_true", help="Run jobs in-process (no fork); default on macOS")
    wk.set_defaults(func=cmd_worker)

    sc = sub.add_parser("scheduler", help="Enqueue scheduled (daily/weekly) radar scans; reads CAROUSEL_DATABASE_URL and CAROUSEL_REDIS_URL")
    sc.add_argument("--once", action="store_true", help="Check once, enqueue what is due, and exit (for cron)")
    sc.add_argument("--interval", type=float, default=60.0, help="Seconds between checks (default 60)")
    sc.set_defaults(func=cmd_scheduler)
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
