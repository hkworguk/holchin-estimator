"""YAML reading and writing for Holchin project and help files, using PyYAML.

A thin wrapper so the rest of the code only sees ``load``, ``dump`` and ``YAMLError``:

* ``load`` uses PyYAML's safe loader (the fast C version when available). It never constructs
  arbitrary Python objects, so project files from other people are safe to open.
* ``dump`` writes the house style the tool has always used: keys in their original order, small
  mappings/lists of plain values inline (``new_sloc: {low: 1, likely: 2, high: 3}``), multi-line
  text as ``|`` blocks, nested lists indented, and an optional ``#`` comment header.
"""

from __future__ import annotations

import yaml

__all__ = ["load", "dump", "YAMLError"]

YAMLError = yaml.YAMLError

_SafeLoader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

# Inline ("flow") style for small collections of plain values, as long as the line stays short.
_FLOW_MAX_ITEMS = 4
_FLOW_MAX_CHARS = 72


def load(text: str):
    """Parse YAML text into Python objects (dicts, lists, str, int, float, bool, None)."""
    if text.startswith("﻿"):
        text = text[1:]
    # Tolerate a stray trailing '---' (an empty second document), common in hand-edited files,
    # but don't silently drop real content in a second document.
    docs = [d for d in yaml.load_all(text, Loader=_SafeLoader)]
    if len([d for d in docs if d is not None]) > 1:
        raise YAMLError("the file contains more than one YAML document ('---'); expected one")
    return next((d for d in docs if d is not None), None)


# --------------------------------------------------------------------------- dumping

class _Dumper(yaml.SafeDumper):
    """Safe dumper with indented sequences ('  - item' under a key, not '- item')."""

    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, False)

    def ignore_aliases(self, data):  # never emit &anchors / *aliases for repeated objects
        return True


def _is_plain(v) -> bool:
    return v is None or isinstance(v, (bool, int, float)) or (isinstance(v, str) and "\n" not in v)


def _short(items) -> bool:
    # measured with the stock dumper: using _Dumper here would recurse back into these representers
    text = yaml.safe_dump(items, default_flow_style=True, sort_keys=False, width=10_000, allow_unicode=True)
    return len(text.strip()) <= _FLOW_MAX_CHARS


def _repr_dict(dumper, data):
    flow = (0 < len(data) <= _FLOW_MAX_ITEMS and all(isinstance(k, str) for k in data)
            and all(_is_plain(v) for v in data.values()) and _short(dict(data)))
    return dumper.represent_mapping("tag:yaml.org,2002:map", data.items(), flow_style=flow)


def _repr_list(dumper, data):
    flow = all(_is_plain(v) for v in data) and _short(list(data))
    return dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=flow)


def _repr_str(dumper, data):
    # Multi-line text as a literal block, unless YAML can't represent it that way (e.g. leading
    # spaces or trailing whitespace on a line), in which case PyYAML falls back to quoting.
    style = "|" if "\n" in data and not data.startswith(" ") else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)


_Dumper.add_representer(dict, _repr_dict)
_Dumper.add_representer(list, _repr_list)
_Dumper.add_representer(tuple, _repr_list)
_Dumper.add_representer(str, _repr_str)


def dump(data, header: str | None = None) -> str:
    """Serialise Python objects to YAML text, with an optional '#' comment header."""
    body = yaml.dump(data, Dumper=_Dumper, sort_keys=False, allow_unicode=True,
                     default_flow_style=False, width=120, indent=2)
    if not header:
        return body
    comment = "\n".join("# " + line if line else "#" for line in header.split("\n"))
    return comment + "\n" + body
