"""Build the public documentation (plan task 39) into ``<out>/guide/``.

    python scripts/build_docs.py --out docs

Guides are Markdown in ``guide/``; the changelog is ``CHANGELOG.md``. The reference pages are generated, so they can't
drift: the REST API from ``openapi/carousel-v1.json``, the command line from its parser, the Python API from docstrings,
and the radar config from its model. **The build fails if a route, command, option, config field, or public Python name
has no description** (:func:`undocumented`), or if a link between pages is broken.

The Pages workflow runs this after ``carousel site``, which replaces its output directory. Needs the ``[dev]`` extra.
"""

from __future__ import annotations

import argparse
import html
import inspect
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Tuple

import markdown

import carousel
from carousel import cli, site
from carousel.connectors import Connector, CountResult, HttpClient, QueryCoverage, SearchQuery, SearchResult
from carousel.core.paper import SourceRecord

REPO = Path(__file__).resolve().parents[1]
GUIDE = REPO / "guide"
OPENAPI = REPO / "openapi" / "carousel-v1.json"
PAGES = (
    ("Guide", (("index", "Overview"), ("getting-started", "Getting started"), ("radars", "Radars"), ("ranking", "Ranking and modes"),
               ("whats-new", "What's New"), ("trends", "Trends"), ("server", "Web app and API"), ("evaluation", "Evaluation"))),
    ("Reference", (("config", "Radar config"), ("cli", "Command line"), ("python", "Python API"), ("api", "REST API"))),
    ("Project", (("stability", "Stability policy"), ("changelog", "Changelog"), ("contributing", "Contributing"))),
)
CONNECTOR_CONTRACT = (Connector, SearchQuery, SearchResult, QueryCoverage, CountResult, SourceRecord, HttpClient)
METHODS = ("get", "post", "put", "patch", "delete")
e = site.e

CSS = """
.docs{display:grid;grid-template-columns:190px minmax(0,1fr);gap:32px;margin-top:24px}
.docs nav{font-size:14px}.docs nav b{display:block;margin:14px 0 4px;color:var(--muted);font-weight:600}
.docs nav a{display:block;padding:3px 0;color:var(--ink);text-decoration:none}.docs nav a[aria-current]{color:var(--teal);font-weight:600}
.docs article h1{margin-top:0}.docs article h2{font-size:21px;margin-top:36px}.docs article h3{font-size:16px;margin:26px 0 6px;overflow-wrap:anywhere}
.docs code{font:13px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;background:var(--chip);border-radius:4px;padding:1px 4px;overflow-wrap:anywhere}
.docs pre{background:var(--chip);border-radius:8px;padding:12px 14px;overflow-x:auto}.docs pre code{background:none;padding:0;overflow-wrap:normal}
.docs .table{overflow-x:auto}.docs table{border-collapse:collapse;font-size:14px;width:100%;margin:10px 0}
.docs th,.docs td{text-align:left;vertical-align:top;border-bottom:1px solid var(--line);padding:6px 10px 6px 0}.docs th{color:var(--muted);font-weight:600}
.docs blockquote{margin:14px 0;padding:2px 14px;border-left:3px solid var(--gold)}
@media (max-width:760px){.docs{grid-template-columns:minmax(0,1fr);gap:8px}.docs nav div{display:flex;flex-wrap:wrap;gap:2px 14px}.docs nav b{width:100%;margin:6px 0 0}}
"""


class DocsError(Exception):
    """The documentation can't be built as it is."""


# -------------------------
# Markdown
# -------------------------

def md(text: str) -> str:
    """Markdown to HTML. Words after a code block's language are for the example tests, and left out here."""
    text = re.sub(r"^```(\w+)[^\n]*$", r"```\1", text, flags=re.M)
    out = markdown.markdown(text, extensions=["fenced_code", "tables", "toc", "attr_list", "sane_lists"], output_format="html")
    return out.replace("<table>", '<div class="table"><table>').replace("</table>", "</table></div>")


def rst(doc: Optional[str]) -> str:
    """A docstring (the reStructuredText this code base uses) as Markdown."""
    text = re.sub(r":\w+:`~?([^`]+)`", lambda m: f"`{m.group(1).split('.')[-1]}`", inspect.cleandoc(doc or ""))
    return text.replace("``", "`")


def anchor(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def cell(text: str) -> str:
    """Markdown text inside a table."""
    return " ".join(text.split()).replace("|", "\\|")


def table(head: List[str], rows: List[List[str]]) -> str:
    return "\n".join(["| " + " | ".join(r) + " |" for r in [head, ["---"] * len(head), *rows]]) + "\n" if rows else ""


# -------------------------
# JSON Schema (the API's models, and the radar config)
# -------------------------

def type_of(s: Mapping[str, Any], link: str = "#") -> str:
    if "$ref" in s:
        name = s["$ref"].split("/")[-1]
        return f"[{name}]({link}{anchor(name)})"
    for key in ("anyOf", "oneOf", "allOf"):
        if key in s:
            return " or ".join(dict.fromkeys(type_of(x, link) for x in s[key]))
    if "const" in s:
        return f"`{json.dumps(s['const'])}`"
    if "enum" in s:
        return " or ".join(f"`{x}`" for x in s["enum"])
    t = s.get("type", "any")
    if t == "array":
        return f"list of {type_of(s.get('items', {}), link)}"
    if t == "object":
        extra = s.get("additionalProperties")
        return f"object of {type_of(extra, link)}" if isinstance(extra, dict) and extra else "object"
    fmt = {"date": "date", "date-time": "date and time"}.get(s.get("format", ""))
    return fmt or t


def fields_table(schema: Mapping[str, Any]) -> str:
    rows = []
    for name, p in schema.get("properties", {}).items():
        default = "required" if name in schema.get("required", []) else \
            f"`{json.dumps(p['default'], ensure_ascii=False)}`" if p.get("default") is not None else ""
        rows.append([f"`{name}`", cell(type_of(p)), cell(default), cell(p.get("description", ""))])
    return table(["Field", "Type", "Default", "Meaning"], rows)


def schema_md(name: str, schema: Mapping[str, Any]) -> str:
    body = fields_table(schema) if "properties" in schema else f"One of: {cell(type_of(schema))}\n"
    return f"### {name} {{: #{anchor(name)} }}\n\n{rst(schema.get('description'))}\n\n{body}"


def config_schema() -> Dict[str, Any]:
    return carousel.RadarConfig.model_json_schema()


def config_page() -> str:
    s = config_schema()
    defs = s.get("$defs", {})
    parts = ["# Radar config reference\n\nEvery field of a radar file, from the model that validates it. "
             "[Radars](radars.md) explains how to write one.\n",
             "## Radar {: #radarconfig }\n\n" + fields_table(s)]
    return "\n".join(parts + ["## Nested values\n"] + [schema_md(n, d) for n, d in sorted(defs.items())])


# -------------------------
# REST API
# -------------------------

def operations(spec: Mapping[str, Any]) -> Iterator[Tuple[str, str, Dict[str, Any]]]:
    for path, item in spec["paths"].items():
        for method in METHODS:
            if method in item:
                yield method.upper(), path, item[method]


def api_page(spec: Mapping[str, Any]) -> str:
    parts = [f"# REST API reference\n\nVersion `{spec['info']['version']}`, generated from the "
             f"[OpenAPI file]({site.REPO_URL}/blob/main/openapi/carousel-v1.json), which tests compare with the running app. "
             "[Web app and API](server.md) shows how to start the server, sign in, and make a first call. A running server also has "
             "interactive docs at `/api/v1/docs`.\n\n"
             "On a server with users, send `Authorization: Bearer TOKEN` with every request (except `/health`). A radar you are "
             "not a member of answers 404, and a role that is too low answers 403. Invalid input answers 422.\n"]
    by_tag: Dict[str, List[str]] = {}
    for method, path, op in operations(spec):
        out = [f"### {method} {path} {{: #{anchor(method + ' ' + path)} }}\n", rst(op.get("description")) + "\n"]
        params = [p for p in op.get("parameters", []) if p["in"] != "header"]  # Authorization, the same everywhere
        rows = [[f"`{p['name']}`", p["in"] + (", required" if p.get("required") else ""), cell(type_of(p.get("schema", {}))),
                 cell(p.get("description", ""))] for p in params]
        out.append(table(["Parameter", "In", "Type", "Meaning"], rows))
        body = op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
        if body:
            out.append(f"Body (JSON): {type_of(body)}\n")
        for status, r in sorted(op.get("responses", {}).items()):
            if status == "422":
                continue
            schema = r.get("content", {}).get("application/json", {}).get("schema")
            what = r.get("description", "")
            kind = type_of(schema) if schema else ", ".join(f"`{c}`" for c in r.get("content", {}) if c != "application/json")
            out.append(f"Returns **{status}**" + (f": {kind}" if kind and kind != "any" else "")
                       + (f" ({what})" if what not in ("", "Successful Response") else "") + "\n")
        by_tag.setdefault(op.get("tags", ["other"])[0], []).append("\n".join(out))
    parts += [f"## {tag[0].upper() + tag[1:]}\n\n" + "\n".join(ops) for tag, ops in by_tag.items()]
    skip = ("HTTPValidationError", "ValidationError")
    parts.append("## Models\n\n" + "\n".join(schema_md(n, s) for n, s in sorted(spec["components"]["schemas"].items()) if n not in skip))
    return "\n".join(parts)


# -------------------------
# Command line
# -------------------------

def commands(parser: argparse.ArgumentParser, about: str = "") -> Iterator[Tuple[argparse.ArgumentParser, str]]:
    """Every command that does something (not the groups), with its one-line help."""
    subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    if not subs:
        yield parser, about
    for a in subs:
        helps = {c.dest: c.help or "" for c in a._choices_actions}
        for name, sub in a.choices.items():
            yield from commands(sub, helps.get(name, ""))


def arguments(parser: argparse.ArgumentParser) -> List[argparse.Action]:
    return [a for a in parser._actions if not isinstance(a, (argparse._HelpAction, argparse._VersionAction, argparse._SubParsersAction))]


def arg_name(a: argparse.Action) -> str:
    value = a.metavar or ("{" + ",".join(map(str, a.choices)) + "}" if a.choices else a.dest.upper())
    if not a.option_strings:
        return str(value)
    return ", ".join(a.option_strings) + ("" if a.nargs == 0 else f" {value}")


def cli_page() -> str:
    parts = ["# Command-line reference\n\nGenerated from the `carousel` command itself; `carousel COMMAND --help` prints the same. "
             "Commands exit with 0 on success, and 1 or 2 with a message on failure.\n"]
    for parser, about in commands(cli.build_parser()):
        args = arguments(parser)
        line = " ".join([parser.prog] + [("[%s]" if not a.required else "%s") % arg_name(a) + ("..." if a.nargs in ("+", "*") else "")
                                         for a in args if not a.option_strings] + (["[options]"] if any(a.option_strings for a in args) else []))
        rows = [[f"`{arg_name(a)}`".replace("|", "\\|"), cell((a.help or "").replace("%%", "%"))] for a in args]
        parts.append(f"## {parser.prog} {{: #{anchor(parser.prog)} }}\n\n{about}.\n\n```text\n{line}\n```\n\n" + table(["Argument", "Meaning"], rows))
    return "\n".join(parts)


# -------------------------
# Python
# -------------------------

def members(cls: type) -> List[Tuple[str, Any]]:
    """A class's own public methods and properties, in source order."""
    return [(n, v) for n, v in vars(cls).items() if not n.startswith("_")
            and (inspect.isfunction(v) or isinstance(v, (classmethod, staticmethod, property)))
            and not hasattr(v, "wrapped")]  # pydantic's validators


class _Text(str):
    """An annotation shown as written, without quotes."""

    def __repr__(self) -> str:
        return str(self).replace("'", "").replace('"', "")


def signature(name: str, obj: Any) -> str:
    sig = inspect.signature(obj)

    def shown(a: Any) -> Any:
        return _Text(a) if isinstance(a, str) else a

    params = [p.replace(annotation=shown(p.annotation)) for n, p in sig.parameters.items() if n not in ("self", "cls")]
    text = f"{name}{sig.replace(parameters=params, return_annotation=shown(sig.return_annotation))}"
    if len(text) <= 100:
        return text
    star = [i for i, p in enumerate(params) if p.kind is p.KEYWORD_ONLY][:1]  # long: one argument a line
    lines = [str(p) for p in params]
    for i in star:
        lines.insert(i, "*")
    return f"{name}(\n    " + ",\n    ".join(lines) + "\n)" + text[text.rindex(")") + 1:]


def describe(obj: Any, level: str = "##") -> str:
    name = obj.__name__
    if not inspect.isclass(obj):
        return f"{level} {name} {{: #{anchor(name)} }}\n\n```python\n{signature(name, obj)}\n```\n\n{rst(obj.__doc__)}\n"
    out = [f"{level} {name} {{: #{anchor(name)} }}\n"]
    model = hasattr(obj, "model_fields")
    if not model and not issubclass(obj, Exception):
        out.append(f"```python\n{signature(name, obj).removesuffix(' -> None')}\n```\n")
    out.append(rst(obj.__doc__) + "\n")
    if model and obj is carousel.RadarConfig:
        out.append("Its fields are in the [radar config reference](config.md).\n")
    elif model:
        rows = [[f"`{n}`", "required" if f.is_required() else "", cell(f.description or "")] for n, f in obj.model_fields.items()]
        out.append(table(["Field", "", "Meaning"], rows))
    for n, v in members(obj):
        full = f"{name}.{n}"
        out.append(f"{level}# {full} {{: #{anchor(full)} }}\n")
        if not isinstance(v, property):
            out.append(f"```python\n{signature(n, v.__func__ if isinstance(v, (classmethod, staticmethod)) else v)}\n```\n")
        out.append(rst(getattr(v, "__doc__", None)) + "\n")
    return "\n".join(out)


def public() -> List[Any]:
    return [getattr(carousel, n) for n in carousel.__all__ if n != "__version__"]


def python_page() -> str:
    return "\n".join([
        "# Python API reference\n\nGenerated from docstrings. The names in `carousel` are the public API "
        "([stability policy](stability.md)); everything else in the package may change without notice.\n",
        *(describe(o) for o in public()),
        "## Writing a connector {: #writing-a-connector }\n\nWhat a new source implements, from `carousel.connectors` "
        "(see [Contributing](contributing.md)). This interface may change between releases.\n",
        *(describe(o, "###") for o in CONNECTOR_CONTRACT)])


# -------------------------
# Checks and build
# -------------------------

def undocumented(spec: Mapping[str, Any], parser: argparse.ArgumentParser) -> List[str]:
    """Everything users can call that has no description."""
    out = [f"route {m} {p}: no docstring" for m, p, op in operations(spec) if not (op.get("description") or "").strip()]
    for sub, about in commands(parser):
        if not about.strip():
            out.append(f"command {sub.prog}: no help")
        out += [f"command {sub.prog}: {arg_name(a)} has no help" for a in arguments(sub) if not (a.help or "").strip()]
    schema = config_schema()
    out += [f"config {n}.{f}: no description" for n, s in [("RadarConfig", schema), *schema.get("$defs", {}).items()]
            for f, p in s.get("properties", {}).items() if not p.get("description") and n != "LegacyScoring"]
    for obj in public():
        if not (vars(obj).get("__doc__") if inspect.isclass(obj) else obj.__doc__):
            out.append(f"python {obj.__name__}: no docstring")
        if inspect.isclass(obj):
            out += [f"python {obj.__name__}.{n}: no docstring" for n, v in members(obj) if not getattr(v, "__doc__", None)]
    return out


def sources(spec: Mapping[str, Any]) -> Dict[str, str]:
    """Every page's Markdown."""
    made = {"config": config_page, "cli": cli_page, "python": python_page, "api": lambda: api_page(spec),
            "changelog": lambda: (REPO / "CHANGELOG.md").read_text(encoding="utf-8")}
    return {slug: made[slug]() if slug in made else (GUIDE / f"{slug}.md").read_text(encoding="utf-8")
            for _, group in PAGES for slug, _ in group}


def page(slug: str, title: str, body: str) -> str:
    nav = "".join(f"<b>{e(group)}</b>" + "".join(
        f'<a href="{s}.html"{" aria-current=page" if s == slug else ""}>{e(t)}</a>' for s, t in pages) for group, pages in PAGES)
    body = f'<style>{CSS}</style><div class="docs"><nav aria-label="Documentation"><div>{nav}</div></nav><article>{body}</article></div>'
    return site._page(f"{title} · CAROUSEL docs", body, "../", f"CAROUSEL documentation: {title}")


def broken_links(pages: Mapping[str, str]) -> List[str]:
    ids = {slug: set(re.findall(r'id="([^"]+)"', text)) for slug, text in pages.items()}
    out = []
    for slug, text in pages.items():
        for href in re.findall(r'<a href="([^"]+)"', text):
            if re.match(r"https?:|mailto:|\.\./index\.html", href):
                continue
            target, _, frag = html.unescape(href).partition("#")
            to = target.removesuffix(".html") or slug
            if to not in ids or (frag and frag not in ids[to]):
                out.append(f"{slug}: broken link to {href}")
    return out


def build(out: Path) -> List[Path]:
    spec = json.loads(OPENAPI.read_text(encoding="utf-8"))
    missing = undocumented(spec, cli.build_parser())
    if missing:
        raise DocsError("undocumented:\n  " + "\n  ".join(missing))
    titles = {s: t for _, group in PAGES for s, t in group}
    pages = {slug: page(slug, titles[slug], re.sub(r'href="([\w-]+)\.md(#[^"]*)?"', r'href="\1.html\2"', md(text)))
             for slug, text in sources(spec).items()}
    broken = broken_links(pages)
    if broken:
        raise DocsError("\n".join(broken))
    guide = out / "guide"
    shutil.rmtree(guide, ignore_errors=True)
    guide.mkdir(parents=True)
    (out / "assets").mkdir(exist_ok=True)
    for src, dest in site.ASSETS.items():  # the pages share the dashboard's logo
        shutil.copyfile(site.LOGO_DIR / src, out / "assets" / dest)
    for slug, text in pages.items():
        (guide / f"{slug}.html").write_text(text, encoding="utf-8")
    return sorted(guide.iterdir())


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="docs", help="The site's directory; pages go to OUT/guide (default: docs)")
    args = ap.parse_args(argv)
    try:
        written = build(Path(args.out))
    except DocsError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    print(f"wrote {len(written)} pages to {Path(args.out) / 'guide'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
