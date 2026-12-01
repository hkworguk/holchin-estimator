/* Holchin Estimator — front end. Vanilla JS, no dependencies. */
'use strict';

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) =>
({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' } [c]));
const clone = (o) => JSON.parse(JSON.stringify(o));
const uid = () => Math.random().toString(16).slice(2, 12).padEnd(10, '0');
const ROOT = '__root__';

// No filter on the assumptions dashboard. status / category / impact hold the ticked values (empty = all).
function asmNoFilter() { return { text: '', status: [], category: [], impact: [], quick: '' }; }
const asmFiltered = (F) => !!(F.quick || F.text || F.status.length || F.category.length || F.impact.length);

const S = {
  project: null,
  file: null,
  schema: null,
  settings: null,
  defaults: {},
  results: {},
  iterations: 0,
  idx: new Map(),
  visible: [],
  sel: new Set(),
  primary: ROOT,
  dirty: false,
  saved: null, // snapshot of the project as last loaded/saved (null = never saved: always dirty)
  filter: '',
  metric: 'effort_pm',
  undo: [],
  redo: [],
  lastCoalesce: null,
  lastTime: 0,
  renaming: false,
  busy: false,
  view: 'node', // 'node' (the tree selection) or 'assumptions' (the dashboard)
  asmTab: 'register',
  asmSel: null,
  asmFilter: asmNoFilter(), // status / category / impact are lists: any of the ticked values
  asmSort: { key: 'id', dir: 1 }, // register column sort: dir 1 ascending, -1 descending
  mxClosed: new Set(), // groups collapsed in the matrix
  effortUnit: (() => { try { return localStorage.getItem('holchin-effort-unit') === 'h' ? 'h' : 'pm'; } catch (_) { return 'pm'; } })(),
  mxHideGroups: (() => { try { return !!localStorage.getItem('holchin-mx-hide-groups'); } catch (_) { return false; } })(),
};

// ======================================================================= API
async function api(path, body, { text = false, raw = false } = {}) {
  const opt = body === undefined ? {} : {
    method: 'POST',
    headers: { 'Content-Type': raw ? 'text/plain' : 'application/json' },
    body: raw ? body : JSON.stringify(body),
  };
  const res = await fetch(path, opt);
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).error || msg; } catch (_) { /* ignore */ }
    throw new Error(msg);
  }
  return text ? res.text() : res.json();
}

function toast(msg, err = false) {
  const t = $('#toast');
  t.textContent = msg;
  t.className = 'toast show' + (err ? ' err' : '');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.className = 'toast'), err ? 4500 : 2200);
}

// ======================================================================= formatting
const CUR = () => (S.settings && S.settings.currency) || '$';

function fmtN(x, d = 0) {
  if (x == null || !isFinite(x)) return '–';
  return Number(x).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
}

function fmtCompact(x, d = 1) {
  const a = Math.abs(x);
  if (a >= 1e9) return (x / 1e9).toFixed(2) + 'B';
  if (a >= 1e6) return (x / 1e6).toFixed(2) + 'M';
  if (a >= 1e4) return (x / 1e3).toFixed(0) + 'k';
  if (a >= 1e3) return (x / 1e3).toFixed(d) + 'k';
  return fmtN(x, a < 10 && x % 1 ? 1 : 0);
}
const METRICS = {
  effort_pm: { label: 'Effort', unit: 'PM', fmt: (x) => fmtN(x, x < 100 ? 1 : 0) + ' PM', tick: (x) => fmtCompact(
    x) },
  cost: { label: 'Cost', unit: '', fmt: (x) => CUR() + fmtCompact(x), tick: (x) => CUR() + fmtCompact(x) },
  schedule_months: { label: 'Schedule', unit: 'months', fmt: (x) => fmtN(x, 1) + ' mo', tick: (x) => fmtN(x, x < 10 ?
      1 : 0) },
  esloc: { label: 'Size', unit: 'ESLOC', fmt: (x) => fmtCompact(x) + ' ESLOC', tick: (x) => fmtCompact(x) },
  effort_hours: { label: 'Effort', unit: 'hours', fmt: (x) => fmtN(x) + ' h', tick: (x) => fmtCompact(x) },
};
// Effort charts show person-months or hours (the PM / Hours toggle on their cards; remembered per browser).
const effHours = () => S.effortUnit === 'h';
const effF = () => effHours() ? (+S.settings.hours_per_pm || 152) : 1; // PM -> display unit
const fmtEff = (v) => effHours() ? fmtN(v) + ' h' : fmtN(v, 1) + ' PM';  // v already in the display unit
const unitToggle = () => `<span class="seg" title="Show effort in person-months or hours">` +
  [['pm', 'PM'], ['h', 'Hours']].map(([k, l]) =>
    `<button data-eunit="${k}" class="${S.effortUnit === k ? 'on' : ''}">${l}</button>`).join('') + '</span>';
// The metric the three-point / distribution / S-curve charts draw. Effort in hours is the PM result scaled,
// built on first use (the server sends only hour statistics, not the histogram and CDF).
function chartMetric(r) {
  if (S.metric !== 'effort_pm' || !effHours()) return S.metric;
  const src = r.mc.effort_pm, f = effF();
  if (!r.mc.effort_hours?.cdf || r.mc.effort_hours.f !== f) r.mc.effort_hours = { f,
    stats: Object.fromEntries(Object.entries(src.stats).map(([k, v]) => [k, v * f])),
    hist: { edges: src.hist.edges.map((v) => v * f), counts: src.hist.counts },
    cdf: src.cdf.map(([v, p]) => [v * f, p]) };
  return 'effort_hours';
}

// ======================================================================= tree index
function rootNode() {
  return { id: ROOT, type: 'group', name: S.project.project?.name || 'Project', children: S.project.tree,
  expanded: true };
}

function buildIndex() {
  S.idx = new Map();
  const root = rootNode();
  S.idx.set(ROOT, { node: root, parent: null, depth: 0 });
  const walk = (list, parent, depth) => {
    for (const n of list) {
      S.idx.set(n.id, { node: n, parent, depth });
      if (n.type === 'group') { n.children = n.children || [];
        walk(n.children, n, depth + 1); }
    }
  };
  walk(root.children, root, 1);
  for (const id of [...S.sel])
    if (!S.idx.has(id)) S.sel.delete(id);
  if (!S.idx.has(S.primary)) S.primary = ROOT;
  if (!S.sel.size) S.sel.add(S.primary);
}
const getNode = (id) => S.idx.get(id)?.node;
const parentOf = (id) => S.idx.get(id)?.parent;

function isDescendantOrSelf(id, ancestorId) {
  let cur = id;
  while (cur) { if (cur === ancestorId) return true;
    cur = parentOf(cur)?.id; }
  return false;
}

function pathTo(id) {
  const out = [];
  let cur = getNode(id);
  while (cur) { out.unshift(cur);
    cur = parentOf(cur.id); }
  return out;
}

function allGroups() {
  const out = [];
  const walk = (n, d) => { if (n.type === 'group') { out.push({ node: n, depth: d });
      n.children.forEach((c) => walk(c, d + 1)); } };
  walk(rootNode(), 0);
  return out;
}

function forEachComponent(fn) {
  const walk = (list) => list.forEach((n) => (n.type === 'group' ? walk(n.children) : fn(n)));
  walk(S.project.tree);
}

function normalizeIds(ids) {
  // drop root and anything whose ancestor is also selected
  return ids.filter((id) => id !== ROOT && S.idx.has(id) &&
    !ids.some((o) => o !== id && isDescendantOrSelf(id, o)));
}

// ======================================================================= state mutation & undo
function mutate(fn, { coalesce = null, tree = true, main = false } = {}) {
  const now = Date.now();
  if (!(coalesce && S.lastCoalesce === coalesce && now - S.lastTime < 1500)) {
    S.undo.push(JSON.stringify(S.project));
    if (S.undo.length > 200) S.undo.shift();
    S.redo = [];
  }
  S.lastCoalesce = coalesce;
  S.lastTime = now;
  fn();
  refreshDirty();
  buildIndex();
  if (tree) renderTree();
  if (main) renderMain();
  scheduleEstimate();
  renderStatus();
}

function undo() {
  if (!S.undo.length) return toast('Nothing to undo');
  S.redo.push(JSON.stringify(S.project));
  S.project = JSON.parse(S.undo.pop());
  S.lastCoalesce = null;
  afterChangeAll();
}

function redo() {
  if (!S.redo.length) return toast('Nothing to redo');
  S.undo.push(JSON.stringify(S.project));
  S.project = JSON.parse(S.redo.pop());
  S.lastCoalesce = null;
  afterChangeAll();
}
async function afterChangeAll() {
  refreshDirty();
  buildIndex();
  await loadSchema();
  renderAll();
  scheduleEstimate(0);
}

// ======================================================================= schema & estimate
async function loadSchema() {
  const r = await api('/api/schema', { settings: S.project.settings || {} });
  S.schema = r.parameters;
  S.settings = r.settings;
  S.defaults = r.defaults;
  S.help = r.help || {};
}
let estTimer = null,
  estCtl = null,
  estSeq = 0;

function scheduleEstimate(delay = 220) {
  clearTimeout(estTimer);
  estTimer = setTimeout(runEstimate, delay);
}
async function runEstimate() {
  if (estCtl) estCtl.abort();
  estCtl = new AbortController();
  const seq = ++estSeq;
  S.busy = true;
  renderStatus();
  try {
    const res = await fetch('/api/estimate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(S.project),
      signal: estCtl.signal,
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error);
    if (seq !== estSeq) return;
    S.results = data.results;
    S.iterations = data.iterations;
    S.busy = false;
    if (!S.renaming) renderTree();
    renderResults();
    renderStatus();
  } catch (e) {
    if (e.name === 'AbortError') return;
    S.busy = false;
    renderStatus();
    toast('Estimate failed: ' + e.message, true);
  }
}

// ======================================================================= dirty tracking
// Compare with the last-saved snapshot rather than just flagging edits, so undoing back to the
// saved state makes the project clean again. Expand/collapse state is ignored: it's view state.
const saveKey = (project) => JSON.stringify(project, (k, v) => (k === 'expanded' ? undefined : v));

function markSaved(snapshot = saveKey(S.project)) {
  S.saved = snapshot;
  refreshDirty();
}

function refreshDirty() {
  S.dirty = S.saved === null || saveKey(S.project) !== S.saved;
}

// ======================================================================= status bar
function renderStatus() {
  const f = S.file ? S.file.split(/[\\/]/).pop() : 'unsaved';
  $('#status').innerHTML =
    (S.busy ? '<span class="busy">● computing…</span>' : (S.iterations ?
      `<span>${fmtN(S.iterations)} Monte Carlo runs</span>` : '')) +
    `<span class="${S.dirty ? 'dirty' : ''}" title="${esc(S.file || 'Not saved to a file yet')}"><span class="dot"></span>${esc(f)}${S.dirty ? ' — unsaved changes' : ''}</span>`;
  const save = $('[data-act=save]');
  if (save) {
    save.disabled = !S.dirty;
    save.title = S.dirty ? `Save to ${S.file || 'a file'} (Ctrl+S)` : 'No changes to save';
  }
  $('[data-act=undo]').disabled = !S.undo.length;
  $('[data-act=redo]').disabled = !S.redo.length;
  document.title = (S.dirty ? '• ' : '') + (S.project.project?.name || 'Project') + ' — Holchin Estimator';
}

// ======================================================================= tree
const ICONS = {
  chevron: '<svg width="10" height="10" viewBox="0 0 10 10"><path d="M3 1.5 L7 5 L3 8.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  group: '<svg width="16" height="16" viewBox="0 0 16 16"><path d="M1.5 4.5a1 1 0 0 1 1-1h3.6l1.4 1.6h6a1 1 0 0 1 1 1v6.4a1 1 0 0 1-1 1h-11a1 1 0 0 1-1-1z" fill="none" stroke="var(--text-secondary)" stroke-width="1.3"/></svg>',
  component: '<svg width="16" height="16" viewBox="0 0 16 16"><path d="M8 1.8 13.6 5v6L8 14.2 2.4 11V5z M2.4 5 8 8.2 13.6 5 M8 8.2v6" fill="none" stroke="var(--series-1)" stroke-width="1.3" stroke-linejoin="round"/></svg>',
  note: '<svg width="11" height="11" viewBox="0 0 12 12" aria-hidden="true"><path d="M2.5 1.5h7v9h-7z M4 4h4 M4 6h4 M4 8h2.5" fill="none" stroke="currentColor" stroke-width="1.1" stroke-linejoin="round"/></svg>',
  root: '<svg width="16" height="16" viewBox="0 0 16 16"><path d="M8 2 14 5 8 8 2 5z M2 8l6 3 6-3 M2 11l6 3 6-3" fill="none" stroke="var(--text-primary)" stroke-width="1.3" stroke-linejoin="round"/></svg>',
};

function matchesFilter(n) {
  if (!S.filter) return true;
  if (n.name.toLowerCase().includes(S.filter)) return true;
  return n.type === 'group' && n.children.some(matchesFilter);
}

function highlight(name) {
  if (!S.filter) return esc(name);
  const i = name.toLowerCase().indexOf(S.filter);
  if (i < 0) return esc(name);
  return esc(name.slice(0, i)) + '<mark>' + esc(name.slice(i, i + S.filter.length)) + '</mark>' + esc(name.slice(i + S
    .filter.length));
}

function renderTree() {
  const rows = [];
  S.visible = [];
  const rootMean = S.results[ROOT]?.mc?.effort_pm?.stats?.mean || 0;
  const rowHtml = (n, depth) => {
    if (n.id !== ROOT && !matchesFilter(n)) return;
    const isGroup = n.type === 'group';
    const open = isGroup && (n.expanded !== false || !!S.filter);
    const r = S.results[n.id];
    const st = r?.mc?.effort_pm?.stats;
    const warn = r?.warnings?.length ? `<span class="warn-ico" title="${esc(r.warnings.join('\n'))}">!</span>` : '';
    const share = st && rootMean ? Math.max(2, Math.min(100, (st.mean / rootMean) * 100)) : 0;
    const badge = st ?
      `<span class="badge" title="Effort P50 ${esc(METRICS.effort_pm.fmt(st.p50))} · ${share.toFixed(0)}% of total (mean)">${warn}${fmtN(st.p50, st.p50 < 100 ? 1 : 0)} PM<span class="minibar"><span style="left:0;width:${share}%"></span></span></span>` :
      '';
    const pad = 4 + (depth) * 16;
    const cls = ['row', n.id === ROOT ? 'root' : n.type, S.sel.has(n.id) ? 'selected' : '', S.primary === n.id ?
      'primary-sel' : ''
    ].join(' ');
    rows.push(`<div class="${cls}" data-id="${esc(n.id)}" role="treeitem" aria-level="${depth + 1}" aria-selected="${S.sel.has(n.id)}"${isGroup ? ` aria-expanded="${open}"` : ''} ${n.id !== ROOT ? 'draggable="true"' : ''} style="padding-left:${pad}px;--indent:${pad + 22}px">
      ${isGroup && n.id !== ROOT ? `<span class="twisty ${open ? 'open' : ''}" data-twisty>${ICONS.chevron}</span>` : '<span class="twisty"></span>'}
      <span class="node-icon">${n.id === ROOT ? ICONS.root : ICONS[n.type]}</span>
      <span class="node-name" title="${esc(n.name)}">${highlight(n.name)}</span>${levelTags(n)}${asmTag(n)}${badge}</div>`);
    S.visible.push(n.id);
    if (open) n.children.forEach((c) => rowHtml(c, depth + 1));
  };
  rowHtml(rootNode(), 0);
  if (S.filter && S.visible.length === 1) rows.push('<div class="empty" style="padding:20px">No matches</div>');
  $('#tree').innerHTML = rows.join('');
}

// Small level tags (e.g. "B") on a component's tree row, one per standard; full names on hover.
function levelTags(n) {
  const list = n.type === 'component' && Array.isArray(n.attributes?.standards) ? n.attributes.standards : [];
  return list.map((e) => `<span class="lvl-tag" title="${esc(stdShort(e))}">${esc(e.level)}</span>`).join('');
}

function select(id, { additive = false, range = false, focusMain = true } = {}) {
  if (range && S.primary) {
    const a = S.visible.indexOf(S.primary),
      b = S.visible.indexOf(id);
    if (a >= 0 && b >= 0) {
      S.sel = new Set(S.visible.slice(Math.min(a, b), Math.max(a, b) + 1));
    }
  } else if (additive) {
    if (S.sel.has(id) && S.sel.size > 1) { S.sel.delete(id); if (S.primary === id) S.primary = [...S.sel][0];
      renderTree();
      renderMain(); return; }
    S.sel.add(id);
  } else {
    S.sel = new Set([id]);
  }
  S.primary = id;
  if (focusMain) S.view = 'node';
  try { history.replaceState(null, '', id === ROOT ? location.pathname : '#' + encodeURIComponent(id)); } catch (
  _) { /* ignore */ }
  renderTree();
  if (focusMain) renderMain();
  const row = $(`.row[data-id="${CSS.escape(id)}"]`);
  if (row) row.scrollIntoView({ block: 'nearest' });
}

function toggle(id, force) {
  const n = getNode(id);
  if (!n || n.type !== 'group' || id === ROOT) return;
  n.expanded = force ?? n.expanded === false;
  renderTree();
}

function setAllExpanded(v) {
  const walk = (list) => list.forEach((n) => { if (n.type === 'group') { n.expanded = v;
      walk(n.children); } });
  walk(S.project.tree);
  renderTree();
}

function startRename(id) {
  if (id === ROOT) { $('#projectName').focus();
    $('#projectName').select(); return; }
  const row = $(`.row[data-id="${CSS.escape(id)}"]`);
  if (!row) return;
  const n = getNode(id);
  const span = $('.node-name', row);
  S.renaming = true;
  span.innerHTML = `<input value="${esc(n.name)}" aria-label="Rename">`;
  const inp = $('input', span);
  inp.focus();
  inp.select();
  let done = false;
  const finish = (ok) => {
    if (done) return;
    done = true;
    S.renaming = false;
    const v = inp.value.trim();
    if (ok && v && v !== n.name) mutate(() => { n.name = v; }, { main: S.primary === id });
    else renderTree();
    $('#tree').focus();
  };
  inp.addEventListener('keydown', (e) => {
    e.stopPropagation();
    if (e.key === 'Enter') finish(true);
    if (e.key === 'Escape') finish(false);
  });
  inp.addEventListener('blur', () => finish(true));
  inp.addEventListener('mousedown', (e) => e.stopPropagation());
  inp.addEventListener('click', (e) => e.stopPropagation());
}

// -- structural operations
function newComponent(name) {
  return { id: uid(), type: 'component', name: name || 'New component', attributes: clone(S.defaults) };
}

function newGroup(name) { return { id: uid(), type: 'group', name: name || 'New group', expanded: true,
children: [] }; }

function insertionPoint() {
  const n = getNode(S.primary) || rootNode();
  if (n.type === 'group') return { list: n.children, index: n.children.length, parent: n };
  const p = parentOf(n.id);
  return { list: p.children, index: p.children.indexOf(n) + 1, parent: p };
}

function addNode(kind) {
  const node = kind === 'group' ? newGroup() : newComponent();
  if (kind === 'component') {
    // inherit language & maturity from a sibling component for convenience
    const { list } = insertionPoint();
    const sib = list.find((x) => x.type === 'component');
    if (sib)
      for (const k of ['language', 'maturity']) node.attributes[k] = sib.attributes[k];
  }
  mutate(() => {
    const { list, index, parent } = insertionPoint();
    parent.expanded = true;
    list.splice(index, 0, node);
  });
  select(node.id);
  setTimeout(() => startRename(node.id), 0);
}

// Create a group of direct-effort items from a standard's overhead template (plans, audits, ...).
function addCertificationItems(parent, stdKey) {
  const std = STD_REGISTRY()[stdKey];
  if (!std) return;
  const g = newGroup(`Certification (${std.name || stdKey})`);
  for (const o of std.overheads || []) {
    const c = newComponent(o.name);
    c.attributes.size_basis = 'effort';
    c.attributes.direct_effort_pm = { low: 0, likely: 0, high: 0, ...(o.effort || {}) };
    c.attributes.effort_activity = o.activity || S.settings.direct_effort_activity || c.attributes.effort_activity;
    c.attributes.description = `Certification overhead for ${std.name || stdKey}, from the standard's template. ` +
      'The template values are placeholders: adjust the range to your programme.';
    g.children.push(c);
  }
  mutate(() => { parent.children.push(g); parent.expanded = true; });
  select(g.id);
  toast(`Added ${g.children.length} certification items for ${std.name || stdKey}`);
}

function withNewIds(n) {
  const c = clone(n);
  const walk = (x) => { x.id = uid();
    (x.children || []).forEach(walk); };
  walk(c);
  return c;
}

function duplicate(ids) {
  ids = normalizeIds(ids);
  if (!ids.length) return;
  const created = [];
  mutate(() => {
    for (const id of ids) {
      const n = getNode(id),
        p = parentOf(id);
      const c = withNewIds(n);
      c.name = n.name + ' (copy)';
      p.children.splice(p.children.indexOf(n) + 1, 0, c);
      created.push(c.id);
    }
  });
  S.sel = new Set(created);
  S.primary = created[0];
  renderTree();
  renderMain();
}

function removeNodes(ids) {
  ids = normalizeIds(ids);
  if (!ids.length) return;
  const count = ids.reduce((a, id) => a + countComponents(getNode(id)), 0);
  const names = ids.map((id) => getNode(id).name);
  const msg = ids.length === 1 ? `Delete “${names[0]}”` : `Delete ${ids.length} items`;
  if ((count > 1 || ids.some((id) => getNode(id).type === 'group' && getNode(id).children.length)) &&
    !confirm(`${msg} including ${count} component(s)? You can undo this.`)) return;
  const fallback = parentOf(ids[0])?.id || ROOT;
  mutate(() => {
    for (const id of ids) {
      const p = parentOf(id),
        n = getNode(id);
      p.children.splice(p.children.indexOf(n), 1);
    }
  });
  S.sel = new Set([S.idx.has(fallback) ? fallback : ROOT]);
  S.primary = [...S.sel][0];
  renderTree();
  renderMain();
  toast(`${msg} — Ctrl+Z to undo`);
}

function countComponents(n) { return n.type === 'component' ? 1 : n.children.reduce((a, c) => a + countComponents(c),
  0); }

function canDrop(ids, targetId, pos) {
  if (!ids.length) return false;
  if (targetId === ROOT && pos !== 'inside') return false;
  const t = getNode(targetId);
  if (!t) return false;
  if (pos === 'inside' && t.type !== 'group') return false;
  return !ids.some((id) => isDescendantOrSelf(targetId, id));
}

function moveNodes(ids, targetId, pos) {
  ids = normalizeIds(ids);
  if (!canDrop(ids, targetId, pos)) return false;
  // keep visual order of the moved items
  ids.sort((a, b) => S.visible.indexOf(a) - S.visible.indexOf(b));
  const target = getNode(targetId);
  const dest = pos === 'inside' ? target : parentOf(targetId);
  mutate(() => {
    const nodes = ids.map(getNode);
    for (const id of ids) { const p = parentOf(id);
      p.children.splice(p.children.indexOf(getNode(id)), 1); }
    let index;
    if (pos === 'inside') { index = dest.children.length;
      dest.expanded = true; } else {
      index = dest.children.indexOf(target) + (pos === 'after' ? 1 : 0);
    }
    dest.children.splice(index, 0, ...nodes);
  }, { main: true });
  toast(
    `Moved ${ids.length > 1 ? ids.length + ' items' : '“' + getNode(ids[0]).name + '”'} to ${dest.id === ROOT ? 'project root' : '“' + dest.name + '”'}`
    );
  return true;
}

function wrapInGroup(ids) {
  ids = normalizeIds(ids);
  if (!ids.length) return;
  ids.sort((a, b) => S.visible.indexOf(a) - S.visible.indexOf(b));
  const g = newGroup();
  mutate(() => {
    const first = getNode(ids[0]),
      p = parentOf(ids[0]);
    p.children.splice(p.children.indexOf(first), 0, g);
    for (const id of ids) { const pp = parentOf(id);
      pp.children.splice(pp.children.indexOf(getNode(id)), 1);
      g.children.push(getNode(id)); }
  });
  select(g.id);
  setTimeout(() => startRename(g.id), 0);
}

// -- tree events
function initTree() {
  const tree = $('#tree');
  tree.addEventListener('click', (e) => {
    const row = e.target.closest('.row');
    if (!row) return;
    const id = row.dataset.id;
    if (e.target.closest('[data-twisty]')) { toggle(id); return; }
    select(id, { additive: e.ctrlKey || e.metaKey, range: e.shiftKey });
    tree.focus({ preventScroll: true });
  });
  tree.addEventListener('dblclick', (e) => {
    const row = e.target.closest('.row');
    if (!row || e.target.closest('[data-twisty]')) return;
    const n = getNode(row.dataset.id);
    if (e.target.closest('.node-name')) startRename(n.id);
    else if (n.type === 'group') toggle(n.id);
  });
  tree.addEventListener('contextmenu', (e) => {
    const row = e.target.closest('.row');
    if (!row) return;
    e.preventDefault();
    const id = row.dataset.id;
    if (!S.sel.has(id)) select(id);
    showNodeMenu(e.clientX, e.clientY);
  });
  tree.addEventListener('keydown', (e) => {
    if (S.renaming) return;
    const i = S.visible.indexOf(S.primary);
    const n = getNode(S.primary);
    const k = e.key;
    if (k === 'ArrowDown' || k === 'ArrowUp') {
      e.preventDefault();
      const j = Math.max(0, Math.min(S.visible.length - 1, i + (k === 'ArrowDown' ? 1 : -1)));
      select(S.visible[j], { range: e.shiftKey });
    } else if (k === 'ArrowRight' && n?.type === 'group') {
      e.preventDefault();
      if (n.expanded === false) toggle(n.id, true);
      else if (n.children[0]) select(n.children[0].id);
    } else if (k === 'ArrowLeft') {
      e.preventDefault();
      if (n?.type === 'group' && n.expanded !== false && n.id !== ROOT) toggle(n.id, false);
      else if (parentOf(S.primary)) select(parentOf(S.primary).id);
    } else if (k === 'F2') { e.preventDefault();
      startRename(S.primary); } else if (k === 'Delete' || k === 'Backspace') { e.preventDefault();
      removeNodes([...S.sel]); } else if ((e.ctrlKey || e.metaKey) && k.toLowerCase() === 'd') { e.preventDefault();
      duplicate([...S.sel]); } else if (k === 'Enter') { e.preventDefault(); const t = $('.title-input'); if (t) t
        .focus(); }
  });

  // drag & drop
  let dragIds = [],
    hoverTimer = null,
    hoverId = null;
  const clearDrop = () => $$('.drop-before,.drop-after,.drop-inside', tree).forEach((r) => r.classList.remove(
    'drop-before', 'drop-after', 'drop-inside'));
  const dropPos = (row, e) => {
    const n = getNode(row.dataset.id);
    const rect = row.getBoundingClientRect();
    const y = (e.clientY - rect.top) / rect.height;
    if (n.id === ROOT) return 'inside';
    if (n.type === 'group') return y < 0.28 ? 'before' : y > 0.72 && (n.expanded === false || !n.children.length) ?
      'after' : 'inside';
    return y < 0.5 ? 'before' : 'after';
  };
  tree.addEventListener('dragstart', (e) => {
    const row = e.target.closest('.row');
    if (!row || row.dataset.id === ROOT) { e.preventDefault(); return; }
    const id = row.dataset.id;
    if (!S.sel.has(id)) { S.sel = new Set([id]);
      S.primary = id;
      renderTree();
      renderMain(); }
    dragIds = normalizeIds([...S.sel]);
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', dragIds.map((x) => getNode(x).name).join(', '));
    requestAnimationFrame(() => dragIds.forEach((x) => $(`.row[data-id="${CSS.escape(x)}"]`)?.classList.add(
      'dragging')));
  });
  tree.addEventListener('dragover', (e) => {
    const row = e.target.closest('.row');
    clearDrop();
    if (!row || !dragIds.length) return;
    const id = row.dataset.id,
      pos = dropPos(row, e);
    if (!canDrop(dragIds, id, pos)) { e.dataTransfer.dropEffect = 'none'; return; }
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    row.classList.add('drop-' + pos);
    // hover-to-expand collapsed groups
    const n = getNode(id);
    if (n.type === 'group' && n.expanded === false && pos === 'inside') {
      if (hoverId !== id) { clearTimeout(hoverTimer);
        hoverId = id;
        hoverTimer = setTimeout(() => { toggle(id, true); }, 650); }
    } else if (hoverId !== id) { clearTimeout(hoverTimer);
      hoverId = null; }
    // autoscroll
    const tr = tree.getBoundingClientRect();
    if (e.clientY < tr.top + 30) tree.scrollTop -= 8;
    else if (e.clientY > tr.bottom - 30) tree.scrollTop += 8;
  });
  tree.addEventListener('dragleave', (e) => { if (!tree.contains(e.relatedTarget)) clearDrop(); });
  tree.addEventListener('drop', (e) => {
    e.preventDefault();
    const row = e.target.closest('.row');
    clearDrop();
    clearTimeout(hoverTimer);
    hoverId = null;
    if (!row) return;
    moveNodes(dragIds, row.dataset.id, dropPos(row, e));
    dragIds = [];
  });
  tree.addEventListener('dragend', () => { clearDrop();
    dragIds = [];
    $$('.dragging', tree).forEach((r) => r.classList.remove('dragging')); });
}

// ======================================================================= menus
function showMenu(x, y, html, bind) {
  const m = $('#menu');
  m.innerHTML = html;
  m.classList.add('show');
  const w = m.offsetWidth,
    h = m.offsetHeight;
  m.style.left = Math.min(x, innerWidth - w - 8) + 'px';
  m.style.top = Math.min(y, innerHeight - h - 8) + 'px';
  m.onclick = (e) => { const b = e.target.closest('button'); if (!b) return;
    hideMenu();
    bind(b.dataset.m, b.dataset); };
}

function hideMenu() { $('#menu').classList.remove('show'); }

function moveTargetsHtml(ids) {
  return allGroups().filter((g) => canDrop(ids, g.node.id, 'inside') && !ids.every((id) => parentOf(id)?.id === g.node
      .id))
    .map((g) =>
      `<button data-m="moveto" data-target="${esc(g.node.id)}" style="padding-left:${10 + g.depth * 14}px">${g.node.id === ROOT ? '⌂ Project root' : esc(g.node.name)}</button>`
      ).join('') ||
    '<div class="sub-title">No other groups</div>';
}

function showNodeMenu(x, y) {
  const ids = [...S.sel];
  const norm = normalizeIds(ids);
  const n = getNode(S.primary);
  const multi = norm.length > 1;
  const isRoot = S.primary === ROOT && !multi;
  let html = '';
  if (!multi) html += `<button data-m="rename">Rename<span class="k">F2</span></button>`;
  if (n.type === 'group' && !multi) html +=
    `<button data-m="add-component">Add component</button><button data-m="add-group">Add group</button>`;
  if (!isRoot) {
    html +=
      `<button data-m="dup">Duplicate${multi ? ` ${norm.length} items` : ''}<span class="k">Ctrl+D</span></button>`;
    html += `<button data-m="wrap">Put ${multi ? norm.length + ' items' : 'in'} in a new group</button>`;
    html +=
      `<hr><div class="sub-title">Move ${multi ? norm.length + ' items ' : ''}to…</div><div class="scroll">${moveTargetsHtml(norm)}</div><hr>`;
  }
  const certStds = Object.entries(STD_REGISTRY()).filter(([, s]) => (s.overheads || []).length);
  if (n.type === 'group' && !multi && certStds.length) {
    html += `<hr><div class="sub-title">Add certification items</div>` + certStds.map(([k, s]) =>
      `<button data-m="cert" data-std="${esc(k)}" style="padding-left:20px">${esc(s.name || k)} (${(s.overheads || []).length} items)</button>`).join('');
  }
  if (n.type === 'group') html +=
    `<hr><button data-m="expand">Expand all below</button><button data-m="collapse">Collapse all below</button>`;
  if (!isRoot) html +=
    `<hr><button data-m="del" class="danger">Delete${multi ? ` ${norm.length} items` : ''}<span class="k">Del</span></button>`;
  showMenu(x, y, html, (m, d) => {
    if (m === 'rename') startRename(S.primary);
    else if (m === 'add-component') addNode('component');
    else if (m === 'add-group') addNode('group');
    else if (m === 'dup') duplicate(ids);
    else if (m === 'wrap') wrapInGroup(ids);
    else if (m === 'moveto') moveNodes(ids, d.target, 'inside');
    else if (m === 'cert') addCertificationItems(n, d.std);
    else if (m === 'del') removeNodes(ids);
    else if (m === 'expand' || m === 'collapse') {
      const walk = (g) => { if (g.type === 'group') { if (g.id !== ROOT) g.expanded = m === 'expand';
          g.children.forEach(walk); } };
      walk(n);
      if (n.id !== ROOT && m === 'collapse') n.expanded = true;
      renderTree();
    }
  });
}

// ======================================================================= main panel
function renderAll() { renderTree();
  renderMain();
  renderStatus();
  $('#projectName').value = S.project.project?.name || ''; }

function renderMain() {
  $('[data-act=assumptions]')?.classList.toggle('on', S.view === 'assumptions');
  if (S.view === 'assumptions') return renderAssumptions();
  const n = getNode(S.primary) || rootNode();
  const main = $('#main');
  const scroll = main.scrollTop;
  const isRoot = n.id === ROOT,
    isComp = n.type === 'component';
  const crumbs = pathTo(n.id).slice(0, -1).map((p) =>
    `<a data-goto="${esc(p.id)}">${esc(p.id === ROOT ? (p.name || 'Project') : p.name)}</a>`).join(' / ');
  const moveOpts = !isRoot ? allGroups().map((g) => {
    const ok = canDrop([n.id], g.node.id, 'inside');
    return `<option value="${esc(g.node.id)}" ${parentOf(n.id)?.id === g.node.id ? 'selected' : ''} ${ok ? '' : 'disabled'}>${'  '.repeat(g.depth)}${esc(g.node.id === ROOT ? 'Project root' : g.node.name)}</option>`;
  }).join('') : '';
  const multi = normalizeIds([...S.sel]).length > 1 ?
    `<div class="warn" style="background:var(--select-bg);border-color:var(--accent)">${normalizeIds([...S.sel]).length} items selected — drag them in the tree, or right-click for Move to / Put in group / Delete.</div>` :
    '';
  main.innerHTML = `
    <div class="node-header">
      <div class="node-title">
        <div class="crumbs">${crumbs || '&nbsp;'}</div>
        <input class="title-input" value="${esc(isRoot ? S.project.project?.name || '' : n.name)}" aria-label="Name">
        <div class="kind-tag">${isRoot ? 'Project' : isComp ? 'Component' : 'Group'} · <span id="kindInfo"></span></div>
      </div>
      <div class="node-actions">
        ${!isRoot ? `<label class="kind-tag" for="moveSel">Parent</label><select id="moveSel" title="Move to another group">${moveOpts}</select>
        <button data-na="dup">Duplicate</button><button data-na="del" class="danger">Delete</button>` : ''}
        ${!isComp ? `<button data-na="add-component">＋ Component</button><button data-na="add-group">＋ Group</button>` : ''}
      </div>
    </div>
    ${multi}
    ${isRoot && !projectHasSize() ? `<div class="welcome">${helpHtml('welcome')}</div>` : ''}
    <div id="warnings"></div>
    <div class="kpis" id="kpis"></div>
    <div id="asmBox" class="asm-box"></div>
    <div class="split ${isComp ? '' : 'group-view'}">
      ${isComp ? `<div class="editor" id="editor"></div>` : ''}
      <div class="charts" id="results"></div>
    </div>`;
  main.scrollTop = scroll;

  $('.title-input', main).addEventListener('input', (e) => {
    const v = e.target.value;
    mutate(() => { if (isRoot) { S.project.project.name = v;
        $('#projectName').value = v; } else n.name = v; }, { coalesce: 'name' + n.id });
  });
  $$('[data-goto]', main).forEach((a) => a.addEventListener('click', () => select(a.dataset.goto)));
  $('#moveSel', main)?.addEventListener('change', (e) => moveNodes([n.id], e.target.value, 'inside'));
  $$('[data-na]', main).forEach((b) => b.addEventListener('click', () => {
    const a = b.dataset.na;
    if (a === 'dup') duplicate([n.id]);
    else if (a === 'del') removeNodes([n.id]);
    else addNode(a === 'add-group' ? 'group' : 'component');
  }));
  if (isComp) renderEditor(n);
  else renderAsmRollup(n);
  renderResults();
  if (chartObserver) { chartObserver.disconnect();
    chartObserver.observe(main);
    chartObserver.observe($('#results')); }
}
let chartObserver = null;

// ----------------------------------------------------------------------- KPIs & charts
function renderResults() {
  const n = getNode(S.primary) || rootNode();
  const r = S.results[n.id];
  const box = $('#results');
  if (!box) return;
  const kinfo = $('#kindInfo');
  if (!r) { box.innerHTML = '<div class="card wide empty">Computing…</div>';
    $('#kpis').innerHTML = ''; return; }
  if (kinfo) kinfo.textContent = n.type === 'component' ? (r.size_basis === 'effort' ? 'Direct effort item' :
    `${r.maturity || ''} · EM ×${(r.em ?? 1).toFixed(2)}` +
    (r.standards?.length ? ` · ${r.standards.map((x) => x.short).join(', ')} ×${r.standards_factor[1].toFixed(2)}` : '') +
    (r.scale_factors && Object.keys(r.scale_factors).length ? ` · exponent ${r.exponent.toFixed(3)}` : '') +
    (r.schedule_factor && r.schedule_factor !== 1 ? ` · schedule ×${r.schedule_factor.toFixed(2)}` : '')) :
    `${r.components} component${r.components === 1 ? '' : 's'}`;
  $('#warnings').innerHTML = (r.warnings || []).map((w) => `<div class="warn">${esc(w)}</div>`).join('');

  const e = r.mc.effort_pm.stats,
    c = r.mc.cost.stats,
    s = r.mc.schedule_months.stats,
    z = r.mc.esloc.stats;
  const h = r.mc.effort_hours.stats;
  $('#kpis').innerHTML = [
    kpi('Effort P50', METRICS.effort_pm.fmt(e.p50), `P10 ${fmtN(e.p10, 1)} · P90 ${fmtN(e.p90, 1)} PM`,
      METRICS.effort_hours.fmt(h.p50)),
    kpi('Effort P80', METRICS.effort_pm.fmt(e.p80), `P10 ${fmtCompact(h.p10)} · P90 ${fmtCompact(h.p90)} h`,
      METRICS.effort_hours.fmt(h.p80)),
    kpi('Cost P80', METRICS.cost.fmt(c.p80), `P50 ${METRICS.cost.fmt(c.p50)}`),
    kpi('Schedule P50', METRICS.schedule_months.fmt(s.p50), `P80 ${METRICS.schedule_months.fmt(s.p80)}`),
    kpi('Size (likely)', fmtN(r.points.likely.esloc) + ' ESLOC',
      `MC P50 ${fmtCompact(z.p50)} · P90 ${fmtCompact(z.p90)}`),
  ].join('') + actualKpi(r, n);

  const m = S.metric;
  const eu = m === 'effort_pm' ? unitToggle() : '';
  const seg = eu +
    `<span class="seg">${Object.entries(METRICS).filter(([k]) => k !== 'effort_hours').map(([k, v]) => `<button data-metric="${k}" class="${k === m ? 'on' : ''}">${v.label}</button>`).join('')}</span>`;
  const cards = [];
  if (n.type === 'group') {
    cards.push(card('Contribution by child',
      `${METRICS.effort_pm.label} P50 with P10–P90 range. Click a bar to open it.`, 'contrib', 'wide', unitToggle()));
  }
  cards.push(card(`Three-point estimate — ${METRICS[m].label}`,
    'Deterministic low / most likely / PERT / high against the Monte Carlo spread.', 'three', 'wide', seg));
  cards.push(card(`Distribution — ${METRICS[m].label}`, `${fmtN(S.iterations)} Monte Carlo runs.`, 'hist', '', eu));
  cards.push(card(`Confidence (S-curve) — ${METRICS[m].label}`, 'Probability that the outcome is at or below a value.',
    'scurve', '', eu));
  if (r.size_basis !== 'effort' && r.activities && Object.keys(r.activities).length) {
    const tot = Object.values(r.activities).reduce((a, b) => a + b, 0);
    const totBase = Object.values(r.activities_base || {}).reduce((a, b) => a + b, 0);
    const extra = tot - totBase;
    const floorNote = r.verification_floor?.binding ?
      ` Verification is set by the per-requirement floor (${fmtN(r.verification_floor.hours_per_requirement)} h per requirement).` : '';
    cards.push(card('Effort by activity (most likely)', (extra > 0.05 ?
      `Where the effort goes. Standards add ${fmtEff(extra * effF())} (+${(extra / (totBase || 1) * 100).toFixed(0)}%), mostly in verification and assurance.` :
      'Where the effort goes, by lifecycle activity.') + floorNote, 'activities', 'wide', unitToggle()));
  }
  cards.push(card('Size composition (most likely)',
    'Equivalent SLOC from new code, adapted existing code, and Holchin growth.', 'comp'));
  if (n.type === 'component') {
    cards.push(card('Size cross-check by basis',
      'Likely ESLOC from each sizing basis before growth; the selected basis is solid.', 'bases'));
    const stdF = r.standards_factor?.[1] ?? 1;
    cards.push(card('Effort multipliers', stdF !== 1 ?
      `Language, cost drivers and standards. Combined ×${((r.em ?? 1) * stdF).toFixed(3)} (drivers ×${(r.em ?? 1).toFixed(3)} × standards ×${stdF.toFixed(3)}, most likely).` :
      `Language and cost drivers. Combined ×${(r.em ?? 1).toFixed(3)}.`, 'mults'));
  }
  cards.push(
    `<div class="card wide">${cardHead('Estimate table', 'table')}<p class="desc">Point estimates and Monte Carlo percentiles.</p><div class="table-scroll">${pointsTable(r)}</div></div>`
    );
  box.innerHTML = cards.join('');
  $$('[data-metric]', box).forEach((b) => b.addEventListener('click', () => { S.metric = b.dataset.metric;
    renderResults(); }));
  $$('[data-eunit]', box).forEach((b) => b.addEventListener('click', () => { S.effortUnit = b.dataset.eunit;
    try { localStorage.setItem('holchin-effort-unit', S.effortUnit); } catch (_) { /* ignore */ }
    renderResults(); }));
  drawCharts();
}
// Shown when the component (or components under a group) record an actual_effort_pm attribute.
function actualKpi(r, n) {
  const a = r.actuals;
  if (!a || !a.effort_pm) return '';
  const ratio = a.predicted_pm / a.effort_pm;
  const diff = (ratio - 1) * 100;
  const verdict = Math.abs(diff) < 0.5 ? 'matches actual' : `${diff > 0 ? '+' : ''}${diff.toFixed(0)}% ${diff > 0 ? 'over' : 'under'}`;
  const scope = n.type === 'group' ? ` (${a.count} of ${r.components})` : '';
  return kpi('Actual effort' + scope, METRICS.effort_pm.fmt(a.effort_pm),
    `Most likely estimate ${fmtN(a.predicted_pm, 1)} PM · ${verdict}`,
    METRICS.effort_hours.fmt(a.effort_pm * (+S.settings.hours_per_pm || 152)));
}
const kpi = (l, v, s, alt = '') => {
  const tip = (helpEntry('kpi', l.replace(/ \(.*\)$/, '')).tip) || helpEntry('kpi', l).tip;
  const star = HEADLINE_LABELS.has(l) ?
    `<span class="kpi-star" title="Marked with a star on the three-point chart">${starIcon(12)}</span>` : '';
  return `<div class="kpi"><div class="lbl">${star}${esc(l)}${infoIcon(tip, l)}</div><div class="val">${esc(v)}${alt ? `<span class="alt">${esc(alt)}</span>` : ''}</div><div class="sub">${esc(s)}</div></div>`;
};

// Chart card with an (i) "how to read this" tip and a link to the guide section.
function cardHead(title, key, extra = '') {
  const { tip, anchor } = helpEntry('cards', key);
  return `<h3>${esc(title)}${infoIcon(tip, 'How to read this chart')}${anchor ? helpLink(anchor, 'How to read this chart (user guide)') : ''}<span class="spacer"></span>${extra}</h3>`;
}
const card = (title, desc, chart, cls = '', extra = '') =>
  `<div class="card ${cls}">${cardHead(title, chart, extra)}<p class="desc">${esc(desc)}</p><div class="chart" data-chart="${chart}"></div></div>`;

function pointsTable(r) {
  const rows = [
    ['Size (ESLOC)', 'esloc', (x) => fmtN(x)],
    ['Effort (PM)', 'effort_pm', (x) => fmtN(x, 1)],
    ['Effort (hours)', 'effort_hours', (x) => fmtN(x)],
    ['Cost', 'cost', (x) => CUR() + fmtN(x)],
    ['Schedule (months)', 'schedule_months', (x) => fmtN(x, 1)]
  ];
  const hours = S.settings.hours_per_pm;
  const mc = (k, p) => k === 'effort_hours' ? r.mc.effort_pm.stats[p] * hours : r.mc[k].stats[p];
  return `<table class="pts"><thead><tr><th></th><th>Low</th><th>Likely</th><th>PERT</th><th>High</th><th>MC P10</th><th>MC P50</th><th>MC mean</th><th>MC P80</th><th>MC P90</th></tr></thead><tbody>` +
    rows.map(([l, k, f]) =>
      `<tr><td>${l}</td>${['low', 'likely', 'pert', 'high'].map((w) => `<td>${f(r.points[w][k])}</td>`).join('')}` + [
        'p10', 'p50', 'mean', 'p80', 'p90'
      ].map((p) => `<td class="${p === 'p80' ? 'em' : ''}">${f(mc(k, p))}</td>`).join('') + '</tr>').join('') +
    '</tbody></table>';
}

// ----------------------------------------------------------------------- chart primitives
// A domain with (almost) no spread - e.g. all inputs are single-point values - would make the
// axis ticks collapse into identical labels. Widen it to +/-5% around the value instead.
function spanDomain(lo, hi) {
  const mid = (lo + hi) / 2,
    ref = Math.max(Math.abs(mid), 1);
  if ((hi - lo) / ref < 0.01) return [mid - 0.05 * ref, mid + 0.05 * ref, true];
  return [lo, hi, false];
}

function niceTicks(lo, hi, count = 5) {
  if (!(hi > lo)) { hi = lo + 1; }
  const span = hi - lo,
    step0 = span / count;
  const mag = Math.pow(10, Math.floor(Math.log10(step0)));
  const err = step0 / mag;
  const step = (err >= 7.5 ? 10 : err >= 3.5 ? 5 : err >= 1.5 ? 2 : 1) * mag;
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + step * 1e-6; v += step) out.push(+v.toFixed(10));
  return out;
}
const scale = (d0, d1, r0, r1) => (v) => r0 + ((v - d0) / ((d1 - d0) || 1)) * (r1 - r0);

function topRoundedRect(x, y, w, h, r = 4) {
  if (h <= 0 || w <= 0) return '';
  r = Math.min(r, w / 2, h);
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}

function rightRoundedRect(x, y, w, h, r = 4) {
  if (w <= 0 || h <= 0) return '';
  r = Math.min(r, h / 2, w);
  return `M${x},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h - r}Q${x + w},${y + h} ${x + w - r},${y + h}H${x}Z`;
}
const tipAttr = (html) => `data-tip="${esc(html)}"`;

function drawCharts() {
  const n = getNode(S.primary) || rootNode();
  const r = S.results[n.id];
  if (!r) return;
  const m = chartMetric(r);
  for (const el of $$('.chart[data-chart]')) {
    const w = Math.max(260, el.clientWidth);
    const k = el.dataset.chart;
    try {
      if (k === 'hist') el.innerHTML = chartHist(r, m, w);
      else if (k === 'scurve') { el.innerHTML = chartSCurve(r, m, w);
        bindSCurve(el, r, m); } else if (k === 'three') el.innerHTML = chartThree(r, m, w);
      else if (k === 'comp') el.innerHTML = chartComposition(r, w);
      else if (k === 'contrib') { el.innerHTML = chartContrib(r, w);
        $$('[data-goto]', el).forEach((g) => g.addEventListener('click', () => select(g.dataset.goto))); } else if (
        k === 'bases') el.innerHTML = chartBases(r, getNode(S.primary), w);
      else if (k === 'mults') el.innerHTML = chartMults(r, w);
      else if (k === 'activities') el.innerHTML = chartActivities(r, w);
    } catch (err) { el.textContent = 'Chart error: ' + err.message;
      console.error(err); }
  }
}

function chartHist(r, m, W) {
  const d = r.mc[m],
    H = 230,
    M = { l: 44, r: 14, t: 26, b: 34 };
  let { edges, counts } = d.hist;
  const n = counts.reduce((a, b) => a + b, 0) || 1;
  const [x0, x1, flat] = spanDomain(edges[0], edges[edges.length - 1]);
  if (flat) { // no spread: draw one narrow bar holding every run
    const mid = (edges[0] + edges[edges.length - 1]) / 2,
      half = (x1 - x0) * 0.008;
    edges = [mid - half, mid + half];
    counts = [n];
  }
  const ymax = Math.max(...counts) / n;
  const yt = niceTicks(0, ymax * 1.05, 4);
  const x = scale(x0, x1, M.l, W - M.r),
    y = scale(0, yt[yt.length - 1] || ymax, H - M.b, M.t);
  const fmt = METRICS[m];
  let g = '<g class="grid">' + yt.map((t) => `<line x1="${M.l}" x2="${W - M.r}" y1="${y(t)}" y2="${y(t)}"/>`).join('') +
    '</g>';
  g += yt.map((t) =>
    `<text x="${M.l - 6}" y="${y(t) + 4}" text-anchor="end">${(t * 100).toFixed(t < 0.1 && t ? 1 : 0)}%</text>`).join(
    '');
  const xt = niceTicks(x0, x1, Math.max(3, Math.floor(W / 90)));
  g += `<g class="axis"><line x1="${M.l}" x2="${W - M.r}" y1="${H - M.b}" y2="${H - M.b}"/></g>`;
  g += xt.filter((t) => t >= x0 && t <= x1).map((t) =>
    `<text x="${x(t)}" y="${H - M.b + 16}" text-anchor="middle">${fmt.tick(t)}</text>`).join('');
  g +=
    `<text x="${(M.l + W - M.r) / 2}" y="${H - 3}" text-anchor="middle" class="t-muted">${fmt.label}${fmt.unit ? ' (' + fmt.unit + ')' : ''}</text>`;
  counts.forEach((c, i) => {
    const bx = x(edges[i]) + 1,
      bw = Math.max(1, x(edges[i + 1]) - x(edges[i]) - 2);
    const by = y(c / n);
    g += `<g ${tipAttr(`<b>${fmt.fmt(edges[i])} – ${fmt.fmt(edges[i + 1])}</b><div class="tt-row"><span>Runs</span><span>${fmtN(c)} (${(c / n * 100).toFixed(1)}%)</span></div>`)}>
      <rect class="hit" x="${bx - 1}" y="${M.t}" width="${bw + 2}" height="${H - M.b - M.t}"/>
      <path class="bar" d="${topRoundedRect(bx, by, bw, H - M.b - by, 3)}"/></g>`;
  });
  const st = d.stats;
  const marks = [
    ['P50', st.p50],
    ['P80', st.p80]
  ];
  marks.forEach(([l, v], i) => {
    if (x1 <= x0) return;
    const px = x(v);
    g +=
      `<line x1="${px}" x2="${px}" y1="${M.t - 4}" y2="${H - M.b}" stroke="var(--text-secondary)" stroke-width="1.2" stroke-dasharray="4 3"/>`;
    const anchor = px > W - 90 ? 'end' : 'start';
    g +=
      `<text x="${px + (anchor === 'end' ? -5 : 5)}" y="${M.t - 10 + i * 13}" text-anchor="${anchor}" class="t-primary">${l} ${fmt.fmt(v)}</text>`;
  });
  return `<svg width="${W}" height="${H}" role="img" aria-label="Histogram of ${fmt.label}">${g}</svg>`;
}

function chartSCurve(r, m, W) {
  const d = r.mc[m],
    H = 230,
    M = { l: 44, r: 16, t: 14, b: 34 };
  const pts = d.cdf;
  const [x0, x1] = spanDomain(pts[0][0], pts[pts.length - 1][0]);
  const x = scale(x0, x1, M.l, W - M.r),
    y = scale(0, 1, H - M.b, M.t);
  const fmt = METRICS[m];
  let g = '<g class="grid">' + [0, .25, .5, .75, 1].map((t) =>
    `<line x1="${M.l}" x2="${W - M.r}" y1="${y(t)}" y2="${y(t)}"/>`).join('') + '</g>';
  g += [0, .25, .5, .75, 1].map((t) => `<text x="${M.l - 6}" y="${y(t) + 4}" text-anchor="end">${t * 100}%</text>`)
    .join('');
  const xt = niceTicks(x0, x1, Math.max(3, Math.floor(W / 90)));
  g += `<g class="axis"><line x1="${M.l}" x2="${W - M.r}" y1="${H - M.b}" y2="${H - M.b}"/></g>`;
  g += xt.filter((t) => t >= x0 && t <= x1).map((t) =>
    `<text x="${x(t)}" y="${H - M.b + 16}" text-anchor="middle">${fmt.tick(t)}</text>`).join('');
  g +=
    `<text x="${(M.l + W - M.r) / 2}" y="${H - 3}" text-anchor="middle" class="t-muted">${fmt.label}${fmt.unit ? ' (' + fmt.unit + ')' : ''}</text>`;
  const line = [[x0, 0], ...pts, [x1, 1]].map(([v, p], i) => `${i ? 'L' : 'M'}${x(v).toFixed(1)},${y(p).toFixed(1)}`)
    .join('');
  g += `<path d="${line}L${x(x1)},${y(0)}L${x(x0)},${y(0)}Z" fill="var(--series-1)" opacity=".10"/>`;
  g += `<path d="${line}" fill="none" stroke="var(--series-1)" stroke-width="2" stroke-linejoin="round"/>`;
  const st = d.stats;
  [
    ['P10', .1, st.p10],
    ['P50', .5, st.p50],
    ['P80', .8, st.p80],
    ['P90', .9, st.p90]
  ].forEach(([l, p, v]) => {
    const px = x(v),
      py = y(p);
    g += `<line x1="${M.l}" x2="${px}" y1="${py}" y2="${py}" stroke="var(--axis)" stroke-dasharray="2 3"/>`;
    g +=
    `<circle cx="${px}" cy="${py}" r="4.5" fill="var(--series-1)" stroke="var(--surface-1)" stroke-width="2"/>`;
    // P50 sits below-right of the rising curve, P80 above-left: both land in empty space
    if (l === 'P50') g +=
      `<text x="${px + 9}" y="${py + 14}" text-anchor="${px > W - 110 ? 'end' : 'start'}" class="t-primary">${l} ${fmt.fmt(v)}</text>`;
    if (l === 'P80') g +=
      `<text x="${px - 9}" y="${py - 6}" text-anchor="end" class="t-primary">${l} ${fmt.fmt(v)}</text>`;
  });
  g +=
    `<g class="xhair" style="display:none"><line y1="${M.t}" y2="${H - M.b}" stroke="var(--text-secondary)" stroke-width="1"/><circle r="4.5" fill="var(--surface-1)" stroke="var(--series-1)" stroke-width="2"/></g>`;
  g += `<rect class="hit" x="${M.l}" y="${M.t}" width="${W - M.l - M.r}" height="${H - M.t - M.b}"/>`;
  return `<svg width="${W}" height="${H}" data-x0="${x0}" data-x1="${x1}" data-l="${M.l}" data-r="${W - M.r}" data-t="${M.t}" data-b="${H - M.b}" role="img" aria-label="S-curve of ${fmt.label}">${g}</svg>`;
}

function bindSCurve(el, r, m) {
  const svg = $('svg', el),
    hit = $('.hit', svg),
    xh = $('.xhair', svg);
  const ds = svg.dataset,
    pts = r.mc[m].cdf,
    fmt = METRICS[m];
  const L = +ds.l,
    R = +ds.r,
    T = +ds.t,
    B = +ds.b,
    x0 = +ds.x0,
    x1 = +ds.x1;
  hit.addEventListener('mousemove', (e) => {
    const rect = svg.getBoundingClientRect();
    const px = Math.max(L, Math.min(R, e.clientX - rect.left));
    const v = x0 + (px - L) / (R - L || 1) * (x1 - x0);
    let p = 1;
    for (let i = 1; i < pts.length; i++) {
      if (pts[i][0] >= v) {
        const [va, pa] = pts[i - 1], [vb, pb] = pts[i];
        p = vb > va ? pa + (v - va) / (vb - va) * (pb - pa) : pb;
        break;
      }
    }
    if (v <= pts[0][0]) p = 0;
    const py = B - p * (B - T);
    xh.style.display = '';
    $('line', xh).setAttribute('x1', px);
    $('line', xh).setAttribute('x2', px);
    $('circle', xh).setAttribute('cx', px);
    $('circle', xh).setAttribute('cy', py);
    showTip(
      `<b>${(p * 100).toFixed(0)}% confidence</b><div class="tt-row"><span>${fmt.label} ≤</span><span>${fmt.fmt(v)}</span></div>`,
      e);
  });
  hit.addEventListener('mouseleave', () => { xh.style.display = 'none';
    hideTip(); });
}

// The headline figures in the summary tiles, per measure: [tile label, statistic]. The three-point chart
// marks these with an orange star, and the matching tiles carry the same star.
const HEADLINES = {
  effort_pm: [['Effort P50', 'p50'], ['Effort P80', 'p80']],
  effort_hours: [['Effort P50', 'p50'], ['Effort P80', 'p80']],
  cost: [['Cost P80', 'p80']],
  schedule_months: [['Schedule P50', 'p50']],
  esloc: [['Size (likely)', 'likely']],
};
const HEADLINE_LABELS = new Set(Object.values(HEADLINES).flat().map(([l]) => l));
const starPath = (r = 7) => Array.from({ length: 10 }, (_, i) => {
  const a = -Math.PI / 2 + i * Math.PI / 5, rad = i % 2 ? r * 0.45 : r;
  return `${i ? 'L' : 'M'}${(rad * Math.cos(a)).toFixed(2)},${(rad * Math.sin(a)).toFixed(2)}`;
}).join('') + 'Z';
const starIcon = (size = 12) =>
  `<svg class="star-icon" width="${size}" height="${size}" viewBox="-8 -8 16 16" aria-hidden="true"><path d="${starPath(7)}" fill="var(--series-2)" stroke="var(--surface-1)" stroke-width="1.2"/></svg>`;

function chartThree(r, m, W) {
  const P = r.points,
    st = r.mc[m].stats,
    fmt = METRICS[m];
  const heads = (HEADLINES[m] || []).map(([l, k]) => [l, k === 'likely' ? P.likely[m] : st[k]]);
  const M = { l: 16, r: 16 };
  const vals = [P.low[m], P.likely[m], P.pert[m], P.high[m], st.p5, st.p95];
  const [lo, hi] = spanDomain(Math.min(...vals), Math.max(...vals));
  const pad = (hi - lo) * 0.06;
  const x = scale(lo - pad, hi + pad, M.l, W - M.r);

  // All labels sit above the plot: the headline stars (summary-tile figures) first, so they get the lowest
  // rows, then low / likely / PERT / high. A label moves up a row when it would overlap one already placed.
  const items = [
    ...heads.map(([l, v]) => ({ l, v, head: true })),
    ...[['Low', P.low[m], 'M-5,0L0,-5L5,0L0,5Z'], ['Likely', P.likely[m], 'circle'],
      ['PERT', P.pert[m], 'M-5.5,4L0,-5L5.5,4Z'], ['High', P.high[m], 'M-5,0L0,-5L5,0L0,5Z']]
      .sort((a, b) => a[1] - b[1]).map(([l, v, shape]) => ({ l, v, shape })),
  ];
  const placed = [];
  for (const it of items) {
    it.px = x(it.v);
    const w = (it.l.length + fmt.fmt(it.v).length + 1) * 6.3;
    it.anchor = it.px < w / 2 + 4 ? 'start' : it.px > W - w / 2 - 4 ? 'end' : 'middle';
    const x0 = it.anchor === 'start' ? it.px : it.anchor === 'end' ? it.px - w : it.px - w / 2;
    it.span = [x0 - 6, x0 + w + 6];
    // labels on the same row must not overlap; leader lines may pass behind labels (they're masked by a halo)
    it.row = 0;
    while (placed.some((p) => p.row === it.row && p.span[0] < it.span[1] && it.span[0] < p.span[1])) it.row++;
    placed.push(it);
  }
  const maxRow = Math.max(0, ...placed.map((p) => p.row));
  const axisY = 58 + maxRow * 15, // room for every label row above the plot
    starY = axisY - 21;           // stars sit just above the bands (which span axisY +/- 11)
  const labelY = (row) => axisY - 38 - row * 15;
  let g = '';
  const xt = niceTicks(lo - pad, hi + pad, Math.max(3, Math.floor(W / 100)));
  g += `<g class="axis"><line x1="${M.l}" x2="${W - M.r}" y1="${axisY}" y2="${axisY}"/></g>`;
  g += xt.map((t) =>
    `<line x1="${x(t)}" x2="${x(t)}" y1="${axisY + 12}" y2="${axisY + 16}" stroke="var(--axis)"/><text x="${x(t)}" y="${axisY + 29}" text-anchor="middle">${fmt.tick(t)}</text>`
    ).join('');
  // MC bands
  const band = (a, b, h, fill, label) =>
    `<rect x="${x(a)}" y="${axisY - h / 2}" width="${Math.max(1, x(b) - x(a))}" height="${h}" rx="4" fill="${fill}" ${tipAttr(label)}/>`;
  g += band(st.p5, st.p95, 22, 'var(--series-1-soft)',
    `<b>Monte Carlo P5–P95</b><div class="tt-row"><span>${fmt.fmt(st.p5)}</span><span>${fmt.fmt(st.p95)}</span></div>`
    );
  g += band(st.p10, st.p90, 22, 'var(--series-1-mid)',
    `<b>Monte Carlo P10–P90</b><div class="tt-row"><span>${fmt.fmt(st.p10)}</span><span>${fmt.fmt(st.p90)}</span></div>`
    );
  g +=
    `<line x1="${x(st.p50)}" x2="${x(st.p50)}" y1="${axisY - 15}" y2="${axisY + 15}" stroke="var(--series-1)" stroke-width="3" stroke-linecap="round" ${tipAttr(`<b>MC P50</b> ${fmt.fmt(st.p50)}`)}/>`;
  // point markers on the axis, then the headline stars above the bands, each with a leader up to its label.
  // Labels are drawn last, with a surface-coloured halo, so leader lines passing behind them don't cut the text.
  let labels = '';
  for (const it of placed) {
    const ly = labelY(it.row);
    if (it.head) {
      // dashed orange line from the label, through the star, down across the bands to the exact value
      g += `<line x1="${it.px}" x2="${it.px}" y1="${ly + 3}" y2="${axisY + 11}" stroke="var(--series-2)" stroke-width="1.5" stroke-dasharray="3 2"/>`;
      g += `<g transform="translate(${it.px},${starY})" ${tipAttr(`<b>${esc(it.l)}</b> ${fmt.fmt(it.v)}<div class="tt-row"><span>Shown in the summary tiles</span><span></span></div>`)}>` +
        `<circle r="11" fill="transparent"/><path d="${starPath(8)}" fill="var(--series-2)" stroke="var(--surface-1)" stroke-width="1.5"/></g>`;
    } else {
      g += `<line x1="${it.px}" x2="${it.px}" y1="${ly + 3}" y2="${axisY - 7}" stroke="var(--border-strong)"/>`;
      const sh = it.shape === 'circle' ?
        `<circle r="5.5" fill="var(--text-primary)" stroke="var(--surface-1)" stroke-width="2"/>` :
        `<path d="${it.shape}" fill="var(--text-primary)" stroke="var(--surface-1)" stroke-width="1.5"/>`;
      g += `<g transform="translate(${it.px},${axisY})" ${tipAttr(`<b>${it.l}</b> ${fmt.fmt(it.v)}`)}><circle r="10" fill="transparent"/>${sh}</g>`;
    }
    labels += `<text class="halo" x="${it.px}" y="${ly}" text-anchor="${it.anchor}"><tspan class="t-primary">${esc(it.l)}</tspan> ${fmt.fmt(it.v)}</text>`;
  }
  g += labels;
  const H = axisY + 36;
  return `<svg width="${W}" height="${H}" role="img" aria-label="Three-point estimate">${g}</svg>
    <div class="legend"><span><i style="background:var(--series-1-mid)"></i>MC P10–P90</span><span><i style="background:var(--series-1-soft)"></i>MC P5–P95</span><span><i style="background:var(--series-1);width:3px"></i>MC P50</span><span>◆ low / high · ● likely · ▲ PERT (L+4M+H)/6</span>${heads.length ? `<span>${starIcon(12)} headline figure from the summary</span>` : ''}</div>`;
}

function chartComposition(r, W) {
  const b = r.breakdown || {};
  const parts = [
    ['New code', b.new_esloc || 0, 'var(--series-1)'],
    ['Adapted existing', b.adapted_esloc || 0, 'var(--series-2)'],
    ['Holchin growth', b.growth_esloc || 0, 'var(--series-3)']
  ];
  const tot = parts.reduce((a, p) => a + p[1], 0);
  if (!tot) return '<div class="empty" style="padding:30px">No size entered yet.</div>';
  const H = 44,
    bw = W;
  let x = 0,
    g = '';
  parts.forEach(([l, v, c], i) => {
    if (!v) return;
    const w = v / tot * bw;
    const gap = 2;
    const rx = 4;
    g +=
      `<rect x="${x + (x ? gap / 2 : 0)}" y="4" width="${Math.max(1, w - (x ? gap / 2 : 0) - (x + w < bw - 0.5 ? gap / 2 : 0))}" height="28" rx="${rx}" fill="${c}" ${tipAttr(`<b>${l}</b><div class="tt-row"><span>ESLOC</span><span>${fmtN(v)}</span></div><div class="tt-row"><span>Share</span><span>${(v / tot * 100).toFixed(1)}%</span></div>`)}/>`;
    if (w > 70) g +=
      `<text x="${x + 8}" y="22" fill="#fff" style="fill:#fff;font-weight:600">${(v / tot * 100).toFixed(0)}%</text>`;
    x += w;
  });
  return `<svg width="${W}" height="${H}" role="img" aria-label="Size composition">${g}</svg>
    <div class="legend">${parts.map(([l, v, c]) => `<span><i style="background:${c}"></i>${l}: <b>${fmtN(v)}</b></span>`).join('')}<span>Total: <b>${fmtN(tot)} ESLOC</b></span></div>`;
}

function chartContrib(r, W) {
  const f = effF();
  const kids = (r.children || []).slice().sort((a, b) => b.mean - a.mean)
    .map((k) => ({ ...k, p10: k.p10 * f, p50: k.p50 * f, p90: k.p90 * f, likely: k.likely * f }));
  if (!kids.length)
  return '<div class="empty" style="padding:30px">This group is empty. Add components, or drag them here from the tree.</div>';
  const rowH = 28,
    M = { t: 6, b: 24 },
    labelW = Math.min(220, Math.max(110, W * 0.28)),
    valW = 120;
  const H = M.t + kids.length * rowH + M.b;
  const xmax = Math.max(...kids.map((k) => k.p90)) || 1;
  const x = scale(0, xmax * 1.04, labelW, W - valW);
  const xt = niceTicks(0, xmax * 1.04, Math.max(3, Math.floor((W - labelW - valW) / 90)));
  let g = '<g class="grid">' + xt.map((t) => `<line x1="${x(t)}" x2="${x(t)}" y1="${M.t}" y2="${H - M.b}"/>`).join('') +
    '</g>';
  g += xt.map((t) => `<text x="${x(t)}" y="${H - 8}" text-anchor="middle">${fmtCompact(t)}</text>`).join('');
  kids.forEach((k, i) => {
    const cy = M.t + i * rowH + rowH / 2;
    const name = k.name.length > 30 ? k.name.slice(0, 29) + '…' : k.name;
    const icon = k.type === 'group' ? '▸ ' : '';
    g += `<g class="clickable" data-goto="${esc(k.id)}" ${tipAttr(`<b>${esc(k.name)}</b><div class="tt-row"><span>P10</span><span>${fmtEff(k.p10)}</span></div><div class="tt-row"><span>P50</span><span>${fmtEff(k.p50)}</span></div><div class="tt-row"><span>P90</span><span>${fmtEff(k.p90)}</span></div><div class="tt-row"><span>Most likely</span><span>${fmtEff(k.likely)}</span></div><div class="tt-row"><span>Share of mean</span><span>${(k.mean / (r.mc.effort_pm.stats.mean || 1) * 100).toFixed(1)}%</span></div>`)}>
      <rect x="0" y="${cy - rowH / 2}" width="${W}" height="${rowH}" fill="transparent"/>
      <text x="${labelW - 10}" y="${cy + 4}" text-anchor="end" class="t-primary" style="font-weight:500">${icon}${esc(name)}</text>
      <path class="bar" d="${rightRoundedRect(x(0), cy - 7, Math.max(1, x(k.p50) - x(0)), 14, 4)}"/>
      <line x1="${x(k.p10)}" x2="${x(k.p90)}" y1="${cy}" y2="${cy}" stroke="var(--text-primary)" stroke-width="1.5"/>
      <line x1="${x(k.p10)}" x2="${x(k.p10)}" y1="${cy - 5}" y2="${cy + 5}" stroke="var(--text-primary)" stroke-width="1.5"/>
      <line x1="${x(k.p90)}" x2="${x(k.p90)}" y1="${cy - 5}" y2="${cy + 5}" stroke="var(--text-primary)" stroke-width="1.5"/>
      <text x="${W - valW + 10}" y="${cy + 4}">${fmtEff(k.p50)}</text></g>`;
  });
  return `<svg width="${W}" height="${H}" role="img" aria-label="Contribution by child">${g}</svg>
    <div class="legend"><span><i style="background:var(--series-1)"></i>Effort P50 (${effHours() ? 'hours' : 'PM'})</span><span>├─┤ P10–P90</span></div>`;
}

// Effort by lifecycle activity: with standards (solid) against the same work without them (lighter).
function chartActivities(r, W) {
  const order = (S.settings.activities || []).map((a) => a.name);
  const names = [...new Set([...order, ...Object.keys(r.activities || {})])]
    .filter((k) => (r.activities[k] || 0) > 1e-9 || (r.activities_base?.[k] || 0) > 1e-9);
  if (!names.length) return '<div class="empty" style="padding:30px">No effort yet.</div>';
  const f = effF();
  const withStd = names.map((k) => (r.activities[k] || 0) * f), base = names.map((k) => (r.activities_base?.[k] || 0) * f);
  const tot = withStd.reduce((a, b) => a + b, 0);
  const twoSeries = withStd.some((v, i) => Math.abs(v - base[i]) > 1e-6);
  const rowH = twoSeries ? 32 : 26, labelW = Math.min(190, W * 0.3), valW = effHours() ? 148 : 132, upX = valW - 60; // hours are wider: room for "123,456 h"
  const H = names.length * rowH + 24;
  const vmax = Math.max(...withStd, ...base) || 1;
  const x = scale(0, vmax * 1.04, labelW, W - valW);
  const xt = niceTicks(0, vmax * 1.04, Math.max(3, Math.floor((W - labelW - valW) / 90)));
  let g = '<g class="grid">' + xt.map((t) => `<line x1="${x(t)}" x2="${x(t)}" y1="0" y2="${H - 20}"/>`).join('') + '</g>';
  g += xt.map((t) => `<text x="${x(t)}" y="${H - 6}" text-anchor="middle">${fmtCompact(t)}</text>`).join('');
  names.forEach((k, i) => {
    const y0 = i * rowH, v = withStd[i], b = base[i];
    const up = b > 0 ? v / b : null;
    const tip = `<b>${esc(k)}</b><div class="tt-row"><span>${twoSeries ? 'With standards' : 'Effort'}</span><span>${fmtEff(v)}</span></div>` +
      (twoSeries ? `<div class="tt-row"><span>Without standards</span><span>${fmtEff(b)}</span></div>` +
        `<div class="tt-row"><span>Uplift</span><span>${up ? '×' + up.toFixed(2) : 'new'}</span></div>` : '') +
      `<div class="tt-row"><span>Share of total</span><span>${(v / (tot || 1) * 100).toFixed(1)}%</span></div>`;
    g += `<g ${tipAttr(tip)}><rect x="0" y="${y0}" width="${W}" height="${rowH}" fill="transparent"/>`;
    g += `<text x="${labelW - 10}" y="${y0 + rowH / 2 + 4}" text-anchor="end">${esc(k)}</text>`;
    if (twoSeries) {
      g += `<path d="${rightRoundedRect(x(0), y0 + 5, Math.max(0, x(b) - x(0)), 8, 3)}" fill="var(--series-1-mid)"/>`;
      g += `<path d="${rightRoundedRect(x(0), y0 + 15, Math.max(0, x(v) - x(0)), 12, 4)}" fill="var(--series-1)"/>`;
    } else {
      g += `<path d="${rightRoundedRect(x(0), y0 + 6, Math.max(0, x(v) - x(0)), 14, 4)}" fill="var(--series-1)"/>`;
    }
    g += `<text x="${W - valW + 10}" y="${y0 + rowH / 2 + 4}" class="t-primary">${fmtEff(v)}</text>` +
      `<text x="${W - valW + upX}" y="${y0 + rowH / 2 + 4}" class="t-muted">${twoSeries && up && up > 1.005 ? '×' + up.toFixed(2) : (v / (tot || 1) * 100).toFixed(0) + '%'}</text>`;
    g += '</g>';
  });
  return `<svg width="${W}" height="${H}" role="img" aria-label="Effort by activity">${g}</svg>` +
    (twoSeries ? `<div class="legend"><span><i style="background:var(--series-1)"></i>With standards (${effHours() ? 'hours' : 'PM'})</span><span><i style="background:var(--series-1-mid)"></i>Without standards</span><span>×: uplift from standards</span></div>` : '');
}

function chartBases(r, n, W) {
  const b = r.points.likely.bases || {};
  const basis = n.attributes.size_basis || 'sloc';
  const items = [
    ['sloc', 'SLOC'],
    ['requirements', 'Requirements'],
    ['use_cases', 'Use cases']
  ];
  const vmax = Math.max(1, ...items.map(([k]) => b[k] || 0));
  const rowH = 30,
    labelW = 100,
    valW = 90,
    H = items.length * rowH + 4;
  const x = scale(0, vmax, labelW, W - valW);
  let g = '';
  items.forEach(([k, l], i) => {
    const v = b[k] || 0,
      cy = i * rowH + rowH / 2;
    const on = basis === k || basis === 'max' || basis === 'average';
    g +=
      `<text x="${labelW - 10}" y="${cy + 4}" text-anchor="end" class="${basis === k ? 't-primary' : ''}">${l}</text>`;
    g +=
      `<rect x="${labelW}" y="${cy - 8}" width="${W - valW - labelW}" height="16" rx="4" fill="var(--surface-2)"/>`;
    if (v) g +=
      `<path d="${rightRoundedRect(labelW, cy - 8, x(v) - labelW, 16, 4)}" fill="${on ? 'var(--series-1)' : 'var(--series-1-mid)'}" ${tipAttr(`<b>${l}</b> ${fmtN(v)} ESLOC`)}/>`;
    g += `<text x="${W - valW + 10}" y="${cy + 4}">${v ? fmtN(v) : 'no data'}</text>`;
  });
  return `<svg width="${W}" height="${H}" role="img" aria-label="Size by basis">${g}</svg>`;
}

function chartMults(r, W) {
  const ents = Object.entries(r.multipliers || {});
  const rowH = 26,
    labelW = Math.min(250, W * 0.45),
    valW = 56,
    H = ents.length * rowH + 22,
    maxChars = Math.max(12, Math.floor((labelW - 14) / 6.1)); // ~6px per character at 11px
  const lo = Math.min(0.6, ...ents.map((e) => e[1])),
    hi = Math.max(1.5, ...ents.map((e) => e[1]));
  const x = scale(lo, hi, labelW, W - valW);
  let g = `<line x1="${x(1)}" x2="${x(1)}" y1="0" y2="${H - 18}" stroke="var(--axis)"/>`;
  g +=
    `<text x="${x(1)}" y="${H - 4}" text-anchor="middle">×1.0</text><text x="${x(lo)}" y="${H - 4}" text-anchor="start" class="t-muted">less effort</text><text x="${x(hi)}" y="${H - 4}" text-anchor="end" class="t-muted">more effort</text>`;
  ents.forEach(([l, v], i) => {
    const cy = i * rowH + rowH / 2;
    const a = Math.min(x(1), x(v)),
      w = Math.abs(x(v) - x(1));
    g +=
    `<text x="${labelW - 10}" y="${cy + 4}" text-anchor="end"><title>${esc(l === 'language' ? 'Language' : l)}</title>${esc((l === 'language' ? 'Language' : l).length > maxChars ? (l.slice(0, maxChars - 1) + '…') : (l === 'language' ? 'Language' : l))}</text>`;
    if (w > 0.5) g +=
      `<rect x="${a}" y="${cy - 7}" width="${w}" height="14" rx="3" fill="${v > 1 ? 'var(--div-pos)' : 'var(--div-neg)'}" ${tipAttr(`<b>${esc(l)}</b> ×${v.toFixed(3)}`)}/>`;
    else g += `<circle cx="${x(1)}" cy="${cy}" r="3" fill="var(--axis)"/>`;
    g += `<text x="${W - valW + 8}" y="${cy + 4}" class="${v !== 1 ? 't-primary' : ''}">×${v.toFixed(2)}</text>`;
  });
  return `<svg width="${W}" height="${H}" role="img" aria-label="Effort multipliers">${g}</svg>`;
}

// ----------------------------------------------------------------------- tooltip
function showTip(html, e) {
  const t = $('#tooltip');
  t.innerHTML = html;
  t.classList.add('show');
  const w = t.offsetWidth,
    h = t.offsetHeight;
  let x = e.clientX + 14,
    y = e.clientY + 14;
  if (x + w > innerWidth - 8) x = e.clientX - w - 14;
  if (y + h > innerHeight - 8) y = e.clientY - h - 14;
  t.style.left = x + 'px';
  t.style.top = y + 'px';
}

function hideTip() { $('#tooltip').classList.remove('show'); }
document.addEventListener('mousemove', (e) => {
  const el = e.target.closest?.('[data-tip]');
  if (el) showTip(el.dataset.tip, e);
  else if (!e.target.closest?.('.hit') && !document.activeElement?.matches?.('.info')) hideTip();
});

// ----------------------------------------------------------------------- help & info tooltips
const HELP_PAGE = 'help.html';

// Plain text (newlines allowed) -> safe tooltip HTML.
const tipHtml = (text) => esc(text).replace(/\n/g, '<br>');

// Focusable (i) icon: shows its tip on hover, keyboard focus, or click/tap.
function infoIcon(text, label = 'More information') {
  if (!text) return '';
  return `<button type="button" class="info" data-tip="${esc(tipHtml(text))}" aria-label="${esc(label)}: ${esc(text)}">i</button>`;
}

// "?" link to a section of the user guide (opens in a new tab).
function helpLink(anchor, label = 'Open the user guide') {
  return `<a class="help-link" href="${HELP_PAGE}#${esc(anchor)}" target="_blank" rel="noopener" title="${esc(label)}" aria-label="${esc(label)}">?</a>`;
}

function showTipAt(el) {
  const r = el.getBoundingClientRect();
  showTip(el.dataset.tip, { clientX: r.left, clientY: r.bottom });
}
document.addEventListener('focusin', (e) => { if (e.target.matches?.('.info')) showTipAt(e.target); });
document.addEventListener('focusout', (e) => { if (e.target.matches?.('.info')) hideTip(); });
document.addEventListener('click', (e) => {
  const b = e.target.closest?.('.info');
  if (!b) return;
  e.preventDefault(); // don't toggle a <details> section when the icon sits in its <summary>
  e.stopPropagation();
  b.focus();
  showTipAt(b);
}, true);

// All help text comes from the server (holchin/help_content.yaml, resolved against this project's
// settings) - nothing is hard-coded here. Returns {tip, anchor} (either may be undefined).
function helpEntry(group, key) {
  return (S.help && S.help[group] && S.help[group][key]) || {};
}
// Trusted HTML snippet from the help content (ui.text.<key>.html).
const helpHtml = (key) => helpEntry('text', key).html || '';

// ======================================================================= assumptions
// One project-wide register (S.project.assumptions: [{id, statement, category, status, impact, impact_notes}]);
// components hold only the ids they depend on (node.assumptions). Documentation only: no effect on the numbers.
const asmList = () => S.project.assumptions || [];
const asmById = (id) => asmList().find((a) => a.id === id);
const asmLinks = (n) => (n && Array.isArray(n.assumptions) ? n.assumptions : []);
const asmOpts = () => ({ statuses: ['Open', 'Validated', 'Invalidated', 'Retired'], impacts: ['Low', 'Medium', 'High'],
  categories: [], ...(S.settings?.assumptions || {}) });
const asmTip = (key, label) => infoIcon(helpEntry('assumptions', key).tip, label);
const asmInvalid = (a) => a?.status === 'Invalidated';
const asmSlug = (s) => String(s || '').toLowerCase().replace(/[^a-z]+/g, '-');
const asmPill = (a) => `<span class="asm-status st-${asmSlug(a.status)}">${esc(a.status)}</span>`;
const asmImpact = (a) => `<span class="asm-impact im-${asmSlug(a.impact)}">${esc(a.impact || '')}</span>`;

function asmComponents(id) {
  const out = [];
  forEachComponent((c) => { if (asmLinks(c).includes(id)) out.push(c); });
  return out;
}

function nextAsmId() {
  const ids = new Set(asmList().map((a) => a.id));
  let n = Math.max(0, ...[...ids].map((id) => +(/^A-(\d+)$/.exec(id)?.[1] || 0))) + 1;
  while (ids.has(`A-${String(n).padStart(3, '0')}`)) n++;
  return `A-${String(n).padStart(3, '0')}`;
}

// These three change S.project: call them inside mutate().
function asmCreate(statement = '') {
  const o = asmOpts();
  const a = { id: nextAsmId(), statement, status: o.statuses[0], impact: o.impacts[Math.min(1, o.impacts.length - 1)] };
  (S.project.assumptions = S.project.assumptions || []).push(a);
  return a;
}

function asmSetLink(c, id, on) {
  const l = asmLinks(c).filter((x) => x !== id);
  if (on) l.push(id);
  if (l.length) c.assumptions = l;
  else delete c.assumptions;
}

function asmDelete(id) {
  S.project.assumptions = asmList().filter((a) => a.id !== id);
  if (!S.project.assumptions.length) delete S.project.assumptions;
  forEachComponent((c) => asmSetLink(c, id, false));
}

function componentsUnder(n) {
  if (n.type === 'component') return [n];
  return n.children.flatMap(componentsUnder);
}

// Tree row tag: number of linked assumptions (red when any is invalidated).
function asmTag(n) {
  const ids = n.type === 'component' ? asmLinks(n) : [];
  if (!ids.length) return '';
  const list = ids.map(asmById).filter(Boolean);
  const bad = list.some(asmInvalid);
  const title = 'Assumptions:\n' + list.map((a) => `${a.id} [${a.status}] ${a.statement}`).join('\n');
  return `<span class="asm-tag ${bad ? 'bad' : ''}" title="${esc(title)}">${ICONS.note}${list.length}</span>`;
}

function openAssumptions(id = null, tab = null) {
  S.view = 'assumptions';
  if (id) { S.asmSel = id;
    S.asmTab = 'register'; } else if (tab) S.asmTab = tab;
  try { history.replaceState(null, '', '#assumptions'); } catch (_) { /* ignore */ }
  renderMain();
  if (id) $(`tr[data-asm="${CSS.escape(id)}"]`)?.scrollIntoView({ block: 'nearest' });
}

// ----------------------------------------------------------------------- dashboard
function renderAssumptions() {
  const main = $('#main');
  const scroll = main.scrollTop;
  const list = asmList();
  const o = asmOpts();
  const F = S.asmFilter;
  let comps = 0, linkedComps = 0;
  forEachComponent((c) => { comps++; if (asmLinks(c).some(asmById)) linkedComps++; });
  const users = new Map(list.map((a) => [a.id, asmComponents(a.id)]));
  const count = (st) => list.filter((a) => a.status === st).length;
  const unlinked = list.filter((a) => !users.get(a.id).length).length;
  const tile = (label, val, sub, filter, cls = '') =>
    `<button class="kpi asm-kpi ${cls} ${(filter.startsWith('st:') ? F.status.length === 1 && F.status[0] === filter.slice(3) : F.quick === filter) ? 'on' : ''}" data-asm-quick="${esc(filter)}" title="Show only these"><div class="lbl">${esc(label)}</div><div class="val">${val}</div><div class="sub">${esc(sub)}</div></button>`;
  const badLinked = list.filter((a) => asmInvalid(a) && users.get(a.id).length);
  const tab = S.asmTab;
  main.innerHTML = `
    <div class="node-header">
      <div class="node-title">
        <div class="crumbs"><a data-goto="${ROOT}">${esc(S.project.project?.name || 'Project')}</a></div>
        <div class="asm-h1">Assumptions</div>
        <div class="kind-tag">${list.length} assumption${list.length === 1 ? '' : 's'} · ${linkedComps} of ${comps} components linked</div>
      </div>
      <div class="node-actions">
        <div class="seg" role="tablist" aria-label="Assumptions view">
          <button role="tab" data-asm-tab="register" class="${tab === 'register' ? 'on' : ''}" aria-selected="${tab === 'register'}">Register</button>
          <button role="tab" data-asm-tab="matrix" class="${tab === 'matrix' ? 'on' : ''}" aria-selected="${tab === 'matrix'}">Matrix</button>
        </div>${asmTip(tab, tab === 'register' ? 'Register' : 'Matrix')}${helpLink(helpEntry('assumptions', tab).anchor, 'Assumptions: user guide')}
        <button class="primary" data-asm-new>＋ New assumption</button>
      </div>
    </div>
    <div class="kpis asm-kpis">
      ${tile('Open', count(o.statuses[0] || 'Open'), 'not yet confirmed', 'st:' + (o.statuses[0] || 'Open'))}
      ${tile('Validated', count('Validated'), 'confirmed', 'st:Validated')}
      ${tile('Invalidated', count('Invalidated'), `${badLinked.length} still linked`, 'st:Invalidated', badLinked.length ? 'bad' : '')}
      ${tile('High impact, open', list.filter((a) => a.impact === 'High' && a.status === 'Open').length, 'confirm these first', 'high-open')}
      ${tile('Not linked', unlinked, 'to any component', 'unlinked')}
      ${tile('Components without', comps - linkedComps, 'no assumptions linked', 'bare')}
    </div>
    ${badLinked.map((a) => `<div class="warn"><b>${esc(a.id)}</b> is invalidated but still linked to ${users.get(a.id).map((c) => `<a data-goto="${esc(c.id)}">${esc(c.name)}</a>`).join(', ')}. Revisit those estimates, then unlink it or replace it.</div>`).join('')}
    <div id="asmBody"></div>`;
  main.scrollTop = scroll;
  $$('[data-goto]', main).forEach((a) => a.addEventListener('click', () => select(a.dataset.goto)));
  $$('[data-asm-tab]', main).forEach((b) => b.addEventListener('click', () => { S.asmTab = b.dataset.asmTab;
    renderMain(); }));
  $('[data-asm-new]', main).addEventListener('click', () => {
    let a;
    mutate(() => { a = asmCreate(''); }, { tree: false });
    S.asmFilter = asmNoFilter();
    openAssumptions(a.id);
    $('#asmPanel [data-af=statement]')?.focus();
  });
  $$('[data-asm-quick]', main).forEach((b) => b.addEventListener('click', () => {
    const q = b.dataset.asmQuick;
    if (q.startsWith('st:')) {
      const st = q.slice(3);
      F.status = F.status.length === 1 && F.status[0] === st ? [] : [st];
      F.quick = '';
      S.asmTab = 'register';
      return renderMain();
    }
    S.asmFilter.quick = F.quick === q ? '' : q;
    if (S.asmFilter.quick === 'bare') S.asmTab = 'matrix';
    else if (S.asmFilter.quick) S.asmTab = 'register';
    renderMain();
  }));
  if (tab === 'matrix') renderMatrix(users);
  else renderRegister(users);
}

function asmVisible(a, users) {
  const F = S.asmFilter;
  const q = F.text.toLowerCase();
  if (q && !`${a.id} ${a.statement} ${a.category || ''} ${a.impact_notes || ''}`.toLowerCase().includes(q)) return false;
  if (F.status.length && !F.status.includes(a.status)) return false;
  if (F.category.length && !F.category.includes(a.category || '')) return false;
  if (F.impact.length && !F.impact.includes(a.impact)) return false;
  if (F.quick === 'high-open' && !(a.impact === 'High' && a.status === 'Open')) return false;
  if (F.quick === 'unlinked' && users.get(a.id).length) return false;
  return true;
}

// Register order for S.asmSort. Status and impact follow their picklist order (Open -> Retired,
// Low -> High) rather than the alphabet; ids compare numerically (A-2 before A-10); blanks sort last.
function asmSorted(list, users) {
  const { key, dir } = S.asmSort;
  const o = asmOpts();
  const rank = (arr, v) => { const i = arr.indexOf(v); return i < 0 ? arr.length : i; };
  const val = (a) => {
    if (key === 'status') return rank(o.statuses, a.status);
    if (key === 'impact') return rank(o.impacts, a.impact);
    if (key === 'links') return users.get(a.id).length;
    return String(a[key] || '');
  };
  const byId = (x, y) => x.id.localeCompare(y.id, undefined, { numeric: true });
  return [...list].sort((x, y) => {
    const a = val(x), b = val(y);
    if (typeof a === 'string' && (a === '') !== (b === '')) return a === '' ? 1 : -1;
    const c = typeof a === 'number' ? a - b : a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' });
    return c * dir || byId(x, y); // ties keep id order
  });
}

// Multi-select filter: a button summarising the ticked values and a pop-up list of check-boxes.
// The value '' stands for "(none)", e.g. assumptions without a category.
let mselOpen = null; // key of the open pop-up, kept open across re-renders while ticking
function multiFilter(key, label, plural, values) {
  const cur = S.asmFilter[key];
  const name = (v) => (v === '' ? '(none)' : v);
  const summary = !cur.length ? `All ${plural}` : cur.length <= 2 ? cur.map(name).join(', ') : `${cur.length} ${plural}`;
  const open = mselOpen === key;
  return `<div class="msel ${cur.length ? 'active' : ''}" data-msel="${key}">
    <button type="button" class="msel-btn" aria-haspopup="true" aria-expanded="${open}" title="${esc(label)} filter${cur.length ? ': ' + cur.map(name).join(', ') : ''}"><span>${esc(summary)}</span><span class="msel-caret" aria-hidden="true">▾</span></button>
    <div class="msel-pop" role="group" aria-label="${esc(label)} filter" ${open ? '' : 'hidden'}>
      ${values.map((v) => `<label class="msel-opt"><input type="checkbox" value="${esc(v)}" ${cur.includes(v) ? 'checked' : ''}> ${esc(name(v))}</label>`).join('') || '<div class="muted msel-opt">Nothing to filter</div>'}
      <div class="msel-foot"><button type="button" data-msel-all>All</button><button type="button" data-msel-none ${cur.length ? '' : 'disabled'}>Clear</button></div>
    </div></div>`;
}

function bindMultiFilters(root) {
  $$('[data-msel]', root).forEach((m) => {
    const key = m.dataset.msel;
    const pop = $('.msel-pop', m);
    const set = (vals, focusVal) => {
      S.asmFilter[key] = vals;
      mselOpen = key;
      renderMain();
      const again = $(`[data-msel="${key}"]`);
      (focusVal !== undefined ? $(`input[value="${CSS.escape(focusVal)}"]`, again) : $('.msel-btn', again))?.focus();
    };
    $('.msel-btn', m).addEventListener('click', () => {
      mselOpen = mselOpen === key ? null : key;
      $$('.msel-pop').forEach((x) => { x.hidden = x !== pop || mselOpen !== key; });
      $$('.msel-btn').forEach((b) => b.setAttribute('aria-expanded', String(b.closest('.msel') === m && mselOpen === key)));
      if (mselOpen === key) $('input', pop)?.focus();
    });
    $$('input[type=checkbox]', pop).forEach((cb) => cb.addEventListener('change', () =>
      set($$('input[type=checkbox]', pop).filter((x) => x.checked).map((x) => x.value), cb.value)));
    // "All" = no restriction (same as nothing ticked); "Clear" also empties it.
    $('[data-msel-all]', pop).addEventListener('click', () => set([]));
    $('[data-msel-none]', pop).addEventListener('click', () => set([]));
  });
}
// Close an open filter pop-up when clicking elsewhere or pressing Escape.
document.addEventListener('mousedown', (e) => {
  if (mselOpen && !e.target.closest?.('.msel')) {
    mselOpen = null;
    $$('.msel-pop').forEach((x) => { x.hidden = true; });
    $$('.msel-btn').forEach((b) => b.setAttribute('aria-expanded', 'false'));
  }
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && mselOpen) {
    const btn = $(`[data-msel="${mselOpen}"] .msel-btn`);
    mselOpen = null;
    $$('.msel-pop').forEach((x) => { x.hidden = true; });
    btn?.setAttribute('aria-expanded', 'false');
    btn?.focus();
  }
});

function renderRegister(users) {
  const body = $('#asmBody');
  const list = asmList();
  const o = asmOpts();
  const F = S.asmFilter;
  const cats = [...new Set(list.map((a) => a.category).filter(Boolean))].sort();
  const shown = asmSorted(list.filter((a) => asmVisible(a, users)), users);
  const { key: sk, dir: sd } = S.asmSort;
  const th = (key, label) => `<th aria-sort="${sk === key ? (sd > 0 ? 'ascending' : 'descending') : 'none'}"><button type="button" class="asm-sort ${sk === key ? 'on' : ''}" data-sort="${key}" title="Sort by ${label.toLowerCase()}">${label}<span class="asm-sort-ico" aria-hidden="true">${sk === key ? (sd > 0 ? '▲' : '▼') : '↕'}</span></button></th>`;
  const sel = asmById(S.asmSel);
  const chips = (a) => {
    const cs = users.get(a.id);
    if (!cs.length) return '<span class="muted">Not linked</span>';
    return cs.slice(0, 4).map((c) => `<a class="asm-chip" data-goto="${esc(c.id)}" title="${esc(pathTo(c.id).slice(1).map((p) => p.name).join(' / '))}">${esc(c.name)}</a>`).join('') +
      (cs.length > 4 ? `<span class="muted">+${cs.length - 4} more</span>` : '');
  };
  body.innerHTML = `<div class="asm-layout ${sel ? 'with-panel' : ''}">
    <div class="card asm-reg">
      <div class="asm-filters">
        <input type="search" id="asmFind" placeholder="Filter assumptions…" value="${esc(F.text)}" aria-label="Filter assumptions">
        ${multiFilter('status', 'Status', 'statuses', o.statuses)}
        ${multiFilter('category', 'Category', 'categories', [...cats, ...(list.some((a) => !a.category) ? [''] : [])])}
        ${multiFilter('impact', 'Impact', 'impacts', o.impacts)}
        ${asmFiltered(F) ? '<button data-asm-clear>Clear filters</button>' : ''}
        <span class="muted asm-shown">${shown.length} of ${list.length}</span>
      </div>
      ${list.length ? `<div class="table-scroll"><table class="asm-table">
        <thead><tr>${th('id', 'ID')}${th('statement', 'Assumption')}${th('category', 'Category')}${th('status', 'Status')}${th('impact', 'Impact')}${th('links', 'Linked components')}</tr></thead>
        <tbody>${shown.map((a) => `<tr data-asm="${esc(a.id)}" class="${a.id === S.asmSel ? 'selected' : ''} ${a.status === 'Retired' ? 'retired' : ''}" tabindex="0">
          <td class="asm-idc">${esc(a.id)}</td>
          <td class="asm-stmt">${a.statement ? esc(a.statement) : '<span class="muted">(no statement yet)</span>'}${a.impact_notes ? `<div class="asm-note">If wrong: ${esc(a.impact_notes)}</div>` : ''}</td>
          <td>${esc(a.category || '')}</td><td>${asmPill(a)}</td><td>${asmImpact(a)}</td>
          <td class="asm-links-cell"><div class="asm-chips">${chips(a)}</div></td></tr>`).join('') || '<tr><td colspan="6" class="muted" style="text-align:center;padding:18px">No assumptions match the filters.</td></tr>'}</tbody>
      </table></div>` : `<div class="empty" style="padding:36px 20px">No assumptions yet. Add one with <b>＋ New assumption</b>, or from a component's <b>Assumptions</b> section.</div>`}
    </div>
    ${sel ? `<aside class="card asm-panel" id="asmPanel">${asmPanelHtml(sel, users)}</aside>` : ''}
  </div>`;

  const refilter = () => { const p = $('#asmFind').selectionStart;
    renderRegister(users);
    const f = $('#asmFind');
    f.focus();
    f.setSelectionRange(p, p); };
  $('#asmFind', body).addEventListener('input', (e) => { F.text = e.target.value; refilter(); });
  $$('[data-sort]', body).forEach((b) => b.addEventListener('click', () => {
    const key = b.dataset.sort;
    // first click: ascending, except impact and links which are most useful highest-first
    S.asmSort = S.asmSort.key === key ? { key, dir: -S.asmSort.dir } : { key, dir: key === 'impact' || key === 'links' ? -1 : 1 };
    renderRegister(users);
    $(`[data-sort="${key}"]`)?.focus();
  }));
  bindMultiFilters(body);
  $('[data-asm-clear]', body)?.addEventListener('click', () => { S.asmFilter = asmNoFilter();
    renderMain(); });
  $$('[data-goto]', body).forEach((a) => a.addEventListener('click', (e) => { e.stopPropagation();
    select(a.dataset.goto); }));
  $$('tr[data-asm]', body).forEach((tr) => {
    const pick = () => { S.asmSel = S.asmSel === tr.dataset.asm ? null : tr.dataset.asm;
      renderRegister(users); };
    tr.addEventListener('click', pick);
    tr.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault();
        pick(); } });
  });
  if (sel) bindAsmPanel(sel, users);
}

function asmPanelHtml(a, users) {
  const o = asmOpts();
  const cats = [...new Set([...(o.categories || []), ...asmList().map((x) => x.category).filter(Boolean)])];
  const sel = (key, opts) => `<select data-af="${key}">${opts.map((v) => `<option ${v === a[key] ? 'selected' : ''}>${esc(v)}</option>`).join('')}${opts.includes(a[key]) ? '' : `<option selected>${esc(a[key])}</option>`}</select>`;
  const linked = new Set(users.get(a.id).map((c) => c.id));
  const rows = [];
  const walk = (n, d) => {
    if (n.type === 'group') {
      const cs = componentsUnder(n);
      if (!cs.length) return;
      const k = cs.filter((c) => linked.has(c.id)).length;
      rows.push(`<label class="asm-tree-row grp" style="padding-left:${d * 14}px"><input type="checkbox" data-alink-group="${esc(n.id)}" ${k && k === cs.length ? 'checked' : ''} ${k && k < cs.length ? 'data-indet' : ''}> ${esc(n.id === ROOT ? 'All components' : n.name)} <span class="muted">${k}/${cs.length}</span></label>`);
      n.children.forEach((c) => walk(c, d + 1));
    } else {
      rows.push(`<label class="asm-tree-row" style="padding-left:${d * 14}px"><input type="checkbox" data-alink="${esc(n.id)}" ${linked.has(n.id) ? 'checked' : ''}> ${esc(n.name)}</label>`);
    }
  };
  walk(rootNode(), 0);
  return `<div class="asm-panel-head"><b>${esc(a.id)}</b>${asmPill(a)}<span class="spacer"></span><button data-asm-close title="Close" aria-label="Close">✕</button></div>
    <div class="field"><label class="lbl"><span>Statement${asmTip('statement', 'Statement')}</span></label><textarea data-af="statement" rows="3" placeholder="What is being assumed?">${esc(a.statement)}</textarea></div>
    <div class="field"><label class="lbl"><span>Category${asmTip('category', 'Category')}</span></label><input data-af="category" list="asmCats" value="${esc(a.category || '')}" placeholder="e.g. Reuse"><datalist id="asmCats">${cats.map((c) => `<option value="${esc(c)}">`).join('')}</datalist></div>
    <div class="asm-two">
      <div class="field"><label class="lbl"><span>Status${asmTip('status', 'Status')}</span></label>${sel('status', o.statuses)}</div>
      <div class="field"><label class="lbl"><span>Impact if wrong${asmTip('impact', 'Impact if wrong')}</span></label>${sel('impact', o.impacts)}</div>
    </div>
    <div class="field"><label class="lbl"><span>What changes if it's wrong${asmTip('impact_notes', 'Impact notes')}</span></label><textarea data-af="impact_notes" rows="2" placeholder="Effect on the estimate">${esc(a.impact_notes || '')}</textarea></div>
    <div class="field"><label class="lbl"><span>Linked components (${linked.size})${asmTip('links', 'Linked components')}</span></label><div class="asm-tree">${rows.join('') || '<div class="muted">No components in the project.</div>'}</div></div>
    <button class="danger" data-asm-del>Delete assumption</button>`;
}

function bindAsmPanel(a, users) {
  const panel = $('#asmPanel');
  $$('[data-indet]', panel).forEach((cb) => { cb.indeterminate = true; });
  $('[data-asm-close]', panel).addEventListener('click', () => { S.asmSel = null;
    renderRegister(users); });
  // Text fields update in place (no re-render, so typing keeps focus); selects re-render.
  $$('[data-af]', panel).forEach((f) => {
    const key = f.dataset.af;
    const isSel = f.tagName === 'SELECT';
    f.addEventListener(isSel ? 'change' : 'input', () => {
      const v = isSel ? f.value : f.value.replace(/^\s+/, '');
      mutate(() => { if (v.trim() || key === 'statement' || isSel) a[key] = v;
        else delete a[key]; }, { tree: key === 'status' || key === 'statement', coalesce: isSel ? null : 'asm' + a.id + key });
      if (isSel) renderMain();
      else {
        const row = $(`tr[data-asm="${CSS.escape(a.id)}"]`);
        if (row && key === 'statement') $('.asm-stmt', row).firstChild.textContent = v || '(no statement yet)';
        if (row && key === 'category') row.children[2].textContent = v;
        if (row && key === 'impact_notes') {
          const cell = $('.asm-stmt', row);
          let note = $('.asm-note', cell);
          if (v.trim() && !note) { note = document.createElement('div');
            note.className = 'asm-note';
            cell.append(note); }
          if (note) v.trim() ? (note.textContent = 'If wrong: ' + v) : note.remove();
        }
      }
    });
  });
  const relink = (ids, on) => {
    mutate(() => { ids.forEach((id) => asmSetLink(getNode(id), a.id, on)); });
    renderMain();
  };
  $$('[data-alink]', panel).forEach((cb) => cb.addEventListener('change', () => relink([cb.dataset.alink], cb.checked)));
  $$('[data-alink-group]', panel).forEach((cb) => cb.addEventListener('change', () =>
    relink(componentsUnder(getNode(cb.dataset.alinkGroup)).map((c) => c.id), cb.checked)));
  $('[data-asm-del]', panel).addEventListener('click', () => {
    const n = users.get(a.id).length;
    if (!confirm(`Delete ${a.id}${n ? ` and unlink it from ${n} component${n === 1 ? '' : 's'}` : ''}?`)) return;
    mutate(() => asmDelete(a.id));
    S.asmSel = null;
    renderMain();
  });
}

function renderMatrix(users) {
  const body = $('#asmBody');
  const F = S.asmFilter;
  const cols = asmList().filter((a) => asmVisible(a, users) && (F.showRetired || a.status !== 'Retired'));
  const bareOnly = F.quick === 'bare';
  const rows = [];
  const walk = (n, d) => {
    const isGroup = n.type === 'group';
    const cs = isGroup ? componentsUnder(n) : [n];
    if (isGroup && !cs.length && n.id !== ROOT) return;
    if (bareOnly && !cs.some((c) => !asmLinks(c).some(asmById))) return;
    // "Hide groups": no group rows (or the All components row); every component listed flat, collapse ignored.
    if (isGroup && S.mxHideGroups) return n.children.forEach((c) => walk(c, d));
    const open = isGroup && !S.mxClosed.has(n.id);
    const cells = cols.map((a) => {
      const label = `${a.id} – ${n.id === ROOT ? 'all components' : n.name}`;
      if (!isGroup) {
        const on = asmLinks(n).includes(a.id);
        return `<td><button class="mx ${on ? 'on' : ''} ${on && asmInvalid(a) ? 'bad' : ''}" data-mx="${esc(n.id)}" data-a="${esc(a.id)}" aria-pressed="${on}" aria-label="Link ${esc(label)}"></button></td>`;
      }
      const k = cs.filter((c) => asmLinks(c).includes(a.id)).length;
      return `<td><button class="mx grp ${k === 0 ? '' : k === cs.length ? 'all' : 'some'}" data-mxg="${esc(n.id)}" data-a="${esc(a.id)}" aria-label="${esc(label)}: ${k} of ${cs.length} linked">${k ? `${k}/${cs.length}` : ''}</button></td>`;
    }).join('');
    const total = isGroup ? '' : asmLinks(n).filter(asmById).length;
    rows.push(`<tr class="${isGroup ? 'grp' : 'comp'} ${n.id === ROOT ? 'root' : ''}">
      <th class="mx-name"><div style="padding-left:${d * 14}px">${isGroup && n.id !== ROOT ? `<span class="twisty ${open ? 'open' : ''}" data-mxt="${esc(n.id)}">${ICONS.chevron}</span>` : '<span class="twisty"></span>'}<a data-goto="${esc(n.id)}" title="${esc(pathTo(n.id).slice(1).map((p) => p.name).join(' / ') || n.name)}">${esc(n.id === ROOT ? 'All components' : n.name)}</a></div></th>
      ${cells}<td class="mx-total ${!isGroup && !total ? 'none' : ''}">${isGroup ? '' : total || '0'}</td></tr>`);
    if (isGroup && (open || n.id === ROOT)) n.children.forEach((c) => walk(c, d + 1));
  };
  walk(rootNode(), 0);
  const retired = asmList().filter((a) => a.status === 'Retired').length;
  body.innerHTML = `<div class="card asm-mx-card">
    <div class="asm-filters">
      <input type="search" id="asmFind" placeholder="Filter assumptions…" value="${esc(F.text)}" aria-label="Filter assumptions">
      ${retired ? `<label class="muted"><input type="checkbox" id="mxRetired" ${F.showRetired ? 'checked' : ''}> Show ${retired} retired</label>` : ''}
      <label class="muted"><input type="checkbox" id="mxHideGroups" ${S.mxHideGroups ? 'checked' : ''}> Hide groups</label>
      ${asmFiltered(F) ? '<button data-asm-clear>Clear filters</button>' : ''}
      <span class="muted asm-shown">Click a cell to link or unlink.${S.mxHideGroups ? '' : ' A group\'s cell does all of its components.'}</span>
    </div>
    ${cols.length ? `<div class="mx-scroll"><table class="asm-matrix">
      <thead><tr><th class="mx-corner">Component</th>${cols.map((a) => `<th class="mx-col st-${asmSlug(a.status)}" data-mxc="${esc(a.id)}" title="${esc(`${a.id} [${a.status} · ${a.impact} impact]\n${a.statement}`)}"><span>${esc(a.id)}</span></th>`).join('')}<th class="mx-total" title="Assumptions linked to the component">Σ</th></tr></thead>
      <tbody>${rows.join('')}</tbody>
      <tfoot><tr><th class="mx-name">Components linked</th>${cols.map((a) => `<td class="mx-total ${users.get(a.id).length ? '' : 'none'}">${users.get(a.id).length}</td>`).join('')}<td></td></tr></tfoot>
    </table></div>` : `<div class="empty" style="padding:36px 20px">${asmList().length ? 'No assumptions match the filters.' : 'No assumptions yet. Add one with <b>＋ New assumption</b>.'}</div>`}
  </div>`;
  $('#asmFind', body).addEventListener('input', (e) => { F.text = e.target.value;
    const p = e.target.selectionStart;
    renderMatrix(users);
    const f = $('#asmFind');
    f.focus();
    f.setSelectionRange(p, p); });
  $('#mxRetired', body)?.addEventListener('change', (e) => { F.showRetired = e.target.checked;
    renderMatrix(users); });
  $('#mxHideGroups', body).addEventListener('change', (e) => {
    S.mxHideGroups = e.target.checked;
    try { localStorage.setItem('holchin-mx-hide-groups', S.mxHideGroups ? '1' : ''); } catch (_) { /* ignore */ }
    renderMatrix(users);
    $('#mxHideGroups')?.focus();
  });
  $('[data-asm-clear]', body)?.addEventListener('click', () => { S.asmFilter = asmNoFilter();
    renderMain(); });
  $$('[data-goto]', body).forEach((a) => a.addEventListener('click', () => select(a.dataset.goto)));
  $$('[data-mxt]', body).forEach((t) => t.addEventListener('click', () => {
    const id = t.dataset.mxt;
    S.mxClosed.has(id) ? S.mxClosed.delete(id) : S.mxClosed.add(id);
    renderMatrix(users);
  }));
  $$('[data-mxc]', body).forEach((th) => th.addEventListener('click', () => openAssumptions(th.dataset.mxc)));
  const keepScroll = (fn) => { const sc = $('.mx-scroll', body),
      x = sc?.scrollLeft;
    fn();
    renderMain();
    const sc2 = $('.mx-scroll');
    if (sc2) sc2.scrollLeft = x; };
  $$('[data-mx]', body).forEach((b) => b.addEventListener('click', () => keepScroll(() => mutate(() =>
    asmSetLink(getNode(b.dataset.mx), b.dataset.a, b.getAttribute('aria-pressed') !== 'true')))));
  $$('[data-mxg]', body).forEach((b) => b.addEventListener('click', () => keepScroll(() => {
    const cs = componentsUnder(getNode(b.dataset.mxg));
    const all = cs.every((c) => asmLinks(c).includes(b.dataset.a));
    mutate(() => cs.forEach((c) => asmSetLink(c, b.dataset.a, !all)));
  })));
}

// ----------------------------------------------------------------------- component editor section
function asmSectionHtml(n, open) {
  const ids = asmLinks(n);
  const rows = ids.map((id) => {
    const a = asmById(id);
    if (!a) return '';
    return `<div class="asm-link ${asmInvalid(a) ? 'bad' : ''}"><button type="button" class="asm-id" data-asm-open="${esc(a.id)}" title="Open in the assumptions register">${esc(a.id)}</button><span class="asm-text">${a.statement ? esc(a.statement) : '<span class="muted">(no statement yet)</span>'}</span>${asmPill(a)}<button type="button" data-asm-unlink="${esc(a.id)}" title="Unlink from this component" aria-label="Unlink ${esc(a.id)}">✕</button></div>`;
  }).join('');
  const bad = ids.map(asmById).filter(asmInvalid);
  return `<details class="section" data-sec="Assumptions" ${open ? 'open' : ''}><summary>${sectionTitle('Assumptions')}<span class="count">${ids.length || ''}</span></summary><div class="fields">
    ${bad.length ? `<div class="warn" style="margin:0">${bad.map((a) => esc(a.id)).join(', ')} ${bad.length === 1 ? 'is' : 'are'} invalidated: revisit this estimate.</div>` : ''}
    <div class="asm-links">${rows || '<div class="help">No assumptions linked.</div>'}</div>
    <div class="asm-add-row"><div class="asm-add"><input id="asmAdd" placeholder="Link an assumption, or type a new one…" autocomplete="off" role="combobox" aria-expanded="false" aria-controls="asmSuggest" aria-label="Link or create an assumption">
      <div class="asm-suggest" id="asmSuggest" role="listbox" hidden></div></div>
      <button type="button" class="primary asm-plus" data-asm-plus title="Add a new assumption to this component: the text typed, or a blank one to fill in" aria-label="Add a new assumption">＋</button></div>
    <div class="help"><a data-asm-open="">Open the assumptions dashboard</a></div>
  </div></details>`;
}

// Group / project view: assumptions rolled up from the components underneath (links live on components only).
// The project root lists the whole register, including assumptions nothing links to yet.
let asmRollupOpen = true;
function renderAsmRollup(g) {
  const box = $('#asmBox');
  if (!box) return;
  const isRoot = g.id === ROOT;
  const comps = componentsUnder(g);
  const users = new Map(asmList().map((a) => [a.id, comps.filter((c) => asmLinks(c).includes(a.id))]));
  const shown = asmList().filter((a) => isRoot || users.get(a.id).length);
  const bad = shown.filter((a) => asmInvalid(a) && users.get(a.id).length);
  const bare = comps.filter((c) => !asmLinks(c).some(asmById));
  const chips = (cs) => cs.length ? cs.map((c) => `<a class="asm-chip" data-goto="${esc(c.id)}" title="${esc(pathTo(c.id).slice(1).map((p) => p.name).join(' / '))}">${esc(c.name)}</a>`).join('') :
    '<span class="muted">Not linked</span>';
  const rows = shown.map((a) => `<div class="asm-roll ${asmInvalid(a) && users.get(a.id).length ? 'bad' : ''} ${a.status === 'Retired' ? 'retired' : ''}">
      <button type="button" class="asm-id" data-asm-open="${esc(a.id)}" title="Open in the assumptions register">${esc(a.id)}</button>
      <span class="asm-text" title="${esc(a.statement)}">${a.statement ? esc(a.statement) : '<span class="muted">(no statement yet)</span>'}</span>
      ${asmPill(a)}${asmImpact(a)}
      <span class="asm-count" title="Components in this ${isRoot ? 'project' : 'group'} linked to it">${users.get(a.id).length}/${comps.length}</span>
      <span class="asm-chips">${chips(users.get(a.id))}</span></div>`).join('');
  box.innerHTML = `<details class="section" data-sec="Assumptions" ${asmRollupOpen ? 'open' : ''}><summary>${sectionTitle('Assumptions')}<span class="count">${shown.length}${isRoot ? '' : ` from ${comps.length} component${comps.length === 1 ? '' : 's'}`}</span></summary><div class="fields">
    ${bad.map((a) => `<div class="warn" style="margin:0"><b>${esc(a.id)}</b> is invalidated but still linked to ${users.get(a.id).map((c) => esc(c.name)).join(', ')}: revisit ${users.get(a.id).length === 1 ? 'that estimate' : 'those estimates'}.</div>`).join('')}
    <div class="asm-links">${rows || `<div class="help">${isRoot ? 'No assumptions yet.' : 'None of the components in this group have assumptions linked.'}</div>`}</div>
    <div class="help">${bare.length && comps.length ? `${bare.length} of ${comps.length} components have no assumptions linked. ` : ''}Assumptions are linked on each component, or in bulk from the <a data-asm-open="">assumptions dashboard</a>.</div>
  </div></details>`;
  $('details', box).addEventListener('toggle', (e) => { asmRollupOpen = e.target.open; });
  $$('[data-goto]', box).forEach((a) => a.addEventListener('click', () => select(a.dataset.goto)));
  $$('[data-asm-open]', box).forEach((b) => b.addEventListener('click', () =>
    openAssumptions(b.dataset.asmOpen || null, b.dataset.asmOpen ? null : (isRoot ? 'register' : 'matrix'))));
}

function bindAsmSection(ed, n) {
  $$('[data-asm-open]', ed).forEach((b) => b.addEventListener('click', () => openAssumptions(b.dataset.asmOpen || null, b.dataset.asmOpen ? null : 'register')));
  $$('[data-asm-unlink]', ed).forEach((b) => b.addEventListener('click', () =>
    mutate(() => asmSetLink(n, b.dataset.asmUnlink, false), { main: true })));
  const inp = $('#asmAdd', ed),
    box = $('#asmSuggest', ed);
  let items = [],
    active = 0;
  const show = () => {
    const q = inp.value.trim();
    const ql = q.toLowerCase();
    const linked = new Set(asmLinks(n));
    items = asmList().filter((a) => !linked.has(a.id) &&
      (!ql || a.id.toLowerCase().includes(ql) || (a.statement || '').toLowerCase().includes(ql))).slice(0, 8)
      .map((a) => ({ id: a.id, html: `<b>${esc(a.id)}</b> ${esc(a.statement || '(no statement yet)')} ${asmPill(a)}` }));
    if (q && !asmList().some((a) => (a.statement || '').trim().toLowerCase() === ql))
      items.push({ create: q, html: `＋ Create <b>“${esc(q)}”</b> as a new assumption` });
    active = Math.min(active, Math.max(0, items.length - 1));
    box.innerHTML = items.map((it, i) => `<div class="asm-opt ${i === active ? 'active' : ''}" role="option" data-i="${i}" aria-selected="${i === active}">${it.html}</div>`).join('') ||
      `<div class="asm-opt muted">${asmList().length ? 'All assumptions are already linked. Type to create a new one.' : 'Type an assumption to create it.'}</div>`;
    box.hidden = false;
    inp.setAttribute('aria-expanded', 'true');
  };
  const hide = () => { box.hidden = true;
    inp.setAttribute('aria-expanded', 'false'); };
  const pick = (it) => {
    if (!it) return;
    renderEditor.open.Assumptions = true;
    renderEditor.focusAsm = true;
    mutate(() => asmSetLink(n, it.create !== undefined ? asmCreate(it.create).id : it.id, true), { main: true });
  };
  // "+": add the typed text as an assumption (linking an existing one with exactly that wording rather
  // than duplicating it). With nothing typed, add a blank one and open it in the register to fill in.
  $('[data-asm-plus]', ed).addEventListener('click', () => {
    const q = inp.value.trim();
    if (q) {
      const same = asmList().find((a) => (a.statement || '').trim().toLowerCase() === q.toLowerCase());
      return pick(same ? { id: same.id } : { create: q });
    }
    let a;
    mutate(() => { a = asmCreate('');
      asmSetLink(n, a.id, true); });
    S.asmFilter = asmNoFilter();
    openAssumptions(a.id);
    $('#asmPanel [data-af=statement]')?.focus();
  });
  inp.addEventListener('input', () => { active = 0; show(); });
  inp.addEventListener('focus', show);
  inp.addEventListener('blur', () => setTimeout(hide, 120));
  inp.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (box.hidden) return show();
      active = (active + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % Math.max(1, items.length);
      show();
    } else if (e.key === 'Enter') { e.preventDefault();
      pick(items[active]); } else if (e.key === 'Escape') hide();
  });
  box.addEventListener('mousedown', (e) => {
    const o = e.target.closest('[data-i]');
    if (!o) return;
    e.preventDefault();
    pick(items[+o.dataset.i]);
  });
  if (renderEditor.focusAsm) { renderEditor.focusAsm = false;
    inp.focus(); }
}

// ======================================================================= component editor
function renderEditor(n) {
  const ed = $('#editor');
  const attrs = n.attributes = n.attributes || {};
  const sections = new Map();
  for (const p of S.schema) {
    if (!sections.has(p.section)) sections.set(p.section, []);
    sections.get(p.section).push(p);
  }
  const known = new Set(S.schema.map((p) => p.key));
  const custom = Object.keys(attrs).filter((k) => !known.has(k));
  const openState = renderEditor.open || (renderEditor
.open = { 'General': true, 'Safety & certification': true, 'Direct effort': true, 'Existing baseline': true,
    'Modification of existing': true, 'New development': true, 'Assumptions': true });
  let html = '';
  for (const [sec, params] of sections) {
    html +=
      `<details class="section" data-sec="${esc(sec)}" ${openState[sec] ? 'open' : ''}><summary>${sectionTitle(sec)}<span class="count">${sectionSummary(sec, attrs)}</span></summary><div class="fields">` +
      params.map((p) => fieldHtml(p, attrs[p.key])).join('') + '</div></details>';
  }
  html += `<details class="section" data-sec="Custom attributes" ${openState['Custom attributes'] ? 'open' : ''}><summary>${sectionTitle('Custom attributes')}<span class="count">${custom.length || ''}</span></summary><div class="fields">
    <div class="help" style="margin-top:-4px">Free-form fields saved with the component in the YAML file.</div>
    ${custom.map((k) => `<div class="custom-row" data-ckey="${esc(k)}"><input value="${esc(k)}" data-cname aria-label="Field name"><input value="${esc(typeof attrs[k] === 'object' ? JSON.stringify(attrs[k]) : attrs[k] ?? '')}" data-cval aria-label="Field value"><button data-cdel title="Remove field" aria-label="Remove field">✕</button></div>`).join('')}
    <div class="custom-row"><input id="newCKey" placeholder="field name"><input id="newCVal" placeholder="value"><button id="addCustom" title="Add field" aria-label="Add field">＋</button></div>
  </div></details>`;
  ed.innerHTML = html;

  $$('details.section', ed).forEach((d) => d.addEventListener('toggle', () => { openState[d.dataset.sec] = d.open; }));
  const set = (key, val) => {
    mutate(() => { attrs[key] = val; }, { coalesce: n.id + key, tree: false });
    if (DEPENDENCIES().has(key)) applyConditions(ed, attrs);
  };
  applyConditions(ed, attrs);
  // Assumptions sit full width under the KPI summary rather than in the form.
  const asmBox = $('#asmBox');
  asmBox.innerHTML = asmSectionHtml(n, openState.Assumptions);
  $('details', asmBox).addEventListener('toggle', (e) => { openState.Assumptions = e.target.open; });
  bindAsmSection(asmBox, n);
  for (const p of S.schema) {
    const f = $(`.field[data-key="${CSS.escape(p.key)}"]`, ed);
    if (!f) continue;
    if (p.type === 'standards') { bindStandards(f, n, p.key); continue; }
    if (p.type === 'tri' || p.type === 'tri_percent') {
      const inputs = $$('input[data-k]', f);
      const upd = () => {
        const v = {};
        inputs.forEach((i) => { v[i.dataset.k] = i.value === '' ? 0 : +i.value; });
        const bad = !(v.low <= v.likely && v.likely <= v.high);
        inputs.forEach((i) => i.classList.toggle('bad', bad));
        $('svg', f).outerHTML = triSvg(v);
        $('.pert-note', f).innerHTML = triNote(v, p);
        set(p.key, v);
        refreshSummary(ed, p.section, attrs);
      };
      inputs.forEach((i) => i.addEventListener('input', upd));
      $('[data-spread]', f)?.addEventListener('click', () => {
        const lk = +inputs[1].value || 0;
        const pct = p.type === 'tri_percent';
        const sp = S.settings.spread;
        inputs[0].value = round(Math.max(0, lk * sp.low));
        inputs[2].value = round(pct ? Math.min(100, lk * sp.high) : lk * sp.high);
        upd();
      });
    } else {
      const inp = $('input,select,textarea', f);
      inp.addEventListener(p.type === 'select' ? 'change' : 'input', () => {
        let v = inp.value;
        if (['number', 'int', 'percent'].includes(p.type)) v = v === '' ? (p.default === null ? null : 0) : (p
          .type === 'int' ? Math.round(+v) : +v);
        set(p.key, v);
        refreshSummary(ed, p.section, attrs);
      });
    }
  }
  // custom attributes
  $$('.custom-row[data-ckey]', ed).forEach((row) => {
    const k = row.dataset.ckey;
    const parse = (s) => (s !== '' && !isNaN(+s) ? +s : s);
    $('[data-cval]', row).addEventListener('input', (e) => set(k, parse(e.target.value)));
    $('[data-cname]', row).addEventListener('change', (e) => {
      const nk = e.target.value.trim();
      if (!nk || nk === k || nk in attrs) { e.target.value = k; return; }
      mutate(() => { const v = attrs[k];
        delete attrs[k];
        attrs[nk] = v; }, { tree: false, main: true });
    });
    $('[data-cdel]', row).addEventListener('click', () => mutate(() => { delete attrs[k]; }, { tree: false,
      main: true }));
  });
  $('#addCustom', ed).addEventListener('click', () => {
    const k = $('#newCKey', ed).value.trim(),
      v = $('#newCVal', ed).value;
    if (!k) return toast('Enter a field name', true);
    if (known.has(k) || k in attrs) return toast('That field already exists', true);
    renderEditor.open['Custom attributes'] = true;
    mutate(() => { attrs[k] = v !== '' && !isNaN(+v) ? +v : v; }, { tree: false, main: true });
  });
}
const round = (v) => Math.round(v * 100) / 100;

// Keys that other parameters depend on via `requires`.
const DEPENDENCIES = () => new Set(S.schema.filter((p) => p.requires).map((p) => p.requires));
// Active unless it `requires` another attribute that is not > 0 (or, with `requires_value`, not equal to it).
const paramActive = (p, attrs) => !p.requires ||
  (p.requires_value !== undefined ? attrs[p.requires] === p.requires_value : (+attrs[p.requires] || 0) > 0);

// ----------------------------------------------------------------------- safety & certification standards
const STD_REGISTRY = () => (S.settings && S.settings.standards) || {};
const stdShort = (e) => `${STD_REGISTRY()[e.standard]?.name || e.standard} ${e.level}`;

function standardsHtml(list) {
  const reg = STD_REGISTRY();
  const rows = (Array.isArray(list) ? list : []).map((e, i) => {
    const std = reg[e.standard];
    const stdOpts = Object.entries(reg).map(([k, s]) =>
      `<option value="${esc(k)}" ${k === e.standard ? 'selected' : ''}>${esc(s.name || k)}</option>`).join('') +
      (std ? '' : `<option selected value="${esc(e.standard)}">${esc(e.standard)} (unknown)</option>`);
    const levels = std?.levels || {};
    const lvlOpts = Object.entries(levels).map(([k, l]) =>
      `<option value="${esc(k)}" ${k === String(e.level) ? 'selected' : ''}>${esc(l.label || k)} (×${l.effort?.likely ?? 1})</option>`).join('');
    const sups = Object.entries(std?.supplements || {}).map(([k, s]) =>
      `<label class="std-sup"><input type="checkbox" data-sup="${esc(k)}" ${(e.supplements || []).includes(k) ? 'checked' : ''}> ${esc(s.label || k)} (×${s.effort?.likely ?? 1})</label>`).join('');
    return `<div class="std-row" data-i="${i}">
      <select data-std aria-label="Standard">${stdOpts}</select>
      <select data-lvl aria-label="Level">${lvlOpts}</select>
      <button type="button" data-std-del title="Remove this standard" aria-label="Remove standard">✕</button>
      ${sups ? `<div class="std-sups">${sups}</div>` : ''}
      ${std?.source ? `<div class="std-src">${esc(std.source)}</div>` : ''}</div>`;
  }).join('');
  return `<div class="std-list">${rows || '<div class="help">None: no safety or certification standard applies.</div>'}</div>
    <button type="button" data-std-add style="margin-top:6px">＋ Add standard</button>`;
}

function bindStandards(f, n, key) {
  const attrs = n.attributes;
  const save = (fn) => mutate(() => {
    const list = (Array.isArray(attrs[key]) ? attrs[key] : []).map((e) => ({ ...e, supplements: [...(e.supplements || [])] }));
    fn(list);
    attrs[key] = list;
  }, { tree: true, main: true });
  const reg = STD_REGISTRY();
  $('[data-std-add]', f).addEventListener('click', () => save((list) => {
    const [k, std] = Object.entries(reg)[0] || [];
    if (!k) return toast('No standards are defined in Settings', true);
    const lv = Object.keys(std.levels || {});
    list.push({ standard: k, level: lv[lv.length - 1], supplements: [] }); // least stringent: pick the real level next
  }));
  $$('.std-row', f).forEach((row) => {
    const i = +row.dataset.i;
    $('[data-std]', row).addEventListener('change', (e) => save((list) => {
      const lv = Object.keys(reg[e.target.value]?.levels || {});
      list[i] = { standard: e.target.value, level: lv[lv.length - 1], supplements: [] };
    }));
    $('[data-lvl]', row).addEventListener('change', (e) => save((list) => { list[i].level = e.target.value; }));
    $('[data-std-del]', row).addEventListener('click', () => save((list) => { list.splice(i, 1); }));
    $$('[data-sup]', row).forEach((cb) => cb.addEventListener('change', () => save((list) => {
      const s = new Set(list[i].supplements || []);
      cb.checked ? s.add(cb.dataset.sup) : s.delete(cb.dataset.sup);
      list[i].supplements = [...s];
    })));
  });
}

// Drivers that a component's standards replace (e.g. DO-178C replaces 'reliability'): key -> "DO-178C B".
function replacedDrivers(attrs) {
  const out = {};
  for (const e of Array.isArray(attrs.standards) ? attrs.standards : []) {
    for (const d of STD_REGISTRY()[e.standard]?.replaces_drivers || []) if (!(d in out)) out[d] = stdShort(e);
  }
  return out;
}

// Hide & disable parameters whose `requires` attribute is not > 0, and hide a section
// when all of its fields are hidden. Stored values are kept; the model ignores them.
function applyConditions(ed, attrs) {
  for (const p of S.schema) {
    if (!p.requires) continue;
    const f = $(`.field[data-key="${CSS.escape(p.key)}"]`, ed);
    if (!f) continue;
    const on = paramActive(p, attrs);
    f.hidden = !on;
    $$('input,select,textarea,button', f).forEach((el) => { el.disabled = !on; });
  }
  // drivers covered by a safety standard are fixed at x1 so safety isn't counted twice
  const replaced = replacedDrivers(attrs);
  for (const p of S.schema) {
    if (!p.key.startsWith('mult_')) continue;
    const f = $(`.field[data-key="${CSS.escape(p.key)}"]`, ed);
    if (!f) continue;
    const by = replaced[p.key.slice(5)];
    const sel = $('select', f);
    sel.disabled = !!by;
    f.classList.toggle('replaced', !!by);
    let note = $('.replaced-note', f);
    if (by && !note) { note = document.createElement('div'); note.className = 'help replaced-note'; f.appendChild(note); }
    if (note) note.textContent = by ? `Set to ×1 by ${by}: the standard's multiplier covers it.` : '';
    if (note && !by) note.remove();
  }
  for (const d of $$('details.section[data-sec]', ed)) {
    const fields = $$('.field', d);
    d.hidden = fields.length > 0 && fields.every((f) => f.hidden);
  }
}

// True once any component has a size entered (used to show the welcome note on new projects).
function projectHasSize() {
  let any = false;
  const likely = (v) => (v && typeof v === 'object' ? +v.likely || 0 : +v || 0);
  forEachComponent((c) => {
    const a = c.attributes || {};
    if (likely(a.new_sloc) || likely(a.new_requirements) || likely(a.new_use_cases) || +a.existing_sloc > 0) any = true;
  });
  return any;
}

function settingsHead(key, label) {
  const { tip, anchor } = helpEntry('settings', key);
  return infoIcon(tip, label) + (anchor ? helpLink(anchor, `${label} (user guide)`) : '');
}

function sectionTitle(sec) {
  const { tip, anchor } = helpEntry('sections', sec);
  return `<span class="sec-title">${esc(sec)}${infoIcon(tip, sec)}${anchor ? helpLink(anchor, `${sec}: user guide`) : ''}</span>`;
}

function labelMark(p) {
  if (p.required) return ' <span class="req" title="Required">*</span>';
  if (p.optional) return ' <span class="opt">optional</span>';
  return '';
}

function fieldHtml(p, val) {
  const help = p.help ? `<div class="help">${esc(p.help)}</div>` : '';
  const unit = p.type === 'percent' ? '%' : p.unit || '';
  let ctl;
  if (p.type === 'standards') {
    return `<div class="field" data-key="${esc(p.key)}"><label class="lbl"><span>${esc(p.label)}${labelMark(p)}${infoIcon(p.tip, p.label)}</span></label>${standardsHtml(val)}${help}</div>`;
  }
  if (p.type === 'tri' || p.type === 'tri_percent') {
    const v = { low: 0, likely: 0, high: 0, ...(typeof val === 'object' && val ? val : { low: +val || 0, likely: +val ||
          0, high: +val || 0 }) };
    const max = p.type === 'tri_percent' ? 'max="100"' : '';
    const bad = !(v.low <= v.likely && v.likely <= v.high) ? 'bad' : '';
    ctl = `<div class="tri">${['low', 'likely', 'high'].map((k) => `<div><div class="sub">${k === 'likely' ? 'Most likely' : k}</div><input type="number" min="0" ${max} step="any" data-k="${k}" class="${bad}" value="${esc(v[k])}" aria-label="${esc(p.label)} ${k}"></div>`).join('')}${triSvg(v)}</div>
      <div class="pert-note">${triNote(v, p)}</div>`;
    return `<div class="field" data-key="${esc(p.key)}"><label class="lbl"><span>${esc(p.label)}${p.type === 'tri_percent' ? ' (%)' : unit ? ` (${esc(unit)})` : ''}${labelMark(p)}${infoIcon(p.tip, p.label)}</span><button data-spread type="button" style="padding:0 6px;font-size:11px" title="${esc(helpEntry('text', 'spread_button').tip || '')}">spread</button></label>${ctl}${help}</div>`;
  }
  if (p.type === 'select') {
    const opts = (p.options || []).slice();
    if (val != null && !opts.includes(val)) opts.push(val);
    ctl =
      `<select aria-label="${esc(p.label)}">${opts.map((o) => `<option value="${esc(o)}" ${o === val ? 'selected' : ''}>${esc(p.option_labels?.[o] ?? o)}${!(p.options || []).includes(o) ? ' (unknown)' : ''}</option>`).join('')}</select>`;
  } else if (p.type === 'textarea') {
    ctl = `<textarea aria-label="${esc(p.label)}">${esc(val ?? '')}</textarea>`;
  } else if (p.type === 'text') {
    ctl = `<input type="text" value="${esc(val ?? '')}" aria-label="${esc(p.label)}">`;
  } else {
    const attrs =
      `${p.min != null ? `min="${p.min}"` : ''} ${p.max != null ? `max="${p.max}"` : p.type === 'percent' ? 'max="100"' : ''} step="${p.step ?? (p.type === 'int' ? 1 : 'any')}"`;
    ctl =
      `<div class="unit-wrap"><input type="number" ${attrs} value="${val ?? ''}" placeholder="${p.default === null ? 'default' : ''}" aria-label="${esc(p.label)}">${unit ? `<span class="unit">${esc(unit)}</span>` : ''}</div>`;
  }
  return `<div class="field" data-key="${esc(p.key)}"><label class="lbl"><span>${esc(p.label)}${labelMark(p)}${infoIcon(p.tip, p.label)}</span></label>${ctl}${help}</div>`;
}

function triSvg(v) {
  const W = 64,
    H = 30;
  const lo = +v.low,
    m = +v.likely,
    hi = +v.high;
  if (!(hi > lo) || !(lo <= m && m <= hi))
  return `<svg width="${W}" height="${H}" aria-hidden="true"><line x1="4" x2="${W - 4}" y1="${H - 3}" y2="${H - 3}" stroke="var(--axis)"/><line x1="${W / 2}" x2="${W / 2}" y1="4" y2="${H - 3}" stroke="var(--series-1)" stroke-width="2"/></svg>`;
  const x = scale(lo, hi, 4, W - 4);
  return `<svg width="${W}" height="${H}" aria-hidden="true"><path d="M${x(lo)},${H - 3}L${x(m)},4L${x(hi)},${H - 3}Z"/></svg>`;
}

function triNote(v, p) {
  const pert = (+v.low + 4 * +v.likely + +v.high) / 6;
  const sd = (+v.high - +v.low) / 6;
  const u = p.type === 'tri_percent' ? '%' : '';
  return `PERT mean ${fmtN(pert, pert < 100 && pert % 1 ? 1 : 0)}${u} · σ≈${fmtN(sd, sd < 100 && sd % 1 ? 1 : 0)}${u}`;
}

function sectionSummary(sec, a) {
  const tri = (k) => { const v = a[k]; return v && typeof v === 'object' ? +v.likely || 0 : +v || 0; };
  if (sec === 'General') return esc([a.language, a.maturity].filter(Boolean).join(' · '));
  if (sec === 'Existing baseline') return a.existing_sloc ? fmtCompact(+a.existing_sloc) + ' SLOC' : '';
  if (sec === 'New development') return tri('new_sloc') ? fmtCompact(tri('new_sloc')) + ' SLOC' : tri(
    'new_requirements') ? fmtN(tri('new_requirements')) + ' reqs' : '';
  if (sec === 'Modification of existing') return tri('percent_code_modified') ? `CM ${tri('percent_code_modified')}%` :
    '';
  if (sec === 'Safety & certification') return esc((Array.isArray(a.standards) ? a.standards : []).map(stdShort).join(', '));
  if (sec === 'Direct effort') return tri('direct_effort_pm') ? fmtN(tri('direct_effort_pm'), 1) + ' PM' : '';
  return '';
}

function refreshSummary(ed, sec, attrs) {
  const d = $(`details[data-sec="${CSS.escape(sec)}"] .count`, ed);
  if (d) d.innerHTML = sectionSummary(sec, attrs);
}

// ======================================================================= modals
function openModal(html, onMount) {
  const bd = $('#modal'),
    m = $('.modal', bd);
  m.innerHTML = html;
  bd.hidden = false;
  const close = () => { bd.hidden = true;
    m.innerHTML = '';
    document.removeEventListener('keydown', onKey, true); };
  const onKey = (e) => { if (e.key === 'Escape') { e.stopPropagation();
      close(); } };
  document.addEventListener('keydown', onKey, true);
  bd.onclick = (e) => { if (e.target === bd) close(); };
  $$('[data-close]', m).forEach((b) => b.addEventListener('click', close));
  onMount?.(m, close);
  ($('[autofocus]', m) || $('input,button', m))?.focus();
}

function confirmDiscard() { return !S.dirty || confirm('You have unsaved changes. Discard them?'); }

async function doSave(path) {
  try {
    const snapshot = saveKey(S.project); // edits made while the save is in flight stay unsaved
    const r = await api('/api/save', { project: S.project, path: path || S.file });
    S.file = r.file;
    markSaved(snapshot);
    renderStatus();
    toast('Saved to ' + r.file);
    return true;
  } catch (e) { toast('Save failed: ' + e.message, true); return false; }
}

function saveAsDialog() {
  const def = S.file || ((S.project.project?.name || 'estimate').replace(/[^\w.-]+/g, '_') + '.yaml');
  openModal(`<header><h2>Save as</h2></header><div class="body">
    <div class="field"><label class="lbl">File path on this machine (relative paths are relative to where the server was started)</label>
    <input id="saPath" class="mono" value="${esc(def)}" autofocus></div>
    <p class="help">To save a copy elsewhere via the browser instead, use <b>Download</b>.</p></div>
    <footer><button data-close>Cancel</button><button class="primary" id="saGo">Save</button></footer>`, (m,
  close) => {
    const go = async () => { if (await doSave($('#saPath', m).value.trim())) close(); };
    $('#saGo', m).addEventListener('click', go);
    $('#saPath', m).addEventListener('keydown', (e) => { if (e.key === 'Enter') go(); });
  });
}

function openDialog() {
  if (!confirmDiscard()) return;
  openModal(`<header><h2>Open project</h2></header><div class="body">
    <div class="field"><label class="lbl">Open a YAML file from this machine by path (Save will write back to it)</label>
    <div style="display:flex;gap:8px"><input id="opPath" class="mono" placeholder="/path/to/project.yaml" value="${esc(S.file || '')}" autofocus><button class="primary" id="opGo">Open</button></div></div>
    <p class="help" style="margin:16px 0 6px">…or upload a file through the browser (you'll be asked for a path when saving):</p>
    <button id="opUpload">Choose file…</button></div>
    <footer><button data-close>Cancel</button></footer>`, (m, close) => {
    const go = async () => {
      try {
        const r = await api('/api/open', { path: $('#opPath', m).value.trim() });
        await loadProject(r.project, r.file);
        close();
        toast('Opened ' + r.file);
      } catch (e) { toast('Open failed: ' + e.message, true); }
    };
    $('#opGo', m).addEventListener('click', go);
    $('#opPath', m).addEventListener('keydown', (e) => { if (e.key === 'Enter') go(); });
    $('#opUpload', m).addEventListener('click', () => { close();
      $('#fileInput').click(); });
  });
}
async function importFile(file) {
  try {
    const text = await file.text();
    const r = await api('/api/parse', text, { raw: true });
    await loadProject(r.project, null);
    S.saved = null; // uploaded through the browser: not saved to a file yet
    refreshDirty();
    renderStatus();
    toast(`Loaded ${file.name} — use Save as to choose where to save`);
  } catch (e) { toast('Could not read YAML: ' + e.message, true); }
}
async function download() {
  try {
    const text = await api('/api/dump', S.project, { text: true });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([text], { type: 'text/yaml' }));
    a.download = (S.project.project?.name || 'estimate').replace(/[^\w.-]+/g, '_') + '.yaml';
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  } catch (e) { toast('Download failed: ' + e.message, true); }
}

// ----------------------------------------------------------------------- settings dialog
function settingsDialog() {
  const draft = clone(S.settings);
  draft.maturity.forEach((m) => (m._orig = m.name));
  draft.languages.forEach((l) => (l._orig = l.name));
  (draft.activities || []).forEach((a) => (a._orig = a.name));
  const multRows = Object.entries(draft.multipliers).map(([k, m]) => ({ _orig: k, key: k, label: m.label, default: m
      .default, options: Object.entries(m.options).map(([o, f]) => `${o}=${f}`).join(', ') }));
  let tab = 'general',
    yamlText = null,
    yamlDirty = false;
  const num = (path, label, step = 'any') => {
    const v = path.split('.').reduce((o, k) => o?.[k], draft);
    return `<div class="field"><label class="lbl"><span>${label}${infoIcon(helpEntry('settings', path).tip, label)}${helpEntry('settings', path).anchor ? helpLink(helpEntry('settings', path).anchor) : ''}</span></label><input type="number" step="${step}" data-path="${path}" value="${v ?? ''}"></div>`;
  };
  const body = () => {
    if (tab === 'general')
    return `
      <p class="help">${helpHtml('settings_intro')}</p>
      <h4>Cost & effort</h4><div class="grid-form">
        <div class="field"><label class="lbl">Currency symbol</label><input data-path="currency" value="${esc(draft.currency)}"></div>
        ${num('labour_rate_per_hour', 'Labour rate per hour')}${num('hours_per_pm', 'Hours per person-month')}
        ${num('effort.A', 'Effort coefficient A')}${num('effort.B', 'Effort exponent B (diseconomy of scale)')}
        ${num('schedule.C', 'Schedule coefficient C')}${num('schedule.D', 'Schedule exponent D')}</div>
      <p class="help">Effort PM = A × KESLOC<sup>B</sup> × multipliers. Schedule months = C × PM<sup>D</sup>.</p>
      <h4>Adaptation of existing code</h4><div class="grid-form">
        ${num('adaptation_weights.design', 'Design weight (DM)')}${num('adaptation_weights.code', 'Code weight (CM)')}${num('adaptation_weights.integration', 'Integration weight (IM)')}</div>
      <p class="help">Adapted ESLOC = existing SLOC × (wDM·DM + wCM·CM + wIM·IM).</p>
      <h4>Sizing conversions</h4><div class="grid-form">
        ${num('sizing.sloc_per_requirement', 'SLOC per requirement')}${num('sizing.sloc_per_use_case', 'SLOC per use case')}</div>
      <h4>Monte Carlo</h4><div class="grid-form">
        ${num('monte_carlo.iterations', 'Iterations', 1)}${num('monte_carlo.seed', 'Random seed', 1)}${num('monte_carlo.correlation', 'Correlation between components (0–1)')}</div>
      <p class="help">Correlation models common-cause risk: 0 treats components as independent (narrow roll-up), 1 makes them move together.</p>`;
    if (tab === 'maturity') return `<p class="help">Holchin growth: % growth from today's estimate to delivered size, by programme maturity. Applied separately to new and adapted code. <b>Defaults are illustrative — calibrate to your own growth data.</b></p>
      <table class="edit"><thead><tr><th>Maturity${settingsHead('maturity', 'Holchin growth')}</th><th colspan="3">New code growth % (low / likely / high)</th><th colspan="3">Adapted code growth % (low / likely / high)</th><th></th></tr></thead><tbody>
      ${draft.maturity.map((m, i) => `<tr data-i="${i}"><td><input data-f="name" value="${esc(m.name)}"></td>${['growth_new', 'growth_reused'].map((g) => ['low', 'likely', 'high'].map((k) => `<td><input type="number" step="any" data-g="${g}" data-k="${k}" value="${m[g]?.[k] ?? 0}"></td>`).join('')).join('')}<td><button data-del="${i}" aria-label="Remove">✕</button></td></tr>`).join('')}
      </tbody></table><button id="addRow" style="margin-top:8px">＋ Add maturity level</button>`;
    if (tab === 'standards') return `<p class="help">Safety and certification standards available to components, with each
      level's effort multiplier (low / likely / high). To change levels, multipliers or overhead templates, or to add a standard,
      edit <span class="mono">settings.standards</span> in the <b>YAML</b> tab.${settingsHead('standards', 'Standards')}</p>
      <div class="grid-form" style="margin-bottom:12px">${num('standards_overlap', 'Overlap between standards (0–1)')}</div>
      <table class="edit"><thead><tr><th>Standard</th><th>Level / supplement</th><th>Effort multiplier</th><th>Schedule</th><th>Verification h / req</th><th>Replaces driver</th></tr></thead><tbody>
      ${Object.values(draft.standards || {}).map((s) => {
        const rows = [...Object.values(s.levels || {}), ...Object.values(s.supplements || {}).map((x) => ({ ...x, label: '+ ' + x.label }))];
        return rows.map((l, i) => `<tr>${i === 0 ? `<td rowspan="${rows.length}"><b>${esc(s.name)}</b><div class="help">${esc(s.source || '')}</div></td>` : ''}
          <td>${esc(l.label)}${l.activities ? ' <span class="help">(per-activity uplifts)</span>' : ''}</td><td class="mono">×${l.effort?.low ?? 1} / ×${l.effort?.likely ?? 1} / ×${l.effort?.high ?? 1}</td>
          <td class="mono">${l.schedule != null ? '×' + l.schedule : ''}</td><td class="mono">${l.verification_hours_per_requirement ?? ''}</td>
          ${i === 0 ? `<td rowspan="${rows.length}">${esc((s.replaces_drivers || []).join(', '))}</td>` : ''}</tr>`).join('');
      }).join('')}</tbody></table>
      <h4>Certification evidence for existing code${settingsHead('certification_credit', 'Certification credit')}</h4>
      <table class="edit"><thead><tr><th>Evidence</th><th>Minimum DM</th><th>Minimum CM</th><th>Minimum IM</th></tr></thead><tbody>
      ${(draft.certification_credit || []).map((c) => `<tr><td>${esc(c.name)}</td><td class="mono">${c.min_dm}%</td><td class="mono">${c.min_cm}%</td><td class="mono">${c.min_im}%</td></tr>`).join('')}
      </tbody></table>`;
    if (tab === 'activities') {
      const sum = (draft.activities || []).reduce((a, x) => a + (+x.share || 0), 0);
      return `<p class="help">How baseline effort splits across lifecycle activities, and where a standard's extra effort lands.
        <b>Share</b> is the share of baseline effort (normalised to 100%); <b>uplift weight</b> is how strongly standards
        add effort to the activity, relative to the others. Defaults are placeholders: calibrate from your own effort-by-activity data.${settingsHead('activities', 'Activities')}</p>
        <table class="edit"><thead><tr><th>Activity</th><th>Share (0–1)</th><th>Uplift weight</th><th></th></tr></thead><tbody>
        ${(draft.activities || []).map((a, i) => `<tr data-i="${i}"><td><input data-f="name" value="${esc(a.name)}"></td><td><input type="number" step="any" min="0" data-f="share" value="${a.share}"></td><td><input type="number" step="any" min="0" data-f="uplift_weight" value="${a.uplift_weight}"></td><td><button data-del="${i}" aria-label="Remove">✕</button></td></tr>`).join('')}
        </tbody></table><p class="help">Shares currently sum to <b>${(sum * 100).toFixed(0)}%</b>${Math.abs(sum - 1) > 0.005 ? ' (they are normalised to 100% when estimating)' : ''}.</p>
        <button id="addRow" style="margin-top:4px">＋ Add activity</button>`;
    }
    if (tab === 'languages') return `<p class="help">The language effort factor multiplies effort (1.0 = baseline).</p>
      <table class="edit"><thead><tr><th>Language${settingsHead('languages', 'Languages')}</th><th>Effort factor</th><th></th></tr></thead><tbody>
      ${draft.languages.map((l, i) => `<tr data-i="${i}"><td><input data-f="name" value="${esc(l.name)}"></td><td><input type="number" step="any" data-f="effort_factor" value="${l.effort_factor}"></td><td><button data-del="${i}" aria-label="Remove">✕</button></td></tr>`).join('')}
      </tbody></table><button id="addRow" style="margin-top:8px">＋ Add language</button>`;
    if (tab === 'mults') return `<p class="help">Each driver appears as a dropdown under <b>Effort adjustment</b> on every component and multiplies effort. Options are <span class="mono">Name=factor</span>, comma-separated.</p>
      <table class="edit"><thead><tr><th style="width:16%">Key${settingsHead('mults', 'Effort drivers')}</th><th style="width:22%">Label</th><th style="width:14%">Default</th><th>Options</th><th></th></tr></thead><tbody>
      ${multRows.map((r, i) => `<tr data-i="${i}"><td><input class="mono" data-f="key" value="${esc(r.key)}"></td><td><input data-f="label" value="${esc(r.label)}"></td><td><input data-f="default" value="${esc(r.default)}"></td><td><input class="mono" data-f="options" value="${esc(r.options)}"></td><td><button data-del="${i}" aria-label="Remove">✕</button></td></tr>`).join('')}
      </tbody></table><button id="addRow" style="margin-top:8px">＋ Add effort driver</button>`;
    return `<p class="help">Edit the <span class="mono">settings:</span> block directly. Other keys in this text are ignored.</p><textarea class="yaml" id="yamlBox" spellcheck="false">${esc(yamlText ?? 'loading…')}</textarea>`;
  };
  openModal(
    `<header><h2>Model settings & calibration</h2><button data-close aria-label="Close">✕</button></header>
    <div class="body"><div class="tabs">${[['general', 'General'], ['maturity', 'Holchin growth'], ['languages', 'Languages'], ['mults', 'Effort drivers'], ['standards', 'Standards'], ['activities', 'Activities'], ['yaml', 'YAML']].map(([k, l]) => `<button data-tab="${k}">${l}</button>`).join('')}</div><div id="tabBody"></div></div>
    <footer><button id="resetDefaults" style="margin-right:auto">Reset to defaults</button><button data-close>Cancel</button><button class="primary" id="applySettings">Apply</button></footer>`,
    (m, close) => {
      const draw = async () => {
        $$('[data-tab]', m).forEach((b) => b.classList.toggle('on', b.dataset.tab === tab));
        $('#tabBody', m).innerHTML = body();
        bindTab();
        if (tab === 'yaml' && yamlText === null) {
          const t = await api('/api/dump', { project: { name: 'settings' }, settings: stripPriv(collect()),
            tree: [] }, { text: true });
          yamlText = t.slice(t.indexOf('settings:'), t.indexOf('\ntree:'));
          $('#yamlBox', m).value = yamlText;
        }
      };
      const bindTab = () => {
        $$('[data-path]', m).forEach((i) => i.addEventListener('input', () => {
          const ks = i.dataset.path.split('.');
          let o = draft;
          ks.slice(0, -1).forEach((k) => (o = o[k] = o[k] || {}));
          o[ks[ks.length - 1]] = i.type === 'number' ? (i.value === '' ? null : +i.value) : i.value;
          yamlText = null;
        }));
        const list = tab === 'maturity' ? draft.maturity : tab === 'languages' ? draft.languages :
          tab === 'activities' ? draft.activities : multRows;
        $$('tr[data-i]', m).forEach((tr) => {
          const row = list[+tr.dataset.i];
          $$('input', tr).forEach((i) => i.addEventListener('input', () => {
            yamlText = null;
            if (i.dataset.g) { row[i.dataset.g] = row[i.dataset.g] || {};
              row[i.dataset.g][i.dataset.k] = +i.value; } else row[i.dataset.f] = i.type === 'number' ? +i
              .value : i.value;
          }));
        });
        $$('[data-del]', m).forEach((b) => b.addEventListener('click', () => { list.splice(+b.dataset.del, 1);
          yamlText = null;
          draw(); }));
        $('#addRow', m)?.addEventListener('click', () => {
          if (tab === 'maturity') list.push({ name: 'New level', growth_new: { low: 0, likely: 10, high: 25 },
            growth_reused: { low: 0, likely: 5, high: 15 } });
          else if (tab === 'languages') list.push({ name: 'New language', effort_factor: 1 });
          else if (tab === 'activities') list.push({ name: 'New activity', share: 0, uplift_weight: 1 });
          else list.push({ key: 'driver_' + (list.length + 1), label: 'New driver', default: 'Nominal',
            options: 'Low=0.9, Nominal=1, High=1.15' });
          yamlText = null;
          draw();
        });
        $('#yamlBox', m)?.addEventListener('input', (e) => { yamlText = e.target.value;
          yamlDirty = true; });
      };
      const collect = () => {
        const out = clone(draft);
        out.multipliers = {};
        for (const r of multRows) {
          const options = {};
          String(r.options).split(',').forEach((p) => { const [o, f] = p.split('='); if (o && o.trim()) options[o
              .trim()] = +f || 1; });
          const key = String(r.key).trim().replace(/\W+/g, '_') || 'driver';
          out.multipliers[key] = { label: r.label || key, default: options[r.default] != null ? r.default : Object
              .keys(options)[0], options };
          const desc = draft.multipliers?.[r._orig]?.description; // keep a driver's tooltip text
          if (desc) out.multipliers[key].description = desc;
        }
        return out;
      };
      $$('[data-tab]', m).forEach((b) => b.addEventListener('click', () => { if (tab === 'yaml' && yamlDirty) { if (!
            confirm('Discard YAML edits?')) return;
          yamlDirty = false; } tab = b.dataset.tab;
        yamlText = null;
        draw(); }));
      $('#resetDefaults', m).addEventListener('click', async () => {
        if (!confirm('Reset all settings to the built-in defaults?')) return;
        const d = await api('/api/defaults');
        applySettings(clone(d.settings), {}, {}, {}, {});
        close();
      });
      $('#applySettings', m).addEventListener('click', async () => {
        let out;
        if (tab === 'yaml' && yamlDirty) {
          try { out = (await api('/api/parse', $('#yamlBox', m).value, { raw: true })).project.settings ||
            {}; } catch (e) { return toast('YAML error: ' + e.message, true); }
        } else out = collect();
        const renMat = {},
          renLang = {},
          renMult = {};
        (draft.maturity || []).forEach((x) => { if (x._orig && x._orig !== x.name) renMat[x._orig] = x.name; });
        (draft.languages || []).forEach((x) => { if (x._orig && x._orig !== x.name) renLang[x._orig] = x
            .name; });
        multRows.forEach((r) => { const k = String(r.key).trim().replace(/\W+/g, '_'); if (r._orig && r
            ._orig !== k) renMult[r._orig] = k; });
        const renAct = {};
        (draft.activities || []).forEach((x) => { if (x._orig && x._orig !== x.name) renAct[x._orig] = x.name; });
        for (const k of ['verification_activity', 'direct_effort_activity']) if (renAct[out[k]]) out[k] = renAct[out[k]];
        applySettings(stripPriv(out), renMat, renLang, renMult, renAct);
        close();
      });
      draw();
    });
}

function stripPriv(s) {
  s = clone(s);
  (s.maturity || []).forEach((x) => delete x._orig);
  (s.languages || []).forEach((x) => delete x._orig);
  (s.activities || []).forEach((x) => delete x._orig);
  return s;
}
async function applySettings(settings, renMat, renLang, renMult, renAct = {}) {
  mutate(() => {
    S.project.settings = settings;
    forEachComponent((c) => {
      const a = c.attributes;
      if (renMat[a.maturity]) a.maturity = renMat[a.maturity];
      if (renLang[a.language]) a.language = renLang[a.language];
      if (renAct[a.effort_activity]) a.effort_activity = renAct[a.effort_activity];
      for (const [o, nk] of Object.entries(renMult))
        if ('mult_' + o in a) { a['mult_' + nk] = a['mult_' + o];
          delete a['mult_' + o]; }
    });
  }, { tree: false });
  await loadSchema();
  // add defaults for any new parameters (e.g. new drivers)
  forEachComponent((c) => { for (const [k, v] of Object.entries(S.defaults))
      if (!(k in c.attributes)) c.attributes[k] = clone(v); });
  renderMain();
  toast('Settings applied');
}

// ======================================================================= load / init
async function loadProject(project, file) {
  S.project = project;
  S.file = file;
  S.project.project = S.project.project || { name: 'Untitled' };
  S.undo = [];
  S.redo = [];
  markSaved();
  S.results = {};
  const want = decodeURIComponent(location.hash.slice(1));
  S.sel = new Set([ROOT]);
  S.primary = ROOT;
  buildIndex();
  if (want && S.idx.has(want)) { S.sel = new Set([want]);
    S.primary = want; }
  S.view = want === 'assumptions' ? 'assumptions' : 'node';
  S.asmSel = null;
  await loadSchema();
  renderAll();
  scheduleEstimate(0);
}

function initChrome() {
  document.addEventListener('click', (e) => {
    if (!e.target.closest('#menu')) hideMenu();
    const b = e.target.closest('[data-act]');
    if (!b) return;
    const a = b.dataset.act;
    if (a === 'new') { if (confirmDiscard()) api('/api/new').then((r) => loadProject(r.project, null)); } else if (
      a === 'import') openDialog();
    else if (a === 'save') S.file ? doSave() : saveAsDialog();
    else if (a === 'saveas') saveAsDialog();
    else if (a === 'download') download();
    else if (a === 'undo') undo();
    else if (a === 'redo') redo();
    else if (a === 'settings') settingsDialog();
    else if (a === 'assumptions') S.view === 'assumptions' ? select(S.primary) : openAssumptions();
    else if (a === 'add-group') addNode('group');
    else if (a === 'add-component') addNode('component');
    else if (a === 'expand-all') setAllExpanded(true);
    else if (a === 'collapse-all') setAllExpanded(false);
  });
  $('#fileInput').addEventListener('change', (e) => { const f = e.target.files[0]; if (f) importFile(f);
    e.target.value = ''; });
  $('#projectName').addEventListener('input', (e) => {
    mutate(() => { S.project.project.name = e.target.value; }, { coalesce: 'projname' });
    if (S.primary === ROOT) { const t = $('.title-input'); if (t) t.value = e.target.value; }
  });
  $('#treeFilter').addEventListener('input', (e) => { S.filter = e.target.value.trim().toLowerCase();
    renderTree(); });
  document.addEventListener('keydown', (e) => {
    const mod = e.ctrlKey || e.metaKey;
    const inField = e.target.matches('input,textarea,select');
    if (e.key === 'F1' || (e.key === '?' && !inField && !mod)) {
      e.preventDefault();
      window.open(HELP_PAGE, '_blank', 'noopener');
      return;
    }
    if (e.key === 'Escape') hideTip();
    if (mod && e.key.toLowerCase() === 's') { e.preventDefault();
      if (!S.dirty) toast('No changes to save');
      else S.file ? doSave() : saveAsDialog(); } else if (mod && !inField && e.key.toLowerCase() === 'z') { e
        .preventDefault();
      e.shiftKey ? redo() : undo(); } else if (mod && !inField && e.key.toLowerCase() === 'y') { e.preventDefault();
      redo(); } else if (e.key === 'Escape') hideMenu();
  });
  window.addEventListener('beforeunload', (e) => { if (S.dirty) { e.preventDefault();
      e.returnValue = ''; } });
  window.addEventListener('blur', hideMenu);

  // sidebar resize
  const rz = $('#resizer'),
    sb = $('#sidebar');
  try { const w = localStorage.getItem('holchin-sidebar'); if (w) sb.style.width = w; } catch (_) { /* ignore */ }
  rz.addEventListener('mousedown', (e) => {
    e.preventDefault();
    rz.classList.add('active');
    const move = (ev) => { sb.style.width = Math.max(220, Math.min(innerWidth * 0.7, ev.clientX)) + 'px'; };
    const up = () => {
      rz.classList.remove('active');
      removeEventListener('mousemove', move);
      removeEventListener('mouseup', up);
      try { localStorage.setItem('holchin-sidebar', sb.style.width); } catch (_) { /* ignore */ }
      drawCharts();
    };
    addEventListener('mousemove', move);
    addEventListener('mouseup', up);
  });
  let rt, lastW = 0;
  chartObserver = new ResizeObserver(() => {
    const w = $('#results')?.clientWidth || 0;
    if (w === lastW) return;
    lastW = w;
    clearTimeout(rt);
    rt = setTimeout(drawCharts, 100);
  });
  chartObserver.observe($('#main'));
}

// ======================================================================= theme
// 'light' / 'dark' set data-theme on <html>; 'system' removes it so the CSS
// CSS 'color-scheme: light dark' (and each colour's light-dark()) follows the OS, updating live when it changes.
function getThemeMode() {
  try {
    const t = localStorage.getItem('holchin-theme');
    return t === 'light' || t === 'dark' ? t : 'system';
  } catch (_) { return 'system'; }
}

function setThemeMode(mode) {
  const root = document.documentElement;
  if (mode === 'light' || mode === 'dark') root.dataset.theme = mode;
  else { delete root.dataset.theme; mode = 'system'; }
  try { localStorage.setItem('holchin-theme', mode); } catch (_) { /* ignore */ }
  $$('[data-theme-mode]').forEach((b) => {
    const on = b.dataset.themeMode === mode;
    b.classList.toggle('on', on);
    b.setAttribute('aria-checked', String(on));
  });
}

function initTheme() {
  setThemeMode(getThemeMode());
  document.addEventListener('click', (e) => {
    const b = e.target.closest('[data-theme-mode]');
    if (b) setThemeMode(b.dataset.themeMode);
  });
}

(async function init() {
  initTheme();
  initChrome();
  initTree();
  try {
    const r = await api('/api/project');
    await loadProject(r.project, r.file);
  } catch (e) {
    $('#main').innerHTML = `<div class="empty">Could not reach the estimation server: ${esc(e.message)}</div>`;
  }
})();
