# Stability policy

CAROUSEL is before 1.0 and has had no release yet. This page says what you can rely on now, and what changes at 1.0.

## What is covered

| Interface | Promise |
| --- | --- |
| REST API, `/api/v1` | No breaking change within `v1` from 1.0 on |
| Python names in `carousel` | As above. Everything else in the package is internal |
| Command line | Commands and options, as above. The wording of text output is not covered; use `--format json`, `--json`, or `--csv` in scripts |
| Radar files | A file with a supported `schema_version` keeps loading |
| Your data | An update never silently drops stored papers, runs, or feedback. The store and the database are upgraded by migrations |

**Before 1.0**, a minor version (0.2, 0.3) may break any of these except your data. Each break is listed in the
[changelog](changelog.md) under **Breaking**, with what to do about it.

## What counts as breaking

Removing or renaming a route, field, command, option, or public Python name. Making an optional input required. Changing the type or
meaning of a field. Refusing input that used to work.

These don't count: new routes, new optional inputs, and new fields in answers. So **ignore fields you don't know**. New values can
also appear where more kinds are expected, such as event types and flags.

## How something is removed, from 1.0 on

1. It is marked deprecated in the reference and the changelog, with its replacement.
2. It keeps working for at least one minor release and six months.
3. It is removed in the next major version. A broken REST API would be `/api/v2`, next to `v1` for a time.

A security problem may need a faster change. The changelog will say so.

## Results have versions too

Improving the ranking changes results without breaking any interface. So each method has its own version, stored with every
run: `ranking_version`, `explanation_version`, the topic model, the trend model, and others. A changed method gets a new
version, and stored runs are never rewritten. To compare runs, or cite one, quote these versions and the run ID.
