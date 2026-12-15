"""Adding seed papers to a radar YAML file without touching the rest of it (comments and layout are kept)."""

from __future__ import annotations

from pathlib import Path
from typing import List, Sequence, Union

import yaml

from carousel.core.config import ConfigError, RadarConfig, load_radar


class SeedsNotWritten(ValueError):
    pass


def add_seed_papers(path: Union[str, Path], dois: Sequence[str]) -> List[str]:
    """Add the DOIs the radar doesn't have yet to ``seed_papers``; returns those added.

    The edited text is validated before the file is replaced, so a bad edit never reaches it.
    """
    p = Path(path)
    try:
        current = load_radar(p)
    except ConfigError as exc:
        raise SeedsNotWritten(str(exc)) from None
    added = [d for d in dict.fromkeys(dois) if d not in current.seed_papers]
    if not added:
        return []
    text = p.read_text(encoding="utf-8")
    node = next((v for k, v in yaml.compose(text).value if k.value == "seed_papers"), None)
    quoted = [f'"{d}"' for d in added]
    if node is None:
        new = text.rstrip("\n") + "\n\nseed_papers:\n" + "".join(f"  - {q}\n" for q in quoted)
    elif isinstance(node, yaml.SequenceNode) and node.flow_style:
        end = node.end_mark.index - 1  # the closing bracket
        head = text[:end].rstrip()
        sep = "" if head.endswith(("[", ",")) else ", "
        new = head + (" " if head.endswith(",") else sep) + ", ".join(quoted) + text[end:]
    elif isinstance(node, yaml.SequenceNode) and node.value:
        last = node.value[-1].end_mark
        indent = " " * node.start_mark.column
        eol = text.find("\n", last.index)
        eol = len(text) if eol < 0 else eol
        new = text[:eol] + "".join(f"\n{indent}- {q}" for q in quoted) + text[eol:]
    else:
        raise SeedsNotWritten(f"{p}: seed_papers is not a list; add these yourself: {', '.join(added)}")
    try:
        got = RadarConfig.model_validate(yaml.safe_load(new)).seed_papers
    except (ValueError, yaml.YAMLError) as exc:
        raise SeedsNotWritten(f"{p}: not changed, the result would be invalid ({exc})") from None
    if got != [*current.seed_papers, *added]:
        raise SeedsNotWritten(f"{p}: not changed; add these to seed_papers yourself: {', '.join(added)}")
    p.write_text(new, encoding="utf-8")
    return added


__all__ = ["SeedsNotWritten", "add_seed_papers"]
