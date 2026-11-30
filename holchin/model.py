"""Holchin-style software estimation model.

Pipeline for each component (applied to every Monte Carlo iteration and to the
deterministic low / likely / high / PERT cases):

1.  **Size** in equivalent SLOC (ESLOC), from the component's sizing basis:

    * ``sloc``         new SLOC + existing SLOC x AAF, where
                       AAF = wDM*DM + wCM*CM + wIM*IM  (COCOMO-style adaptation)
    * ``requirements`` (new reqs + existing reqs x %modified) x SLOC/requirement
    * ``use_cases``    (new UCs + existing UCs x %modified) x SLOC/use case
    * ``max`` / ``average`` of the three bases above (bases with no data are ignored)

2.  **Holchin code growth**: new and adapted ESLOC are grown separately by the
    growth percentage for the component's programme maturity, which is itself
    a three-point range that narrows as the programme matures.

3.  **Effort** (person-months) = A x KESLOC^B x language factor x product of
    effort multipliers (complexity, capability, ...).

4.  **Schedule** (months) = C x PM^D; **cost** = PM x hours/PM x labour rate.

Groups are the roll-up of their descendant components: Monte Carlo samples are
summed iteration-by-iteration (with an optional common-cause correlation), so
group percentiles are true percentiles of the total, not sums of percentiles.

Adding parameters
-----------------
* Data-capture parameters: append to ``BASE_PARAMETERS``. Anything stored in a
  component's attributes round-trips through YAML even if unused by the maths.
* Effort multipliers: add an entry under ``settings.multipliers`` (in code
  defaults or directly in the YAML file). It appears in the UI automatically and
  multiplies effort. No code change needed.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import uuid

import numpy as np

from . import helpcontent

# --------------------------------------------------------------------------- defaults

def _t(low, likely, high):
    return {"low": low, "likely": likely, "high": high}


def _standards_defaults() -> dict:
    """Built-in standards. Effort factors are relative to good non-certified practice (= 1.0).
    DO-178C figures are indicative (AFuzion's published relative costs, read cumulatively); the
    others are UNCALIBRATED placeholders mapped by analogous severity. Calibrate with your own data."""
    do178_src = ("Indicative: AFuzion relative-cost figures (E to D +15%, D to C +35%, C to B +10%, "
                 "B to A +5%, read cumulatively). Calibrate with your own projects.")
    mapped = "UNCALIBRATED placeholder: mapped by analogous severity to DO-178C. Calibrate with your own projects."
    lvl_a, lvl_b, lvl_c = _t(1.55, 1.80, 2.30), _t(1.50, 1.70, 2.10), _t(1.35, 1.55, 1.85)
    lvl_d, none = _t(1.05, 1.15, 1.30), _t(1, 1, 1)
    out = {
        "do178c": {
            "name": "DO-178C", "scope": "Airborne software (RTCA DO-178C / EUROCAE ED-12C)", "source": do178_src,
            "replaces_drivers": ["reliability"],
            "levels": {
                "A": {"label": "A - Catastrophic", "effort": lvl_a},
                "B": {"label": "B - Hazardous", "effort": lvl_b},
                "C": {"label": "C - Major", "effort": lvl_c},
                "D": {"label": "D - Minor", "effort": lvl_d},
                "E": {"label": "E - No safety effect", "effort": none},
            },
            "supplements": {
                "do331": {"label": "DO-331 Model-based development", "effort": _t(1.0, 1.05, 1.15)},
                "do332": {"label": "DO-332 Object-oriented technology", "effort": _t(1.0, 1.05, 1.12)},
                "do333": {"label": "DO-333 Formal methods", "effort": _t(0.95, 1.05, 1.20)},
            },
            "overheads": [
                {"name": "Certification plans (PSAC, SDP, SVP, SCMP, SQAP)", "effort": _t(3, 6, 10)},
                {"name": "SOI audits 1-4 and certification liaison", "effort": _t(4, 8, 14)},
                {"name": "SAS, SCI and certification data", "effort": _t(1, 2, 4)},
                {"name": "Tool qualification (DO-330), per tool", "effort": _t(1, 3, 6)},
            ],
        },
        "ecss_q_st_80c": {
            "name": "ECSS-Q-ST-80C", "scope": "Space software product assurance (ECSS)", "source": mapped,
            "replaces_drivers": ["reliability"],
            "levels": {
                "A": {"label": "Category A - Catastrophic", "effort": lvl_a},
                "B": {"label": "Category B - Critical", "effort": lvl_b},
                "C": {"label": "Category C - Major", "effort": lvl_c},
                "D": {"label": "Category D - Minor", "effort": lvl_d},
            },
            "supplements": {},
            "overheads": [
                {"name": "Software product assurance plan and development plan", "effort": _t(3, 5, 9)},
                {"name": "Review support (SRR, PDR, CDR, QR, AR)", "effort": _t(4, 8, 14)},
                {"name": "Independent software verification and validation (ISVV) support", "effort": _t(6, 12, 24)},
            ],
        },
        "iec61508": {
            "name": "IEC 61508", "scope": "Functional safety of E/E/PE systems (generic)", "source": mapped,
            "replaces_drivers": ["reliability"],
            "levels": {
                "SIL4": {"label": "SIL 4", "effort": lvl_a},
                "SIL3": {"label": "SIL 3", "effort": lvl_b},
                "SIL2": {"label": "SIL 2", "effort": lvl_c},
                "SIL1": {"label": "SIL 1", "effort": lvl_d},
            },
            "supplements": {},
            "overheads": [
                {"name": "Safety plan and safety case", "effort": _t(3, 6, 10)},
                {"name": "Functional safety assessment", "effort": _t(2, 5, 9)},
            ],
        },
        "iso26262": {
            "name": "ISO 26262", "scope": "Road vehicles functional safety", "source": mapped,
            "replaces_drivers": ["reliability"],
            "levels": {
                "D": {"label": "ASIL D", "effort": lvl_b},
                "C": {"label": "ASIL C", "effort": lvl_c},
                "B": {"label": "ASIL B", "effort": _t(1.20, 1.35, 1.60)},
                "A": {"label": "ASIL A", "effort": lvl_d},
                "QM": {"label": "QM - Quality managed", "effort": none},
            },
            "supplements": {},
            "overheads": [
                {"name": "Safety plan and safety case", "effort": _t(3, 6, 10)},
                {"name": "Confirmation measures (reviews, audit, assessment)", "effort": _t(2, 5, 9)},
                {"name": "Software tool confidence / qualification", "effort": _t(1, 3, 6)},
            ],
        },
    }
    # Stage 2 (placeholders, keyed by the level's most-likely effort factor): a schedule factor (independence
    # and authority audits add calendar time) and a minimum verification effort per requirement.
    extra = {1.80: (1.15, 10), 1.70: (1.12, 8), 1.55: (1.08, 6), 1.35: (1.05, 4), 1.15: (1.03, 3), 1: (1.0, 0)}
    for std in out.values():
        for lvl in std["levels"].values():
            sched, hrs = extra[lvl["effort"]["likely"]]
            lvl.setdefault("schedule", sched)
            lvl.setdefault("verification_hours_per_requirement", hrs)
    return out


DEFAULT_SETTINGS = {
    "currency": "$",
    "labour_rate_per_hour": 120.0,
    "hours_per_pm": 152.0,
    "effort": {"A": 2.94, "B": 1.10},
    "schedule": {"C": 3.67, "D": 0.318},
    "adaptation_weights": {"design": 0.4, "code": 0.3, "integration": 0.3},
    "sizing": {"sloc_per_requirement": 120.0, "sloc_per_use_case": 900.0},
    "monte_carlo": {"iterations": 3000, "seed": 1234, "correlation": 0.3},
    # Illustrative Holchin growth ranges (% growth from current estimate to
    # delivered size). Calibrate these to your organisation's growth tables.
    "maturity": [
        {"name": "Concept / Proposal", "growth_new": {"low": 20, "likely": 55, "high": 100},
         "growth_reused": {"low": 10, "likely": 30, "high": 60}},
        {"name": "SRR", "growth_new": {"low": 15, "likely": 40, "high": 80},
         "growth_reused": {"low": 8, "likely": 25, "high": 50}},
        {"name": "SDR / SFR", "growth_new": {"low": 10, "likely": 30, "high": 60},
         "growth_reused": {"low": 5, "likely": 18, "high": 40}},
        {"name": "PDR", "growth_new": {"low": 5, "likely": 20, "high": 45},
         "growth_reused": {"low": 3, "likely": 12, "high": 30}},
        {"name": "CDR", "growth_new": {"low": 3, "likely": 12, "high": 30},
         "growth_reused": {"low": 2, "likely": 8, "high": 20}},
        {"name": "TRR / Code complete", "growth_new": {"low": 0, "likely": 5, "high": 15},
         "growth_reused": {"low": 0, "likely": 3, "high": 10}},
        {"name": "Delivered", "growth_new": {"low": 0, "likely": 0, "high": 0},
         "growth_reused": {"low": 0, "likely": 0, "high": 0}},
    ],
    "languages": [
        {"name": "C", "effort_factor": 1.00},
        {"name": "C++", "effort_factor": 1.00},
        {"name": "C#", "effort_factor": 0.95},
        {"name": "Java", "effort_factor": 0.95},
        {"name": "Python", "effort_factor": 0.90},
        {"name": "JavaScript / TypeScript", "effort_factor": 0.95},
        {"name": "Ada", "effort_factor": 1.05},
        {"name": "Rust", "effort_factor": 1.00},
        {"name": "Go", "effort_factor": 0.92},
        {"name": "Fortran", "effort_factor": 1.05},
        {"name": "SQL", "effort_factor": 0.85},
        {"name": "VHDL / Verilog", "effort_factor": 1.20},
        {"name": "Assembly", "effort_factor": 1.40},
        {"name": "Other", "effort_factor": 1.00},
    ],
    # Optional COCOMO II-style scale factors: each becomes a dropdown and its value is
    # added to the effort exponent as B + 0.01 * sum(SF). None by default.
    "scale_factors": {},
    # The 'spread' button on three-point inputs: low = likely x low, high = likely x high.
    "spread": {"low": 0.8, "high": 1.5},
    # Assumptions register: picklists for its fields (the first status/impact is the default for a new one).
    # Categories are suggestions only; any text is allowed.
    "assumptions": {
        "statuses": ["Open", "Validated", "Invalidated", "Retired"],
        "impacts": ["Low", "Medium", "High"],
        "categories": ["Scope", "Requirements", "Reuse", "Technical", "Interfaces", "Staffing", "Schedule",
                       "Customer", "Tools & environment"],
    },
    # Safety / certification standards. Each component may list any number of {standard, level,
    # supplements}. A level's effort factor is three-point (sampled, so higher levels widen the range).
    # Several standards on one component share most activities, so: combined = largest factor x
    # product over the others of (1 + standards_overlap x (factor - 1)).
    "standards_overlap": 0.25,
    # Activity breakdown (stage 2). 'share' = share of baseline effort (normalised to sum to 1);
    # 'uplift_weight' = how much of a standard's extra effort lands in the activity (relative).
    # Placeholders: calibrate from your own effort-by-activity data.
    "activities": [
        {"name": "Requirements", "share": 0.10, "uplift_weight": 1.0},
        {"name": "Design", "share": 0.16, "uplift_weight": 0.7},
        {"name": "Code & unit test", "share": 0.26, "uplift_weight": 0.15},
        {"name": "Integration & test", "share": 0.18, "uplift_weight": 1.0},
        {"name": "Verification & coverage", "share": 0.14, "uplift_weight": 3.0},
        {"name": "CM & QA", "share": 0.08, "uplift_weight": 2.0},
        {"name": "Management", "share": 0.08, "uplift_weight": 0.7},
        {"name": "Certification & liaison", "share": 0.0, "uplift_weight": 0.0},
    ],
    "verification_activity": "Verification & coverage",   # receives the per-requirement verification floor
    "direct_effort_activity": "Certification & liaison",  # default activity for direct-effort items
    # Certification evidence for existing code: minimum DM / CM / IM (%) when a standard applies. Placeholders.
    "certification_credit": [
        {"name": "Certified at this level or higher", "min_dm": 0, "min_cm": 0, "min_im": 0},
        {"name": "Certified at a lower level", "min_dm": 10, "min_cm": 0, "min_im": 50},
        {"name": "Developed to a defined process, not certified", "min_dm": 20, "min_cm": 5, "min_im": 75},
        {"name": "No certification evidence", "min_dm": 30, "min_cm": 10, "min_im": 100},
        {"name": "COTS / third-party (no lifecycle data)", "min_dm": 0, "min_cm": 0, "min_im": 100},
    ],
    "standards": _standards_defaults(),
    # Each multiplier becomes a dropdown in the "Effort adjustment" section.
    "multipliers": {
        "complexity": {"label": "Product complexity", "default": "Nominal",
                       "options": {"Very Low": 0.73, "Low": 0.87, "Nominal": 1.0, "High": 1.17,
                                   "Very High": 1.34, "Extra High": 1.74}},
        "reliability": {"label": "Required reliability", "default": "Nominal",
                        "options": {"Very Low": 0.82, "Low": 0.92, "Nominal": 1.0, "High": 1.10,
                                    "Very High": 1.26}},
        "team_capability": {"label": "Team capability", "default": "Nominal",
                            "options": {"Very Low": 1.34, "Low": 1.15, "Nominal": 1.0, "High": 0.88,
                                        "Very High": 0.76}},
        "platform_volatility": {"label": "Platform volatility", "default": "Nominal",
                                "options": {"Low": 0.87, "Nominal": 1.0, "High": 1.15, "Very High": 1.30}},
        "process_maturity": {"label": "Process maturity (CMMI)", "default": "Level 3",
                             "options": {"Level 1": 1.20, "Level 2": 1.08, "Level 3": 1.0, "Level 4": 0.93,
                                         "Level 5": 0.87}},
    },
}

# Growth is a programme-wide risk, so it is always sampled with at least this correlation.
GROWTH_MIN_CORRELATION = 0.5

SIZE_BASES = {
    "sloc": "SLOC (new + adapted)",
    "requirements": "Requirements",
    "use_cases": "Use cases",
    "max": "Max of available bases",
    "average": "Average of available bases",
    "effort": "Direct effort (PM)",
}

# Parameter registry. Types:
#   text, textarea, number, int, percent, select, tri (three-point number),
#   tri_percent (three-point percentage)
# ``options_from`` names a settings list whose ``name`` fields populate a select.
# ``required`` / ``optional`` only affect the label shown in the UI.
# Help text is NOT kept here: the short line shown under a field (``help``) and its longer (i)
# tooltip (``tip``) live in help_content.yaml under ``parameters.<key>`` - the single source for
# all help text - and parameter_schema() attaches them.
# ``requires: <key>`` makes a parameter conditional: it is hidden and disabled in the UI
# and treated as zero by the model unless attribute <key> is > 0 - or, with ``requires_value``,
# unless attribute <key> equals that value. Stored values are kept.
BASE_PARAMETERS = [
    # -- General
    {"key": "description", "label": "Description", "type": "textarea", "section": "General", "default": ""},
    {"key": "owner", "label": "Owner / team", "type": "text", "section": "General", "default": ""},
    {"key": "language", "label": "Primary language", "type": "select", "section": "General",
     "options_from": "languages", "default": "C++"},
    {"key": "maturity", "label": "Programme maturity (Holchin growth)", "type": "select", "section": "General",
     "options_from": "maturity", "default": "SRR"},
    {"key": "size_basis", "label": "Sizing basis", "type": "select", "section": "General",
     "options": list(SIZE_BASES), "option_labels": SIZE_BASES, "default": "sloc"},

    # -- Safety & certification (list of {standard, level, supplements}; see settings.standards)
    {"key": "standards", "label": "Standards and levels", "type": "standards", "section": "Safety & certification",
     "default": []},

    # -- Direct effort (only for the 'effort' sizing basis, e.g. certification overhead items)
    {"key": "direct_effort_pm", "requires": "size_basis", "requires_value": "effort", "label": "Effort",
     "type": "tri", "section": "Direct effort", "unit": "PM", "default": {"low": 0, "likely": 0, "high": 0}},
    {"key": "effort_activity", "requires": "size_basis", "requires_value": "effort", "label": "Activity",
     "type": "select", "section": "Direct effort", "options_from": "activities", "default": "Certification & liaison"},

    # -- Existing baseline
    {"key": "existing_sloc", "label": "Existing SLOC", "type": "int", "section": "Existing baseline",
     "default": 0, "min": 0, "unit": "SLOC", "required": True},
    {"key": "existing_requirements", "label": "Existing requirements", "type": "int",
     "section": "Existing baseline", "default": 0, "min": 0, "optional": True},
    {"key": "existing_use_cases", "label": "Existing use cases", "type": "int",
     "section": "Existing baseline", "default": 0, "min": 0, "optional": True},

    # -- Modification of existing (in lifecycle order: requirements -> use cases -> design -> code -> I&T)
    {"key": "percent_requirements_modified", "requires": "existing_sloc", "label": "Requirements modified", "type": "tri_percent",
     "section": "Modification of existing", "default": {"low": 0, "likely": 0, "high": 0}},
    {"key": "percent_use_cases_modified", "requires": "existing_sloc", "label": "Use cases modified", "type": "tri_percent",
     "section": "Modification of existing", "default": {"low": 0, "likely": 0, "high": 0}},
    {"key": "percent_design_modified", "requires": "existing_sloc", "label": "Design modified (DM)", "type": "tri_percent",
     "section": "Modification of existing", "default": {"low": 0, "likely": 0, "high": 0}},
    {"key": "percent_code_modified", "requires": "existing_sloc", "label": "Code modified (CM)", "type": "tri_percent",
     "section": "Modification of existing", "default": {"low": 0, "likely": 0, "high": 0}},
    {"key": "percent_integration", "requires": "existing_sloc", "label": "Integration & test (IM)", "type": "tri_percent",
     "section": "Modification of existing", "default": {"low": 0, "likely": 0, "high": 0}},
    {"key": "existing_certification", "requires": "existing_sloc", "label": "Certification evidence for existing code",
     "type": "select", "section": "Modification of existing", "options_from": "certification_credit",
     "default": "Certified at this level or higher"},

    # -- New development
    {"key": "new_sloc", "label": "New SLOC", "type": "tri", "section": "New development",
     "default": {"low": 0, "likely": 0, "high": 0}, "unit": "SLOC"},
    {"key": "new_requirements", "label": "New requirements", "type": "tri", "section": "New development",
     "default": {"low": 0, "likely": 0, "high": 0}},
    {"key": "new_use_cases", "label": "New use cases", "type": "tri", "section": "New development",
     "default": {"low": 0, "likely": 0, "high": 0}},

    # -- Overrides
    {"key": "sloc_per_requirement", "label": "SLOC per requirement (override)", "type": "number",
     "section": "Sizing overrides", "default": None, "min": 0},
    {"key": "sloc_per_use_case", "label": "SLOC per use case (override)", "type": "number",
     "section": "Sizing overrides", "default": None, "min": 0},
    {"key": "extra_effort_factor", "label": "Additional effort factor", "type": "number",
     "section": "Effort adjustment", "default": 1.0, "min": 0, "step": 0.05},
]


def new_id() -> str:
    return uuid.uuid4().hex[:10]


def merged_settings(settings: dict | None) -> dict:
    """Overlay user settings on defaults (deep for dicts, replace for lists)."""
    out = copy.deepcopy(DEFAULT_SETTINGS)

    def deep(dst, src):
        for k, v in (src or {}).items():
            if isinstance(v, dict) and isinstance(dst.get(k), dict) and k not in ("multipliers", "scale_factors", "standards"):
                deep(dst[k], v)
            else:
                dst[k] = copy.deepcopy(v)

    deep(out, settings)
    return out


def _driver_tip(key: str, m: dict, kind: str, fmt, settings: dict) -> str:  # kind: multiplier | scale_factor
    """Tooltip for an effort driver / scale factor: its description plus the rating table.
    The description comes from the project's settings if given, else from help_content.yaml."""
    ratings = ", ".join(f"{o} {fmt(v)}" for o, v in m.get("options", {}).items())
    desc = m.get("description") or helpcontent.driver_description(key)
    desc = helpcontent.render(desc, settings) if desc else None
    kind_text = helpcontent.render(helpcontent.driver_kind(kind) or "", settings)
    return "\n".join(x for x in (desc, kind_text, f"Ratings: {ratings}.") if x)


def parameter_schema(settings: dict) -> list[dict]:
    """Full parameter list (base + effort multipliers) with options resolved."""
    params = []
    for p in BASE_PARAMETERS:
        p = dict(p)
        if p.get("options_from"):
            p["options"] = [x["name"] for x in settings.get(p["options_from"], [])]
        for field, text in helpcontent.param_text(p["key"]).items():  # 'help' and 'tip'
            if field in ("help", "tip") and text:
                p[field] = helpcontent.render(text, settings)
        params.append(p)
    # multipliers are inserted before the free factor
    mults = []
    for key, m in settings.get("multipliers", {}).items():
        opts = list(m.get("options", {}))
        mults.append({"key": f"mult_{key}", "label": m.get("label", key), "type": "select",
                      "section": "Effort adjustment", "options": opts,
                      "option_labels": {o: f"{o} (×{m['options'][o]:g})" for o in opts},
                      "default": m.get("default", opts[0] if opts else None),
                      "tip": _driver_tip(key, m, "multiplier",
                                         lambda v: f"×{v:g}", settings)})
    # scale factors add to the size exponent (COCOMO II style): B + 0.01 * sum(SF)
    for key, m in settings.get("scale_factors", {}).items():
        opts = list(m.get("options", {}))
        mults.append({"key": f"sf_{key}", "label": m.get("label", key) + " (exponent)", "type": "select",
                      "section": "Effort adjustment", "options": opts,
                      "option_labels": {o: f"{o} (+{m['options'][o]:g})" for o in opts},
                      "default": m.get("default", opts[0] if opts else None),
                      "tip": _driver_tip(key, m, "scale_factor", lambda v: f"+{v:g}", settings)})
    idx = next(i for i, p in enumerate(params) if p["key"] == "extra_effort_factor")
    return params[:idx] + mults + params[idx:]


_REQUIRES = {p["key"]: (p["requires"], p.get("requires_value")) for p in BASE_PARAMETERS if p.get("requires")}


def parameter_active(key: str, attrs: dict) -> bool:
    """False when ``key`` depends on another attribute (``requires``) that is not > 0
    (or, with ``requires_value``, that doesn't equal the required value)."""
    if key not in _REQUIRES:
        return True
    dep, want = _REQUIRES[key]
    return attrs.get(dep) == want if want is not None else _num(attrs.get(dep)) > 0


def default_attributes(settings: dict) -> dict:
    return {p["key"]: copy.deepcopy(p["default"]) for p in parameter_schema(settings)}


# --------------------------------------------------------------------------- project helpers

def new_project(name="New estimate") -> dict:
    s = merged_settings(None)
    return {
        "project": {"name": name, "version": 1},
        "settings": {},
        "tree": [
            {"id": new_id(), "type": "group", "name": "System", "expanded": True, "children": [
                {"id": new_id(), "type": "component", "name": "Component 1",
                 "attributes": default_attributes(s)},
            ]},
        ],
    }


# Attribute keys renamed in later versions: old key -> new key. Applied on load so
# older project files keep working; the file is written with the new keys on save.
RENAMED_ATTRIBUTES = {
    "pct_design_modified": "percent_design_modified",
    "pct_code_modified": "percent_code_modified",
    "pct_integration": "percent_integration",
    "pct_requirements_modified": "percent_requirements_modified",
    "pct_use_cases_modified": "percent_use_cases_modified",
}


def normalise_project(data: dict) -> dict:
    """Make a loaded project structurally valid (ids, types, attribute defaults)."""
    if not isinstance(data, dict):
        raise ValueError("project file must contain a mapping at the top level")
    data.setdefault("project", {"name": "Untitled"})
    data.setdefault("settings", {})
    if data["settings"] is None:
        data["settings"] = {}
    data.setdefault("tree", [])
    s = merged_settings(data["settings"])
    defaults = default_attributes(s)
    seen = set()

    def walk(nodes):
        out = []
        for n in nodes or []:
            if not isinstance(n, dict):
                continue
            nid = str(n.get("id") or new_id())
            while nid in seen:
                nid = new_id()
            seen.add(nid)
            n["id"] = nid
            n.setdefault("name", "Unnamed")
            n["name"] = str(n["name"])
            if n.get("type") not in ("group", "component"):
                n["type"] = "group" if "children" in n else "component"
            if n["type"] == "group":
                n["children"] = walk(n.get("children"))
                n.pop("attributes", None)
            else:
                attrs = n.get("attributes") or {}
                for old, new in RENAMED_ATTRIBUTES.items():
                    if old in attrs:
                        val = attrs.pop(old)
                        attrs.setdefault(new, val)
                for k, v in defaults.items():
                    attrs.setdefault(k, copy.deepcopy(v))
                n["attributes"] = attrs
                n.pop("children", None)
            out.append(n)
        return out

    data["tree"] = walk(data["tree"])
    _normalise_assumptions(data, s)
    return data


ASSUMPTION_FIELDS = ("id", "statement", "category", "status", "impact", "impact_notes")


def _next_assumption_id(taken: set) -> str:
    """Next free "A-nnn" id, one past the highest number already used."""
    nums = [int(m[1]) for t in taken if (m := re.fullmatch(r"A-(\d+)", t))]
    n = max(nums, default=0) + 1
    while f"A-{n:03d}" in taken:
        n += 1
    return f"A-{n:03d}"


def _normalise_assumptions(data: dict, settings: dict) -> None:
    """Project-level assumptions register, and the ids each component links to.

    data["assumptions"] is a list of {id, statement, category, status, impact, impact_notes}; a bare
    string is taken as a statement. Components hold only ids (node["assumptions"]); links to ids not
    in the register are dropped. Empty lists are removed so projects without assumptions stay tidy."""
    opts = settings.get("assumptions") or {}
    statuses, impacts = opts.get("statuses") or ["Open"], opts.get("impacts") or ["Medium"]
    register, ids = [], set()
    for a in data.get("assumptions") or []:
        if isinstance(a, str):
            a = {"statement": a}
        if not isinstance(a, dict):
            continue
        aid = str(a.get("id") or "").strip()
        if not aid or aid in ids:
            aid = _next_assumption_id(ids | {str(x.get("id")) for x in data["assumptions"] if isinstance(x, dict)})
        ids.add(aid)
        out = {"id": aid, "statement": str(a.get("statement") or "").strip()}
        for k in ("category", "impact_notes"):
            if str(a.get(k) or "").strip():
                out[k] = str(a[k]).strip()
        out["status"] = str(a.get("status") or statuses[0])
        out["impact"] = str(a.get("impact") or impacts[min(1, len(impacts) - 1)])
        out.update({k: v for k, v in a.items() if k not in ASSUMPTION_FIELDS})  # keep any extra fields
        register.append(out)
    order = {"id": 0, "statement": 1, "category": 2, "status": 3, "impact": 4, "impact_notes": 5}
    register = [dict(sorted(a.items(), key=lambda kv: order.get(kv[0], 9))) for a in register]
    if register:
        data["assumptions"] = register
    else:
        data.pop("assumptions", None)

    def walk(nodes):
        for n in nodes:
            links = n.pop("assumptions", None)
            if n["type"] == "group":
                walk(n["children"])
            elif isinstance(links, list):
                kept = list(dict.fromkeys(str(x) for x in links if str(x) in ids))
                if kept:
                    n["assumptions"] = kept
    walk(data["tree"])


# --------------------------------------------------------------------------- numeric helpers

def _num(v, default=0.0) -> float:
    try:
        if v is None or v == "":
            return default
        f = float(v)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def tri_values(v) -> tuple[float, float, float]:
    """Return (low, likely, high), sorted, from a 3-point dict or scalar."""
    if isinstance(v, dict):
        lk = _num(v.get("likely"))
        lo = _num(v.get("low"), lk)
        hi = _num(v.get("high"), lk)
    elif isinstance(v, (list, tuple)) and len(v) == 3:
        lo, lk, hi = (_num(x) for x in v)
    else:
        lo = lk = hi = _num(v)
    a, b, c = sorted((lo, lk, hi))
    return a, b, c


def pert_mean(t):
    lo, lk, hi = t
    return (lo + 4 * lk + hi) / 6.0


def tri_inv(u, t):
    """Inverse CDF of the triangular distribution (u may be a NumPy array)."""
    a, m, b = t
    if b <= a:
        return np.full_like(u, a, dtype=float)
    fc = (m - a) / (b - a)
    return np.where(u < fc, a + np.sqrt(u * (b - a) * (m - a)), b - np.sqrt((1 - u) * (b - a) * (b - m)))


def _py(v):
    """NumPy scalars / 0-d arrays -> Python floats, recursively (for JSON results)."""
    if isinstance(v, dict):
        return {k: _py(x) for k, x in v.items()}
    return float(v) if isinstance(v, (np.generic, np.ndarray)) else v


# --------------------------------------------------------------------------- component model

def activity_profile(settings: dict):
    """[(name, normalised share, uplift weight)] for the activity breakdown."""
    acts = [a for a in settings.get("activities") or [] if isinstance(a, dict) and a.get("name")]
    if not acts:
        acts = [{"name": "Development", "share": 1, "uplift_weight": 1}]
    total = sum(max(0.0, _num(a.get("share"))) for a in acts) or 1.0
    return [(a["name"], max(0.0, _num(a.get("share"))) / total, max(0.0, _num(a.get("uplift_weight"), 1.0)))
            for a in acts]


def standards_detail(entries, settings: dict) -> dict:
    """Stage 2 detail for a component's standards (see standards_factor for the total factor).

    'profile': activity -> relative weight of the extra effort that lands there (from explicit level
    'activities' uplifts where given, else the settings' uplift weights), averaged over the standards by
    their uplift. 'schedule': largest schedule factor. 'ver_hours': largest verification hours/requirement."""
    profile = activity_profile(settings)
    shares = {n: sh for n, sh, _ in profile}
    default_d = {n: w for n, _, w in profile}
    registry = settings.get("standards") or {}
    acc, total_extra, sched, ver_hours = {n: 0.0 for n in shares}, 0.0, 1.0, 0.0
    for e in entries if isinstance(entries, list) else []:
        std = registry.get((e or {}).get("standard")) or {}
        lvl = (std.get("levels") or {}).get(str((e or {}).get("level")))
        if not lvl:
            continue
        sched = max(sched, _num(lvl.get("schedule"), 1.0))
        ver_hours = max(ver_hours, _num(lvl.get("verification_hours_per_requirement"), 0.0))
        explicit = lvl.get("activities") if isinstance(lvl.get("activities"), dict) else None
        d = {n: max(0.0, _num(explicit.get(n), 1.0) - 1) for n in shares} if explicit else dict(default_d)
        norm = sum(shares[n] * d[n] for n in shares)
        extra = _level_likely(lvl, shares) - 1
        if norm > 0 and extra > 0:
            for n in shares:
                acc[n] += extra * d[n] / norm
            total_extra += extra
    prof = {n: acc[n] / total_extra for n in shares} if total_extra > 0 else default_d
    return {"profile": prof, "schedule": sched, "ver_hours": ver_hours}


def _level_likely(lvl: dict, shares: dict) -> float:
    """A level's most-likely factor: the weighted sum of explicit activity uplifts, else effort.likely."""
    explicit = lvl.get("activities") if isinstance(lvl.get("activities"), dict) else None
    if explicit:
        return sum(sh * _num(explicit.get(n), 1.0) for n, sh in shares.items())
    return tri_values(lvl.get("effort", 1))[1]


def standards_factor(entries, settings: dict):
    """Combine a component's standards into one three-point effort factor.

    Returns (applied, (low, likely, high), replaced_drivers, warnings). Each entry's factor is its
    level's effort x its supplements' efforts (point by point). Several standards share most of their
    activities, so the largest factor counts in full and each other one adds only
    ``standards_overlap`` of its uplift."""
    registry = settings.get("standards") or {}
    overlap = max(0.0, min(1.0, _num(settings.get("standards_overlap"), 0.25)))
    applied, factors, replaced, warnings = [], [], {}, []
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict):
            continue
        std = registry.get(e.get("standard"))
        if not std:
            warnings.append(f"Unknown standard '{e.get('standard')}' is ignored.")
            continue
        lvl = (std.get("levels") or {}).get(str(e.get("level")))
        if not lvl:
            warnings.append(f"{std.get('name', e.get('standard'))}: unknown level '{e.get('level')}' is ignored.")
            continue
        f = list(tri_values(lvl.get("effort", 1)))
        if isinstance(lvl.get("activities"), dict):  # explicit per-activity uplifts define the factor
            likely = _level_likely(lvl, {n: sh for n, sh, _ in activity_profile(settings)})
            f = [likely * (x / f[1] if f[1] else 1) for x in f]
        sups = []
        for sk in e.get("supplements") or []:
            sup = (std.get("supplements") or {}).get(sk)
            if sup:
                sf = tri_values(sup.get("effort", 1))
                f = [a * b for a, b in zip(f, sf)]
                sups.append(sup.get("label", sk))
        name = std.get("name", e.get("standard"))
        short = f"{name} {e.get('level')}"
        for d in std.get("replaces_drivers") or []:
            replaced.setdefault(d, short)
        applied.append({"standard": e.get("standard"), "name": name, "level": e.get("level"),
                        "label": lvl.get("label", e.get("level")), "short": short, "supplements": sups,
                        "factor": tuple(f)})
        factors.append(f)
    if not factors:
        return applied, (1.0, 1.0, 1.0), replaced, warnings
    combined = []
    for i in range(3):
        vals = sorted((f[i] for f in factors), reverse=True)
        c = vals[0]
        for other in vals[1:]:
            c *= 1 + overlap * (other - 1)
        combined.append(c)
    return applied, tuple(sorted(combined)), replaced, warnings


class ComponentModel:
    """Evaluates one component for a given choice of input values."""

    TRI_KEYS = ["new_sloc", "new_requirements", "new_use_cases", "percent_design_modified",
                "percent_code_modified", "percent_integration", "percent_requirements_modified",
                "percent_use_cases_modified", "direct_effort_pm"]

    def __init__(self, attrs: dict, settings: dict):
        self.s = settings
        self.a = attrs
        self.tri = {k: (0.0, 0.0, 0.0) if not parameter_active(k, attrs) else tri_values(attrs.get(k))
                    for k in self.TRI_KEYS}
        mat_name = attrs.get("maturity")
        mats = settings.get("maturity") or [{"name": "-", "growth_new": 0, "growth_reused": 0}]
        mat = next((m for m in mats if m.get("name") == mat_name), mats[0])
        self.maturity = mat.get("name")
        self.tri["growth_new"] = tri_values(mat.get("growth_new", 0))
        self.tri["growth_reused"] = tri_values(mat.get("growth_reused", 0))
        self.standards, self.tri["standards_factor"], replaced, self.standard_warnings = \
            standards_factor(attrs.get("standards"), settings)
        detail = standards_detail(attrs.get("standards") if self.standards else [], settings)
        self.profile = activity_profile(settings)
        self.extra_profile = detail["profile"]
        self.schedule_factor = detail["schedule"]
        self.ver_hours = detail["ver_hours"]
        self.ver_activity = settings.get("verification_activity") or "Verification & coverage"
        self.direct_activity = attrs.get("effort_activity") or settings.get("direct_effort_activity") \
            or "Certification & liaison"
        # certification evidence for existing code sets minimum DM/CM/IM - only when a standard applies
        self.credit = None
        if self.standards and parameter_active("existing_certification", attrs):
            self.credit = next((c for c in settings.get("certification_credit") or []
                                if c.get("name") == attrs.get("existing_certification")), None)

        lang = next((l for l in settings.get("languages", []) if l.get("name") == attrs.get("language")), None)
        self.lang_factor = _num(lang.get("effort_factor"), 1.0) if lang else 1.0
        em = self.lang_factor * _num(attrs.get("extra_effort_factor"), 1.0)
        self.multipliers = {"language": self.lang_factor}
        self.replaced_drivers = {}
        for key, m in settings.get("multipliers", {}).items():
            label = m.get("label", key)
            if key in replaced:  # a safety standard covers this driver: don't count it twice
                self.replaced_drivers[key] = replaced[key]
                self.multipliers[f"{label} (set by {replaced[key]})"] = 1.0
                continue
            choice = attrs.get(f"mult_{key}", m.get("default"))
            f = _num(m.get("options", {}).get(choice), 1.0)
            self.multipliers[label] = f
            em *= f
        self.em = em
        if self.standards:
            self.multipliers["Standards: " + ", ".join(x["short"] for x in self.standards)] = \
                self.tri["standards_factor"][1]
        self.existing_sloc = max(0.0, _num(attrs.get("existing_sloc")))
        self.existing_req = max(0.0, _num(attrs.get("existing_requirements")))
        self.existing_uc = max(0.0, _num(attrs.get("existing_use_cases")))
        sz = settings.get("sizing", {})
        self.sloc_per_req = _num(attrs.get("sloc_per_requirement"), _num(sz.get("sloc_per_requirement"), 120))
        self.sloc_per_uc = _num(attrs.get("sloc_per_use_case"), _num(sz.get("sloc_per_use_case"), 900))
        self.basis = attrs.get("size_basis") or "sloc"
        w = settings.get("adaptation_weights", {})
        self.w = (_num(w.get("design"), 0.4), _num(w.get("code"), 0.3), _num(w.get("integration"), 0.3))
        e = settings.get("effort", {})
        self.A, self.B = _num(e.get("A"), 2.94), _num(e.get("B"), 1.1)
        self.scale_factors = {}
        for key, m in settings.get("scale_factors", {}).items():
            choice = attrs.get(f"sf_{key}", m.get("default"))
            self.scale_factors[m.get("label", key)] = _num(m.get("options", {}).get(choice), 0.0)
        self.B += 0.01 * sum(self.scale_factors.values())
        sc = settings.get("schedule", {})
        self.C, self.D = _num(sc.get("C"), 3.67), _num(sc.get("D"), 0.318)
        self.hours = _num(settings.get("hours_per_pm"), 152)
        self.rate = _num(settings.get("labour_rate_per_hour"), 100)

    def evaluate(self, v: dict) -> dict:
        """v maps TRI_KEYS (+ growth) to values: scalars for a point estimate, or NumPy arrays to
        evaluate every Monte Carlo run at once."""
        pos = lambda k: np.maximum(0.0, v[k])  # noqa: E731
        dm, cm, im = (np.clip(v[k], 0.0, 100.0) / 100.0 for k in
                      ("percent_design_modified", "percent_code_modified", "percent_integration"))
        if self.credit:  # e.g. code certified at a lower level still needs re-verification
            dm = np.maximum(dm, _num(self.credit.get("min_dm")) / 100.0)
            cm = np.maximum(cm, _num(self.credit.get("min_cm")) / 100.0)
            im = np.maximum(im, _num(self.credit.get("min_im")) / 100.0)
        aaf = self.w[0] * dm + self.w[1] * cm + self.w[2] * im
        # each sizing basis as (new, adapted); a basis "has data" where its total is > 0
        bases = {
            "sloc": (pos("new_sloc"), self.existing_sloc * aaf),
            "requirements": (pos("new_requirements") * self.sloc_per_req,
                             self.existing_req * pos("percent_requirements_modified") / 100.0 * self.sloc_per_req),
            "use_cases": (pos("new_use_cases") * self.sloc_per_uc,
                          self.existing_uc * pos("percent_use_cases_modified") / 100.0 * self.sloc_per_uc),
        }
        if self.basis in bases:
            new, adapted = bases[self.basis]
        else:  # max / average over the bases that have data (per run)
            news, adapts = (np.array(np.broadcast_arrays(*(b[i] for b in bases.values())), dtype=float)
                            for i in (0, 1))
            totals = news + adapts
            if self.basis == "max":
                pick = np.argmax(totals, axis=0)
                new, adapted = (np.take_along_axis(a, pick[None], axis=0)[0] for a in (news, adapts))
            else:
                count = np.maximum(1, (totals > 0).sum(axis=0))
                new, adapted = news.sum(axis=0) / count, adapts.sum(axis=0) / count

        if self.basis == "effort":  # direct effort: no size, growth, multipliers or standards
            pm = pos("direct_effort_pm")
            acts = {self.direct_activity: pm}
            return {"esloc": 0.0, "new_esloc": 0.0, "adapted_esloc": 0.0, "growth_esloc": 0.0, "aaf": aaf,
                    "effort_pm": pm, "effort_hours": pm * self.hours, "cost": pm * self.hours * self.rate,
                    "schedule_months": schedule_months(pm, self.C, self.D), "bases": {},
                    "activities": acts, "activities_base": dict(acts), "verification_floor_pm": 0.0}

        g_new = new * pos("growth_new") / 100.0
        g_ad = adapted * pos("growth_reused") / 100.0
        esloc = new + adapted + g_new + g_ad
        base = self.A * (esloc / 1000.0) ** self.B * self.em
        acts, acts_base, floor_pm = self._activities(base, pos("standards_factor"), v)
        pm = sum(acts.values())
        return {
            "activities": acts, "activities_base": acts_base, "verification_floor_pm": floor_pm,
            "esloc": esloc,
            "new_esloc": new,
            "adapted_esloc": adapted,
            "growth_esloc": g_new + g_ad,
            "aaf": aaf,
            "effort_pm": pm,
            "effort_hours": pm * self.hours,
            "cost": pm * self.hours * self.rate,
            "schedule_months": schedule_months(pm, self.C, self.D) * self.schedule_factor,
            "bases": {k: p[0] + p[1] for k, p in bases.items() if np.any(p[0] + p[1] > 0)},
        }

    def _activities(self, base: float, factor: float, v: dict):
        """Split effort across activities. Without standards each activity gets its share of the base effort.
        A standard's extra effort (factor - 1) is distributed by the extra-effort profile, so the total is
        still base x factor. A per-requirement verification floor can then raise the verification activity."""
        acts_base = {n: base * sh for n, sh, _ in self.profile}
        norm = sum(sh * self.extra_profile.get(n, 0.0) for n, sh, _ in self.profile)
        acts = {}
        for n, sh, _ in self.profile:
            u = 1 + (factor - 1) * self.extra_profile.get(n, 0.0) / norm if norm > 0 else factor
            acts[n] = base * sh * u
        floor_pm = 0.0
        if self.ver_hours > 0 and self.hours:
            reqs = np.maximum(0.0, v["new_requirements"]) + \
                self.existing_req * np.maximum(0.0, v["percent_requirements_modified"]) / 100.0
            floor_pm = reqs * self.ver_hours / self.hours
            acts[self.ver_activity] = np.maximum(acts.get(self.ver_activity, 0.0), floor_pm)
        return acts, acts_base, floor_pm

    def point(self, which: str) -> dict:
        if which == "pert":
            return _py(self.evaluate({k: pert_mean(t) for k, t in self.tri.items()}))
        i = {"low": 0, "likely": 1, "high": 2}[which]
        return _py(self.evaluate({k: t[i] for k, t in self.tri.items()}))


def schedule_months(pm, C, D):
    """C x PM^D (0 for no effort); pm may be a NumPy array."""
    pm = np.maximum(pm, 0.0)
    return np.where(pm > 0, C * pm ** D, 0.0)


# --------------------------------------------------------------------------- estimation engine

METRICS = ["esloc", "effort_pm", "cost", "schedule_months", "growth_esloc"]
_CACHE: dict[str, dict] = {}
_CACHE_MAX = 2000


def _rng(label: str) -> np.random.Generator:
    """A reproducible random generator for a label (e.g. seed + component id)."""
    return np.random.default_rng(int.from_bytes(hashlib.sha256(label.encode()).digest()[:8], "little"))


def simulate_component(node_id, attrs, settings, common):
    """Monte Carlo samples (NumPy arrays) for a component; cached on its inputs.

    Inputs are correlated through a Gaussian copula: each input's normal draw mixes the common
    (programme-wide) factor with its own noise, and the rank of that draw becomes its quantile in
    the input's triangular distribution - so marginals stay exactly triangular."""
    mc = settings.get("monte_carlo", {})
    n = len(common)
    key = hashlib.sha1(json.dumps([node_id, attrs, settings, n], sort_keys=True, default=str).encode()).hexdigest()
    if key in _CACHE:
        return _CACHE[key]
    model = ComponentModel(attrs, settings)
    rng = _rng(f"{mc.get('seed', 0)}-{node_id}")
    rho = max(0.0, min(1.0, _num(mc.get("correlation"), 0.0)))
    v = {}
    for k, t in model.tri.items():
        if t[0] == t[2]:
            v[k] = t[0]
            continue
        r = max(rho, GROWTH_MIN_CORRELATION) if k.startswith("growth") else rho  # growth: programme-wide
        z = math.sqrt(r) * common + math.sqrt(1 - r) * rng.standard_normal(n)
        u = (np.argsort(np.argsort(z)) + 0.5) / n  # ranks -> uniform quantiles
        v[k] = tri_inv(u, t)
    r = model.evaluate(v)
    out = {m: np.broadcast_to(np.asarray(r[m], dtype=float), (n,)) for m in METRICS + ["new_esloc", "adapted_esloc"]}
    if len(_CACHE) > _CACHE_MAX:
        _CACHE.clear()
    _CACHE[key] = out
    return out


PERCENTILES = (5, 10, 20, 50, 70, 80, 90, 95)


def summarise(samples, bins=30) -> dict:
    s = np.sort(np.asarray(samples, dtype=float))
    if s.size == 0:
        return {}
    stats = {"min": s[0], "max": s[-1], "mean": s.mean(), "sd": s.std(ddof=1) if s.size > 1 else 0.0}
    stats.update(zip((f"p{p}" for p in PERCENTILES), np.percentile(s, PERCENTILES)))
    if s[-1] - s[0] < 1e-9:
        counts, edges = np.array([s.size]), np.array([s[0], s[0] + 1e-9])
    else:
        counts, edges = np.histogram(s, bins=bins)
    cdf_p = np.arange(0, 101, 2)
    return {"stats": {k: float(x) for k, x in stats.items()},
            "hist": {"edges": edges.tolist(), "counts": counts.tolist()},
            "cdf": [[float(x), p / 100] for x, p in zip(np.percentile(s, cdf_p), cdf_p)]}


def _actuals(attrs: dict, predicted_pm: float):
    """Recorded actual effort for a component (custom attribute ``actual_effort_pm``), if any.
    Groups sum these over the components that have actuals, alongside the matching predictions."""
    actual = _num(attrs.get("actual_effort_pm"), 0.0)
    if actual <= 0:
        return None
    return {"effort_pm": actual, "predicted_pm": predicted_pm, "count": 1}


def estimate(project: dict) -> dict:
    """Estimate every node in the tree. Returns {node_id: result}."""
    settings = merged_settings(project.get("settings"))
    n = max(100, min(50000, int(_num(settings["monte_carlo"].get("iterations"), 3000))))
    common = _rng(f"common-{settings['monte_carlo'].get('seed', 0)}").standard_normal(n)
    C, D = _num(settings["schedule"]["C"], 3.67), _num(settings["schedule"]["D"], 0.318)
    hours, rate = _num(settings["hours_per_pm"], 152), _num(settings["labour_rate_per_hour"], 100)
    results = {}

    def finish(node, samples, points, extra):
        res = {"id": node["id"], "type": node["type"], "name": node.get("name"),
               "points": points, "mc": {}, **extra}
        for m in ("esloc", "effort_pm", "cost", "schedule_months"):
            res["mc"][m] = summarise(samples[m])
        res["mc"]["effort_hours"] = {"stats": {k: v * hours for k, v in res["mc"]["effort_pm"]["stats"].items()
                                               if k != "sd"}}
        results[node["id"]] = res

    def walk(node):
        if node["type"] == "component":
            attrs = node.get("attributes") or {}
            model = ComponentModel(attrs, settings)
            points = {w: model.point(w) for w in ("low", "likely", "pert", "high")}
            samples = simulate_component(node["id"], attrs, settings, common)
            warnings = []
            if model.basis == "effort":
                if points["likely"]["effort_pm"] == 0:
                    warnings.append("No effort entered for this direct-effort item.")
            elif points["likely"]["esloc"] == 0:
                warnings.append("No size entered for the selected sizing basis.")
            warnings.extend(model.standard_warnings)
            if model.basis not in points["likely"]["bases"] and points["likely"]["bases"] \
                    and model.basis in ("sloc", "requirements", "use_cases"):
                warnings.append(f"Sizing basis '{model.basis}' has no data, but other bases do.")
            if model.existing_sloc <= 0 and (model.existing_req > 0 or model.existing_uc > 0):
                warnings.append("Existing requirements/use cases are ignored until Existing SLOC is entered.")
            finish(node, samples, points, {
                "multipliers": model.multipliers, "em": model.em, "maturity": model.maturity,
                "exponent": model.B, "scale_factors": model.scale_factors,
                "standards": [dict(x, factor=list(x["factor"])) for x in model.standards],
                "standards_factor": list(model.tri["standards_factor"]),
                "replaced_drivers": model.replaced_drivers, "size_basis": model.basis,
                "activities": points["likely"]["activities"], "activities_base": points["likely"]["activities_base"],
                "schedule_factor": model.schedule_factor if model.basis != "effort" else 1.0,
                "verification_floor": {"hours_per_requirement": model.ver_hours,
                                       "pm": points["likely"]["verification_floor_pm"],
                                       "binding": model.ver_hours > 0 and points["likely"]["verification_floor_pm"] >=
                                       points["likely"]["activities"].get(model.ver_activity, 0) > 0},
                "certification_credit": model.credit,
                "components": 1, "warnings": warnings, "actuals": _actuals(attrs, points["likely"]["effort_pm"]),
                "breakdown": {k: points["likely"][k] for k in ("new_esloc", "adapted_esloc", "growth_esloc")},
            })
            return samples, points, 1
        tot = {m: np.zeros(n) for m in METRICS + ["new_esloc", "adapted_esloc"]}
        pts = {w: {"esloc": 0.0, "effort_pm": 0.0, "new_esloc": 0.0, "adapted_esloc": 0.0,
                   "growth_esloc": 0.0, "bases": {}} for w in ("low", "likely", "pert", "high")}
        count = 0
        children = []
        actuals = None
        for ch in node.get("children", []):
            s, p, c = walk(ch)
            count += c
            ca = results[ch["id"]].get("actuals")
            if ca:
                actuals = {k: (actuals or {}).get(k, 0) + v for k, v in ca.items()}
            for m in tot:
                tot[m] += s[m]  # run by run; group schedule is recomputed from total effort below
            for w in pts:
                for k in ("esloc", "effort_pm", "new_esloc", "adapted_esloc", "growth_esloc"):
                    pts[w][k] += p[w][k]
            r = results[ch["id"]]
            children.append({"id": ch["id"], "name": ch.get("name"), "type": ch["type"],
                             "p10": r["mc"]["effort_pm"]["stats"]["p10"],
                             "p50": r["mc"]["effort_pm"]["stats"]["p50"],
                             "p90": r["mc"]["effort_pm"]["stats"]["p90"],
                             "mean": r["mc"]["effort_pm"]["stats"]["mean"],
                             "likely": r["points"]["likely"]["effort_pm"]})
        # a group's schedule comes from its total effort, stretched by its most stringent child's schedule factor
        sfac = max([results[ch["id"]].get("schedule_factor", 1.0) for ch in node.get("children", [])] or [1.0])
        tot["schedule_months"] = schedule_months(tot["effort_pm"], C, D) * sfac
        for p in pts.values():
            p["effort_hours"] = p["effort_pm"] * hours
            p["cost"] = p["effort_hours"] * rate
            p["schedule_months"] = float(schedule_months(p["effort_pm"], C, D) * sfac)
        acts, acts_base = {}, {}
        for ch in node.get("children", []):
            for k, d in (("activities", acts), ("activities_base", acts_base)):
                for name, val in (results[ch["id"]].get(k) or {}).items():
                    d[name] = d.get(name, 0.0) + val
        finish(node, tot, pts, {"components": count, "children": children, "warnings": [], "actuals": actuals,
                                "activities": acts, "activities_base": acts_base, "schedule_factor": sfac,
                                "breakdown": {k: pts["likely"][k] for k in
                                              ("new_esloc", "adapted_esloc", "growth_esloc")}})
        return tot, pts, count

    root = {"id": "__root__", "type": "group", "name": project.get("project", {}).get("name", "Project"),
            "children": project.get("tree", [])}
    walk(root)
    return {"settings": settings, "iterations": n, "results": results}
