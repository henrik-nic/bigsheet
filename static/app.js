'use strict';
const $ = s => document.querySelector(s), RH = 26, RN = 96, PAGE = 200;
const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids.filter(k => k != null)); return e };
const nf = n => typeof n === 'number' ? n.toLocaleString('en-US', { maximumFractionDigits: 2 }) : n ?? '';
const base = p => p.split(/[\\/]/).pop();
const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
let tables = [], T = null, live = null;   // T: open table, live: import being watched
const states = {};                         // per table: filters, sort, search, widths, position
let S = null, view = null, count = 0, pages = new Map(), epoch = 0, sel = null, busyN = 0;

async function api(action, body = {}) {
  let r;
  try { r = await fetch('/api/' + action, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-BigSheet': '1' }, body: JSON.stringify(body) }) }
  catch { throw Error('BigSheet is not running. Start it again.') }
  const j = await r.json();
  if (!r.ok) throw Error(j.error || 'Something went wrong');
  return j;
}
let toastT;
function toast(msg, btn, fn) {
  const t = $('#toast'); t.replaceChildren(msg); t.hidden = false;
  if (btn) t.append(el('button', { textContent: btn, onclick: fn }));
  clearTimeout(toastT); toastT = setTimeout(() => t.hidden = true, btn ? 12000 : 6000);
}
async function busy(label, p) {
  busyN++; if (!live) $('#busy').replaceChildren(el('progress'), ' ' + label);
  try { return await p } finally { if (!--busyN && !live) $('#busy').replaceChildren() }
}
const act = fn => async (...a) => { try { await fn(...a) } catch (e) { toast(e.message) } };
const query = () => ({ filters: S.filters, search: S.search, sort: S.sort });

/* ---------- tables ---------- */
async function loadTables(open) {
  tables = await api('tables');
  const t = tables.find(t => t.id === (open || T?.id)) || tables[tables.length - 1];
  if (t) await openTable(t); else { T = null; S = null; drawAll() }
}
async function openTable(t) {
  if (live) live.watch = false;
  const same = T?.id === t.id;
  T = t; S = states[t.id] ||= { filters: [], search: '', sort: [], w: {}, top: 0, left: 0, dismissed: false };
  const names = new Set(t.columns.map(c => c.name));
  S.filters = S.filters.filter(f => names.has(f.col)); S.sort = S.sort.filter(s => names.has(s.col));
  if (!same) { sel = null; closePanel(); closeDash() }
  $('#search').value = S.search;
  await refresh(true);
}
async function refresh(keep) {
  const my = ++epoch, id = T.id, st = S;
  const r = await busy(S.sort.length ? 'Sorting…' : 'Filtering…', api('view', { table: id, ...query(), old: st.view }));
  st.view = r.view;
  if (my !== epoch) return;
  view = r.view; count = r.count; pages = new Map();
  if (!keep) S.top = 0;
  drawAll(); summary();
  if ($('#panel').classList.contains('wide') && !$('#panel').hidden) drawChart();
  if (dash) drawDash();
}
function drawAll() {
  $('#empty').hidden = !!T || !!live?.watch;
  document.querySelectorAll('[data-t]').forEach(b => b.disabled = !T || !!live?.watch);
  drawTabs(); drawChips(); drawBanner(); layout(); draw(); drawCount();
}
function drawCount() {
  $('#count').textContent = live?.watch ? `${nf(count)} rows so far` : !T ? '' : count === T.rows ? `${nf(count)} rows × ${T.columns.length} columns` : `${nf(count)} of ${nf(T.rows)} rows`;
}
function drawTabs() {
  $('#tabs').replaceChildren(...tables.map(t => el('button', {
    className: 'tab' + (t.id === T?.id && !live?.watch ? ' on' : ''), textContent: (t.kind === 'group' ? 'Σ ' : '') + t.name, title: t.name + ' (right-click for options)',
    onclick: act(() => openTable(t)),
    oncontextmenu: e => { e.preventDefault(); tabMenu(e, t) }, ondblclick: () => renameTable(t)
  })), ...(live ? [el('button', { className: 'tab' + (live.watch ? ' on' : ''), textContent: '⏳ ' + live.name, onclick: () => { live.watch = true; T = null; closePanel(); closeDash(); pages = new Map(); S = live.S; drawAll() } })] : []));
}
function drawBanner() {
  const b = $('#banner'), show = T && !live?.watch && T.notes.length && !S.dismissed;
  b.hidden = !show; if (!show) return;
  b.replaceChildren(el('ul', {}, ...T.notes.map(n => el('li', { textContent: n }))), el('button', { textContent: 'Dismiss', onclick: () => { S.dismissed = true; drawBanner(); layout(); draw() } }));
}
const OPS = { contains: 'contains', notcontains: 'does not contain', starts: 'starts with', eq: '=', ne: '≠', gt: '>', ge: '≥', lt: '<', le: '≤', between: 'between', blank: 'is blank', notblank: 'is not blank', in: 'is one of' };
function drawChips() {
  if (!T || live?.watch) return $('#chips').replaceChildren();
  const chip = (txt, rm, edit) => el('span', { className: 'chip' }, el('span', { textContent: txt, onclick: edit || null }), el('button', { textContent: '✕', ariaLabel: 'Remove ' + txt, onclick: act(async () => { rm(); await refresh() }) }));
  const c = [];
  if (S.search) c.push(chip(`Search: ${S.search}`, () => { S.search = ''; $('#search').value = '' }));
  S.filters.forEach((f, i) => c.push(chip(`${f.col} ${OPS[f.op]} ${f.op === 'in' ? (f.value.length > 3 ? f.value.length + ' values' : f.value.map(v => v ?? '(blank)').join(', ')) : f.op === 'between' ? f.value + ' and ' + f.value2 : f.value ?? ''}`, () => S.filters.splice(i, 1), () => filterDlg(f.col, f))));
  S.sort.forEach((s, i) => c.push(chip(`Sorted by ${s.col} ${s.desc ? '↓' : '↑'}`, () => S.sort.splice(i, 1))));
  if (T.kind === 'group') c.push(el('button', { className: 'link', textContent: 'Change grouping', onclick: () => groupPanel(true) }));
  $('#chips').replaceChildren(...c);
}

/* ---------- grid: only the visible cells exist, so row count does not matter ---------- */
const G = { grid: $('#grid'), head: $('#head'), body: $('#body'), cells: $('#cells'), v: $('#vscroll'), h: $('#hscroll') };
const cols = () => live?.watch ? live.columns : T?.columns || [];
const cw = c => S.w[c.name] ||= Math.min(260, Math.max(90, c.name.length * 8 + 40, c.kind === 'text' ? 130 : 100));
const visRows = () => G.body.clientHeight / RH, maxTop = () => Math.max(0, count - visRows() + 1);
let vLock = false;
function layout() {
  if (!S) return;
  const w = cols().reduce((a, c) => a + cw(c), RN) + 40;
  G.h.firstElementChild.style.width = w + 'px'; G.v.firstElementChild.style.height = Math.min(8e6, count * RH + 60) + 'px';
  S.left = Math.max(0, Math.min(S.left, w - G.body.clientWidth)); G.h.scrollLeft = S.left; syncV();
}
function syncV() {
  const max = G.v.scrollHeight - G.v.clientHeight, y = maxTop() ? S.top / maxTop() * max : 0;
  if (Math.abs(G.v.scrollTop - y) > 1) { vLock = true; G.v.scrollTop = y }
}
G.v.onscroll = () => { editing?.blur(); if (vLock) { vLock = false; return } const max = G.v.scrollHeight - G.v.clientHeight; if (S && max > 0) { S.top = G.v.scrollTop / max * maxTop(); draw() } };
G.h.onscroll = () => { editing?.blur(); if (S) { S.left = G.h.scrollLeft; draw() } };
G.grid.addEventListener('wheel', e => {
  if (!S || e.target.closest('#vscroll,#hscroll')) return; e.preventDefault(); editing?.blur();
  const dx = e.shiftKey && !e.deltaX ? e.deltaY : e.deltaX, dy = e.shiftKey && !e.deltaX ? 0 : e.deltaY;
  if (dx) G.h.scrollLeft += dx;
  if (dy) { S.top = Math.max(0, Math.min(maxTop(), S.top + dy / RH)); syncV(); draw() }
}, { passive: false });
new ResizeObserver(() => { layout(); draw() }).observe(G.grid);

let raf = 0;
const draw = () => { raf ||= requestAnimationFrame(() => { raf = 0; paint() }) };
function fmt(v, c) {
  if (v === null || v === undefined) return '';
  if (typeof v === 'number') return Number.isInteger(v) ? String(v) : String(+v.toFixed(6));
  if (v === true) return 'TRUE'; if (v === false) return 'FALSE';
  return String(v).replace(/[\r\n]+/g, ' ⏎ ');
}
function paint() {
  if (!S) { G.head.replaceChildren(); G.cells.replaceChildren(); return }
  const cs = cols(), vis = [], W = G.body.clientWidth; let x = RN - S.left;
  for (const c of cs) { const w = cw(c); if (x + w > RN && x < W) vis.push([c, x, w, cs.indexOf(c)]); x += w; if (x >= W) break }
  G.head.replaceChildren(...vis.map(([c, x, w]) => {
    const s = S.sort.find(s => s.col === c.name), h = el('div', { className: 'h' + (sel?.col === c.name ? ' on' : ''), title: `${c.name} (${{ number: 'number', date: 'date', text: 'text' }[c.kind]})`, textContent: c.name + (s ? s.desc ? ' ↓' : ' ↑' : '') });
    h.style.cssText = `left:${x}px;width:${w}px`;
    const rs = el('span', { className: 'rs' }); h.append(rs);
    rs.onmousedown = e => { e.preventDefault(); resized = true; const x0 = e.clientX; const mv = m => { S.w[c.name] = Math.max(40, w + m.clientX - x0); layout(); draw() }; addEventListener('mousemove', mv); addEventListener('mouseup', () => removeEventListener('mousemove', mv), { once: true }) };
    
    return h;
  }), (() => { const r = el('div', { className: 'rn' }); r.style.cssText = `left:0;width:${RN}px;height:30px`; return r })());
  const first = Math.floor(S.top), frag = document.createDocumentFragment(), last = Math.min(count, Math.ceil(S.top + visRows()) + 1);
  for (let i = first; i < last; i++) {
    const row = getRow(i), y = (i - S.top) * RH;
    const rn = el('div', { className: 'rn', textContent: nf(i + 1) }); rn.style.cssText = `left:0;width:${RN}px;top:${y}px`; frag.append(rn);
    for (const [c, x, w, ci] of vis) {
      const d = el('div', { className: 'c' + (c.kind === 'number' ? ' num' : '') + (sel?.col === c.name ? sel.row === i ? ' cell-on' : sel.row == null ? ' on' : '' : ''), textContent: row ? fmt(row[ci + 1], c) : '' });
      d.style.cssText = `left:${x}px;width:${w}px;top:${y}px`; d.dataset.r = i; d.dataset.c = ci; frag.append(d);
    }
  }
  G.cells.replaceChildren(frag);
}
function getRow(i) { const p = Math.floor(i / PAGE), pg = pages.get(p); if (!pg) { want(p); return null } return pg === 1 ? null : pg[i - p * PAGE] }
let wantT, wanted = new Set();
function want(p) { wanted.add(p); clearTimeout(wantT); wantT = setTimeout(fetchPages, 25) }
function fetchPages() {
  const now = Math.floor(S.top / PAGE), my = epoch, L = live?.watch ? live : null;
  for (const p of wanted) {
    if (Math.abs(p - now) > 2 || pages.has(p)) continue;
    pages.set(p, 1); const mine = pages;
    (L ? api('peek', { id: L.id, start: p * PAGE, n: PAGE }).then(r => r?.rows || []) : api('rows', { table: T.id, view, start: p * PAGE, n: PAGE }))
      .then(r => { if (mine !== pages || my !== epoch) return; if (L && r.length < PAGE) mine.delete(p); if (r.length || !L) mine.set(p, r); if (L && r.length < PAGE) setTimeout(() => mine === pages && mine.delete(p), 400); if (mine.size > 60) for (const k of mine.keys()) if (Math.abs(k - now) > 10) mine.delete(k); draw() })
      .catch(e => { mine.delete(p); if (mine === pages) toast(e.message) });
  }
  wanted.clear();
}

/* ---------- selecting and editing ---------- */
let editing = null;
// Cells are redrawn while a click is in progress, so clicks are resolved by position, not by element.
let resized = false;
function hit(e) {
  if (!T || live?.watch || e.target.closest('.edit')) return null;
  const b = G.body.getBoundingClientRect(); let x = e.clientX - b.left; if (x < RN) return null;
  x += S.left - RN; const row = Math.floor(S.top + (e.clientY - b.top) / RH);
  for (let ci = 0; ci < T.columns.length; ci++) { x -= cw(T.columns[ci]); if (x < 0) return { ci, row } }
  return null;
}
G.head.addEventListener('mousedown', () => resized = false, true);
G.head.onclick = e => { const h = !resized && hit(e); if (!h) return; const c = T.columns[h.ci]; sel = { col: c.name }; draw(); summary(); colMenu(e, c) };
G.body.onclick = e => { const h = hit(e); if (!h || h.row >= count) return; sel = { row: h.row, col: T.columns[h.ci].name }; draw(); summary() };
G.body.ondblclick = e => { const h = hit(e); if (h && h.row < count) startEdit(h.row, h.ci) };
function startEdit(r, ci, initial) {
  const row = getRow(r), c = T.columns[ci]; if (!row || editing) return;
  const x = RN - S.left + T.columns.slice(0, ci).reduce((a, c) => a + cw(c), 0);
  const old = row[ci + 1], inp = editing = el('input', { className: 'edit', value: initial ?? (old ?? '') });
  inp.style.cssText = `left:${x}px;top:${(r - S.top) * RH}px;width:${Math.max(cw(c), 120)}px`;
  const end = async save => {
    if (editing !== inp) return; editing = null; inp.remove(); G.grid.focus();
    if (save && inp.value !== String(old ?? '')) try { const v = await api('edit', { table: T.id, rid: row[0], col: c.name, value: inp.value }); row[ci + 1] = v.value; summary() } catch (e) { toast(e.message) }
    draw();
  };
  inp.onkeydown = e => { e.stopPropagation(); if (e.key === 'Enter') end(true); if (e.key === 'Escape') end(false) };
  inp.onblur = () => end(true);
  G.body.append(inp); inp.focus(); if (initial == null) inp.select();
}
G.grid.onkeydown = e => {
  if (!S || editing) return;
  const jump = { PageDown: visRows() - 1, PageUp: 1 - visRows(), Home: -count, End: count }[e.key];
  if (jump) { e.preventDefault(); S.top = Math.max(0, Math.min(maxTop(), S.top + jump)); syncV(); return draw() }
  if (sel?.row == null || live?.watch) return;
  let ci = T.columns.findIndex(c => c.name === sel.col), r = sel.row;
  const mv = { ArrowDown: [1, 0], ArrowUp: [-1, 0], ArrowRight: [0, 1], ArrowLeft: [0, -1], Tab: [0, e.shiftKey ? -1 : 1] }[e.key];
  if (mv) {
    e.preventDefault(); r = Math.max(0, Math.min(count - 1, r + mv[0])); ci = Math.max(0, Math.min(T.columns.length - 1, ci + mv[1]));
    const nc = T.columns[ci], changed = nc.name !== sel.col; sel = { row: r, col: nc.name };
    if (r < S.top) S.top = r; if (r > S.top + visRows() - 2) S.top = Math.min(maxTop(), r - visRows() + 2); syncV();
    const x = T.columns.slice(0, ci).reduce((a, c) => a + cw(c), 0); if (x < S.left) G.h.scrollLeft = x; if (x + cw(nc) + RN > S.left + G.body.clientWidth) G.h.scrollLeft = x + cw(nc) + RN - G.body.clientWidth;
    draw(); if (changed) summary();
  } else if (e.key === 'Enter' || e.key === 'F2') { e.preventDefault(); startEdit(r, ci) }
  else if ((e.metaKey || e.ctrlKey) && e.key === 'c') { const row = getRow(r); if (row) copyText(String(row[ci + 1] ?? '')) }
  else if ((e.metaKey || e.ctrlKey) && e.key === 'z') { e.preventDefault(); $('#undo').click() }
  else if (e.key.length === 1 && !e.metaKey && !e.ctrlKey && !e.altKey) { e.preventDefault(); startEdit(r, ci, e.key) }
};
function copyText(t) { const x = el('textarea', { value: t }); x.style.cssText = 'position:fixed;opacity:0'; document.body.append(x); x.select(); document.execCommand('copy'); x.remove(); G.grid.focus() }
let sumN = 0;
async function summary() {
  const my = ++sumN, out = $('#sel'); if (!sel || !T || live?.watch) return out.textContent = '';
  out.textContent = `${sel.col}: calculating…`;
  try {
    const s = await api('summary', { table: T.id, col: sel.col, ...query() }); if (my !== sumN) return;
    const p = [`${sel.col}`, `Filled ${nf(s.filled)}`, `Blank ${nf(s.rows - s.filled)}`];
    if (s.sum !== null) p.push(`Sum ${nf(s.sum)}`, `Average ${nf(s.avg)}`, `Median ${nf(s.median)}`); else p.push(`Unique ≈${nf(s.distinct)}`);
    if (s.min !== null && T.columns.find(c => c.name === sel.col)?.kind !== 'text') p.push(`Min ${nf(s.min)}`, `Max ${nf(s.max)}`);
    out.textContent = p.join('  ·  ');
  } catch { if (my === sumN) out.textContent = '' }
}

/* ---------- menus and dialogs ---------- */
function menu(e, items) {
  e.stopPropagation?.(); const m = $('#menu');
  m.replaceChildren(...items.filter(Boolean).map(i => i === '-' ? el('hr') : el('button', { textContent: i[0], onclick: () => { m.hidden = true; act(i[1])() } }))); m.hidden = false;
  m.style.left = Math.min(e.clientX, innerWidth - m.offsetWidth - 8) + 'px'; m.style.top = Math.max(4, Math.min(e.clientY + 6, innerHeight - m.offsetHeight - 8)) + 'px';
}
addEventListener('mousedown', e => { if (!e.target.closest('#menu')) $('#menu').hidden = true });
function dialog(title, body, ok, fn, big) {
  const d = $('#dlg'), err = el('div', { className: 'err' }), b = ok && el('button', { className: 'primary', textContent: ok });
  d.className = big ? 'big' : '';
  const go = async () => { b.disabled = true; err.textContent = ''; try { if (await fn() !== false) d.close() } catch (e) { err.textContent = e.message } b.disabled = false };
  if (b) b.onclick = go;
  d.onkeydown = e => { if (e.key === 'Enter' && b && !b.disabled && e.target.tagName === 'INPUT') { e.preventDefault(); go() } };
  d.replaceChildren(el('h2', { textContent: title }), body, err, el('div', { className: 'acts' }, el('button', { textContent: ok ? 'Cancel' : 'Close', onclick: () => d.close() }), b || null));
  if (!d.open) d.showModal(); return err;
}
const fld = (label, input) => el('label', { className: 'fld' }, label, input);
const select = (opts, val, on) => { const s = el('select', { onchange: on || null }); s.append(...opts.map(([v, t]) => el('option', { value: v, textContent: t }))); if (val != null) s.value = val; return s };
function ask(title, label, val, ok, fn) { const i = el('input', { value: val }); dialog(title, fld(label, i), ok, () => fn(i.value)); i.select() }

const setSort = (col, desc) => { S.sort = [{ col, desc }]; return refresh() };
function colMenu(e, c) {
  menu(e, [
    [c.kind === 'text' ? 'Sort A to Z' : 'Sort smallest first', () => setSort(c.name, false)], [c.kind === 'text' ? 'Sort Z to A' : 'Sort largest first', () => setSort(c.name, true)],
    S.sort.length && !S.sort.some(s => s.col === c.name) && ['Then sort by this too', () => { S.sort.push({ col: c.name }); return refresh() }],
    '-', ['Filter…', () => filterDlg(c.name)], ['Group by this', () => groupPanel(false, c.name)], ['Chart this', () => chartPanel(c.name)],
    '-', ['Rename…', () => ask('Rename column', 'New name', c.name, 'Rename', async v => { await api('rename_column', { table: T.id, col: c.name, name: v }); fixState(c.name, v.trim()); await loadTables() })],
    ['Split column…', () => splitDlg(c.name)],
    ['Change type…', () => typeDlg(c)],
    ['Delete column…', () => dialog(`Delete "${c.name}"?`, el('p', { textContent: 'This removes the column from BigSheet and cannot be undone. Your original file is not changed.' }), 'Delete column', async () => { await api('drop_column', { table: T.id, col: c.name }); sel = null; await loadTables() })]]);
}
function fixState(a, b) { S.filters.forEach(f => f.col === a && (f.col = b)); S.sort.forEach(s => s.col === a && (s.col = b)); if (sel?.col === a) sel.col = b }
function splitDlg(col, pre = {}) {
  const inp = (v, p) => el('input', { value: v ?? '', placeholder: p || '', oninput: () => later() });
  const mode = select([['between', 'Take the part between two texts'], ['every', 'Split at every separator']], pre.mode || 'between', () => { show(); later() });
  const after = inp(pre.after, 'leave empty to start at the beginning'), before = inp(pre.before, 'leave empty to go to the end'), sep = inp(pre.sep ?? '/'), parts = inp(pre.parts ?? 3), name = inp(pre.name, 'Name');
  const box = el('div'), out = el('div'); let t, n = 0;
  const cfg = () => ({ mode: mode.value, after: after.value, before: before.value, sep: sep.value, parts: parts.value, name: name.value });
  const show = () => box.replaceChildren(...(mode.value === 'every' ? [fld('Separator', sep), fld('Number of new columns (the last one keeps the rest)', parts)] : [fld('After this text', after), fld('Up to this text', before)]));
  const later = () => { clearTimeout(t); t = setTimeout(async () => {
    const my = ++n; if (mode.value === 'between' && !after.value && !before.value) return out.replaceChildren(el('p', { className: 'note', textContent: 'Fill in a text to see the result.' }));
    try {
      const r = await api('split', { table: T.id, col, config: cfg(), test: true }); if (my !== n) return;
      out.replaceChildren(el('p', { className: 'note', textContent: `Result${r.top.length === 50 ? ' (50 most common)' : ''}. ` + (r.blank ? `${nf(r.blank)} of ${nf(r.rows)} rows have no match and stay blank.` : `All ${nf(r.rows)} rows get a value.`) }),
        el('div', { className: 'tbl' }, el('table', {}, ...r.top.map(x => el('tr', {}, ...x.slice(0, -1).map(v => el('td', { textContent: v ?? '(blank)' })), el('td', { className: 'num', textContent: nf(x.at(-1)) + ' rows' }))))));
    } catch (e) { if (my === n) out.replaceChildren(el('p', { className: 'note', textContent: e.message })) }
  }, 300) };
  show();
  dialog(`Split "${col}"`, el('div', {}, fld('How', mode), box, fld('Name of the new column', name), out), 'Add column', async () => {
    const r = await busy('Splitting…', api('split', { table: T.id, col, config: cfg() })); await loadTables(); S.left = 1e9; sel = { col: r.names[0] }; layout(); draw(); summary();
  }); later();
}
function typeDlg(c) {
  const s = select([['text', 'Text'], ['whole', 'Whole number'], ['decimal', 'Decimal number'], ['date', 'Date'], ['datetime', 'Date and time'], ['exceldate', 'Date from Excel serial number (45322)']], c.kind === 'number' ? 'text' : 'decimal');
  let force = false; s.onchange = () => force = false;
  const err = dialog(`Change type of "${c.name}"`, fld('New type', s), 'Change type', async () => {
    const r = await busy('Converting…', api('change_type', { table: T.id, col: c.name, to: s.value, force }));
    if (!r.ok) { force = true; throw Error(`${nf(r.lost)} values can't be converted (for example "${r.example}") and would become blank. Choose Change type again to go ahead.`) }
    S.filters = S.filters.filter(f => f.col !== c.name); await loadTables();
  });
}
function renameTable(t) { ask('Rename table', 'Name', t.name, 'Rename', async v => { await api('rename_table', { table: t.id, name: v }); await loadTables() }) }
function tabMenu(e, t) { menu(e, [['Rename…', () => renameTable(t)], ['Remove…', () => dialog(`Remove "${t.name}"?`, el('p', { textContent: 'This removes the table and any edits you made to it in BigSheet. Your original file is not changed.' }), 'Remove table', async () => { await api('drop_table', { table: t.id }); delete states[t.id]; if (T?.id === t.id) T = null; await loadTables() })]]) }

async function filterDlg(col, old) {
  const c = T.columns.find(c => c.name === col), text = c.kind === 'text';
  const op = select([['in', 'is one of'], ...(text ? ['contains', 'notcontains', 'starts', 'eq', 'ne'] : ['eq', 'ne', 'gt', 'ge', 'lt', 'le', 'between']).concat('blank', 'notblank').map(o => [o, OPS[o]])], old?.op || (text ? 'in' : 'between'));
  const type = c.kind === 'date' ? 'date' : 'text', a = el('input', { type, value: Array.isArray(old?.value) ? '' : old?.value ?? '' }), b = el('input', { type, value: old?.value2 ?? '' });
  const vals = el('div', { className: 'vals', textContent: 'Loading values…' }), box = el('div'), picked = new Set(old?.op === 'in' ? old.value : []);
  const show = () => { const o = op.value; box.replaceChildren(...(o === 'in' ? [vals] : o === 'blank' || o === 'notblank' ? [] : o === 'between' ? [fld('From', a), fld('To', b)] : [fld('Value', a)])) };
  op.onchange = show; show();
  dialog(`Filter "${col}"`, el('div', {}, fld('Show rows where it', op), box), 'Apply filter', async () => {
    const o = op.value, f = { col, op: o };
    if (o === 'in') { if (!picked.size) throw Error('Tick at least one value.'); f.value = [...picked] }
    else if (o !== 'blank' && o !== 'notblank') { if (!a.value || (o === 'between' && !b.value)) throw Error('Fill in a value.'); f.value = a.value; if (o === 'between') f.value2 = b.value }
    const prev = [...S.filters]; if (old) S.filters[S.filters.indexOf(old)] = f; else S.filters.push(f);
    try { await refresh() } catch (e) { S.filters = prev; throw e }
  });
  try {
    const s = await api('summary', { table: T.id, col, filters: S.filters.filter(f => f !== old && f.col !== col), search: S.search });
    vals.replaceChildren(...s.top.map(([v, n]) => el('label', {}, el('input', { type: 'checkbox', checked: picked.has(v), onchange: e => e.target.checked ? picked.add(v) : picked.delete(v) }), el('span', { textContent: v === null ? '(blank)' : v === '' ? '(empty text)' : v }), el('i', { textContent: nf(n) }))),
      s.top.length === 100 ? el('p', { className: 'note', textContent: 'The 100 most common values. Use "contains" or "=" to reach others.' }) : '');
  } catch (e) { vals.textContent = e.message }
}

/* ---------- open a file ---------- */
function openDlg() {
  const p = el('input', { placeholder: navigator.platform.startsWith('Win') ? 'C:\\Users\\you\\Documents\\data.xlsx' : '/Users/you/Documents/data.xlsx' });
  dialog('Open file', el('div', {}, el('button', { className: 'primary', textContent: 'Choose file…', onclick: act(async () => { const r = await api('choose'); if (r.path) { p.value = r.path; await previewDlg(r.path) } }) }), el('p', { className: 'note', textContent: 'Excel, CSV, text and Parquet files. The original file is never changed.' }), fld('Or paste the file path', p)),
    'Continue', async () => { await previewDlg(p.value); return false });
}
async function previewDlg(path, sheet) {
  const p = await busy('Reading preview…', api('preview', { path, sheet })); let hd = p.header;
  const tb = el('table', { className: 'pick' }), info = el('p', { className: 'note' });
  const paintT = () => {
    tb.replaceChildren(...p.rows.map((r, i) => el('tr', { className: i + 1 === hd ? 'hd' : i + 1 < hd ? 'skip' : '', onclick: () => { if (p.kind !== 'parquet') { hd = hd === i + 1 ? 0 : i + 1; paintT() } } }, el('th', { textContent: i + 1 }), ...r.slice(0, 40).map(v => el('td', { textContent: v ?? '' })))));
    info.textContent = !p.rows.length ? 'This sheet is empty.' + (p.sheets.length > 1 ? ' Choose another sheet above.' : '') : p.kind === 'parquet' ? '' : hd ? `Row ${hd} is used for column names${hd > 1 ? ', rows above it are left out' : ''}. Click another row to change that.` : 'No header row: columns will be numbered. Click a row to use it for column names.';
  };
  paintT();
  dialog(`${base(p.path)} (${p.size > 1e9 ? (p.size / 1e9).toFixed(1) + ' GB' : p.size > 1e6 ? Math.round(p.size / 1e6) + ' MB' : Math.max(1, Math.round(p.size / 1e3)) + ' KB'})`, el('div', {},
    p.sheets.length > 1 ? fld('Sheet', select(p.sheets.map(s => [s, s]), p.sheet, act(e => previewDlg(path, e.target.value)))) : null, info, el('div', { className: 'tbl' }, tb), p.kind === 'xlsx' ? el('p', { className: 'note', textContent: 'Dates show as numbers in this preview. They are converted when the file loads.' }) : null),
    p.rows.length ? 'Load' : null, async () => { if (live) throw Error('Another file is still loading.'); const { job } = await api('import', { path: p.path, sheet: p.sheet, header: hd }); watchImport(job, base(p.path)) }, true);
}
async function watchImport(id, name) {
  const L = live = { id, name, watch: true, columns: [], S: { filters: [], sort: [], search: '', w: {}, top: 0, left: 0 } };
  T = null; S = L.S; count = 0; view = null; sel = null; pages = new Map(); epoch++; closePanel(); closeDash(); drawAll(); $('#sel').textContent = '';
  try {
    for (; ;) {
      const j = await api('job', { id });
      $('#busy').replaceChildren(el('progress'), ` ${j.stage}${j.loaded ? ` · ${nf(j.loaded)} rows` : ''}`, el('button', { textContent: 'Cancel', onclick: () => api('cancel', { id }) }));
      if (j.done) {
        const w = L.watch; live = null; $('#busy').replaceChildren(); if (j.error) { toast(j.error); T = null; await loadTables(); return }
        if (w) { T = null; await loadTables(j.result) } else { tables = await api('tables'); drawTabs() }
        const msg = `Loaded ${nf(tables.find(t => t.id === j.result).rows)} rows in ${j.secs} s`, fit = w && (await api('dashes', { table: j.result })).find(d => d.auto && !d.missing.length);
        if (fit && T?.id === j.result) { await openDash(fit.id); toast(`${msg}. Opened the dashboard "${fit.name}"${fit.adds.length ? ' and added the column' + (fit.adds.length > 1 ? 's ' : ' ') + fit.adds.join(', ') : ''}.`) }
        else toast(msg, 'Open dashboard', act(async () => { if (T?.id !== j.result) await openTable(tables.find(t => t.id === j.result)); await openDash() })); return;
      }
      if (L.watch && j.loaded) {
        if (!L.columns.length) { const k = await api('peek', { id, start: 0, n: 1 }); if (k) { L.columns = k.columns.map(n => ({ name: n, kind: 'text' })); drawAll() } }
        const was = count; count = j.loaded; if (count !== was) { drawCount(); layout(); draw() }
      }
      await new Promise(r => setTimeout(r, 250));
    }
  } catch (e) { live = null; $('#busy').replaceChildren(); toast(e.message) }
}
async function runJob(label, start) {
  const { job: id } = await start;
  return busy(label, (async () => { for (; ;) { const j = await api('job', { id }); if (j.done) { if (j.error) throw Error(j.error); return j.result } await new Promise(r => setTimeout(r, 300)) } })());
}

/* ---------- group ---------- */
/* ---------- dashboards ---------- */
let dash = null, dashCharts = [], dashN = 0;
function closeDash() { dash = null; dashN++; dashCharts.forEach(c => c.dispose()); dashCharts = []; $('#dash').hidden = true }
const dashDef = d => ({ steps: d.steps, cards: d.cards });
async function openDash(id) {
  closePanel();
  const list = await api('dashes', { table: T.id }); let d = list.find(x => x.id === id);
  if (d?.missing.length) throw Error(`"${d.name}" doesn't fit this table. Missing: ${d.missing.join(', ')}.`);
  if (d?.adds.length) { await busy('Preparing columns…', api('dash_prepare', { table: T.id, id })); const names = d.adds.join(', '); await loadTables(T.id); toast(`Added the columns this dashboard needs: ${names}`) }
  if (!d) d = await busy('Building overview…', api('dash_overview', { table: T.id }));
  dash = d; dash.list = list; drawDash();
}
const saveDash = () => api('dash_save', { id: dash.id, name: dash.name, def: dashDef(dash), auto: dash.auto });
async function drawDash() {
  const my = ++dashN, D = dash, box = $('#dash'); dashCharts.forEach(c => c.dispose()); dashCharts = []; box.hidden = false;
  const own = !!D.id, fits = D.list.filter(x => !x.missing.length), bad = D.list.filter(x => x.missing.length);
  const pick = select([['', 'Overview (automatic)'], ...fits.map(x => [x.id, x.name]), ...bad.map(x => [x.id, x.name + ' (does not fit this table)'])], D.id || '', act(async e => { try { await openDash(e.target.value) } catch (x) { e.target.value = D.id || ''; throw x } }));
  pick.ariaLabel = 'Dashboard';
  const top = el('div', { className: 'dtop' }, pick,
    own ? el('button', { textContent: 'Add figure', onclick: figureDlg }) : el('button', { textContent: 'Save as my dashboard', onclick: () => ask('Save dashboard', 'Name', T.name.slice(0, 40), 'Save', async v => { const id = (await api('dash_save', { name: v, def: dashDef(D), auto: true })).id; await openDash(id) }) }),
    own ? el('button', { textContent: 'Rename', onclick: () => ask('Rename dashboard', 'Name', D.name, 'Rename', async v => { await api('dash_save', { id: D.id, name: v, def: dashDef(D), auto: D.auto }); await openDash(D.id) }) }) : '',
    own ? el('button', { textContent: 'Delete', onclick: () => dialog(`Delete the dashboard "${D.name}"?`, el('p', { textContent: 'Your data is not affected.' }), 'Delete dashboard', async () => { await api('dash_drop', { id: D.id }); await openDash() }) }) : '',
    own ? el('label', {}, el('input', { type: 'checkbox', checked: D.auto, onchange: act(async e => { D.auto = e.target.checked; await saveDash() }) }), ' Open after importing a matching file') : '',
    el('span', { className: 'grow' }), el('button', { textContent: 'Back to table', onclick: closeDash }));
  const nums = el('div', { className: 'dnums' }), grid = el('div', { className: 'dgrid' });
  box.replaceChildren(top, nums, grid, own ? el('p', { className: 'note', textContent: 'To add a chart: go back to the table, click Chart, set it up, then Add to dashboard. Filters on the table also apply here.' }) : '');
  const jobs = D.cards.map(c => {
    const tools = own ? el('button', { className: 'link dx', textContent: '✕', ariaLabel: 'Remove ' + c.title, title: 'Remove from dashboard', onclick: act(async () => { D.cards.splice(D.cards.indexOf(c), 1); await saveDash(); drawDash() }) }) : '';
    const q = { filters: [...S.filters, ...(c.filters || [])], search: S.search || c.search || '' };
    if (c.kind === 'number') { const v = el('div', { className: 'dval', textContent: '…' }); nums.append(el('div', { className: 'dcard' }, el('div', { className: 'dlab', textContent: c.title }), v, tools)); return async () => { const x = await api('number', { table: T.id, card: { ...c, ...q } }); v.textContent = x === null ? 'none' : typeof x === 'number' && Math.abs(x) >= 1e7 ? compact(x) : nf(x); v.title = nf(x) } }
    const plot = el('div', { className: c.kind === 'table' ? 'dtable' : 'dplot', textContent: 'Calculating…' }), note = el('div', { className: 'note' });
    const f = (c.filters || []).map(f => `${f.col} ${OPS[f.op]} ${Array.isArray(f.value) ? f.value.map(v => v ?? '(blank)').join(', ') : f.value ?? ''}${f.op === 'between' ? ' and ' + f.value2 : ''}`).join('; ');
    grid.append(el('div', { className: 'dcard' }, el('h3', { textContent: c.title }), f ? el('div', { className: 'note', textContent: 'Only: ' + f }) : '', plot, note, tools));
    return async () => {
      let d; try { d = await api('chart', { table: T.id, config: { type: c.type, x: c.x, y: c.y, split: c.split, ...q } }) } catch (e) { plot.textContent = e.message; return }
      if (my !== dashN) return; plot.textContent = ''; note.textContent = d.notes.join(' ');
      if (!(d.points || d.x).length) { plot.textContent = 'No rows to show.'; return }
      if (c.kind === 'table') { plot.append(dataTable(d)); return }
      const h = c.type === 'bar' && !d.ordered && !d.splitName ? Math.max(220, d.x.length * 26 + 60) : 280; plot.style.height = h + 'px';
      const ch = echarts.init(plot); dashCharts.push(ch); ch.setOption(chartOption(d, c).o);
    };
  });
  // a few at a time, so the figures appear while larger charts are still being calculated
  let i = 0; await busy('Calculating dashboard…', Promise.all([0, 1, 2].map(async () => { while (i < jobs.length && my === dashN) await act(jobs[i++])() })));
}
function dataTable(d) {
  const tr = (tag, vs) => el('tr', {}, ...vs.map(v => el(tag, { className: typeof v === 'number' ? 'num' : '', textContent: typeof v === 'number' ? nf(v) : v ?? '' })));
  return el('table', {}, ...(d.points ? [tr('th', [d.xName, d.yName]), ...d.points.slice(0, 500).map(p => tr('td', p))] : [tr('th', [d.xName, ...d.series.map(s => s.name)]), ...d.x.slice(0, 2000).map((x, i) => tr('td', [String(x), ...d.series.map(s => s.data[i])]))]));
}
function figureDlg() {
  const y = { agg: 'count', col: '' }, name = el('input', { placeholder: 'Total sales' }), box = el('div', { className: 'row' });
  const show = () => { const only = ['sum', 'avg', 'median'].includes(y.agg), cs = T.columns.filter(c => !only || c.kind === 'number'); if ((y.agg !== 'count' && !y.col) || (y.col && !cs.some(c => c.name === y.col))) y.col = cs[0]?.name || ''; box.replaceChildren(select(AGGS, y.agg, e => { y.agg = e.target.value; show() }), select([...(y.agg === 'count' ? [['', 'all rows']] : []), ...cs.map(c => [c.name, c.name])], y.col, e => y.col = e.target.value)) }; show();
  dialog('Add figure', el('div', {}, fld('Title', name), box), 'Add figure', async () => {
    if (!name.value.trim()) throw Error('Give the figure a title.');
    const card = { kind: 'number', title: name.value.trim(), y: { agg: y.agg, ...(y.col ? { col: y.col } : {}) } }; await api('number', { table: T.id, card });
    dash.cards.push(card); for (const s of T.config?.steps || []) if (!dash.steps.some(x => JSON.stringify(x) === JSON.stringify(s))) dash.steps.push(s); await saveDash(); drawDash();
  });
}
async function addCard() {
  if (!chartData) return; const list = (await api('dashes', { table: T.id })).filter(d => !d.missing.length), title = el('input', { value: $('#ctitle').textContent });
  const to = select([...list.map(d => [d.id, d.name]), ['', 'New dashboard…']], list.at(-1)?.id || '', () => nw.hidden = !!to.value), name = el('input', { placeholder: 'Monthly report' }), nw = fld('Name of the new dashboard', name), as = select([['chart', 'Chart'], ['table', 'Table']], 'chart'); nw.hidden = !!to.value;
  const card = { type: CH.type, x: CH.x, y: CH.y, split: CH.split, filters: S.filters, search: S.search };
  dialog('Add to dashboard', el('div', {}, fld('Title', title), fld('Show as', as), fld('Dashboard', to), nw, S.filters.length || S.search ? el('p', { className: 'note', textContent: 'The current filters are saved with it.' }) : ''), 'Add', async () => {
    const d = list.find(x => x.id === to.value) || { steps: [], cards: [], auto: true, name: name.value }; d.cards.push(structuredClone({ kind: as.value, title: title.value.trim() || 'Chart', ...card }));
    const steps = [...d.steps]; for (const s of T.config?.steps || []) if (!steps.some(x => JSON.stringify(x) === JSON.stringify(s))) steps.push(s);
    const r = await api('dash_save', { id: d.id, name: d.name, def: { steps, cards: d.cards }, auto: d.auto }); toast(`Added to ${d.name}`, 'Open dashboard', act(() => openDash(r.id)));
  });
}
new ResizeObserver(() => dashCharts.forEach(c => c.resize())).observe($('#dash'));

function closePanel() { chart?.dispose(); chart = null; $('#panel').hidden = true; $('#panel').classList.remove('wide') }
const BUCKETS = [['', 'Exact value'], ['year', 'Year'], ['quarter', 'Quarter'], ['month', 'Month'], ['week', 'Week'], ['day', 'Day'], ['weekday', 'Weekday']];
const AGGS = [['sum', 'Sum'], ['avg', 'Average'], ['count', 'Count'], ['distinct', 'Count unique'], ['min', 'Smallest'], ['max', 'Largest'], ['median', 'Median']];
function groupPanel(editExisting, col) {
  let src = T, cfg, replace = null;
  if (editExisting) { src = tables.find(t => t.id === T.source); if (!src) return toast('The table this was grouped from has been removed.'); cfg = structuredClone(T.config); replace = T.id }
  else { const n = T.columns.find(c => c.kind === 'number' && !/\b(id|no|nr|zip|year)\b/i.test(c.name)); cfg = { rows: [{ col: col || (T.columns.find(c => c.kind === 'text') || T.columns[0]).name }], values: [n ? { agg: 'sum', col: n.name } : { agg: 'count' }], split: null, filters: S.filters, search: S.search } }
  const kind = n => src.columns.find(c => c.name === n)?.kind, names = src.columns.map(c => [c.name, c.name]);
  cfg.rows.forEach(r => { if (kind(r.col) === 'date' && r.bucket == null) r.bucket = 'month' });
  const p = $('#panel'); closePanel(); p.hidden = false;
  const dimRow = (d, rm, on) => el('div', { className: 'row' }, select(names, d.col, e => { d.col = e.target.value; d.bucket = kind(d.col) === 'date' ? 'month' : ''; on() }), kind(d.col) === 'date' ? select(BUCKETS, d.bucket || '', e => d.bucket = e.target.value) : null, el('button', { textContent: '✕', ariaLabel: 'Remove', onclick: () => { rm(); on() } }));
  const paintP = () => {
    const err = el('div', { className: 'err' }), go = el('button', { className: 'primary', textContent: replace ? 'Update table' : 'Create table' });
    go.onclick = async () => { go.disabled = true; err.textContent = ''; try { const r = await busy('Grouping…', api('group', { table: src.id, config: cfg, replace })); closePanel(); await loadTables(r.table) } catch (e) { err.textContent = e.message } go.disabled = false };
    p.replaceChildren(el('h2', { textContent: `Group ${src.name}` }), el('h3', { textContent: 'Group by' }), ...cfg.rows.map((d, i) => dimRow(d, () => cfg.rows.splice(i, 1), paintP)), el('button', { className: 'link', textContent: '+ Add column', onclick: () => { const u = src.columns.find(c => !cfg.rows.some(r => r.col === c.name)) || src.columns[0]; cfg.rows.push({ col: u.name, bucket: u.kind === 'date' ? 'month' : '' }); paintP() } }),
      el('h3', { textContent: 'Calculate' }), ...cfg.values.map((v, i) => el('div', { className: 'row' }, select(AGGS, v.agg, e => { v.agg = e.target.value; if (v.agg !== 'count' && !v.col) v.col = src.columns[0].name; if (['sum', 'avg', 'median'].includes(v.agg) && kind(v.col) !== 'number') v.col = src.columns.find(c => c.kind === 'number')?.name; paintP() }), select([...(v.agg === 'count' ? [['', 'all rows']] : []), ...src.columns.filter(c => !['sum', 'avg', 'median'].includes(v.agg) || c.kind === 'number').map(c => [c.name, c.name])], v.col || '', e => v.col = e.target.value || undefined), el('button', { textContent: '✕', ariaLabel: 'Remove', onclick: () => { cfg.values.splice(i, 1); paintP() } }))),
      el('button', { className: 'link', textContent: '+ Add calculation', onclick: () => { cfg.values.push({ agg: 'count' }); paintP() } }),
      el('h3', { textContent: 'Spread across columns (optional)' }), cfg.split ? dimRow(cfg.split, () => cfg.split = null, paintP) : el('button', { className: 'link', textContent: '+ Choose column', onclick: () => { const u = src.columns.find(c => c.kind === 'text' && !cfg.rows.some(r => r.col === c.name)) || src.columns[0]; cfg.split = { col: u.name, bucket: u.kind === 'date' ? 'month' : '' }; paintP() } }),
      cfg.filters?.length || cfg.search ? el('p', { className: 'note', textContent: 'Only rows matching the filters are included.' }) : '', err, el('div', { className: 'acts' }, el('button', { textContent: 'Close', onclick: closePanel }), go));
  };
  paintP();
}

/* ---------- charts ---------- */
let chart = null, CH = null, chartN = 0;
const colorMap = {};   // a value keeps its colour while the app is open, whatever is filtered
function chartPanel(col) {
  const num = T.columns.filter(c => c.kind === 'number'), kind = n => T.columns.find(c => c.name === n)?.kind;
  const val = T.kind === 'group' ? num[0] : num.find(c => !/\b(id|no|nr|zip|year)\b/i.test(c.name));
  const x = col && kind(col) !== 'number' ? col : (T.kind === 'group' ? T.columns[0] : T.columns.find(c => c.kind === 'date') || T.columns.find(c => c.kind === 'text') || T.columns[0]).name;
  const yc = col && kind(col) === 'number' ? T.columns.find(c => c.name === col) : val;
  const timey = kind(x) === 'date' || /\((year|quarter|month|week|day)\)$/.test(x);
  CH = { type: timey ? 'line' : 'bar', x: { col: x, bucket: kind(x) === 'date' ? 'month' : '' }, y: yc && yc.name !== x ? { agg: 'sum', col: yc.name } : { agg: 'count' }, split: null };
  closePanel(); const p = $('#panel'); p.hidden = false; p.classList.add('wide');
  const paintP = () => {
    const names = T.columns.map(c => [c.name, c.name]), nums = num.map(c => [c.name, c.name]), sc = CH.type === 'scatter', hi = CH.type === 'histogram', lab = (t, s) => el('label', {}, t, s), ch = fn => e => { fn(e.target.value); paintP() };
    const ctl = el('div', { className: 'ctl' },
      lab('Chart', select([['bar', 'Bars'], ['stack', 'Stacked bars'], ['line', 'Line'], ['area', 'Area'], ['scatter', 'Scatter'], ['histogram', 'Histogram']], CH.type, ch(v => { CH.type = v; if (['scatter', 'histogram'].includes(v)) { if (kind(CH.x.col) !== 'number') CH.x = { col: num[0]?.name }; CH.split = null; if (v === 'scatter' && kind(CH.y.col) !== 'number') CH.y = { agg: 'sum', col: (num[1] || num[0])?.name } } }))),
      lab(sc || hi ? 'Number column' : 'Across', select(sc || hi ? nums : names, CH.x.col, ch(v => CH.x = { col: v, bucket: kind(v) === 'date' ? 'month' : '' }))),
      !sc && !hi && kind(CH.x.col) === 'date' ? lab('By', select(BUCKETS, CH.x.bucket || '', ch(v => CH.x.bucket = v))) : null,
      !sc && !hi ? lab('Show', select(AGGS, CH.y.agg, ch(v => { CH.y.agg = v; if (v !== 'count' && !CH.y.col) CH.y.col = num[0]?.name || T.columns[0].name; if (['sum', 'avg', 'median'].includes(v) && kind(CH.y.col) !== 'number') CH.y.col = num[0]?.name }))) : null,
      !hi ? lab('Of', select([...(CH.y.agg === 'count' && !sc ? [['', 'all rows']] : []), ...(sc || ['sum', 'avg', 'median'].includes(CH.y.agg) ? nums : names)], CH.y.col || '', ch(v => CH.y.col = v || undefined))) : null,
      !sc && !hi ? lab('Split by', select([['', 'Nothing'], ...names], CH.split?.col || '', ch(v => CH.split = v ? { col: v, bucket: kind(v) === 'date' ? 'year' : '' } : null))) : null);
    p.replaceChildren(el('h2', { id: 'ctitle' }), ctl, el('div', { id: 'plot' }), el('div', { id: 'cnotes', className: 'note' }), el('div', { className: 'acts' }, el('button', { textContent: 'Show as table', onclick: chartTable }), el('button', { textContent: 'Add to dashboard', onclick: act(addCard) }), el('button', { textContent: 'Save image', onclick: savePng }), el('button', { textContent: 'Close', onclick: closePanel })));
    drawChart();
  };
  paintP();
}
const compact = v => Math.abs(v) >= 1e4 ? Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 }).format(v) : nf(v);
let chartData = null;
function chartOption(d, C) {
  const ink = css('--ink'), ink2 = css('--ink2'), line = css('--line'), axis = css('--axis'), surf = css('--surface'), pal = [1, 2, 3, 4, 5, 6, 7, 8].map(i => css('--s' + i));
  const title = d.points ? `${d.yName} against ${d.xName}` : C.type === 'histogram' ? `Distribution of ${d.xName}` : `${d.yName} by ${d.xName}${d.splitName ? ' and ' + d.splitName : ''}`;
  const colour = (s, i) => {
    if (!d.splitName) return pal[0]; if (s.name === 'Other') return axis;
    const m = colorMap[T.id + '|' + d.splitName] ||= {}; const used = new Set(d.series.map(x => m[x.name]).filter(v => v != null));
    if (m[s.name] == null) { let k = 0; while (used.has(k)) k++; m[s.name] = k } return pal[m[s.name] % 8];
  };
  const horiz = C.type === 'bar' && !d.ordered && !d.splitName, hist = C.type === 'histogram', bar = ['bar', 'stack', 'histogram'].includes(C.type), stacked = C.type === 'stack' || (C.type === 'area' && d.splitName);
  const cat = { type: 'category', data: d.x, inverse: horiz, axisLine: { lineStyle: { color: axis } }, axisTick: { show: false }, axisLabel: { color: ink2, hideOverlap: true, width: horiz ? 150 : undefined, overflow: 'truncate' } };
  const value = name => ({ type: 'value', name, nameLocation: 'middle', nameGap: 48, nameTextStyle: { color: ink2 }, axisLabel: { color: ink2, formatter: compact, hideOverlap: true }, splitLine: { lineStyle: { color: line } }, axisLine: { show: false } });
  const o = {
    animation: false, backgroundColor: surf, textStyle: { fontFamily: 'system-ui, sans-serif', color: ink }, grid: { left: 24, right: 32, top: d.series?.length > 1 ? 44 : 20, bottom: 24, containLabel: true },
    tooltip: { trigger: d.points ? 'item' : 'axis', axisPointer: { type: bar ? 'shadow' : 'line' }, backgroundColor: surf, borderColor: axis, textStyle: { color: ink }, valueFormatter: v => v == null ? 'no data' : nf(v), confine: true },
    legend: d.series?.length > 1 ? { top: 4, left: 0, type: 'scroll', textStyle: { color: ink2 }, icon: 'roundRect', itemWidth: 12, itemHeight: 12 } : undefined
  };
  if (d.points) Object.assign(o, { xAxis: { ...value(d.xName), nameGap: 28, scale: true }, yAxis: { ...value(d.yName), scale: true }, series: [{ type: 'scatter', symbolSize: 8, data: d.points, itemStyle: { color: pal[0], opacity: .55, borderColor: surf, borderWidth: 1 } }] });
  else Object.assign(o, {
    xAxis: horiz ? value() : cat, yAxis: horiz ? cat : value(),
    series: d.series.map((s, i) => ({
      name: s.name, type: bar ? 'bar' : 'line', data: s.data, stack: stacked ? 'a' : undefined, barMaxWidth: 24, barGap: '8%', barCategoryGap: hist ? '6%' : undefined, symbol: 'circle', showSymbol: d.x.length === 1, symbolSize: 8, connectNulls: false, lineStyle: { width: 2 }, areaStyle: C.type === 'area' ? { opacity: .1 } : undefined,
      itemStyle: { color: colour(s, i), borderRadius: !bar || stacked ? 0 : horiz ? [0, 4, 4, 0] : [4, 4, 0, 0], ...(stacked && bar ? { borderColor: surf, borderWidth: 1 } : {}) },
      label: horiz ? { show: true, position: 'right', color: ink, formatter: p => compact(p.value) } : undefined
    }))
  });
  return { o, title };
}
async function drawChart() {
  const my = ++chartN, plot = $('#plot'); if (!plot || !T) return; let d;
  try { d = await busy('Calculating chart…', api('chart', { table: T.id, config: { ...CH, ...query() } })) } catch (e) { if (my === chartN) { chart?.dispose(); chart = null; chartData = null; plot.textContent = e.message } return }
  if (my !== chartN || !plot.isConnected) return;
  chartData = d; chart?.dispose(); plot.textContent = ''; chart = echarts.init(plot);
  const { o, title } = chartOption(d, CH);
  $('#ctitle').textContent = title; $('#cnotes').textContent = d.notes.join(' ');
  chart.setOption(o);
}
new ResizeObserver(() => chart?.resize()).observe($('#panel'));
matchMedia('(prefers-color-scheme:dark)').addEventListener('change', () => { if (chart) drawChart(); if (dash) drawDash() });
function chartTable() {
  if (chartData) dialog($('#ctitle').textContent, el('div', { className: 'tbl' }, dataTable(chartData)), null, null, true);
}
function savePng() {
  if (!chart) return; const c = document.createElement('canvas'), i = new Image, t = $('#ctitle').textContent;
  i.onload = () => { c.width = i.width; c.height = i.height + 80; const g = c.getContext('2d'); g.fillStyle = css('--surface'); g.fillRect(0, 0, c.width, c.height); g.fillStyle = css('--ink'); g.font = '600 32px system-ui'; g.fillText(t, 32, 52, c.width - 64); g.drawImage(i, 0, 80); act(async () => { const r = await api('save_image', { name: t, png: c.toDataURL('image/png').split(',')[1] }); toast(`Saved ${r.name}`, 'Show file', () => api('reveal', { path: r.path })) })() };
  i.src = chart.getDataURL({ pixelRatio: 2, backgroundColor: css('--surface') });
}

/* ---------- toolbar ---------- */
$('#open').onclick = $('#open2').onclick = openDlg;
$('#group').onclick = () => { closeDash(); groupPanel(false) };
$('#chart').onclick = () => { closeDash(); chartPanel() };
$('#dashboard').onclick = act(() => dash ? closeDash() : openDash());
$('#undo').onclick = act(async () => { await api('undo', { table: T.id }); pages = new Map(); draw(); summary(); toast('Edit undone') });
$('#search').onkeydown = act(async e => { if (e.key === 'Enter' && T) { S.search = e.target.value.trim(); await refresh() } });
$('#search').addEventListener('search', act(async () => { if (T && !$('#search').value && S.search) { S.search = ''; await refresh() } }));
$('#addcol').onclick = () => {
  const n = el('input', { placeholder: 'Total' }), f = el('textarea', { rows: 3, placeholder: '[Price] * [Quantity]' }), out = el('p', { className: 'note', textContent: 'Write a formula to see the first results.' }); let t;
  f.oninput = () => { clearTimeout(t); t = setTimeout(async () => { if (!f.value.trim()) return; try { out.textContent = 'First rows: ' + (await api('formula_test', { table: T.id, formula: f.value })).map(v => v ?? '(blank)').join(',  ') } catch (e) { out.textContent = e.message } }, 350) };
  const pick = select([['', 'Insert a column…'], ...T.columns.map(c => [c.name, c.name])], '', e => { if (e.target.value) { f.setRangeText(`[${e.target.value}]`, f.selectionStart, f.selectionEnd, 'end'); e.target.value = ''; f.focus(); f.oninput() } });
  const help = el('div', { className: 'note' }); help.innerHTML = 'Examples: <code>[Price] * 1.25</code> &nbsp; <code>if([Qty] &gt; 10, \'big\', \'small\')</code> &nbsp; <code>round([Price], 1)</code> &nbsp; <code>[First] || \' \' || [Last]</code> &nbsp; <code>year([Date])</code><br>The column is calculated once. It does not update if you edit cells later.';
  dialog('Add column', el('div', {}, fld('Column name', n), fld('Formula', f), pick, out, help), 'Add column', async () => { await busy('Calculating…', api('add_column', { table: T.id, name: n.value, formula: f.value })); await loadTables(); S.left = 1e9; layout(); draw() });
};
$('#copy').onclick = () => {
  const n = el('input', { value: T.name + ' copy' }), d = el('input', { type: 'checkbox' });
  dialog('New table from this view', el('div', {}, el('p', { textContent: `Copies the ${nf(count)} rows shown now, with the current filters.` }), fld('Name', n), el('label', {}, d, ' Remove duplicate rows (every column identical)')), 'Create table', async () => { const id = await runJob('Copying…', api('copy', { table: T.id, query: query(), name: n.value.trim() || 'Copy', distinct: d.checked })); await loadTables(id) });
};
$('#export').onclick = act(async () => {
  const { folder } = await api('export_folder');
  const f = select([['xlsx', 'Excel (.xlsx)'], ['csv', 'CSV, comma separated'], ['csv_semicolon', 'CSV, semicolon and decimal comma (Swedish Excel)'], ['parquet', 'Parquet (small and fast, for data tools)']], 'xlsx', () => note()), info = el('p', { className: 'note' });
  const note = () => { const k = Math.ceil(count / 1048575); info.textContent = `${nf(count)} rows, with the current filters and sorting, saved to ${folder}.` + (f.value === 'xlsx' && k > 1 ? ` Excel allows 1,048,576 rows per sheet, so this becomes ${k} files.` : f.value.startsWith('csv') && k > 1 ? ' Excel cannot show all of these rows if you open the file there.' : '') }; note();
  dialog('Export', el('div', {}, fld('Format', f), info), 'Export', async () => { const r = await runJob('Exporting…', api('export', { table: T.id, query: query(), format: f.value })); toast(r.files.length > 1 ? `Saved ${r.files.length} files` : `Saved ${base(r.files[0])}`, 'Show file', () => api('reveal', { path: r.files[0] })) });
});
act(loadTables)();
