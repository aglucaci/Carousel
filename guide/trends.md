# Trends

Trends asks whether a topic is growing **faster than its field**. More papers are published every year, so a rising
count alone means little.

## How it works

1. **Topics.** CAROUSEL groups the radar's papers into topics once it has at least 15.
2. **Weekly counts.** For each topic, and for the radar's whole field, it asks each source how many papers appeared each week.
3. **A model.** It compares the last 4 weeks with the weeks before them, taking the field's growth into account.

## Try it

The trend model needs the `[trends]` extra:

```bash ci="pip install -e"
pip install -e ".[trends]"
```

```bash
carousel scan examples/viral_evolution.yml --quiet
carousel topics list viral-evolution
```

```bash
carousel topics observe viral-evolution --config examples/viral_evolution.yml
carousel topics trends viral-evolution
```

`observe` sends up to 400 small count requests, and fetches no papers. On a server, the scheduler does this every week, and
the **Trends** page draws the result.

## Read a result

Each topic gets a **rate ratio**: its share of the field now, compared with before. `x2.0 [1.4, 2.9]` means it doubled, and the
data fit anything from 1.4 to 2.9 times. A topic is **flagged** only if all of these hold:

- the ratio is at least 1.5, and its interval excludes "no change";
- it survives a correction for testing many topics at once (the false discovery rate is held at 10%);
- there are at least 10 recent papers, and at least 8 weeks before them to compare with;
- the same result holds one week earlier.

## When not to believe it

Databases change too. Before a flag is reported, CAROUSEL checks for the usual false alarms, and names the one that fired:

| Check | What it catches |
| --- | --- |
| Indexing lag | Recent weeks look empty because sources are still adding papers. Those weeks are shown as provisional and left out |
| Field jump | The whole field's count jumped or fell, so the source itself probably changed |
| Topic refit | Counts from different versions of the topics are never mixed |
| Double counting | The rise is mostly preprints and their published versions |

A topic that isn't flagged is not proven flat. It may be too small or too new to tell.
