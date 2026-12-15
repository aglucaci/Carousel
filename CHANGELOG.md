# Changelog

Changes that users would notice. The [stability policy](https://aglucaci.github.io/Carousel/guide/stability.html) says what counts
as breaking. **Results** lists changes to ranking and other methods, which carry their own versions.

## Unreleased (0.1.0.dev0)

There has been no release yet, so nothing here is final. This is what the first one will contain.

### Added

- **Radars:** one YAML file per topic, searched in PubMed, Europe PMC, OpenAlex, and arXiv, with corrections and retractions
  from Crossref. Duplicate records are merged cautiously, and preprints linked to their published versions.
- **Explained ranking:** relevance, novelty, method match, and discovery, in focused, balanced, and exploratory modes.
- **What's New:** new publications, notices, new versions, topic changes, and (off by default) findings on your research question.
- **Trends:** weekly topic counts tested against the field, with checks for false alarms.
- **Method Transfer:** hypotheses from distant fields, each quoting the paper, with tools for experts to judge them.
- **Web app and REST API v1**, scheduled scans, digests by email and RSS, and Docker Compose.
- **Sharing:** users with their own tokens, and private radars with viewers, editors, and owners.
- **Citations:** BibTeX, RIS, and CSL-JSON export, and Zotero in both directions.
- **Documentation** for all of the above.

### Breaking

For anyone running the development version:

- Adding the first user (`carousel users add`) turns sign-in on for good. `CAROUSEL_API_TOKEN` then stops working, and existing
  radars belong to the user `local`. Nothing changes until you do.
- The database needs `carousel db upgrade` after an update.

### Results

- Ranking 0.4.0: on a shared radar, a paper counts once for each member who judged it. One-person radars rank as under 0.3.0.
- Ranking 0.3.0: adds discovery (Method Transfer). Without a shared topic map, as under 0.2.0.
- Ranking 0.2.0: adds citation links to relevance. Without seed or saved papers, as under 0.1.0.
- Ranking 0.1.0: relevance, novelty, and method match. Runs before it used the older ETHER score, `0.0.1-ether`.
