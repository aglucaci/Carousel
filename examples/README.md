# Starter Radars

Starter radar configurations for CAROUSEL. Each radar defines a topic, sources,
query set, signal profile, ranking weights, and outputs. The schema is defined
and validated by `src/carousel/core/config.py`.

```bash
pip install -e .
carousel validate examples/*.yml          # check every template
carousel show examples/viral_evolution.yml  # print the resolved config, defaults included
```

`radar_id` defaults to the file name (`viral_evolution.yml` becomes
`viral-evolution`). Unknown fields, unknown sources, duplicate keys, and
duplicate terms are rejected with line numbers.

## Included Templates

| Template | File |
| --- | --- |
| Cancer Evolution Radar | `cancer_evolution.yml` |
| Viral Evolution Radar | `viral_evolution.yml` |
| Metagenomics Radar | `metagenomics.yml` |
| Urban Microbiome Radar | `urban_microbiome.yml` |
| AI Drug Discovery Radar | `ai_drug_discovery.yml` |
| Protein Design Radar | `protein_design.yml` |
| Wastewater Surveillance Radar | `wastewater_surveillance.yml` |
| Single-Cell Genomics Radar | `single_cell_genomics.yml` |

## Use one

```bash
carousel scan examples/cancer_evolution.yml --csv cancer_evolution.csv
```

To make your own, copy a template and edit it. The [guide](https://aglucaci.github.io/Carousel/guide/radars.html) explains the fields.
