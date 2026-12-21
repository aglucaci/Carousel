# Evaluation

CAROUSEL is built to be measured. The harnesses run on stored data, so anyone can repeat a result.

**What is known so far is limited.** The only benchmark in the repository is a small draft, its annotations still need
expert review, and there are no published results yet on how useful the recommendations are.

## Are the reported trends real?

The benchmark lists episodes with a date an expert would have placed them, and control topics where nothing happened. The
harness replays each week using only what was known by then. These commands run in a checkout, from recorded counts, with no
network:

```bash
carousel eval delta benchmarks/delta/starter.yml --replay tests/fixtures/http/benchmark_delta.json
```

It reports precision, recall, how many days after the expert date each event was found (negative means before), whether the
result holds when the topic is defined slightly differently, and whether each explanation can be recomputed from its evidence.

One limit to know: today's counts are final, so how slowly databases filled in at the time can't be replayed exactly.

## Are Method Transfers useful?

People judge them as *useful*, *plausible*, or *not a transfer*, each without seeing the others' answers. Judge in the web app at
`/transfers`, or in a spreadsheet. Transfers appear once a [topic map](ranking.md#method-transfer) exists and a scan has found some. Then this
writes one blank sheet per person:

```bash
carousel scan examples/viral_evolution.yml --quiet
carousel topicmap fit
carousel scan examples/viral_evolution.yml --quiet
carousel eval transfer-sheet --annotator AB --annotator CD
```

Then report precision at K, and how far the judges agree (Cohen's kappa), from the filled-in sheets or the app's export:

```bash
carousel eval transfer tests/fixtures/transfer_judgments.json
```

Papers nobody judged are reported as coverage, never counted as misses.

## Write your own benchmark

Copy [`benchmarks/delta/starter.yml`](https://github.com/aglucaci/Carousel/blob/main/benchmarks/delta/starter.yml). Give every
episode a source for its date, and include controls: a benchmark with no quiet topics can't show false alarms. Without
`--replay`, the counts come from the live sources.
