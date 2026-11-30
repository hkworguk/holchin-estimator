"""Single source for all help text: tooltips, the user guide, and parameter explanations.

Everything lives in ``help_content.yaml`` next to this module. Text may contain
placeholders that are resolved against the model at runtime, so numbers quoted in the
help (defaults, growth ranges, worked-example results, validation statistics) always
match what the tool actually calculates:

    {{setting:hours_per_pm}}            current project's setting (dotted path)
    {{default:effort.A}}                built-in default (dotted path)
    {{setting:adaptation_weights.design|pct}}   with a format: pct, int
    {{growth:SRR:new}}                  growth range for a maturity level: "15% / 40% / 80%"
    {{growth_table}}                    HTML table rows of the growth ranges
    {{example:esloc}}                   worked-example result (computed with default settings)
    {{validation:bias}}                 statistic from examples/model_validation_baseline.yaml
    {{model:GROWTH_MIN_CORRELATION}}    a model constant
    {{spread:low}} / {{spread:high}}    the 'spread' button's percentages, e.g. -20% / +50%
    {{schedule_doubling}}               % schedule increase when effort doubles (2^D - 1)
    {{hours_per_year:default}}          hours per PM x 12
    {{kpi_table}}                       HTML table rows built from the KPI tooltips
    {{standards_table}}                 HTML table rows: every standard, level and effort multiplier
    {{activities_table}}                HTML table rows: activity shares and uplift weights
    {{credit_table}}                    HTML table rows: certification credit floors for existing code

An unresolved placeholder renders as ``[[missing: ...]]`` (and the tests fail on it).
The file is re-read automatically when it changes, so help can be edited without a restart.
"""

from __future__ import annotations

import html
import math
import re
import threading
from pathlib import Path

from . import yamlio

CONTENT_PATH = Path(__file__).with_name("help_content.yaml")
BASELINE_PATH = Path(__file__).resolve().parents[1] / "examples" / "model_validation_baseline.yaml"
PLACEHOLDER = re.compile(r"\{\{\s*([a-z_]+)(?::([^}|]*?))?(?:\|([a-z]+))?\s*\}\}")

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


def _path(d, dotted):
    for k in dotted.split("."):
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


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

def render(text: str, settings: dict, as_html: bool = False) -> str:
    """Resolve placeholders in ``text`` against ``settings`` (merged project settings)."""
    if not isinstance(text, str) or "{{" not in text:
        return text
    from . import model

    defaults = model.DEFAULT_SETTINGS
    esc = html.escape if as_html else (lambda x: x)

    def sub(m):
        name, arg, mode = m.group(1), (m.group(2) or "").strip(), m.group(3)
        val = None
        if name == "setting":
            val = _path(settings, arg)
        elif name == "default":
            val = _path(defaults, arg)
        elif name == "growth":
            level, _, kind = arg.rpartition(":")
            val = _growth_range(settings, level, kind)
        elif name == "growth_table":
            return "".join(
                f"<tr><td>{html.escape(m_['name'])}</td><td class=\"num\">{_growth_range(settings, m_['name'], 'new')}</td>"
                f"<td class=\"num\">{_growth_range(settings, m_['name'], 'reused')}</td></tr>"
                for m_ in settings.get("maturity", []))
        elif name == "example":
            val = _example().get(arg)
        elif name == "validation":
            val = _validation().get(arg)
        elif name == "model":
            val = getattr(model, arg, None) if arg.isupper() else None
        elif name == "spread":
            f = _path(settings, f"spread.{arg}")
            val = None if f is None else f"{(f - 1) * 100:+g}%".replace("-", "−")
        elif name == "schedule_doubling":
            d = _path(settings, "schedule.D")
            val = None if d is None else f"{round((2 ** d - 1) * 100)}%"
        elif name == "hours_per_year":
            h = _path(defaults if arg == "default" else settings, "hours_per_pm")
            val = None if h is None else h * 12
        elif name == "standards_table":
            rows = []
            for std in (settings.get("standards") or {}).values():
                levels = list((std.get("levels") or {}).values()) + [
                    dict(s_, label="+ " + s_.get("label", "")) for s_ in (std.get("supplements") or {}).values()]
                for i, lvl in enumerate(levels):
                    e = lvl.get("effort") or {}
                    rng = " / ".join(f"×{fmt(e.get(k, 1))}" for k in ("low", "likely", "high"))
                    head = (f"<td rowspan=\"{len(levels)}\"><b>{html.escape(std.get('name', ''))}</b><div class=\"muted\">"
                            f"{html.escape(std.get('scope', ''))}</div><div class=\"muted\" style=\"font-size:12px\">"
                            f"{html.escape(std.get('source', ''))}</div></td>") if i == 0 else ""
                    sched = f"×{fmt(lvl['schedule'])}" if lvl.get("schedule") is not None else ""
                    hrs = fmt(lvl["verification_hours_per_requirement"]) \
                        if lvl.get("verification_hours_per_requirement") is not None else ""
                    rows.append(f"<tr>{head}<td>{html.escape(lvl.get('label', ''))}</td><td class=\"num\">{rng}</td>"
                                f"<td class=\"num\">{sched}</td><td class=\"num\">{hrs}</td></tr>")
            return "".join(rows)
        elif name == "activities_table":
            acts = settings.get("activities") or []
            total = sum(float(a.get("share") or 0) for a in acts) or 1
            return "".join(f"<tr><td>{html.escape(a.get('name', ''))}</td><td class=\"num\">{fmt(round(float(a.get('share') or 0) / total * 100, 1))}%</td>"
                           f"<td class=\"num\">{fmt(a.get('uplift_weight', 1))}</td></tr>" for a in acts)
        elif name == "credit_table":
            return "".join(f"<tr><td>{html.escape(c.get('name', ''))}</td><td class=\"num\">{fmt(c.get('min_dm', 0))}%</td>"
                           f"<td class=\"num\">{fmt(c.get('min_cm', 0))}%</td><td class=\"num\">{fmt(c.get('min_im', 0))}%</td></tr>"
                           for c in settings.get("certification_credit") or [])
        elif name == "kpi_table":
            kpi = ((content().get("ui") or {}).get("kpi") or {})
            return "".join(f"<tr><td>{html.escape(k)}</td><td>{html.escape(render(v.get('tip', ''), settings))}</td></tr>"
                           for k, v in kpi.items())
        if val is None:
            return f"[[missing: {m.group(0)[2:-2].strip()}]]"
        return esc(fmt(val, mode))

    return PLACEHOLDER.sub(sub, text)


def _resolve(obj, settings, as_html):
    if isinstance(obj, str):
        return render(obj, settings, as_html)
    if isinstance(obj, list):
        return [_resolve(x, settings, as_html) for x in obj]
    if isinstance(obj, dict):
        # guide bodies and ui 'text' snippets are HTML; tooltips are plain text
        return {k: _resolve(v, settings, as_html or k in ("body", "lede", "html")) for k, v in obj.items()}
    return obj


def help_payload(settings: dict, parts=("ui", "guide")) -> dict:
    """Resolved UI tooltips and/or user guide for the given (merged) settings."""
    c = content()
    return {part: _resolve(c.get(part) or {}, settings, False) for part in parts}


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
