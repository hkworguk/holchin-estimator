"""Single source for all help text: tooltips, the user guide, and parameter explanations.

Everything lives in ``help_content.yaml`` next to this module. Each text is a Jinja2 template
(https://jinja.palletsprojects.com) rendered against the model when the help is served, so
numbers quoted in the help (defaults, growth ranges, worked-example results, validation
statistics) always match what the tool calculates. Template context:

    setting      the open project's merged settings     {{ setting.hours_per_pm }}
    default      the built-in default settings          {{ default.effort.A }}
    growth()     a maturity level's growth range        {{ growth('SRR', 'new') }} -> "15% / 40% / 80%"
    example      worked-example results (default settings, computed by the model)   {{ example.esloc }}
    validation   statistics on examples/model_validation_baseline.yaml               {{ validation.bias }}
    model        the model's UPPER_CASE constants       {{ model.GROWTH_MIN_CORRELATION }}
    spread       the 'spread' button's percentages      {{ spread.low }} -> "-20%"
    schedule_doubling   % schedule increase when effort doubles (2^D - 1)
    kpi_tips     {tile label: tooltip} (guide only), for building tables with {% for %} loops

Filters: ``pct`` (0.4 -> "40%"), plus Jinja's built-ins (round, sum, length, ...). Numbers are
formatted automatically (85000 -> "85,000", 0.4 -> "0.4"). Guide bodies are HTML and inserted
values are HTML-escaped; tooltips are plain text. A guide section with ``format: markdown`` is
written in Markdown (CommonMark + tables, inline HTML allowed) and converted with markdown-it-py.

A template error or an unknown name renders as ``[[missing: ...]]`` (and the tests fail on it).
The file is re-read automatically when it changes, so help can be edited without a restart.
"""

from __future__ import annotations

import functools
import re
import threading
from pathlib import Path

import jinja2
from markdown_it import MarkdownIt

from . import yamlio

CONTENT_PATH = Path(__file__).with_name("help_content.yaml")
BASELINE_PATH = Path(__file__).resolve().parents[1] / "examples" / "model_validation_baseline.yaml"

_lock = threading.Lock()
_cache: dict = {"mtime": None, "data": None, "example": None, "validation": (None, None)}


# --------------------------------------------------------------------------- loading

def content() -> dict:
    """The parsed content file, re-read when it changes on disk."""
    mtime = CONTENT_PATH.stat().st_mtime
    with _lock:
        if _cache["mtime"] != mtime:
            _cache["data"] = yamlio.load(CONTENT_PATH.read_text(encoding="utf-8")) or {}
            _cache["mtime"] = mtime
            _cache["example"] = None
        return _cache["data"]


def param_text(key: str) -> dict:
    """{'help': short line under the field, 'tip': tooltip text} for a component parameter."""
    entry = (content().get("parameters") or {}).get(key) or {}
    return entry if isinstance(entry, dict) else {"tip": entry}


def driver_description(key: str) -> str | None:
    return (content().get("drivers") or {}).get(key)


def driver_kind(kind: str) -> str | None:
    """Explanation appended to every effort multiplier / scale factor tooltip."""
    return (content().get("driver_kinds") or {}).get(kind)


# --------------------------------------------------------------------------- formatting

def fmt(v, mode: str | None = None) -> str:
    if v is None:
        return "n/a"
    if isinstance(v, str):
        return v
    if mode == "pct":
        return f"{v * 100:g}%"
    if mode == "int" or (isinstance(v, (int, float)) and float(v).is_integer() and abs(v) >= 1):
        return f"{round(v):,}"
    return f"{v:g}"


def _growth_range(settings, level, kind):
    mat = next((m for m in settings.get("maturity", []) if m.get("name") == level), None)
    if not mat:
        return None
    g = mat.get("growth_new" if kind == "new" else "growth_reused") or {}
    return " / ".join(f"{fmt(g.get(k, 0))}%" for k in ("low", "likely", "high"))


# --------------------------------------------------------------------------- computed values

def _example() -> dict:
    """Worked example from the content file, computed with the built-in default settings."""
    with _lock:
        if _cache["example"] is not None:
            return _cache["example"]
    from . import model  # local import: model imports this module
    spec = content().get("example") or {}
    s = model.merged_settings(None)
    attrs = model.default_attributes(s)
    attrs.update(spec.get("attributes") or {})
    m = model.ComponentModel(attrs, s)
    pts = {w: m.point(w) for w in ("low", "likely", "pert", "high")}
    comp = {"id": "example", "type": "component", "name": spec.get("name", "example"), "attributes": attrs}
    mc = model.estimate({"settings": {}, "tree": [comp]})["results"]["example"]["mc"]["effort_pm"]["stats"]
    tri = lambda k: model.tri_values(attrs.get(k))[1]  # noqa: E731 - most likely value
    mat = next(x for x in s["maturity"] if x["name"] == attrs["maturity"])
    lk = pts["likely"]
    out = {
        "name": spec.get("name", ""), "description": spec.get("description", ""),
        "language": attrs.get("language"), "maturity": attrs.get("maturity"),
        "complexity": attrs.get("mult_complexity"),
        "existing_sloc": attrs.get("existing_sloc"), "new_sloc": tri("new_sloc"),
        "dm": tri("percent_design_modified"), "cm": tri("percent_code_modified"), "im": tri("percent_integration"),
        "growth_new": mat["growth_new"]["likely"], "growth_reused": mat["growth_reused"]["likely"],
        "aaf_pct": round(lk["aaf"] * 100, 1), "adapted": round(lk["adapted_esloc"]),
        "growth": round(lk["growth_esloc"]), "esloc": round(lk["esloc"]), "kesloc": round(lk["esloc"] / 1000, 3),
        "pm_likely": round(lk["effort_pm"]), "pm_low": round(pts["low"]["effort_pm"]),
        "pm_high": round(pts["high"]["effort_pm"]), "pm_pert": round(pts["pert"]["effort_pm"]),
        "p50": round(mc["p50"]), "p80": round(mc["p80"]), "p90": round(mc["p90"]),
        "em": round(m.em, 3), "A": s["effort"]["A"], "B": s["effort"]["B"],
    }
    for label, factor in m.multipliers.items():
        if factor != 1:
            out["factor_" + re.sub(r"\W+", "_", label.lower()).strip("_")] = factor
    with _lock:
        _cache["example"] = out
    return out


def _validation() -> dict:
    """Accuracy statistics on the validation baseline (cached by file mtime)."""
    if not BASELINE_PATH.exists():
        return {}
    mtime = BASELINE_PATH.stat().st_mtime
    with _lock:
        if _cache["validation"][0] == mtime:
            return _cache["validation"][1]
    from . import server, validate
    rows, _ = validate.collect(server.from_yaml(BASELINE_PATH.read_text(encoding="utf-8")))
    acc = validate.accuracy([(r["predicted"], r["actual"]) for r in rows]) or {}
    ab = validate.fit_ab(rows)
    out = {"n": len(rows), "bias": round(acc.get("bias", 0), 2),
           "under_pct": round((1 - acc.get("bias", 1)) * 100),
           "pred25": round(acc.get("pred25", 0) * 100), "mdmre": round(acc.get("mdmre", 0) * 100),
           "fitted_A": round(ab[0], 2) if ab else None, "fitted_B": round(ab[1], 3) if ab else None}
    with _lock:
        _cache["validation"] = (mtime, out)
    return out


# --------------------------------------------------------------------------- rendering

def _finalize(v):
    """Format every value printed by a template: numbers nicely, text unchanged."""
    return v if isinstance(v, str) else fmt(v)


def _pct(v) -> str:
    return fmt(v, "pct")


def _environment(as_html: bool) -> jinja2.Environment:
    env = jinja2.Environment(autoescape=as_html, undefined=jinja2.StrictUndefined, finalize=_finalize,
                             keep_trailing_newline=True)
    env.filters["pct"] = _pct
    return env


_ENVS = {False: _environment(False), True: _environment(True)}
_MD = MarkdownIt("commonmark", {"html": True}).enable("table")


@functools.lru_cache(maxsize=4096)
def _template(source: str, as_html: bool) -> jinja2.Template:
    return _ENVS[as_html].from_string(source)


class _Lazy:
    """Mapping computed on first use (the worked example and validation stats are not free)."""

    def __init__(self, fn):
        self._fn = fn

    def __getitem__(self, key):
        return self._fn()[key]

    def __getattr__(self, key):
        try:
            return self._fn()[key]
        except KeyError:
            raise AttributeError(key) from None


def context(settings: dict, **extra) -> dict:
    """Template context for the given (merged) project settings."""
    from . import model  # local import: model imports this module

    def growth(level, kind):
        val = _growth_range(settings, level, kind)
        if val is None:
            raise jinja2.UndefinedError(f"no maturity level {level!r} in the settings")
        return val

    spread = settings.get("spread") or {}
    d = (settings.get("schedule") or {}).get("D")
    return {
        "setting": settings, "default": model.DEFAULT_SETTINGS, "growth": growth,
        "example": _Lazy(_example), "validation": _Lazy(_validation),
        "model": {k: getattr(model, k) for k in dir(model) if k.isupper() and not k.startswith("_")},
        "spread": {k: f"{(f - 1) * 100:+g}%".replace("-", "−") for k, f in spread.items()},
        "schedule_doubling": f"{round((2 ** d - 1) * 100)}%" if d is not None else "n/a",
        **extra,
    }


def render(text: str, settings: dict, as_html: bool = False, ctx: dict | None = None) -> str:
    """Render one help text (a Jinja2 template) for the given settings."""
    if not isinstance(text, str) or ("{{" not in text and "{%" not in text):
        return text
    try:
        return _template(text, as_html).render(ctx if ctx is not None else context(settings))
    except Exception as e:  # noqa: BLE001 - shown in the help (and caught by the tests), never a crash
        return f"[[missing: {type(e).__name__}: {e}]]"


def _resolve(obj, settings, as_html, ctx):
    if isinstance(obj, str):
        return render(obj, settings, as_html, ctx)
    if isinstance(obj, list):
        return [_resolve(x, settings, as_html, ctx) for x in obj]
    if isinstance(obj, dict):
        out = {k: _resolve(v, settings, as_html or k in ("body", "lede", "html"), ctx) for k, v in obj.items()}
        if out.get("format") == "markdown" and isinstance(out.get("body"), str):
            out["body"] = _MD.render(out["body"])
        return out
    return obj


def help_payload(settings: dict, parts=("ui", "guide")) -> dict:
    """Resolved UI tooltips and/or user guide for the given (merged) settings."""
    c = content()
    ctx = context(settings)
    out = {}
    if "ui" in parts or "guide" in parts:
        out["ui"] = _resolve(c.get("ui") or {}, settings, False, ctx)
    if "guide" in parts:
        kpi_tips = {label: v.get("tip", "") for label, v in (out["ui"].get("kpi") or {}).items()}
        out["guide"] = _resolve(c.get("guide") or {}, settings, False, dict(ctx, kpi_tips=kpi_tips))
    return {k: v for k, v in out.items() if k in parts}


def anchors(guide: dict) -> set[str]:
    """All section ids in a guide structure."""
    out = set()

    def walk(sections):
        for s in sections or []:
            if s.get("id"):
                out.add(s["id"])
            walk(s.get("sections"))
    walk(guide.get("sections"))
    return out
