# Ranking and modes

CAROUSEL ranks with a few signals you can inspect, not one opaque rating. **Why this paper?** in the app, and the JSON
export, show each signal's value for each paper.

| Signal | Question it answers |
| --- | --- |
| Relevance | How close is it to your description, queries, seed papers, and feedback? |
| Novelty | How different is it from the papers this radar's store had already seen? |
| Method match | Does it name methods from your `methods_profile`? |
| Discovery | Does it use one of your methods in a distant field? (Method Transfer, below) |

Novelty counts only as far as a paper is relevant, so an odd but off-topic paper can't climb on novelty alone. After scoring, a
diversity step keeps the top of the list from being ten versions of one story.

`momentum` and `evidence` weights are accepted, but not scored yet. Runs say so, and the other weights are rescaled.

## Pick a mode

| Mode | Use it when |
| --- | --- |
| `focused` | You want the papers closest to your topic, and don't mind similar ones |
| `balanced` | The default |
| `exploratory` | You want surprises: more weight on novelty and distant fields, and more variety |

Set `mode` in the radar, or try one for a single scan:

```bash
carousel scan examples/viral_evolution.yml --mode exploratory
```

For finer control, set the weights. They are relative, so only their proportions matter:

```yaml file=weights.yml
radar_name: Viral evolution, methods first
sources: [pubmed]
queries: ["viral evolution"]
methods_profile: [deep mutational scanning, phylodynamics]
ranking:
  relevance: 0.4
  novelty: 0.1
  method_match: 0.4
```

## Two rules that always hold

- **Retractions and corrections are flags, never a penalty.** A retracted paper is left out of new recommendations. A
  corrected one is labelled, so a high score can't hide it.
- **Old is not new.** A paper counts as new only if it was published recently and this store first saw it recently. A database adding
  an old paper is not news.

## Feedback

Saving a paper, or marking it relevant, moves your interest toward it. Marking one irrelevant moves it away. On a shared radar,
each member's view of a paper counts once, and the explanation names who was counted.

## Method Transfer

With a `methods_profile` and a map of topics shared across your radars, CAROUSEL can offer a paper that uses one of your methods in a
field far from yours. It is a **hypothesis**: the method may apply to your question. It always quotes the sentence that
names the method. Build the map once you have a few scans, ideally from several radars:

```bash
carousel scan examples/viral_evolution.yml --quiet
carousel topicmap fit
```

## Compare runs fairly

Each run stores its `ranking_version`, the embedding model, the mode, the weights, and a hash of the config. If two runs rank papers
differently, check those first.

```bash
carousel runs
carousel export RUN_ID --json run.json
```
