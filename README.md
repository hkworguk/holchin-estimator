# Holchin Estimator

A software estimation tool with an interactive web UI. It is written in Python (3.9+),
with a small set of well-supported third-party packages listed in `requirements.txt`
(PyYAML, Jinja2, markdown-it-py, FastAPI, uvicorn, NumPy). The UI is plain HTML/CSS/JS with hand-drawn SVG charts and no CDN
downloads, so it works offline.

```bash
source ./activate.sh     # creates .venv and installs requirements.txt
./run.sh                 # launches with examples/sample.yaml; sets up .venv / installs packages if missing
./run.sh my_project.yaml --port 9000 --no-browser
```

On Windows, use the PowerShell equivalents (they need Python 3.9+ from python.org, found via the
`py` launcher; set `$env:PYTHON` to use another interpreter):

```powershell
. .\activate.ps1         # creates .venv and installs requirements.txt (dot-source to stay active)
.\run.ps1                # launches with examples\sample.yaml
.\run.ps1 my_project.yaml --port 9000 --no-browser
```

If PowerShell refuses to run scripts, allow local ones once with
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, or run
`powershell -ExecutionPolicy Bypass -File .\run.ps1`.

If your Python has no `venv` pip (Debian/Ubuntu without `python3-venv`), `activate.sh` installs
the requirements into `.venv` with the system pip instead (`pip --python`, pip 22.3 or later).

Or, without the scripts (install `requirements.txt` first):

```bash
python3 -m holchin examples/sample.yaml          # opens http://127.0.0.1:8765/
python3 -m holchin my_project.yaml --port 9000   # a new file is created on first Save
python3 -m holchin --no-browser
```

The server is a [FastAPI](https://fastapi.tiangolo.com) app run by uvicorn, on 127.0.0.1 by
default.

## Using it

**Help.** Click **Help** in the toolbar (or press F1) for the full user guide: how to fill in
the forms, how to choose three-point ranges, and how to read every chart. Hover any **i** icon
in the app for a short explanation, or click a **?** to jump to the matching guide section.

All help text lives in one file, [holchin/help_content.yaml](holchin/help_content.yaml): every
tooltip, every help line under a field, every driver description, and the whole user guide.
Nothing is hard-coded in the app or in `help.html`, which only render what the server supplies.
Each text is a [Jinja2](https://jinja.palletsprojects.com) template rendered against the model
when the help is served, for example `{{ default.hours_per_pm }}`, `{{ growth('SRR', 'new') }}`,
`{{ example.esloc }}`, `{{ validation.bias }}`, or a `{% for m in setting.maturity %}` loop
for a table. Defaults, growth ranges, the worked example and the validation statistics therefore
always match what the tool calculates, and tooltips reflect the open project's own settings.
Inserted values are HTML-escaped in guide text, and a misspelt name shows as `[[missing: …]]`
(the tests fail on it). A guide section can be written in Markdown by adding
`format: markdown`. The template context is documented at the top of
[holchin/helpcontent.py](holchin/helpcontent.py). The file is re-read when it changes, so you
can edit the help and just reload the page.

**Tree (left).** Groups can be nested to any depth. Components are the leaves, and only
components hold estimates. Each group shows the roll-up of everything beneath it.

| Action | How |
|---|---|
| Expand / collapse | chevron, double-click a group, ←/→ keys, ⊞ / ⊟ for everything |
| Move | drag onto a group (into it) or onto the top/bottom edge of a row (before/after it); the **Parent** dropdown on the detail page; right-click → *Move to…* |
| Move several | Ctrl/⌘-click or Shift-click to multi-select, then drag or right-click |
| Rename | F2, or double-click the name |
| Other | right-click: duplicate, put in a new group, delete; Ctrl+Z / Ctrl+Shift+Z for undo/redo |

Each row's badge shows effort P50 and a bar for its share of the total project effort.

**Component editor.** The form is generated from the parameter registry. It has these sections:

- *General*: language, programme maturity (selects the Holchin growth range), sizing basis
- *Existing baseline*: existing SLOC, requirements and use cases
- *Modification of existing*: % design / code / integration modified, % requirements / use cases modified (three-point)
- *New development*: new SLOC, requirements and use cases (three-point low / most likely / high). The **spread** button fills low and high as −20% / +50% of the most likely value.
- *Effort adjustment*: language factor, cost drivers (complexity, reliability, ...) and a free extra factor
- *Custom attributes*: any extra key/value fields you want saved with the component

**Charts.** KPI tiles; group contribution (P50 with P10–P90 whiskers, click to drill down);
three-point strip (low / likely / PERT / high against the Monte Carlo P5–P95 and P10–P90 bands);
histogram; S-curve with a hover crosshair; size composition (new / adapted / growth);
a size cross-check by basis; effort multipliers; and a full table of estimates.
You can switch the distribution charts between Effort, Cost, Schedule and Size.

**Files.** *Save* writes back to the file the server was started with (or the last
*Save as* path). *Open…* takes either a path on the server machine or a file uploaded
through the browser. *Download* gives you a YAML copy.

## The model

For each component, for every Monte Carlo run and for the low / likely / PERT / high points:

1. **Size (ESLOC)**, from the selected *sizing basis*:
   - `sloc`: `new SLOC + existing SLOC × AAF`, where `AAF = 0.4·DM + 0.3·CM + 0.3·IM` (the weights are configurable)
   - `requirements`: `(new reqs + existing reqs × %modified) × SLOC/requirement`
   - `use_cases`: `(new UCs + existing UCs × %modified) × SLOC/use case`
   - `max` / `average`: of whichever bases have data
2. **Holchin growth**: new and adapted ESLOC are each grown by a three-point % range that depends on programme maturity (Concept → SRR → SDR → PDR → CDR → TRR → Delivered).
3. **Effort** `PM = A × KESLOC^(B + 0.01·ΣSF) × language factor × Π multipliers`. The optional scale factors (SF, COCOMO II style) are set in `settings.scale_factors`. There are none by default, which makes the exponent simply B.
4. **Schedule** `months = C × PM^D`. **Cost** `= PM × hours/PM × rate`.

Groups add their components run by run. A **correlation** setting (a Gaussian-copula
common factor) controls how much components move together. Use 0 for independent and 1
for fully correlated. Growth is always at least 0.5 correlated because it is a
programme-wide risk. Group percentiles are true percentiles of the total, not sums of
percentiles. Results are reproducible because the random seed is fixed.

> **Calibrate before relying on the numbers.** The Holchin growth ranges, the A/B/C/D
> coefficients (COCOMO II nominal values), the language factors and the multipliers are
> reasonable starting points, not organisational data. Edit them in **Settings**. They
> are saved in the project YAML so each estimate keeps its own calibration.

## Safety & certification standards

Each component can list any number of standards, each with a level, in the **Safety &
certification** section of its form, e.g. DO-178C Level B. **DO-178C** (DAL A–E),
**ECSS-Q-ST-80C** (categories A–D), **IEC 61508** (SIL 1–4) and **ISO 26262** (QM, ASIL A–D)
are built in, as data under `settings.standards`. To add another standard, such as DO-254 or
DEF STAN 00-055, add an entry in the project YAML. No code change is needed.

- **Effort:** each level applies a three-point effort multiplier, which is sampled, so higher
  levels also widen the range. DO-178C defaults are indicative (AFuzion's published relative
  costs, read cumulatively: D ×1.15, C ×1.55, B ×1.70, A ×1.80). The other standards are
  **uncalibrated placeholders** mapped by analogous severity.
- **No double counting:** a standard replaces the generic *Required reliability* driver.
  Several standards on one component combine as `largest × Π(1 + overlap × (other − 1))`;
  `standards_overlap` defaults to 0.25.
- **Supplements:** DO-178C's DO-331, DO-332 and DO-333 are check-boxes, each with its own
  uplift.
- **Certification overheads:** right-click a group → **Add certification items** creates
  direct-effort items (plans, SOI audits, SAS/SCI, tool qualification…) from the standard's
  template. They use the new **Direct effort (PM)** sizing basis.
- **Calibration:** `python3 -m holchin.validate` reports accuracy per standard and level, and a
  suggested multiplier for each level, from components that record `actual_effort_pm`.

**Where the effort goes (activities).** Effort is split across lifecycle activities
(`settings.activities`, edited in Settings → Activities): requirements, design, code, integration
& test, verification, CM & QA, management, and certification. A standard's extra effort is
spread across them by each activity's *uplift weight*, so it lands mostly in verification and
assurance. The total still equals the level's multiplier. A level can instead give explicit
per-activity uplifts (`levels.<L>.activities`), whose share-weighted sum then defines its
multiplier. The **Effort by activity** chart compares each activity with and without standards,
for components and groups.

- **Verification floor:** each level sets verification hours per requirement. For components
  with a standard, verification is at least (new + modified existing requirements) × hours ÷
  hours per PM.
- **Schedule factor per level:** a group uses its most stringent child's factor.
- **Certification credit for existing code:** *Certification evidence for existing code*
  sets minimum DM / CM / IM when a standard applies (`settings.certification_credit`).

All stage 2 defaults (shares, weights, hours, schedule factors, credit minimums) are
placeholders to calibrate from your own data.

## Validating against actuals

[examples/model_validation_baseline.yaml](examples/model_validation_baseline.yaml) contains
**155 completed projects with recorded actual effort, schedule and defects**:

| Dataset | Projects | Source |
|---|---|---|
| COCOMO81 | 62 of 63 | Boehm, *Software Engineering Economics* (1981), via PROMISE [doi:10.5281/zenodo.268424](https://doi.org/10.5281/zenodo.268424) |
| NASA93 | 93 | NASA projects 1971–1987, collected by J. Hihn (JPL), via PROMISE [doi:10.5281/zenodo.268419](https://doi.org/10.5281/zenodo.268419) |

The data is CC BY 4.0 (Tim Menzies, tera-PROMISE). Each project is a component that
holds its size, its COCOMO II driver ratings, and its actuals as custom attributes
(`actual_effort_pm`, `actual_schedule_months`, `actual_defects`). The driver values
are the COCOMO II.2000 tunings as published in Menzies et al.,
[*Negative Results for Software Effort Estimation*](https://arxiv.org/abs/1609.05563)
(Fig. 5). I checked the tool's output against that paper's formula on every project.
COCOMO81 record 40 is left out because its row in the source file is malformed: one
numeric field is missing and there is no way to tell which.

```bash
python3 -m holchin.validate examples/model_validation_baseline.yaml            # accuracy report
python3 -m holchin.validate examples/model_validation_baseline.yaml --csv out.csv
```

The report gives MMRE, MdMRE, PRED(25) and bias overall and per group. It then fits a
local calibration for A and B and reports leave-one-out accuracy, so the gain from
calibrating isn't overstated. In the UI, any component or group with actuals gets an
**Actual effort** tile beside the estimate.

The command works on **any** project file. Add `actual_effort_pm` (and optionally
`actual_schedule_months`) as custom attributes on your own completed components to
validate against your organisation's history. That's the data that matters most.

To rebuild the baseline from the source files, see
[tools/build_validation_baseline.py](tools/build_validation_baseline.py).

What this does **not** validate: Holchin growth (these are delivered sizes, so maturity
is *Delivered*), the requirements and use-case sizing bases, language factors, or the
reuse adjustment. No public per-project data exists for those that I could verify.

## YAML format

```yaml
project: {name: Mission System Upgrade, description: ..., version: 1}
settings: {}            # overrides of the defaults (Settings dialog writes the full set)
tree:
  - id: 2f24b8f426
    type: group
    name: Ground Segment
    expanded: true
    children:
      - id: e71f7538fb
        type: component
        name: Planner core
        attributes:
          language: Java
          maturity: SRR
          size_basis: sloc
          existing_sloc: 85000
          percent_code_modified: {low: 15, likely: 25, high: 45}
          new_sloc: {low: 12000, likely: 18000, high: 30000}
          mult_complexity: High
          safety_level: DAL-B     # custom attributes round-trip untouched
```

Missing ids and attributes are filled in on load, so hand-written files only need the
fields you care about.

## Adding parameters

- **New effort driver (no code change):** *Settings → Effort drivers → Add*, or add an
  entry under `settings.multipliers` in the YAML. It appears on every component and
  multiplies effort. Its tooltip text comes from `drivers.<key>` in `help_content.yaml`,
  or from a `description` on the driver in the project YAML. The rating factors are added
  to the tooltip automatically.
- **New captured field:** append a dict to `BASE_PARAMETERS` in
  [holchin/model.py](holchin/model.py), with `key`, `label`, `type`, `section` and
  `default`. The types are `text`, `textarea`, `number`, `int`, `percent`, `select`,
  `tri` and `tri_percent`. Then add its text under `parameters.<key>` in
  [holchin/help_content.yaml](holchin/help_content.yaml): `help` is the short line under
  the field, and `tip` is the **i** tooltip. The UI form, the YAML and the user guide's
  field reference all pick it up automatically.
- **Use it in the maths:** read `self.a["your_key"]` in `ComponentModel` and fold it
  into `evaluate()`. Three-point inputs go in `TRI_KEYS` so that they are sampled.

## Layout and tests

```
holchin/model.py     parameter registry, defaults, estimation and Monte Carlo (vectorised with NumPy)
holchin/yamlio.py    YAML load/dump (thin wrapper over PyYAML: safe loader, house output style)
holchin/server.py    FastAPI app (JSON API under /api, static UI) run by uvicorn
holchin/validate.py  estimate-vs-actual accuracy report and local calibration
holchin/help_content.yaml  ALL help text: tooltips, field help, driver descriptions, user guide
holchin/helpcontent.py     loads it and renders its Jinja2 templates against the model (Markdown via markdown-it-py)
holchin/static/      single-page UI (index.html, app.js, app.css) and guide renderer (help.html)
examples/sample.yaml worked example
examples/model_validation_baseline.yaml   155 historical projects with actuals
tools/build_validation_baseline.py        rebuilds the baseline from the PROMISE files
```

Development tools (pytest, ruff, vulture) are in `requirements-dev.txt`:

```bash
.venv/bin/python -m pip install -r requirements-dev.txt   # or: python3 -m pip --python .venv/bin/python install -r requirements-dev.txt
.venv/bin/python -m pytest                       # YAML, model, standards, help, validation and HTTP API tests
.venv/bin/python -m pytest -k standards          # just the tests whose names match
.venv/bin/ruff check holchin tests tools         # lint
# UI self-test: start with examples/sample.yaml, then open http://127.0.0.1:8765/selftest.html
```
