"""Run with: python -m unittest discover -s tests"""

import json
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from holchin import model, server, yamlio  # noqa: E402


class YamlTests(unittest.TestCase):
    def rt(self, obj):
        text = yamlio.dump(obj)
        self.assertEqual(yamlio.load(text), obj, msg=text)

    def test_scalars(self):
        self.rt({"a": 1, "b": -2.5, "c": True, "d": None, "e": "hello world", "f": "",
                 "g": "123", "h": "true", "i": "null", "j": "a: b", "k": "# not comment",
                 "l": "x #y", "m": "quote \"me\"", "n": "it's", "o": " padded ", "p": "-dash",
                 "q": "1e5", "r": 1e-7, "s": "yes", "t": "[x]", "u": "tab\there", "v": "ünïcødé"})

    def test_multiline(self):
        self.rt({"a": "line1\nline2", "b": "trailing\n", "c": "x\n\ny", "d": "  indented\nfirst",
                 "e": "two trailing\n\n"})

    def test_nested(self):
        self.rt({"tree": [{"id": "x", "children": [{"id": "y", "v": {"low": 1, "likely": 2, "high": 3}},
                                                    {"id": "z", "children": []}]}],
                 "list": [[1, 2], [3, [4, 5]]], "empty": {}, "el": [],
                 "deep": {"a": {"b": {"c": [{"d": 1, "e": [1, {"f": 2}]}]}}}})

    def test_hand_written(self):
        text = """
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
"""
        d = yamlio.load(text)
        self.assertEqual(d["project"]["name"], "Demo")
        self.assertEqual(d["project"]["tags"], ["a", "b c", "d"])
        c = d["tree"][0]["children"][0]
        self.assertEqual(c["attributes"]["new_sloc"]["likely"], 2)
        self.assertEqual(c["notes"], "folded text\n")

    def test_sample_file_roundtrip(self):
        data = yamlio.load((ROOT / "examples" / "sample.yaml").read_text())
        self.rt(data)


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.s = model.merged_settings(None)

    def comp(self, **kw):
        a = model.default_attributes(self.s)
        a.update(kw)
        return {"id": model.new_id(), "type": "component", "name": "c", "attributes": a}

    def test_esloc_and_effort(self):
        attrs = self.comp(new_sloc={"low": 10000, "likely": 10000, "high": 10000}, existing_sloc=10000,
                          percent_design_modified={"low": 50, "likely": 50, "high": 50},
                          percent_code_modified={"low": 50, "likely": 50, "high": 50},
                          percent_integration={"low": 50, "likely": 50, "high": 50},
                          maturity="Delivered", language="C")["attributes"]
        r = model.ComponentModel(attrs, self.s).point("likely")
        self.assertAlmostEqual(r["adapted_esloc"], 5000)
        self.assertAlmostEqual(r["esloc"], 15000)
        self.assertAlmostEqual(r["effort_pm"], 2.94 * 15 ** 1.10, places=6)

    def test_growth_applied(self):
        attrs = self.comp(new_sloc={"low": 1000, "likely": 1000, "high": 1000}, maturity="SRR")["attributes"]
        r = model.ComponentModel(attrs, self.s).point("likely")
        self.assertAlmostEqual(r["esloc"], 1400)

    def test_requirements_basis(self):
        attrs = self.comp(size_basis="requirements", new_requirements={"low": 10, "likely": 10, "high": 10},
                          maturity="Delivered", sloc_per_requirement=50)["attributes"]
        self.assertAlmostEqual(model.ComponentModel(attrs, self.s).point("likely")["esloc"], 500)

    def test_rollup_and_ordering(self):
        c1 = self.comp(new_sloc={"low": 5000, "likely": 8000, "high": 15000})
        c2 = self.comp(new_sloc={"low": 1000, "likely": 2000, "high": 6000})
        g = {"id": "g", "type": "group", "name": "g", "children": [c1, c2]}
        proj = {"settings": {"monte_carlo": {"iterations": 800}}, "tree": [g]}
        res = model.estimate(proj)["results"]
        rg, r1, r2 = res["g"], res[c1["id"]], res[c2["id"]]
        self.assertAlmostEqual(rg["mc"]["effort_pm"]["stats"]["mean"],
                               r1["mc"]["effort_pm"]["stats"]["mean"] + r2["mc"]["effort_pm"]["stats"]["mean"], places=6)
        st = rg["mc"]["effort_pm"]["stats"]
        self.assertTrue(st["p10"] <= st["p50"] <= st["p80"] <= st["p90"])
        p = r1["points"]
        self.assertTrue(p["low"]["effort_pm"] <= p["likely"]["effort_pm"] <= p["high"]["effort_pm"])
        self.assertEqual(res["__root__"]["components"], 2)
        json.dumps(res, allow_nan=False)

    def test_empty_project(self):
        res = model.estimate({"tree": []})["results"]
        self.assertEqual(res["__root__"]["mc"]["effort_pm"]["stats"]["mean"], 0)

    def test_normalise_fills_defaults_and_keeps_custom(self):
        p = model.normalise_project({"tree": [{"name": "x", "attributes": {"my_field": 7}},
                                              {"name": "g", "children": [{"name": "y"}]}]})
        a = p["tree"][0]["attributes"]
        self.assertEqual(a["my_field"], 7)
        self.assertIn("new_sloc", a)
        self.assertEqual(p["tree"][1]["type"], "group")
        self.assertTrue(p["tree"][1]["children"][0]["id"])

    def test_modification_ignored_without_existing_sloc(self):
        mod = {"low": 50, "likely": 50, "high": 50}
        attrs = self.comp(existing_sloc=0, existing_requirements=100, size_basis="requirements",
                          percent_requirements_modified=mod, percent_code_modified=mod,
                          new_requirements={"low": 10, "likely": 10, "high": 10},
                          maturity="Delivered", sloc_per_requirement=50)["attributes"]
        m = model.ComponentModel(attrs, self.s)
        self.assertEqual(m.tri["percent_code_modified"], (0.0, 0.0, 0.0))
        self.assertAlmostEqual(m.point("likely")["esloc"], 500)  # new reqs only; existing ignored
        attrs["existing_sloc"] = 1000
        self.assertAlmostEqual(model.ComponentModel(attrs, self.s).point("likely")["esloc"], 500 + 100 * 0.5 * 50)
        # stored values are kept, and the warning explains why they're ignored
        attrs["existing_sloc"] = 0
        self.assertEqual(attrs["percent_code_modified"], mod)
        c = {"id": "c1", "type": "component", "name": "c", "attributes": attrs}
        res = model.estimate({"settings": {"monte_carlo": {"iterations": 100}}, "tree": [c]})["results"]
        self.assertTrue(any("Existing SLOC" in w for w in res["c1"]["warnings"]))

    def test_schema_flags(self):
        schema = {p["key"]: p for p in model.parameter_schema(self.s)}
        self.assertTrue(schema["existing_sloc"].get("required"))
        self.assertTrue(schema["existing_requirements"].get("optional"))
        self.assertTrue(schema["existing_use_cases"].get("optional"))
        mods = [k for k, p in schema.items() if p["section"] == "Modification of existing"]
        self.assertTrue(mods and all(schema[k].get("requires") == "existing_sloc" for k in mods))

    def test_scale_factors_add_to_exponent(self):
        s = model.merged_settings({"effort": {"A": 2.94, "B": 0.91},
                                   "scale_factors": {"pmat": {"label": "PMAT", "default": "Nominal",
                                                              "options": {"Nominal": 4.68, "High": 3.12}}}})
        self.assertIn("sf_pmat", [p["key"] for p in model.parameter_schema(s)])
        attrs = model.default_attributes(s)
        attrs.update(new_sloc={"low": 10000, "likely": 10000, "high": 10000}, maturity="Delivered", language="C")
        for k in s["multipliers"]:
            attrs[f"mult_{k}"] = "Nominal" if "Nominal" in s["multipliers"][k]["options"] else attrs[f"mult_{k}"]
        attrs["mult_process_maturity"] = "Level 3"
        m = model.ComponentModel(attrs, s)
        self.assertAlmostEqual(m.B, 0.91 + 0.0468)
        self.assertAlmostEqual(m.point("likely")["effort_pm"], 2.94 * 10 ** (0.91 + 0.0468), places=6)
        # defaults have no scale factors, so existing projects are unchanged
        self.assertEqual(model.merged_settings(None)["scale_factors"], {})

    def test_actuals_roll_up(self):
        c1 = self.comp(new_sloc={"low": 5000, "likely": 5000, "high": 5000}, actual_effort_pm=30)
        c2 = self.comp(new_sloc={"low": 2000, "likely": 2000, "high": 2000}, actual_effort_pm=10)
        c3 = self.comp(new_sloc={"low": 2000, "likely": 2000, "high": 2000})
        res = model.estimate({"settings": {"monte_carlo": {"iterations": 100}},
                              "tree": [{"id": "g", "type": "group", "name": "g", "children": [c1, c2, c3]}]})["results"]
        self.assertIsNone(res[c3["id"]]["actuals"])
        g = res["g"]["actuals"]
        self.assertEqual((g["effort_pm"], g["count"]), (40, 2))
        self.assertAlmostEqual(g["predicted_pm"], res[c1["id"]]["points"]["likely"]["effort_pm"]
                               + res[c2["id"]]["points"]["likely"]["effort_pm"])

    def test_legacy_pct_keys_migrated(self):
        p = model.normalise_project({"tree": [{"name": "x", "attributes": {
            "pct_code_modified": {"low": 5, "likely": 10, "high": 20}}}]})
        a = p["tree"][0]["attributes"]
        self.assertNotIn("pct_code_modified", a)
        self.assertEqual(a["percent_code_modified"], {"low": 5, "likely": 10, "high": 20})

    def test_custom_multiplier_in_settings(self):
        s = {"multipliers": {"security": {"label": "Security", "default": "High",
                                          "options": {"Nominal": 1.0, "High": 1.5}}}}
        merged = model.merged_settings(s)
        keys = [p["key"] for p in model.parameter_schema(merged)]
        self.assertIn("mult_security", keys)
        attrs = model.default_attributes(merged)
        attrs.update(new_sloc={"low": 1000, "likely": 1000, "high": 1000}, maturity="Delivered", language="C")
        self.assertAlmostEqual(model.ComponentModel(attrs, merged).em, 1.5)


def guide_anchors(guide: dict) -> set:
    """All section ids in the user guide structure."""
    ids = set()

    def walk(sections):
        for sec in sections or []:
            ids.add(sec.get("id"))
            walk(sec.get("sections"))
    walk(guide.get("sections"))
    return ids - {None}


class StandardsTests(unittest.TestCase):
    def setUp(self):
        self.s = model.merged_settings(None)

    def attrs(self, **kw):
        a = model.default_attributes(self.s)
        a.update(new_sloc={"low": 10000, "likely": 10000, "high": 10000}, maturity="Delivered", language="C")
        a.update(kw)
        return a

    def effort(self, a, which="likely"):
        return model.ComponentModel(a, self.s).point(which)["effort_pm"]

    def test_level_multiplier_applied_and_level_e_is_neutral(self):
        base = self.effort(self.attrs())
        a = self.effort(self.attrs(standards=[{"standard": "do178c", "level": "A"}]))
        self.assertAlmostEqual(a / base, self.s["standards"]["do178c"]["levels"]["A"]["effort"]["likely"])
        e = self.effort(self.attrs(standards=[{"standard": "do178c", "level": "E"}]))
        self.assertAlmostEqual(e, base)

    def test_reliability_driver_is_replaced_not_double_counted(self):
        plain = self.effort(self.attrs(mult_reliability="Very High"))
        with_std = self.effort(self.attrs(mult_reliability="Very High", standards=[{"standard": "do178c", "level": "B"}]))
        nominal = self.effort(self.attrs())
        self.assertAlmostEqual(with_std / nominal, 1.70)      # only the level factor, not x1.26 as well
        self.assertNotAlmostEqual(with_std / plain, 1.70)
        m = model.ComponentModel(self.attrs(standards=[{"standard": "do178c", "level": "B"}]), self.s)
        self.assertEqual(m.replaced_drivers, {"reliability": "DO-178C B"})

    def test_several_standards_use_the_overlap_rule(self):
        a = self.attrs(standards=[{"standard": "do178c", "level": "B", "supplements": ["do331"]},
                                  {"standard": "iec61508", "level": "SIL2"}])
        f = model.ComponentModel(a, self.s).tri["standards_factor"]
        big = 1.70 * 1.05
        self.assertAlmostEqual(f[1], big * (1 + 0.25 * (1.55 - 1)))
        self.assertLess(f[1], big * 1.55)                    # less than a naive product
        s2 = model.merged_settings({"standards_overlap": 0})
        self.assertAlmostEqual(model.ComponentModel(a, s2).tri["standards_factor"][1], big)

    def test_uncertainty_widens_at_higher_levels(self):
        def spread(level):
            c = {"id": "c", "type": "component", "name": "c",
                 "attributes": self.attrs(standards=[{"standard": "do178c", "level": level}] if level else [])}
            st = model.estimate({"settings": {"monte_carlo": {"iterations": 800}}, "tree": [c]})["results"]["c"]
            st = st["mc"]["effort_pm"]["stats"]
            return (st["p90"] - st["p10"]) / st["p50"]
        self.assertAlmostEqual(spread(None), 0, places=6)     # point inputs, no standard: no spread
        self.assertGreater(spread("A"), spread("D"))

    def test_direct_effort_bypasses_size_and_multipliers(self):
        a = self.attrs(size_basis="effort", direct_effort_pm={"low": 2, "likely": 4, "high": 8},
                       mult_complexity="Extra High", standards=[{"standard": "do178c", "level": "A"}])
        p = model.ComponentModel(a, self.s).point("likely")
        self.assertEqual((p["effort_pm"], p["esloc"]), (4, 0))
        self.assertFalse(model.parameter_active("direct_effort_pm", self.attrs()))

    def test_unknown_standard_or_level_warns_and_is_ignored(self):
        a = self.attrs(standards=[{"standard": "nope", "level": "A"}, {"standard": "do178c", "level": "Z"}])
        m = model.ComponentModel(a, self.s)
        self.assertEqual(m.tri["standards_factor"], (1.0, 1.0, 1.0))
        self.assertEqual(len(m.standard_warnings), 2)

    def test_standards_round_trip_through_yaml(self):
        a = self.attrs(standards=[{"standard": "do178c", "level": "B", "supplements": ["do331", "do332"]},
                                  {"standard": "iso26262", "level": "QM", "supplements": []}])
        proj = {"tree": [{"id": "c", "type": "component", "name": "c", "attributes": a}]}
        back = server.from_yaml(server.to_yaml(proj))
        self.assertEqual(back["tree"][0]["attributes"]["standards"], a["standards"])

    def test_projects_without_standards_are_unchanged(self):
        self.assertEqual(model.ComponentModel(self.attrs(), self.s).tri["standards_factor"], (1.0, 1.0, 1.0))
        self.assertEqual(self.attrs()["standards"], [])

    def test_validation_breakdown_by_level(self):
        from holchin import validate
        rows = []
        for lvl, actual in (("B", 120), ("B", 130), (None, 40), (None, 44)):
            a = self.attrs(actual_effort_pm=actual, standards=[{"standard": "do178c", "level": lvl}] if lvl else [])
            rows.append({"id": f"c{len(rows)}", "type": "component", "name": f"c{len(rows)}", "attributes": a})
        r, _ = validate.collect({"tree": rows})
        out = validate.standards_breakdown(r)
        self.assertIn("DO-178C B", out)
        self.assertEqual(out["DO-178C B"]["n"], 2)
        self.assertGreater(out["DO-178C B"]["suggested"], 0)


class ActivityTests(unittest.TestCase):
    """Stage 2: activity breakdown, verification floor, schedule factor, certification credit."""

    def setUp(self):
        self.s = model.merged_settings(None)

    def attrs(self, **kw):
        a = model.default_attributes(self.s)
        a.update(new_sloc={"low": 20000, "likely": 20000, "high": 20000}, maturity="Delivered", language="C")
        a.update(kw)
        return a

    def point(self, a, settings=None):
        return model.ComponentModel(a, settings or self.s).point("likely")

    def test_activities_sum_to_total_and_follow_shares(self):
        p = self.point(self.attrs())
        self.assertAlmostEqual(sum(p["activities"].values()), p["effort_pm"], places=9)
        prof = dict((n, sh) for n, sh, _ in model.activity_profile(self.s))
        for n, v in p["activities"].items():
            self.assertAlmostEqual(v / p["effort_pm"], prof[n], places=9)

    def test_standard_total_unchanged_but_shifts_to_verification(self):
        base = self.point(self.attrs())
        b = self.point(self.attrs(standards=[{"standard": "do178c", "level": "B"}]))
        self.assertAlmostEqual(b["effort_pm"] / base["effort_pm"], 1.70, places=9)   # stage 1 total preserved
        up = {n: b["activities"][n] / base["activities"][n] for n in base["activities"] if base["activities"][n]}
        self.assertGreater(up["Verification & coverage"], up["Code & unit test"])
        self.assertEqual(max(up, key=up.get), "Verification & coverage")
        self.assertEqual(b["activities_base"], base["activities"])

    def test_explicit_level_activities_define_the_factor(self):
        s = model.merged_settings(None)
        s["standards"]["do178c"]["levels"]["C"]["activities"] = {"Verification & coverage": 3.0, "CM & QA": 2.0}
        a = self.attrs(standards=[{"standard": "do178c", "level": "C"}])
        prof = dict((n, sh) for n, sh, _ in model.activity_profile(s))
        expected = 1 + prof["Verification & coverage"] * 2.0 + prof["CM & QA"] * 1.0
        f = model.ComponentModel(a, s).tri["standards_factor"]
        self.assertAlmostEqual(f[1], expected, places=9)
        base = self.point(self.attrs(), s)
        p = self.point(a, s)
        self.assertAlmostEqual(p["activities"]["Code & unit test"], base["activities"]["Code & unit test"], places=9)

    def test_verification_floor_raises_verification_only_when_binding(self):
        few = self.point(self.attrs(standards=[{"standard": "do178c", "level": "B"}],
                                    new_requirements={"low": 10, "likely": 10, "high": 10}))
        none = self.point(self.attrs(standards=[{"standard": "do178c", "level": "B"}]))
        self.assertAlmostEqual(few["effort_pm"], none["effort_pm"], places=9)          # floor not binding
        many = self.point(self.attrs(standards=[{"standard": "do178c", "level": "B"}],
                                     new_requirements={"low": 3000, "likely": 3000, "high": 3000}))
        hrs = self.s["standards"]["do178c"]["levels"]["B"]["verification_hours_per_requirement"]
        floor = 3000 * hrs / self.s["hours_per_pm"]
        self.assertAlmostEqual(many["activities"]["Verification & coverage"], floor, places=6)
        self.assertGreater(many["effort_pm"], none["effort_pm"])
        no_std = self.point(self.attrs(new_requirements={"low": 3000, "likely": 3000, "high": 3000}))
        self.assertAlmostEqual(no_std["effort_pm"], self.point(self.attrs())["effort_pm"])  # no standard, no floor

    def test_schedule_factor_for_component_and_group(self):
        b = self.point(self.attrs(standards=[{"standard": "do178c", "level": "A"}]))
        sf = self.s["standards"]["do178c"]["levels"]["A"]["schedule"]
        self.assertAlmostEqual(b["schedule_months"], model.schedule_months(b["effort_pm"], 3.67, 0.318) * sf)
        c1 = {"id": "a", "type": "component", "name": "a", "attributes": self.attrs(standards=[{"standard": "do178c", "level": "A"}])}
        c2 = {"id": "b", "type": "component", "name": "b", "attributes": self.attrs()}
        res = model.estimate({"settings": {"monte_carlo": {"iterations": 200}},
                              "tree": [{"id": "g", "type": "group", "name": "g", "children": [c1, c2]}]})["results"]
        g = res["g"]
        self.assertEqual(g["schedule_factor"], sf)
        self.assertAlmostEqual(g["points"]["likely"]["schedule_months"],
                               model.schedule_months(g["points"]["likely"]["effort_pm"], 3.67, 0.318) * sf)
        for n in g["activities"]:
            self.assertAlmostEqual(g["activities"][n], res["a"]["activities"][n] + res["b"]["activities"][n])

    def test_certification_credit_floors_apply_only_with_a_standard(self):
        kw = dict(existing_sloc=50000, existing_certification="No certification evidence")
        with_std = self.point(self.attrs(standards=[{"standard": "do178c", "level": "C"}], **kw))
        credit = next(c for c in self.s["certification_credit"] if c["name"] == "No certification evidence")
        w = self.s["adaptation_weights"]
        self.assertAlmostEqual(with_std["aaf"], (w["design"] * credit["min_dm"] + w["code"] * credit["min_cm"]
                                                 + w["integration"] * credit["min_im"]) / 100)
        self.assertEqual(self.point(self.attrs(**kw))["aaf"], 0)                      # no standard: no floor
        own = self.point(self.attrs(standards=[{"standard": "do178c", "level": "C"}], percent_integration={
            "low": 100, "likely": 100, "high": 100}, existing_sloc=50000,
            existing_certification="Certified at a lower level"))
        self.assertAlmostEqual(own["aaf"], w["design"] * 0.10 + w["integration"] * 1.0)  # user's higher IM kept

    def test_direct_effort_activity(self):
        p = self.point(self.attrs(size_basis="effort", direct_effort_pm={"low": 3, "likely": 5, "high": 9},
                                  effort_activity="CM & QA"))
        self.assertEqual(p["activities"], {"CM & QA": 5})

    def test_shares_are_normalised(self):
        s = model.merged_settings({"activities": [{"name": "X", "share": 2, "uplift_weight": 1},
                                                  {"name": "Y", "share": 2, "uplift_weight": 0}]})
        a = self.attrs()
        p = model.ComponentModel(a, s).point("likely")
        self.assertAlmostEqual(p["effort_pm"], self.point(a)["effort_pm"])
        self.assertAlmostEqual(p["activities"]["X"], p["activities"]["Y"])


class HelpTests(unittest.TestCase):
    # Parameters whose meaning isn't obvious: each must carry a tooltip.
    TRICKY = ["language", "maturity", "size_basis", "existing_sloc", "existing_requirements", "existing_use_cases",
              "percent_requirements_modified", "percent_use_cases_modified", "percent_design_modified",
              "percent_code_modified", "percent_integration", "new_sloc", "new_requirements", "new_use_cases",
              "sloc_per_requirement", "sloc_per_use_case", "extra_effort_factor", "standards", "direct_effort_pm",
              "existing_certification", "effort_activity"]

    def setUp(self):
        from holchin import helpcontent
        self.hc = helpcontent
        self.settings = model.merged_settings(None)
        self.schema = {p["key"]: p for p in model.parameter_schema(self.settings)}
        self.payload = helpcontent.help_payload(self.settings)
        self.help_page = (ROOT / "holchin" / "static" / "help.html").read_text(encoding="utf-8")
        self.app = (ROOT / "holchin" / "static" / "app.js").read_text(encoding="utf-8")
        self.model_src = (ROOT / "holchin" / "model.py").read_text(encoding="utf-8")

    def test_tricky_parameters_have_tips(self):
        missing = [k for k in self.TRICKY if len(self.schema[k].get("tip", "")) < 40]
        self.assertEqual(missing, [])

    def test_drivers_have_tips_with_ratings(self):
        for k, p in self.schema.items():
            if k.startswith("mult_") or k.startswith("sf_"):
                self.assertIn("Ratings:", p.get("tip", ""), k)
        # custom driver without a description still gets a generic tip
        s = model.merged_settings({"multipliers": {"sec": {"label": "Security", "options": {"Nominal": 1, "High": 1.2}}}})
        tip = next(p for p in model.parameter_schema(s) if p["key"] == "mult_sec")["tip"]
        self.assertIn("High ×1.2", tip)

    def test_all_placeholders_resolve(self):
        import json
        import re
        text = json.dumps(self.payload, ensure_ascii=False) + json.dumps(list(self.schema.values()), ensure_ascii=False)
        self.assertEqual(re.findall(r"\[\[missing: [^\]]*\]\]", text), [])
        self.assertEqual(re.findall(r"\{\{[^}]*\}\}", text), [])

    def test_every_link_target_exists(self):
        import json
        import re
        ids = guide_anchors(self.payload["guide"])
        ids.add("field-reference")
        used = set()

        def walk(o):
            if isinstance(o, dict):
                if o.get("anchor"):
                    used.add(o["anchor"])
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)
        walk(self.payload["ui"])
        blob = json.dumps(self.payload, ensure_ascii=False)
        used |= set(re.findall(r'help\.html#([a-z0-9-]+)', blob))   # links from the app into the guide
        used |= set(re.findall(r'href=\\"#([a-z0-9-]+)', blob))     # links within the guide
        self.assertGreater(len(used), 20)
        self.assertEqual(sorted(used - ids), [])

    def test_no_help_text_hard_coded_outside_the_content_file(self):
        # the app and the guide page only render what the server supplies
        self.assertNotIn("const TIPS", self.app)
        self.assertNotIn("help.html#", self.app)
        self.assertNotIn("helpLink('", self.app)
        for phrase in ("Getting started", "Holchin growth", "person-month", "Rules of thumb"):
            self.assertNotIn(phrase, self.help_page, phrase)
        # parameter help/tips and driver descriptions are not in model.py
        self.assertNotIn('"tip":', self.model_src.replace('"tip": _driver_tip', ""))
        self.assertNotIn('"help":', self.model_src)
        self.assertNotIn('"description":', self.model_src)

    def test_templates_are_strict_escaped_and_formatted(self):
        s = model.merged_settings(None)
        # a misspelt name is reported, never silently blank
        self.assertIn("[[missing:", self.hc.render("{{ setting.no_such_key }}", s))
        self.assertIn("[[missing:", self.hc.render("{{ growth('No such level', 'new') }}", s))
        # numbers formatted, pct filter
        self.assertEqual(self.hc.render("{{ setting.hours_per_pm * 1000 }} / {{ setting.adaptation_weights.design | pct }}", s),
                         "152,000 / 40%")
        # inserted values are escaped in HTML (guide) but not in plain text (tooltips, escaped by the browser)
        s2 = model.merged_settings({"currency": "<b>£</b>"})
        self.assertEqual(self.hc.render("{{ setting.currency }}", s2, as_html=True), "&lt;b&gt;£&lt;/b&gt;")
        self.assertEqual(self.hc.render("{{ setting.currency }}", s2), "<b>£</b>")
        # template markup itself is trusted: tags written in the content file are kept
        self.assertEqual(self.hc.render("<b>{{ 1 + 1 }}</b>", s, as_html=True), "<b>2</b>")

    def test_markdown_sections(self):
        files = next(x for x in self.payload["guide"]["sections"] if x["id"] == "files")
        self.assertEqual(files.get("format"), "markdown")
        self.assertIn("<ul>", files["body"])
        self.assertIn("<strong>Save</strong>", files["body"])
        self.assertIn("<code>holchin/help_content.yaml</code>", files["body"])
        self.assertIn("<kbd>Ctrl</kbd>", files["body"])  # inline HTML allowed in Markdown

    def test_text_follows_the_projects_settings(self):
        s = model.merged_settings({"hours_per_pm": 140, "sizing": {"sloc_per_requirement": 75}})
        ui = self.hc.help_payload(s, ("ui",))["ui"]
        self.assertIn("140", ui["kpi"]["Effort P50"]["tip"])
        sc = {p["key"]: p for p in model.parameter_schema(s)}
        self.assertIn("75 SLOC per requirement", sc["new_requirements"]["tip"])

    def test_worked_example_matches_the_model(self):
        body = next(x for x in self.payload["guide"]["sections"] if x["id"] == "form")
        body = next(x for x in body["sections"] if x["id"] == "worked-example")["body"]
        attrs = model.default_attributes(self.settings)
        attrs.update(self.hc.content()["example"]["attributes"])
        lk = model.ComponentModel(attrs, self.settings).point("likely")
        self.assertIn(f"{round(lk['esloc']):,} ESLOC", body)
        self.assertIn(f"{round(lk['effort_pm'])} person-months", body)


class ValidationTests(unittest.TestCase):
    def setUp(self):
        from holchin import validate
        self.v = validate
        self.project = server.from_yaml((ROOT / "examples" / "model_validation_baseline.yaml").read_text())

    def test_baseline_integrity(self):
        comps = []

        def walk(ns):
            for n in ns:
                walk(n["children"]) if n["type"] == "group" else comps.append(n)
        walk(self.project["tree"])
        self.assertEqual(len(comps), 155)
        self.assertTrue(all(c["attributes"]["actual_effort_pm"] > 0 for c in comps))
        self.assertTrue(all(c["attributes"]["maturity"] == "Delivered" for c in comps))

    def test_matches_published_cocomo2_formula(self):
        rows, s = self.v.collect(self.project)
        r = next(r for r in rows if r["name"].startswith("NASA93 #1 "))
        a = next(n for g in self.project["tree"][1]["children"] for n in g["children"]
                 if n["name"] == r["name"])["attributes"]
        sfs = sum(s["scale_factors"][k]["options"][a["sf_" + k]] for k in s["scale_factors"])
        ems = 1.0
        for k in s["multipliers"]:
            ems *= s["multipliers"][k]["options"][a["mult_" + k]]
        expected = 2.94 * ems * (a["new_sloc"]["likely"] / 1000) ** (0.91 + 0.01 * sfs)
        self.assertAlmostEqual(r["predicted"], expected, places=9)

    def test_report_and_calibration(self):
        import io
        buf = io.StringIO()
        res = self.v.report(self.project, out=buf)
        self.assertEqual(len(res["rows"]), 155)
        acc = self.v.accuracy([(r["predicted"], r["actual"]) for r in res["rows"]])
        self.assertTrue(0 < acc["pred25"] < 1 and acc["mmre"] > 0)
        # calibration must remove the geometric bias in-sample
        cal = self.v.accuracy([(self.v.predict_ab(r, res["calibration"]), r["actual"]) for r in res["rows"]])
        self.assertAlmostEqual(cal["bias"], 1.0, places=6)
        self.assertIn("Leave-one-out", buf.getvalue())


class ServerTests(unittest.TestCase):
    """The FastAPI app, served by uvicorn on a free port in a background thread."""

    @classmethod
    def setUpClass(cls):
        app = server.create_app(str(ROOT / "examples" / "sample.yaml"))
        cls.uv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
        cls.thread = threading.Thread(target=cls.uv.run, daemon=True)
        cls.thread.start()
        for _ in range(200):
            if cls.uv.started:
                break
            time.sleep(0.025)
        port = cls.uv.servers[0].sockets[0].getsockname()[1]
        cls.base = f"http://127.0.0.1:{port}"

    @classmethod
    def tearDownClass(cls):
        cls.uv.should_exit = True
        cls.thread.join(timeout=5)

    def call(self, path, body=None, raw=False, method=None):
        """(status, headers, text) without raising on 4xx/5xx."""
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

    def req(self, path, body=None, raw=False):
        status, _, text = self.call(path, body, raw)
        self.assertEqual(status, 200, text[:300])
        return text

    def test_errors_use_the_error_format(self):
        status, headers, text = self.call("/api/parse", "tree:\n  - name: x\n   bad: indent\n", raw=True)
        self.assertEqual(status, 400)
        self.assertTrue(json.loads(text)["error"].startswith("ParserError"))
        status, _, text = self.call("/api/open", {"path": "/no/such/file.yaml"})
        self.assertEqual(status, 400)
        self.assertIn("FileNotFoundError", json.loads(text)["error"])
        status, _, text = self.call("/api/estimate", "not json", raw=True)  # wrong body
        self.assertEqual(status, 400)
        self.assertIn("error", json.loads(text))
        for method in ("GET", "POST"):
            status, _, text = self.call("/api/no-such-endpoint", {} if method == "POST" else None, method=method)
            self.assertEqual((status, json.loads(text)), (404, {"error": "unknown endpoint"}))

    def test_static_files_are_safe_and_not_cached(self):
        status, headers, _ = self.call("/app.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertIn("javascript", headers.get("Content-Type"))
        self.assertEqual(self.call("/api/project")[1].get("Cache-Control"), "no-store")
        for path in ("/missing.js", "/../server.py", "/%2e%2e/server.py", "/static/../../server.py"):
            status, _, text = self.call(path)
            self.assertEqual((status, json.loads(text)), (404, {"error": "Not Found"}), path)

    def test_api_docs_are_switched_off(self):
        # FastAPI's docs pages would load Swagger UI from the internet; the tool must work offline
        for path in ("/api/docs", "/api/redoc", "/api/openapi.json", "/docs", "/redoc", "/openapi.json"):
            self.assertEqual(self.call(path)[0], 404, path)

    def test_static_and_api(self):
        self.assertIn("Holchin", self.req("/"))
        self.assertIn('href="help.html"', self.req("/"))
        self.assertIn("/api/help", self.req("/help.html"))
        guide = json.loads(self.req("/api/help"))["guide"]
        self.assertIn("field-reference", [x["id"] for x in guide["sections"]])
        ui = json.loads(self.req("/api/schema", {}))["help"]
        self.assertIn("Effort P50", ui["kpi"])
        self.assertIn("renderTree", self.req("/app.js"))
        proj = json.loads(self.req("/api/project"))["project"]
        est = json.loads(self.req("/api/estimate", proj))
        self.assertGreater(est["results"]["__root__"]["mc"]["effort_pm"]["stats"]["p50"], 0)
        y = self.req("/api/dump", proj)
        back = json.loads(self.req("/api/parse", y, raw=True))["project"]
        self.assertEqual(back["tree"], proj["tree"])
        schema = json.loads(self.req("/api/schema", proj))
        self.assertTrue(any(p["key"] == "new_sloc" for p in schema["parameters"]))

    def test_save(self):
        import tempfile
        proj = json.loads(self.req("/api/project"))["project"]
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "out.yaml"
            r = json.loads(self.req("/api/save", {"project": proj, "path": str(target)}))
            self.assertTrue(r["ok"])
            self.assertEqual(yamlio.load(target.read_text())["tree"], proj["tree"])


if __name__ == "__main__":
    unittest.main()
