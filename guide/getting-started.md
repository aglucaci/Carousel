# Getting started

You need Python 3.10 or later and an internet connection. Nothing else: papers and runs are kept in one local file.

## Install

CAROUSEL is not on PyPI yet, so install it from a checkout:

```bash
git clone https://github.com/aglucaci/Carousel.git
cd Carousel
```

```bash ci="pip install -e"
pip install -e ".[semantic]"
```

The `[semantic]` extra downloads PyTorch and a small language model, so CAROUSEL can match papers by meaning. Without it
(`pip install -e .`), scans fall back to matching words, and each run says so in its notes.

## Run your first scan

Check a starter radar, then scan it:

```bash
carousel validate examples/viral_evolution.yml
```

```bash
carousel scan examples/viral_evolution.yml --top 10 --csv recommendations.csv
```

The output lists what each source returned, then the ranked papers. A source that fails or is cut short is reported, not
hidden. (This radar names `biorxiv` and `medrxiv`, which have no connector of their own, so its status is `partial`.) The run and its papers are saved in `carousel.db`, next to where you ran the command; use the same file each time,
because "new" means new to that file.

No API keys are required. These environment variables help:

| Variable | What it does |
| --- | --- |
| `OPENALEX_API_KEY` | Lets OpenAlex return more than its first 100 results |
| `NCBI_API_KEY` | Faster PubMed access |
| `CROSSREF_MAILTO` | An email address, for Crossref's faster pool. It is sent to Crossref and never stored |

## Tell it what you think

Each paper has an ID starting with `cp_`. A DOI or PubMed ID works too, as `doi:` or `pmid:`.

```bash
carousel feedback examples/viral_evolution.yml save PAPER_ID
```

`save` and `relevant` pull later rankings toward papers like this one, and `irrelevant` pushes away. `dismiss` only hides
the paper. Papers you saved, dismissed, or judged are not recommended again. Add `--undo` to take one back.

## See what changed

Scan again, then compare the two runs:

```bash
carousel scan examples/viral_evolution.yml --quiet
carousel delta examples/viral_evolution.yml
```

## Use it from Python

```python
from carousel import Radar

results = Radar.from_yaml("examples/viral_evolution.yml").scan()
for item in results.items[:5]:
    print(item["rank"], round(item["score"], 2), item["details"]["paper"]["title"])
results.to_csv("recommendations.csv")
```

A topic is enough to start from:

```python
from carousel import Radar

radar = Radar(topic="phage therapy", sources=["pubmed", "europepmc"], days=30)
print(radar.scan().summary(top=5))
```

## Take the papers with you

```bash
carousel runs
carousel export RUN_ID --bibtex papers.bib --ris papers.ris
carousel library --format bibtex --out saved.bib
```

Next, [write your own radar](radars.md), or [open the web app](server.md).
