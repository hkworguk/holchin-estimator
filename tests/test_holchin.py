"""Holchin estimator tests. Run with:  python -m pytest"""

import io
import json
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import uvicorn

from holchin import helpcontent, model, server, validate, yamlio

ROOT = Path(__file__).resolve().parents[1]
DEFAULTS = model.merged_settings(None)


# --------------------------------------------------------------------------- helpers

def tri(lo, likely=None, hi=None):
    """A three-point value; tri(5) is {5, 5, 5}."""
    likely = lo if likely is None else likely
    return {"low": lo, "likely": likely, "high": likely if hi is None else hi}


def comp(cid=None, settings=DEFAULTS, **attrs):
    """A component node with default attributes, overridden by ``attrs``."""
    a = model.default_attributes(settings)
    a.update(attrs)
    return {"id": cid or model.new_id(), "type": "component", "name": cid or "c", "attributes": a}


def sized(sloc=10000, settings=DEFAULTS, **attrs):
    """Attributes for a simple sized component (delivered, language factor 1) so the maths is easy to check."""
    return comp(settings=settings, **{"new_sloc": tri(sloc), "maturity": "Delivered", "language": "C", **attrs})["attributes"]


def likely(attrs, settings=DEFAULTS):
    return model.ComponentModel(attrs, settings).point("likely")


def estimate(*nodes, iterations=300, **settings):
    return model.estimate({"settings": {"monte_carlo": {"iterations": iterations}, **settings},
                           "tree": list(nodes)})["results"]


def group(gid, *children):
    return {"id": gid, "type": "group", "name": gid, "children": list(children)}


def B(level):
    return [{"standard": "do178c", "level": level}]


# --------------------------------------------------------------------------- YAML

@pytest.mark.parametrize("data", [
    pytest.param({"a": 1, "b": -2.5, "c": True, "d": None, "e": "hello world", "f": "", "g": "123", "h": "true",
                  "i": "null", "j": "a: b", "k": "# not comment", "l": "x #y", "m": "quote \"me\"", "n": "it's",
                  "o": " padded ", "p": "-dash", "q": "1e5", "r": 1e-7, "s": "yes", "t": "[x]", "u": "tab\there",
                  "v": "ünïcødé"}, id="scalars"),
    pytest.param({"a": "line1\nline2", "b": "trailing\n", "c": "x\n\ny", "d": "  indented\nfirst",
                  "e": "two trailing\n\n"}, id="multiline"),
    pytest.param({"tree": [{"id": "x", "children": [{"id": "y", "v": tri(1, 2, 3)}, {"id": "z", "children": []}]}],
                  "list": [[1, 2], [3, [4, 5]]], "empty": {}, "el": [],
                  "deep": {"a": {"b": {"c": [{"d": 1, "e": [1, {"f": 2}]}]}}}}, id="nested"),
    pytest.param(yamlio.load((ROOT / "examples" / "sample.yaml").read_text()), id="sample-file"),
])
def test_yaml_round_trip(data):
    text = yamlio.dump(data)
    assert yamlio.load(text) == data, text


def test_yaml_hand_written():
    d = yamlio.load("""
# comment
project:
  name: "Demo"   # trailing comment
  tags: [a, 'b c', "d"]
tree:
- type: group
  name: G
  children:
    - type: component
      name: C
      attributes: {new_sloc: {low: 1, likely: 2, high: 3}, language: C++}
      notes: >
        folded
        text
---
""")
    assert d["project"]["name"] == "Demo"
    assert d["project"]["tags"] == ["a", "b c", "d"]
    c = d["tree"][0]["children"][0]
    assert c["attributes"]["new_sloc"]["likely"] == 2
    assert c["notes"] == "folded text\n"


# --------------------------------------------------------------------------- core model

def test_esloc_and_effort():
    r = likely(comp(new_sloc=tri(10000), existing_sloc=10000, percent_design_modified=tri(50),
                    percent_code_modified=tri(50), percent_integration=tri(50), maturity="Delivered",
                    language="C")["attributes"])
    assert r["adapted_esloc"] == pytest.approx(5000)
    assert r["esloc"] == pytest.approx(15000)
    assert r["effort_pm"] == pytest.approx(2.94 * 15 ** 1.10)


def test_growth_applied():
    assert likely(comp(new_sloc=tri(1000), maturity="SRR")["attributes"])["esloc"] == pytest.approx(1400)


def test_requirements_basis():
    a = comp(size_basis="requirements", new_requirements=tri(10), maturity="Delivered", sloc_per_requirement=50)
    assert likely(a["attributes"])["esloc"] == pytest.approx(500)


def test_rollup_and_ordering():
    c1, c2 = comp(new_sloc=tri(5000, 8000, 15000)), comp(new_sloc=tri(1000, 2000, 6000))
    res = estimate(group("g", c1, c2), iterations=800)
    mean = lambda r: r["mc"]["effort_pm"]["stats"]["mean"]  # noqa: E731
    assert mean(res["g"]) == pytest.approx(mean(res[c1["id"]]) + mean(res[c2["id"]]))
    st = res["g"]["mc"]["effort_pm"]["stats"]
    assert st["p10"] <= st["p50"] <= st["p80"] <= st["p90"]
    p = res[c1["id"]]["points"]
    assert p["low"]["effort_pm"] <= p["likely"]["effort_pm"] <= p["high"]["effort_pm"]
    assert res["__root__"]["components"] == 2
    json.dumps(res, allow_nan=False)  # results are plain JSON (no NumPy values)


def test_empty_project():
    assert model.estimate({"tree": []})["results"]["__root__"]["mc"]["effort_pm"]["stats"]["mean"] == 0


def test_normalise_fills_defaults_and_keeps_custom():
    p = model.normalise_project({"tree": [{"name": "x", "attributes": {"my_field": 7}},
                                          {"name": "g", "children": [{"name": "y"}]}]})
    a = p["tree"][0]["attributes"]
    assert a["my_field"] == 7 and "new_sloc" in a
    assert p["tree"][1]["type"] == "group"
    assert p["tree"][1]["children"][0]["id"]


def test_legacy_pct_keys_migrated():
    p = model.normalise_project({"tree": [{"name": "x", "attributes": {"pct_code_modified": tri(5, 10, 20)}}]})
    a = p["tree"][0]["attributes"]
    assert "pct_code_modified" not in a
    assert a["percent_code_modified"] == tri(5, 10, 20)


def test_modification_ignored_without_existing_sloc():
    mod = tri(50)
    attrs = comp(existing_sloc=0, existing_requirements=100, size_basis="requirements",
                 percent_requirements_modified=mod, percent_code_modified=mod, new_requirements=tri(10),
                 maturity="Delivered", sloc_per_requirement=50)["attributes"]
    m = model.ComponentModel(attrs, DEFAULTS)
    assert m.tri["percent_code_modified"] == (0.0, 0.0, 0.0)
    assert m.point("likely")["esloc"] == pytest.approx(500)  # new requirements only; existing ignored
    attrs["existing_sloc"] = 1000
    assert likely(attrs)["esloc"] == pytest.approx(500 + 100 * 0.5 * 50)
    # stored values are kept, and the warning explains why they're ignored
    attrs["existing_sloc"] = 0
    assert attrs["percent_code_modified"] == mod
    res = estimate({"id": "c1", "type": "component", "name": "c", "attributes": attrs}, iterations=100)
    assert any("Existing SLOC" in w for w in res["c1"]["warnings"])


def test_schema_flags():
    schema = {p["key"]: p for p in model.parameter_schema(DEFAULTS)}
    assert schema["existing_sloc"].get("required")
    assert schema["existing_requirements"].get("optional") and schema["existing_use_cases"].get("optional")
    mods = [k for k, p in schema.items() if p["section"] == "Modification of existing"]
    assert mods and all(schema[k].get("requires") == "existing_sloc" for k in mods)


def test_scale_factors_add_to_exponent():
    s = model.merged_settings({"effort": {"A": 2.94, "B": 0.91}, "scale_factors": {
        "pmat": {"label": "PMAT", "default": "Nominal", "options": {"Nominal": 4.68, "High": 3.12}}}})
    assert "sf_pmat" in [p["key"] for p in model.parameter_schema(s)]
    m = model.ComponentModel(sized(settings=s), s)
    assert m.B == pytest.approx(0.91 + 0.0468)
    assert m.point("likely")["effort_pm"] == pytest.approx(2.94 * 10 ** (0.91 + 0.0468))
    assert DEFAULTS["scale_factors"] == {}  # default projects are unchanged


def test_custom_multiplier_in_settings():
    s = model.merged_settings({"multipliers": {"security": {"label": "Security", "default": "High",
                                                            "options": {"Nominal": 1.0, "High": 1.5}}}})
    assert "mult_security" in [p["key"] for p in model.parameter_schema(s)]
    assert model.ComponentModel(sized(1000, settings=s), s).em == pytest.approx(1.5)


def test_actuals_roll_up():
    c1, c2 = comp(new_sloc=tri(5000), actual_effort_pm=30), comp(new_sloc=tri(2000), actual_effort_pm=10)
    c3 = comp(new_sloc=tri(2000))
    res = estimate(group("g", c1, c2, c3), iterations=100)
    assert res[c3["id"]]["actuals"] is None
    g = res["g"]["actuals"]
    assert (g["effort_pm"], g["count"]) == (40, 2)
    pred = lambda c: res[c["id"]]["points"]["likely"]["effort_pm"]  # noqa: E731
    assert g["predicted_pm"] == pytest.approx(pred(c1) + pred(c2))


# --------------------------------------------------------------------------- safety & certification standards

def test_level_multiplier_applied_and_level_e_is_neutral():
    base = likely(sized())["effort_pm"]
    assert likely(sized(standards=B("A")))["effort_pm"] / base == \
        pytest.approx(DEFAULTS["standards"]["do178c"]["levels"]["A"]["effort"]["likely"])
    assert likely(sized(standards=B("E")))["effort_pm"] == pytest.approx(base)


def test_reliability_driver_is_replaced_not_double_counted():
    plain = likely(sized(mult_reliability="Very High"))["effort_pm"]
    with_std = likely(sized(mult_reliability="Very High", standards=B("B")))["effort_pm"]
    nominal = likely(sized())["effort_pm"]
    assert with_std / nominal == pytest.approx(1.70)  # only the level factor, not x1.26 as well
    assert with_std / plain != pytest.approx(1.70)
    assert model.ComponentModel(sized(standards=B("B")), DEFAULTS).replaced_drivers == {"reliability": "DO-178C B"}


def test_several_standards_use_the_overlap_rule():
    a = sized(standards=[{"standard": "do178c", "level": "B", "supplements": ["do331"]},
                         {"standard": "iec61508", "level": "SIL2"}])
    f = model.ComponentModel(a, DEFAULTS).tri["standards_factor"]
    big = 1.70 * 1.05
    assert f[1] == pytest.approx(big * (1 + 0.25 * (1.55 - 1)))
    assert f[1] < big * 1.55  # less than a naive product
    s0 = model.merged_settings({"standards_overlap": 0})
    assert model.ComponentModel(a, s0).tri["standards_factor"][1] == pytest.approx(big)


def test_uncertainty_widens_at_higher_levels():
    def spread(level):
        st = estimate(comp("c", **sized(standards=B(level) if level else [])), iterations=800)["c"]
        st = st["mc"]["effort_pm"]["stats"]
        return (st["p90"] - st["p10"]) / st["p50"]
    assert spread(None) == pytest.approx(0, abs=1e-6)  # point inputs and no standard: no spread
    assert spread("A") > spread("D")


def test_direct_effort_bypasses_size_and_multipliers():
    p = likely(sized(size_basis="effort", direct_effort_pm=tri(2, 4, 8), mult_complexity="Extra High",
                     standards=B("A")))
    assert (p["effort_pm"], p["esloc"]) == (4, 0)
    assert not model.parameter_active("direct_effort_pm", sized())


def test_unknown_standard_or_level_warns_and_is_ignored():
    m = model.ComponentModel(sized(standards=[{"standard": "nope", "level": "A"},
                                              {"standard": "do178c", "level": "Z"}]), DEFAULTS)
    assert m.tri["standards_factor"] == (1.0, 1.0, 1.0)
    assert len(m.standard_warnings) == 2


def test_standards_round_trip_through_yaml():
    stds = [{"standard": "do178c", "level": "B", "supplements": ["do331", "do332"]},
            {"standard": "iso26262", "level": "QM", "supplements": []}]
    back = server.from_yaml(server.to_yaml({"tree": [comp("c", standards=stds)]}))
    assert back["tree"][0]["attributes"]["standards"] == stds


def test_projects_without_standards_are_unchanged():
    assert model.ComponentModel(sized(), DEFAULTS).tri["standards_factor"] == (1.0, 1.0, 1.0)
    assert sized()["standards"] == []


# --------------------------------------------------------------------------- activities (stage 2)

def test_activities_sum_to_total_and_follow_shares():
    p = likely(sized(20000))
    assert sum(p["activities"].values()) == pytest.approx(p["effort_pm"], rel=1e-9)
    shares = {n: sh for n, sh, _ in model.activity_profile(DEFAULTS)}
    for n, v in p["activities"].items():
        assert v / p["effort_pm"] == pytest.approx(shares[n], rel=1e-9)


def test_standard_total_unchanged_but_shifts_to_verification():
    base, b = likely(sized(20000)), likely(sized(20000, standards=B("B")))
    assert b["effort_pm"] / base["effort_pm"] == pytest.approx(1.70, rel=1e-9)  # stage 1 total preserved
    up = {n: b["activities"][n] / base["activities"][n] for n in base["activities"] if base["activities"][n]}
    assert up["Verification & coverage"] > up["Code & unit test"]
    assert max(up, key=up.get) == "Verification & coverage"
    assert b["activities_base"] == base["activities"]


def test_explicit_level_activities_define_the_factor():
    s = model.merged_settings(None)
    s["standards"]["do178c"]["levels"]["C"]["activities"] = {"Verification & coverage": 3.0, "CM & QA": 2.0}
    a = sized(20000, settings=s, standards=B("C"))
    shares = {n: sh for n, sh, _ in model.activity_profile(s)}
    expected = 1 + shares["Verification & coverage"] * 2.0 + shares["CM & QA"] * 1.0
    assert model.ComponentModel(a, s).tri["standards_factor"][1] == pytest.approx(expected, rel=1e-9)
    assert likely(a, s)["activities"]["Code & unit test"] == \
        pytest.approx(likely(sized(20000, settings=s), s)["activities"]["Code & unit test"], rel=1e-9)


def test_verification_floor_raises_verification_only_when_binding():
    none = likely(sized(20000, standards=B("B")))
    few = likely(sized(20000, standards=B("B"), new_requirements=tri(10)))
    assert few["effort_pm"] == pytest.approx(none["effort_pm"], rel=1e-9)  # floor not binding
    many = likely(sized(20000, standards=B("B"), new_requirements=tri(3000)))
    hrs = DEFAULTS["standards"]["do178c"]["levels"]["B"]["verification_hours_per_requirement"]
    assert many["activities"]["Verification & coverage"] == pytest.approx(3000 * hrs / DEFAULTS["hours_per_pm"])
    assert many["effort_pm"] > none["effort_pm"]
    no_std = likely(sized(20000, new_requirements=tri(3000)))
    assert no_std["effort_pm"] == pytest.approx(likely(sized(20000))["effort_pm"])  # no standard, no floor


def test_schedule_factor_for_component_and_group():
    sf = DEFAULTS["standards"]["do178c"]["levels"]["A"]["schedule"]
    b = likely(sized(20000, standards=B("A")))
    assert b["schedule_months"] == pytest.approx(model.schedule_months(b["effort_pm"], 3.67, 0.318) * sf)
    res = estimate(group("g", comp("a", **sized(20000, standards=B("A"))), comp("b", **sized(20000))), iterations=200)
    g = res["g"]
    assert g["schedule_factor"] == sf
    assert g["points"]["likely"]["schedule_months"] == \
        pytest.approx(model.schedule_months(g["points"]["likely"]["effort_pm"], 3.67, 0.318) * sf)
    for n in g["activities"]:
        assert g["activities"][n] == pytest.approx(res["a"]["activities"][n] + res["b"]["activities"][n])


def test_certification_credit_floors_apply_only_with_a_standard():
    kw = dict(existing_sloc=50000, existing_certification="No certification evidence")
    credit = next(c for c in DEFAULTS["certification_credit"] if c["name"] == "No certification evidence")
    w = DEFAULTS["adaptation_weights"]
    assert likely(sized(20000, standards=B("C"), **kw))["aaf"] == pytest.approx(
        (w["design"] * credit["min_dm"] + w["code"] * credit["min_cm"] + w["integration"] * credit["min_im"]) / 100)
    assert likely(sized(20000, **kw))["aaf"] == 0  # no standard: no floor
    own = likely(sized(20000, standards=B("C"), percent_integration=tri(100), existing_sloc=50000,
                       existing_certification="Certified at a lower level"))
    assert own["aaf"] == pytest.approx(w["design"] * 0.10 + w["integration"] * 1.0)  # the user's higher IM kept


def test_direct_effort_activity():
    p = likely(sized(20000, size_basis="effort", direct_effort_pm=tri(3, 5, 9), effort_activity="CM & QA"))
    assert p["activities"] == {"CM & QA": 5}


def test_activity_shares_are_normalised():
    s = model.merged_settings({"activities": [{"name": "X", "share": 2, "uplift_weight": 1},
                                              {"name": "Y", "share": 2, "uplift_weight": 0}]})
    p = likely(sized(20000), s)
    assert p["effort_pm"] == pytest.approx(likely(sized(20000))["effort_pm"])
    assert p["activities"]["X"] == pytest.approx(p["activities"]["Y"])


# --------------------------------------------------------------------------- help text

SCHEMA = {p["key"]: p for p in model.parameter_schema(DEFAULTS)}
PAYLOAD = helpcontent.help_payload(DEFAULTS)
STATIC = ROOT / "holchin" / "static"


@pytest.mark.parametrize("key", [  # parameters whose meaning isn't obvious: each must carry a tooltip
    "language", "maturity", "size_basis", "existing_sloc", "existing_requirements", "existing_use_cases",
    "percent_requirements_modified", "percent_use_cases_modified", "percent_design_modified",
    "percent_code_modified", "percent_integration", "new_sloc", "new_requirements", "new_use_cases",
    "sloc_per_requirement", "sloc_per_use_case", "extra_effort_factor", "standards", "direct_effort_pm",
    "existing_certification", "effort_activity"])
def test_tricky_parameter_has_a_tip(key):
    assert len(SCHEMA[key].get("tip", "")) >= 40


def test_drivers_have_tips_with_ratings():
    for k, p in SCHEMA.items():
        if k.startswith(("mult_", "sf_")):
            assert "Ratings:" in p.get("tip", ""), k
    # a custom driver without a description still gets a generic tip
    s = model.merged_settings({"multipliers": {"sec": {"label": "Security", "options": {"Nominal": 1, "High": 1.2}}}})
    assert "High ×1.2" in next(p for p in model.parameter_schema(s) if p["key"] == "mult_sec")["tip"]


def test_all_placeholders_resolve():
    text = json.dumps(PAYLOAD, ensure_ascii=False) + json.dumps(list(SCHEMA.values()), ensure_ascii=False)
    assert re.findall(r"\[\[missing: [^\]]*\]\]", text) == []
    assert re.findall(r"\{\{[^}]*\}\}", text) == []


def test_every_link_target_exists():
    ids = {"field-reference"}

    def walk_ids(sections):
        for sec in sections or []:
            ids.add(sec.get("id"))
            walk_ids(sec.get("sections"))
    walk_ids(PAYLOAD["guide"]["sections"])
    used = set()

    def walk_anchors(o):
        if isinstance(o, dict):
            used.add(o.get("anchor"))
            for v in o.values():
                walk_anchors(v)
        elif isinstance(o, list):
            for v in o:
                walk_anchors(v)
    walk_anchors(PAYLOAD["ui"])
    blob = json.dumps(PAYLOAD, ensure_ascii=False)
    used |= set(re.findall(r'help\.html#([a-z0-9-]+)', blob))  # links from the app into the guide
    used |= set(re.findall(r'href=\\"#([a-z0-9-]+)', blob))    # links within the guide
    used.discard(None)
    assert len(used) > 20
    assert sorted(used - ids) == []


def test_no_help_text_hard_coded_outside_the_content_file():
    app, page = (STATIC / "app.js").read_text(), (STATIC / "help.html").read_text()
    model_src = (ROOT / "holchin" / "model.py").read_text()
    # the app and the guide page only render what the server supplies
    assert "const TIPS" not in app and "help.html#" not in app and "helpLink('" not in app
    for phrase in ("Getting started", "Holchin growth", "person-month", "Rules of thumb"):
        assert phrase not in page, phrase
    # parameter help/tips and driver descriptions are not in model.py
    assert '"tip":' not in model_src.replace('"tip": _driver_tip', "")
    assert '"help":' not in model_src and '"description":' not in model_src


def test_templates_are_strict_escaped_and_formatted():
    r = helpcontent.render
    # a misspelt name is reported, never silently blank
    assert "[[missing:" in r("{{ setting.no_such_key }}", DEFAULTS)
    assert "[[missing:" in r("{{ growth('No such level', 'new') }}", DEFAULTS)
    # numbers formatted, pct filter
    assert r("{{ setting.hours_per_pm * 1000 }} / {{ setting.adaptation_weights.design | pct }}", DEFAULTS) \
        == "152,000 / 40%"
    # inserted values are escaped in HTML (guide) but not in plain text (tooltips, escaped by the browser)
    s2 = model.merged_settings({"currency": "<b>£</b>"})
    assert r("{{ setting.currency }}", s2, as_html=True) == "&lt;b&gt;£&lt;/b&gt;"
    assert r("{{ setting.currency }}", s2) == "<b>£</b>"
    # template markup itself is trusted: tags written in the content file are kept
    assert r("<b>{{ 1 + 1 }}</b>", DEFAULTS, as_html=True) == "<b>2</b>"


def test_markdown_sections():
    files = next(x for x in PAYLOAD["guide"]["sections"] if x["id"] == "files")
    assert files.get("format") == "markdown"
    for html in ("<ul>", "<strong>Save</strong>", "<code>holchin/help_content.yaml</code>",
                 "<kbd>Ctrl</kbd>"):  # the last: inline HTML is allowed in Markdown
        assert html in files["body"]


def test_text_follows_the_projects_settings():
    s = model.merged_settings({"hours_per_pm": 140, "sizing": {"sloc_per_requirement": 75}})
    assert "140" in helpcontent.help_payload(s, ("ui",))["ui"]["kpi"]["Effort P50"]["tip"]
    tips = {p["key"]: p for p in model.parameter_schema(s)}
    assert "75 SLOC per requirement" in tips["new_requirements"]["tip"]


def test_worked_example_matches_the_model():
    form = next(x for x in PAYLOAD["guide"]["sections"] if x["id"] == "form")
    body = next(x for x in form["sections"] if x["id"] == "worked-example")["body"]
    lk = likely(comp(**helpcontent.content()["example"]["attributes"])["attributes"])
    assert f"{round(lk['esloc']):,} ESLOC" in body
    assert f"{round(lk['effort_pm'])} person-months" in body


# --------------------------------------------------------------------------- validation against actuals

@pytest.fixture(scope="module")
def baseline():
    return server.from_yaml((ROOT / "examples" / "model_validation_baseline.yaml").read_text())


def test_baseline_integrity(baseline):
    comps = []

    def walk(ns):
        for n in ns:
            walk(n["children"]) if n["type"] == "group" else comps.append(n)
    walk(baseline["tree"])
    assert len(comps) == 155
    assert all(c["attributes"]["actual_effort_pm"] > 0 for c in comps)
    assert all(c["attributes"]["maturity"] == "Delivered" for c in comps)


def test_matches_published_cocomo2_formula(baseline):
    rows, s = validate.collect(baseline)
    r = next(r for r in rows if r["name"].startswith("NASA93 #1 "))
    a = next(n for g in baseline["tree"][1]["children"] for n in g["children"] if n["name"] == r["name"])["attributes"]
    sfs = sum(s["scale_factors"][k]["options"][a["sf_" + k]] for k in s["scale_factors"])
    ems = 1.0
    for k in s["multipliers"]:
        ems *= s["multipliers"][k]["options"][a["mult_" + k]]
    assert r["predicted"] == pytest.approx(2.94 * ems * (a["new_sloc"]["likely"] / 1000) ** (0.91 + 0.01 * sfs),
                                           rel=1e-12)


def test_report_and_calibration(baseline):
    buf = io.StringIO()
    res = validate.report(baseline, out=buf)
    assert len(res["rows"]) == 155
    acc = validate.accuracy([(r["predicted"], r["actual"]) for r in res["rows"]])
    assert 0 < acc["pred25"] < 1 and acc["mmre"] > 0
    # calibration must remove the geometric bias in-sample
    cal = validate.accuracy([(validate.predict_ab(r, res["calibration"]), r["actual"]) for r in res["rows"]])
    assert cal["bias"] == pytest.approx(1.0, abs=1e-6)
    assert "Leave-one-out" in buf.getvalue()


def test_validation_breakdown_by_level():
    rows = [comp(f"c{i}", **sized(actual_effort_pm=act, standards=B(lvl) if lvl else []))
            for i, (lvl, act) in enumerate((("B", 120), ("B", 130), (None, 40), (None, 44)))]
    out = validate.standards_breakdown(validate.collect({"tree": rows})[0])
    assert out["DO-178C B"]["n"] == 2
    assert out["DO-178C B"]["suggested"] > 0


# --------------------------------------------------------------------------- web server

class Api:
    """HTTP client for the running app; never raises on 4xx/5xx."""

    def __init__(self, base):
        self.base = base

    def call(self, path, body=None, raw=False, method=None):
        """(status, headers, text)."""
        data = None if body is None else (body.encode() if raw else json.dumps(body).encode())
        r = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            r.add_header("Content-Type", "text/plain" if raw else "application/json")
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, resp.headers, resp.read().decode()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.headers, e.read().decode()

    def ok(self, path, body=None, raw=False):
        status, _, text = self.call(path, body, raw)
        assert status == 200, text[:300]
        return text


@pytest.fixture(scope="module")
def api():
    """The FastAPI app, served by uvicorn on a free port in a background thread."""
    uv = uvicorn.Server(uvicorn.Config(server.create_app(str(ROOT / "examples" / "sample.yaml")),
                                       host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=uv.run, daemon=True)
    thread.start()
    for _ in range(200):
        if uv.started:
            break
        time.sleep(0.025)
    yield Api(f"http://127.0.0.1:{uv.servers[0].sockets[0].getsockname()[1]}")
    uv.should_exit = True
    thread.join(timeout=5)


def test_static_and_api(api):
    index = api.ok("/")
    assert "Holchin" in index and 'href="help.html"' in index
    assert "/api/help" in api.ok("/help.html")
    assert "renderTree" in api.ok("/app.js")
    assert "field-reference" in [x["id"] for x in json.loads(api.ok("/api/help"))["guide"]["sections"]]
    assert "Effort P50" in json.loads(api.ok("/api/schema", {}))["help"]["kpi"]
    proj = json.loads(api.ok("/api/project"))["project"]
    assert json.loads(api.ok("/api/estimate", proj))["results"]["__root__"]["mc"]["effort_pm"]["stats"]["p50"] > 0
    back = json.loads(api.ok("/api/parse", api.ok("/api/dump", proj), raw=True))["project"]
    assert back["tree"] == proj["tree"]
    assert any(p["key"] == "new_sloc" for p in json.loads(api.ok("/api/schema", proj))["parameters"])


def test_save(api, tmp_path):
    proj = json.loads(api.ok("/api/project"))["project"]
    target = tmp_path / "out.yaml"
    assert json.loads(api.ok("/api/save", {"project": proj, "path": str(target)}))["ok"]
    assert yamlio.load(target.read_text())["tree"] == proj["tree"]


def test_errors_use_the_error_format(api):
    status, _, text = api.call("/api/parse", "tree:\n  - name: x\n   bad: indent\n", raw=True)
    assert status == 400 and json.loads(text)["error"].startswith("ParserError")
    status, _, text = api.call("/api/open", {"path": "/no/such/file.yaml"})
    assert status == 400 and "FileNotFoundError" in json.loads(text)["error"]
    status, _, text = api.call("/api/estimate", "not json", raw=True)  # wrong body
    assert status == 400 and "error" in json.loads(text)
    for method in ("GET", "POST"):
        status, _, text = api.call("/api/no-such-endpoint", {} if method == "POST" else None, method=method)
        assert (status, json.loads(text)) == (404, {"error": "unknown endpoint"})


def test_static_files_are_not_cached(api):
    status, headers, _ = api.call("/app.js")
    assert status == 200 and "javascript" in headers.get("Content-Type")
    assert headers.get("Cache-Control") == "no-store"
    assert api.call("/api/project")[1].get("Cache-Control") == "no-store"


@pytest.mark.parametrize("path", ["/missing.js", "/../server.py", "/%2e%2e/server.py", "/static/../../server.py"])
def test_static_files_outside_the_folder_are_refused(api, path):
    status, _, text = api.call(path)
    assert (status, json.loads(text)) == (404, {"error": "Not Found"})


@pytest.mark.parametrize("path", ["/api/docs", "/api/redoc", "/api/openapi.json", "/docs", "/redoc", "/openapi.json"])
def test_api_docs_are_switched_off(api, path):
    # FastAPI's docs pages would load Swagger UI from the internet; the tool must work offline
    assert api.call(path)[0] == 404


# --------------------------------------------------------------------------- assumptions

def _with_links(*links, assumptions=None):
    c1, c2 = comp("c1"), comp("c2")
    for c, ids in zip((c1, c2), links):
        c["assumptions"] = ids
    g = group("g", c1, c2)
    g["assumptions"] = ["A-001"]  # groups can't hold links
    p = {"tree": [g]}
    if assumptions is not None:
        p["assumptions"] = assumptions
    return model.normalise_project(p)


def test_assumptions_register_is_normalised():
    p = _with_links(assumptions=[
        "A bare statement",                                    # string -> statement, gets the next free id
        {"id": "A-001", "statement": " ICD frozen ", "status": "Validated", "owner": "Jo"},
        {"id": "A-001", "statement": "duplicate id"},          # duplicate -> renumbered
        {"statement": "", "category": "  ", "impact": "High"},  # blank optional fields dropped
        42,                                                    # junk ignored
    ])
    reg = p["assumptions"]
    assert [a["id"] for a in reg] == ["A-002", "A-001", "A-003", "A-004"]
    assert reg[0] == {"id": "A-002", "statement": "A bare statement", "status": "Open", "impact": "Medium"}
    assert reg[1] == {"id": "A-001", "statement": "ICD frozen", "status": "Validated", "impact": "Medium", "owner": "Jo"}
    assert reg[3] == {"id": "A-004", "statement": "", "status": "Open", "impact": "High"}


def test_assumption_links_keep_only_known_ids():
    p = _with_links(["A-001", "A-001", "A-999", "A-002"], [],
                    assumptions=[{"id": "A-001", "statement": "x"}, {"id": "A-002", "statement": "y"}])
    g = p["tree"][0]
    assert "assumptions" not in g                                 # groups never hold links
    assert g["children"][0]["assumptions"] == ["A-001", "A-002"]  # de-duplicated, unknown id dropped
    assert "assumptions" not in g["children"][1]                  # empty list removed


def test_projects_without_assumptions_stay_tidy():
    p = _with_links(["A-001"], assumptions=[])
    assert "assumptions" not in p and "assumptions" not in p["tree"][0]["children"][0]
    assert "assumptions" not in server.to_yaml(p)


def test_assumptions_round_trip_through_yaml():
    p = _with_links(["A-001", "A-002"], ["A-002"], assumptions=[
        {"id": "A-001", "statement": "RTOS reused: unchanged", "category": "Reuse", "status": "Open", "impact": "High",
         "impact_notes": "+15k SLOC"},
        {"id": "A-002", "statement": "ICD frozen by PDR", "status": "Invalidated", "impact": "Low"}])
    text = server.to_yaml(p)
    assert text.index("\ntree:") < text.index("\nassumptions:")
    back = model.normalise_project(yamlio.load(text))
    assert back["assumptions"] == p["assumptions"]
    assert [c.get("assumptions") for c in back["tree"][0]["children"]] == [["A-001", "A-002"], ["A-002"]]


def test_assumptions_do_not_change_the_estimate():
    plain = estimate(group("g", comp("c1", **sized())))
    linked = group("g", comp("c1", **sized()))
    linked["children"][0]["assumptions"] = ["A-001"]
    with_asm = model.estimate({"settings": {"monte_carlo": {"iterations": 300}}, "tree": [linked],
                               "assumptions": [{"id": "A-001", "statement": "x"}]})["results"]
    assert with_asm["c1"]["mc"]["effort_pm"]["stats"] == plain["c1"]["mc"]["effort_pm"]["stats"]


def test_assumption_picklists_are_settings():
    s = model.merged_settings({"assumptions": {"impacts": ["Minor", "Major"]}})
    assert s["assumptions"]["impacts"] == ["Minor", "Major"]
    assert s["assumptions"]["statuses"][0] == "Open"  # other lists keep their defaults
    p = model.normalise_project({"settings": {"assumptions": {"impacts": ["Minor", "Major"]}},
                                 "assumptions": ["x"], "tree": []})
    assert p["assumptions"][0]["impact"] == "Major"   # default is the 2nd impact (the middle of the default 3)
