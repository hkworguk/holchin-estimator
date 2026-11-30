"""Compare model estimates with recorded actuals.

    python3 -m holchin.validate examples/model_validation_baseline.yaml [--csv out.csv] [--depth N]

Any component with a numeric ``actual_effort_pm`` attribute is used (and
``actual_schedule_months`` for schedule, if present). The comparison uses the
most-likely point estimate, so it measures the model rather than sampling noise.

Reported accuracy measures (standard in the estimation literature):
  MMRE      mean of |predicted - actual| / actual             (lower is better)
  MdMRE     median of the same                                (lower is better; robust)
  PRED(25)  share of projects within 25% of actual            (higher is better)
  Bias      geometric mean of predicted / actual              (1.00 = unbiased; >1 over-estimates)

It also fits a local calibration (effort = A * KESLOC^B * multipliers) by least
squares in log space, and reports leave-one-out accuracy for it, so the gain is
not just the in-sample fit flattering itself.
"""

from __future__ import annotations

import argparse
import csv
import math
import statistics
import sys
from pathlib import Path

from . import model, server


def _num(v):
    try:
        f = float(v)
        return f if math.isfinite(f) and f > 0 else None
    except (TypeError, ValueError):
        return None


def collect(project: dict):
    """Rows of (path, name, predicted, actual, ...) for components with actuals."""
    s = model.merged_settings(project.get("settings"))
    rows = []

    def walk(nodes, path):
        for n in nodes:
            if n["type"] == "group":
                walk(n.get("children", []), path + [n["name"]])
                continue
            a = n.get("attributes") or {}
            actual = _num(a.get("actual_effort_pm"))
            if actual is None:
                continue
            m = model.ComponentModel(a, s)
            p = m.point("likely")
            ksloc = p["esloc"] / 1000.0
            rows.append({
                "path": path, "name": n["name"], "actual": actual, "predicted": p["effort_pm"],
                "ksloc": ksloc, "em": m.em, "sf_exp": m.B - _num_default(s["effort"].get("B"), 1.1),
                "actual_sched": _num(a.get("actual_schedule_months")), "predicted_sched": p["schedule_months"],
                "standards": [x["short"] for x in m.standards], "standards_factor": m.tri["standards_factor"][1],
            })

    walk(project.get("tree", []), [])
    return rows, s


def _num_default(v, d):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def accuracy(pairs):
    """pairs: list of (predicted, actual)."""
    pairs = [(p, a) for p, a in pairs if p and p > 0 and a and a > 0]
    if not pairs:
        return None
    mre = [abs(p - a) / a for p, a in pairs]
    logr = [math.log(p / a) for p, a in pairs]
    return {
        "n": len(pairs),
        "mmre": statistics.fmean(mre),
        "mdmre": statistics.median(mre),
        "pred25": sum(m <= 0.25 for m in mre) / len(mre),
        "pred30": sum(m <= 0.30 for m in mre) / len(mre),
        "bias": math.exp(statistics.fmean(logr)),
    }


def standards_breakdown(rows):
    """Accuracy per standard+level, and a suggested level multiplier from the actuals.

    For each level: bias correction c = geometric mean(actual / predicted). The suggested multiplier
    is the current one x c / c_none, where c_none is the correction for projects with no standard
    (so the level multiplier only absorbs what's specific to that level). Single-standard projects only."""
    if not any(r.get("standards") for r in rows):
        return {}

    def corr(rs):
        rs = [r for r in rs if r["predicted"] > 0]
        return math.exp(statistics.fmean(math.log(r["actual"] / r["predicted"]) for r in rs)) if rs else None
    c_none = corr([r for r in rows if not r.get("standards")]) or 1.0
    out = {}
    labels = sorted({r["standards"][0] for r in rows if len(r.get("standards") or []) == 1})
    for label in labels:
        rs = [r for r in rows if r.get("standards") == [label]]
        c = corr(rs)
        current = statistics.fmean(r["standards_factor"] for r in rs)
        out[label] = {"accuracy": accuracy([(r["predicted"], r["actual"]) for r in rs]), "n": len(rs),
                      "current": current, "suggested": current * c / c_none if c else None}
    multi = [r for r in rows if len(r.get("standards") or []) > 1]
    if multi:
        out["(several standards)"] = {"accuracy": accuracy([(r["predicted"], r["actual"]) for r in multi]),
                                      "n": len(multi), "current": None, "suggested": None}
    return out


def fit_ab(rows):
    """Least-squares fit of log(actual/EM) - sf_exp*log(K) = log A + B*log(K). Returns (A, B)."""
    xs, ys = [], []
    for r in rows:
        if r["ksloc"] > 0:
            x = math.log(r["ksloc"])
            xs.append(x)
            ys.append(math.log(r["actual"] / r["em"]) - r["sf_exp"] * x)
    if len(xs) < 3:
        return None
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    return math.exp(my - b * mx), b


def predict_ab(r, ab):
    a, b = ab
    return a * r["ksloc"] ** (b + r["sf_exp"]) * r["em"] if r["ksloc"] > 0 else 0.0


def loo(rows):
    """Leave-one-out predictions with a locally fitted A, B."""
    out = []
    for i, r in enumerate(rows):
        ab = fit_ab(rows[:i] + rows[i + 1:])
        out.append((predict_ab(r, ab) if ab else None, r["actual"]))
    return out


def fmt(acc):
    if not acc:
        return "      -"
    return (f"{acc['n']:>4}  {acc['mmre'] * 100:6.0f}%  {acc['mdmre'] * 100:6.0f}%  "
            f"{acc['pred25'] * 100:6.0f}%  {acc['bias']:6.2f}")


def report(project: dict, depth: int = 2, out=sys.stdout):
    rows, s = collect(project)
    if not rows:
        print("No components with a numeric 'actual_effort_pm' attribute were found.", file=out)
        return None
    w = out.write
    A, B = s["effort"].get("A"), s["effort"].get("B")
    w(f"Model validation: {project.get('project', {}).get('name', '')}\n")
    w(f"Settings: A={A}, B={B}"
      f"{' + 0.01*sum(scale factors)' if s.get('scale_factors') else ''}; {len(rows)} projects with actuals\n\n")

    header = f"{'':44}{'n':>4}  {'MMRE':>7}  {'MdMRE':>7}  {'PRED25':>7}  {'Bias':>6}\n"
    w("EFFORT - model as configured\n" + header)
    w(f"{'All projects':44}{fmt(accuracy([(r['predicted'], r['actual']) for r in rows]))}\n")
    groups = {}
    for r in rows:
        for d in range(1, min(depth, len(r["path"])) + 1):
            groups.setdefault(tuple(r["path"][:d]), []).append(r)
    for key in sorted(groups, key=lambda k: (k[:1], len(k), k)):
        name = ("  " * (len(key) - 1) + key[-1])[:42]
        w(f"  {name:42}{fmt(accuracy([(r['predicted'], r['actual']) for r in groups[key]]))}\n")

    ab = fit_ab(rows)
    if ab:
        w(f"\nLOCAL CALIBRATION (least squares on all {len(rows)} projects): A = {ab[0]:.3f}, B = {ab[1]:.3f}\n"
          + header)
        w(f"{'In-sample (optimistic)':44}{fmt(accuracy([(predict_ab(r, ab), r['actual']) for r in rows]))}\n")
        w(f"{'Leave-one-out (honest)':44}{fmt(accuracy(loo(rows)))}\n")
        for top in sorted({r["path"][0] for r in rows if r["path"]}):
            sub = [r for r in rows if r["path"] and r["path"][0] == top]
            sab = fit_ab(sub)
            if sab and len(sub) >= 10:
                w(f"  {('Calibrated on ' + top.split(' - ')[0])[:42]:42}{fmt(accuracy(loo(sub)))}   "
                  f"(A = {sab[0]:.3f}, B = {sab[1]:.3f}; leave-one-out)\n")

    by_level = standards_breakdown(rows)
    if by_level:
        w.write("\nBY STANDARD AND LEVEL (calibrate level multipliers in settings.standards)\n"
                f"{'':44}{'n':>4}  {'MMRE':>7}  {'MdMRE':>7}  {'PRED25':>7}  {'Bias':>6}   current -> suggested\n")
        for label, info in by_level.items():
            sugg = f"   ×{info['current']:.2f} -> ×{info['suggested']:.2f}" if info.get("suggested") else ""
            w.write(f"  {label[:42]:42}{fmt(info['accuracy'])}{sugg}\n")
        w.write("  Suggested = current multiplier x (this level's bias correction / no-standard bias correction).\n"
                "  Treat suggestions from fewer than ~5 projects as indicative only.\n")

    sched = [(r["predicted_sched"], r["actual_sched"]) for r in rows if r["actual_sched"]]
    if sched:
        sc = s.get("schedule", {})
        w(f"\nSCHEDULE (C={sc.get('C')}, D={sc.get('D')}, from predicted effort)\n" + header)
        w(f"{'All projects with actual schedule':44}{fmt(accuracy(sched))}\n")

    w("\nMMRE/MdMRE: lower is better. PRED(25): share within 25% of actual. "
      "Bias: >1 over-estimates, <1 under-estimates.\n")
    return {"rows": rows, "calibration": ab}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="holchin.validate", description=__doc__.split("\n\n")[0])
    ap.add_argument("file", help="project YAML containing components with actual_effort_pm")
    ap.add_argument("--csv", help="write per-project predicted vs actual to this CSV file")
    ap.add_argument("--depth", type=int, default=2, help="group levels to break results down by (default 2)")
    a = ap.parse_args(argv)
    project = server.from_yaml(Path(a.file).read_text(encoding="utf-8"))
    res = report(project, a.depth)
    if res and a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8") as f:
            wr = csv.writer(f)
            wr.writerow(["group", "component", "ksloc", "predicted_pm", "actual_pm", "ratio", "mre",
                         "predicted_months", "actual_months"])
            for r in res["rows"]:
                wr.writerow([" / ".join(r["path"]), r["name"], round(r["ksloc"], 3), round(r["predicted"], 2),
                             r["actual"], round(r["predicted"] / r["actual"], 3),
                             round(abs(r["predicted"] - r["actual"]) / r["actual"], 3),
                             round(r["predicted_sched"], 2), r["actual_sched"] or ""])
        print(f"\nPer-project results written to {a.csv}")


if __name__ == "__main__":
    main()
