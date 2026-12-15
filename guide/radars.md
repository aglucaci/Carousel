# Radars

A radar is a YAML file that says what to search for and what matters to you. Copy one of the
[starter radars](https://github.com/aglucaci/Carousel/tree/main/examples), or start with this one:

```yaml file=phage-therapy.yml
radar_name: Phage therapy
description: Bacteriophages as treatments for resistant infections

sources: [pubmed, europepmc, openalex]

queries:
  - "phage therapy"
  - "bacteriophage treatment"

exclude:
  - "case report"

filters:
  date_range: "last_90_days"

mode: balanced
methods_profile: [metagenomics, cryo-EM, randomized controlled trial]
seed_papers: ["10.1038/s41586-020-2012-7"]
```

Check it, and see the full config with defaults filled in:

```bash
carousel validate phage-therapy.yml
carousel show phage-therapy.yml
```

Mistakes are reported with their line number. Unknown fields are errors, so a typo can't silently do nothing.

## The fields that matter most

- **`queries`** decide what is found. A paper matches if it contains any of them. Use the phrases authors use, and prefer
  several specific ones to one broad one.
- **`description`**, the queries, and `research_question` together describe your interest. Papers are ranked by how close they
  are to it, so a sentence or two here is worth writing.
- **`seed_papers`** are DOIs of papers at the heart of your topic. With OpenAlex among the sources, papers that cite them, or share their references, rank higher.
- **`methods_profile`** lists methods you use or want to watch for.
- **`exclude`** removes every paper that contains one of these terms.
- **`date_range`** is the window each scan searches, such as `last_30_days`.

The file name becomes the radar's ID (`phage-therapy`) unless you set `radar_id`. Runs are stored under the ID, so keep it the
same. The [radar config reference](config.md) has every field.

## Sources

| Source | What it adds |
| --- | --- |
| `pubmed` | Biomedical journals |
| `europepmc` | Life-science journals, plus bioRxiv and medRxiv preprints |
| `openalex` | Every field, and the citation links |
| `arxiv` | arXiv preprints |
| `crossref` | Doesn't search. It checks the papers the others found for corrections, retractions, and published versions |

`biorxiv` and `medrxiv` are accepted, but have no connector of their own: use `europepmc`. Preprints are kept apart from their
published versions and linked to them, never merged.

Sources read queries differently. To write one in a source's own syntax, use `source_queries`:

```yaml file=phage-trials.yml
radar_name: Phage trials
sources: [pubmed, europepmc]
queries: ["phage therapy"]
source_queries:
  pubmed: ['"phage therapy"[MeSH Terms] AND clinical trial[pt]']
```

## Follow a research question

Set `research_question` and `question_tracking: true` to hear when a new publication reports a finding on it, with the
sentence quoted. CAROUSEL doesn't say whether the finding supports or contradicts anything. Matching is by words, so
synonyms are missed.

```yaml file=phage-question.yml
radar_name: Phage resistance
sources: [pubmed]
queries: ["phage therapy"]
research_question: "How do bacteria evolve resistance during phage therapy?"
question_tracking: true
```

## Duplicates

When two records look like the same paper but the evidence isn't conclusive, CAROUSEL keeps both and asks. List the open
questions with:

```bash
carousel scan phage-therapy.yml --quiet
carousel review list carousel.db
```

`carousel review merge`, `distinct`, and `link` answer them ([reference](cli.md#carousel-review-merge)).
