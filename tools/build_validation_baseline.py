"""Build examples/model_validation_baseline.yaml from the PROMISE COCOMO81 and NASA93 data.

Usage: python3 tools/build_validation_baseline.py . <data_dir>

<data_dir> must contain (CC BY 4.0, Tim Menzies, tera-PROMISE):
  coc81-dem.arff   https://zenodo.org/records/268424/files/coc81-dem.arff
  nasa93-dem.arff  https://zenodo.org/records/268419/files/nasa93-dem.arff
  nasa93.arff      https://zenodo.org/records/268419/files/nasa93.arff
"""
import sys
from collections import OrderedDict
from pathlib import Path

root, data = Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0, str(root))
from holchin import model, server  # noqa: E402

LEVELS = ["vl", "l", "n", "h", "vh", "xh"]
LABEL = {"vl": "Very Low", "l": "Low", "n": "Nominal", "h": "High", "vh": "Very High", "xh": "Extra High"}
_ = None
# COCOMO II.2000 tunings as published in Menzies, Yang, Mathew, Boehm & Hihn,
# "Negative Results for Software Effort Estimation", arXiv:1609.05563, Fig. 5.
SF = OrderedDict([
    ("prec", ("Precedentedness (PREC)", [6.20, 4.96, 3.72, 2.48, 1.24, _])),
    ("flex", ("Development flexibility (FLEX)", [5.07, 4.05, 3.04, 2.03, 1.01, _])),
    ("resl", ("Architecture / risk resolution (RESL)", [7.07, 5.65, 4.24, 2.83, 1.41, _])),
    ("team", ("Team cohesion (TEAM)", [5.48, 4.38, 3.29, 2.19, 1.01, _])),
    ("pmat", ("Process maturity (PMAT)", [7.80, 6.24, 4.68, 3.12, 1.56, _])),
])
EM = OrderedDict([
    ("rely", ("Required reliability (RELY)", [0.82, 0.92, 1.00, 1.10, 1.26, _])),
    ("data", ("Database size (DATA)", [_, 0.90, 1.00, 1.14, 1.28, _])),
    ("cplx", ("Product complexity (CPLX)", [0.73, 0.87, 1.00, 1.17, 1.34, 1.74])),
    ("ruse", ("Developed for reuse (RUSE)", [_, 0.95, 1.00, 1.07, 1.15, 1.24])),
    ("docu", ("Documentation match (DOCU)", [0.81, 0.91, 1.00, 1.11, 1.23, _])),
    ("time", ("Execution time constraint (TIME)", [_, _, 1.00, 1.11, 1.29, 1.63])),
    ("stor", ("Main storage constraint (STOR)", [_, _, 1.00, 1.05, 1.17, 1.46])),
    ("pvol", ("Platform volatility (PVOL)", [_, 0.87, 1.00, 1.15, 1.30, _])),
    ("acap", ("Analyst capability (ACAP)", [1.42, 1.19, 1.00, 0.85, 0.71, _])),
    ("pcap", ("Programmer capability (PCAP)", [1.34, 1.15, 1.00, 0.88, 0.76, _])),
    ("pcon", ("Personnel continuity (PCON)", [1.29, 1.12, 1.00, 0.90, 0.81, _])),
    ("apex", ("Applications experience (APEX)", [1.22, 1.10, 1.00, 0.88, 0.81, _])),
    ("plex", ("Platform experience (PLEX)", [1.19, 1.09, 1.00, 0.91, 0.85, _])),
    ("ltex", ("Language & tool experience (LTEX)", [1.20, 1.09, 1.00, 0.91, 0.84, _])),
    ("tool", ("Use of software tools (TOOL)", [1.17, 1.09, 1.00, 0.90, 0.78, _])),
    ("site", ("Multisite development (SITE)", [1.22, 1.09, 1.00, 0.93, 0.86, 0.80])),
    ("sced", ("Required schedule (SCED)", [1.43, 1.14, 1.00, 1.00, 1.00, _])),
])
COLS = ["id"] + list(SF) + list(EM) + ["kloc", "effort", "defects", "months"]


def driver_settings(table):
    return {k: {"label": lab, "default": "Nominal",
                "options": {LABEL[lv]: v for lv, v in zip(LEVELS, vals) if v is not None}}
            for k, (lab, vals) in table.items()}


def read_arff(path):
    out, data_ = [], False
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("%"):
            continue
        if line.lower().startswith("@data"):
            data_ = True
            continue
        if data_:
            out.append([x.strip() for x in (line.split(",") if "," in line else line.split())])
    return out


def dem_record(row):
    assert len(row) == len(COLS), row
    r = dict(zip(COLS, row))
    for k in list(SF) + list(EM):
        table = SF if k in SF else EM
        val = table[k][1][LEVELS.index(r[k])]
        assert val is not None, f"rating {r[k]} for {k} has no published value (record {r['id']})"
    for k in ("kloc", "effort", "defects", "months"):
        r[k] = float(r[k])
    return r


settings = model.merged_settings(None)
settings["effort"] = {"A": 2.94, "B": 0.91}
settings["scale_factors"] = driver_settings(SF)
settings["multipliers"] = driver_settings(EM)
settings["monte_carlo"] = {"iterations": 300, "seed": 1234, "correlation": 0.3}
base_attrs = model.default_attributes(settings)


def num(x):
    return int(x) if float(x).is_integer() else x


def component(name, r, source, extra, description):
    a = dict(base_attrs)
    a.update(language="Other", maturity="Delivered", size_basis="sloc", description=description,
             new_sloc={"low": num(r["kloc"] * 1000), "likely": num(r["kloc"] * 1000), "high": num(r["kloc"] * 1000)})
    for k in SF:
        a[f"sf_{k}"] = LABEL[r[k]]
    for k in EM:
        a[f"mult_{k}"] = LABEL[r[k]]
    a.update({"actual_effort_pm": num(r["effort"]), "actual_schedule_months": num(r["months"]),
              "actual_defects": num(r["defects"]), "source_dataset": source, "source_record": int(r["id"])})
    a.update(extra)
    return {"id": model.new_id(), "type": "component", "name": name, "attributes": a}


def group(name, children, expanded=False):
    return {"id": model.new_id(), "type": "group", "name": name, "expanded": expanded, "children": children}


# ---- COCOMO81 (63 projects), grouped by size
coc_raw = read_arff(data / "coc81-dem.arff")
assert len(coc_raw) == 63
# Record 40 is malformed in the source (23 ratings + 3 numbers: one of kloc/effort/defects is
# missing and it cannot be determined which), so it is excluded rather than guessed.
EXCLUDED = {"40"}
coc = [dem_record(r) for r in coc_raw if r[0] not in EXCLUDED]
assert len(coc) == 62
bands = [("Small (< 10 KLOC)", lambda k: k < 10), ("Medium (10-100 KLOC)", lambda k: 10 <= k < 100),
         ("Large (>= 100 KLOC)", lambda k: k >= 100)]
coc_groups = []
for label, test in bands:
    kids = [component(f"COC81 #{r['id']} ({num(r['kloc'])} KLOC)", r, "COCOMO81 (PROMISE coc81-dem)", {},
                      f"Boehm COCOMO81 project {r['id']}. Actual effort {num(r['effort'])} PM, "
                      f"schedule {num(r['months'])} months.")
            for r in coc if test(r["kloc"])]
    coc_groups.append(group(f"{label} - {len(kids)} projects", kids))

# ---- NASA93 (93 projects), grouped by application category; metadata joined by row position
dem = [dem_record(r) for r in read_arff(data / "nasa93-dem.arff")]
meta = read_arff(data / "nasa93.arff")
assert len(dem) == len(meta) == 93
by_cat = OrderedDict()
for r, m in zip(dem, meta):
    # nasa93.arff: recordnumber, projectname, cat2, forg, center, year, mode, 15 EMs, kloc, effort
    assert float(m[-2]) == r["kloc"] and float(m[-1]) == r["effort"], (r["id"], m[0])
    proj, cat, center, year, mode = m[1], m[2], m[4], int(float(m[5])), m[6]
    extra = {"nasa_project": proj, "nasa_category": cat, "nasa_center": int(center), "nasa_year": year,
             "cocomo81_mode": mode}
    c = component(f"NASA93 #{r['id']} {proj} {year} ({num(r['kloc'])} KLOC)", r, "NASA93 (PROMISE nasa93-dem)",
                  extra, f"NASA project '{proj}', category {cat}, centre {center}, {year}, {mode} mode. "
                         f"Actual effort {num(r['effort'])} PM, schedule {num(r['months'])} months.")
    by_cat.setdefault(cat, []).append(c)
nasa_groups = [group(f"{cat} - {len(kids)} projects", kids)
               for cat, kids in sorted(by_cat.items(), key=lambda kv: (-len(kv[1]), kv[0].lower()))]

DESCRIPTION = """Validation baseline: 155 completed projects with recorded size, COCOMO II driver ratings
and ACTUAL effort, schedule and defects. Each component's estimate can be compared with its
actual_effort_pm attribute (run: python3 -m holchin.validate examples/model_validation_baseline.yaml).

Data (CC BY 4.0, Tim Menzies, tera-PROMISE repository):
  - COCOMO81: 62 of the 63 projects from Boehm, Software Engineering Economics (1981)
    (record 40 excluded: malformed row in coc81-dem.arff, one numeric field missing),
    https://doi.org/10.5281/zenodo.268424 (coc81-dem.arff)
  - NASA93: 93 NASA projects 1971-1987, collected by Jairus Hihn (JPL),
    https://doi.org/10.5281/zenodo.268419 (nasa93-dem.arff + nasa93.arff metadata)
Ratings are the PROMISE COCOMO II re-ratings; PREC/FLEX/RESL/TEAM and RUSE/DOCU/PCON/SITE
are constant in the source data. Driver values: COCOMO II.2000 tunings as published in
Menzies et al., Negative Results for Software Effort Estimation, arXiv:1609.05563 (Fig. 5).

Model settings here: A=2.94, B=0.91 + 0.01*sum(scale factors), sizes are equivalent KSLOC
(no reuse adjustment), maturity 'Delivered' (actual size, so no Holchin growth), language
factor 1.0. Effort is person-months of 152 hours. Schedule uses this tool's C/D defaults."""

project = {
    "project": {"name": "Model validation baseline", "description": DESCRIPTION, "version": 1},
    "settings": settings,
    "tree": [group("COCOMO81 (Boehm 1981) - 62 projects", coc_groups, True),
             group("NASA93 (1971-1987) - 93 projects", nasa_groups, True)],
}
out = root / "examples" / "model_validation_baseline.yaml"
out.write_text(server.to_yaml(project), encoding="utf-8")
print("wrote", out, sum(1 for _ in coc), "+", len(dem), "projects")
