"""Run with: python -m unittest discover -s tests"""

import json
import math
import sys
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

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


class HelpTests(unittest.TestCase):
    # Parameters whose meaning isn't obvious: each must carry a tooltip.
    TRICKY = ["language", "maturity", "size_basis", "existing_sloc", "existing_requirements", "existing_use_cases",
              "percent_requirements_modified", "percent_use_cases_modified", "percent_design_modified",
              "percent_code_modified", "percent_integration", "new_sloc", "new_requirements", "new_use_cases",
              "sloc_per_requirement", "sloc_per_use_case", "extra_effort_factor"]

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
        ids = self.hc.anchors(self.payload["guide"])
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
    @classmethod
    def setUpClass(cls):
        server.Handler.app = server.App(str(ROOT / "examples" / "sample.yaml"))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def req(self, path, body=None, raw=False):
        data = None if body is None else (body.encode() if raw else json.dumps(body).encode())
        with urllib.request.urlopen(urllib.request.Request(self.base + path, data=data)) as r:
            return r.read().decode()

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
