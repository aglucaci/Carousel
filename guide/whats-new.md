# What's New

**What's New** answers one question: what has changed in my area since the last scan? It is a page in the web app, and
part of each digest.

A radar's first scan is its baseline, so it reports nothing. Changes appear from the second scan on.

| Change | Reported when |
| --- | --- |
| New publication | A recommended paper was never seen by this radar before, **and** was published inside the scan's window |
| Correction, retraction, or notice | A paper the radar recommended, or you saved or marked relevant, gained a notice since the last scan |
| New version | A preprint and its published version were linked |
| Finding on your question | A new publication reports a finding on the radar's `research_question` (off by default) |
| Topic growth | A topic is growing faster than its field, and passed every check in [Trends](trends.md) |
| New method in a topic | One of your methods appears in several recent papers of a topic, and in none of its earlier ones |
| The topic map changed | After a refit, a topic split, merged, appeared, or was retired |

Each change opens an evidence page with the papers, notices, or counts it rests on. If that evidence isn't there, the
change isn't reported. Changes are worked out only from stored runs, so the same history always gives the same list.

## Read it as a digest

Scan twice, then print the latest digest as Markdown, or write an RSS feed:

```bash
carousel scan examples/viral_evolution.yml --quiet
carousel scan examples/viral_evolution.yml --quiet
carousel digest viral-evolution
```

```bash
carousel digest viral-evolution --format rss --out viral-evolution.xml
```

The server can email digests after each scan. See [Web app and API](server.md#digests-and-schedules).

## Topic changes

Topic changes need a topic model, which is fitted once the radar has about 15 papers, and weekly counts
([Trends](trends.md)). The server handles both. From the command line:

```bash
carousel topics events viral-evolution --config examples/viral_evolution.yml
```
