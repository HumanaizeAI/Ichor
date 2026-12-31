#!/usr/bin/env node
'use strict';
// Builds one self-contained HTML dashboard comparing Ichor and Obscura from benchmark JSON files.
//   node benchmarks/report.cjs benchmarks/results/{browser,livebrowser,runtime,http,queries,load}.json > benchmarks/results/browser.html
//   node benchmarks/report.cjs benchmarks/results/queries-{1000,6000,24000}.json > queries.html   # page sizes, on their own
//   node benchmarks/report.cjs --self-test
// A time is shown only when every attempt was verified. Anything else gets its reason and no bar.
// Ratios compare one task at a time. They are never averaged across tasks.
const fs = require('fs');
const path = require('path');

const ENGINES = ['Ichor', 'Obscura'];
const GOAL = 100; // Obscura's median divided by Ichor's, wanted on every task.
const SUITES = { // Input file name: tab label and what Ichor runs there.
  browser: ['Static CDP', 'Uses Ichor’s default CDP server, which does not run page scripts.'],
  livebrowser: ['Live CDP', 'Uses Ichor’s opt-in V8 server, which is only for trusted loopback pages.'],
  runtime: ['Local JS', 'Uses Ichor’s opt-in V8 build on trusted local pages.'],
  http: ['HTTP'], queries: ['Queries'], load: ['Load'],
};
const PAGE_HEIGHT = 900; // Estimated phone pixels of chart per page, so the report stays under 1800.
const METRICS = [
  { id: 'time', label: 'Time', key: 'median', word: 'faster', better: 'Median time. Lower is better. The thin line reaches p95.', format: ms },
  { id: 'memory', label: 'Memory', key: 'rss', word: 'less', better: 'Peak resident memory. Lower is better.', format: v => `${number(v)} MiB` },
  { id: 'rate', label: 'Throughput', key: 'rate', word: 'more', better: 'Pages per second. Higher is better.', format: v => `${number(v)}/s` },
];

function number(v) {
  if (v > 0 && v < 0.01) return '<0.01';
  return v.toLocaleString('en-US', { maximumFractionDigits: v < 10 ? 2 : v < 100 ? 1 : 0 });
}
function ms(v) { return v >= 10000 ? `${number(v / 1000)} s` : `${number(v)} ms`; }
/** Rounds down, so 99.96 never reads as 100. */
function times(v) {
  if (v < 0.01) return '<0.01×';
  const unit = v < 10 ? 100 : v < 100 ? 10 : 1;
  return `${number(Math.floor(v * unit + 1e-9) / unit)}×`;
}
function clean(value, limit = 400) {
  const text = String(value).replace(/\/(?:Users|home)\/[^/\s]+/g, '~').replace(/\s+/g, ' ').trim();
  return text.length > limit ? `${text.slice(0, limit - 1)}…` : text;
}
function esc(value) {
  return String(value).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
}
function sentence(text) { return text.charAt(0).toUpperCase() + text.slice(1); }

/** Errors may be strings, {reason|message|error, count} objects or a {reason: count} map. */
function reasons(errors) {
  if (errors == null || errors === '') return [];
  const list = Array.isArray(errors) ? errors : typeof errors === 'object'
    ? Object.entries(errors).filter(([, n]) => n).map(([reason]) => reason) : [errors];
  return [...new Set(list.map(e => clean(e && typeof e === 'object' ? e.reason ?? e.message ?? e.error ?? 'unknown error' : e, 160)))].filter(Boolean);
}
function flatten(versions) {
  if (versions == null) return [];
  if (typeof versions !== 'object') return [clean(versions)];
  return Object.entries(versions).filter(([, v]) => v != null).map(([name, v]) =>
    `${clean(name)}: ${clean(typeof v !== 'object' ? v : v.version ?? Object.entries(v).map(([k, x]) => `${k} ${typeof x === 'object' ? JSON.stringify(x) : x}`).join(', '))}`);
}

function readRow(raw, at) {
  const bad = why => { throw new Error(`rows[${at}]: ${why}`); };
  if (!raw || typeof raw !== 'object') bad('not an object');
  for (const key of ['task', 'engine']) if (typeof raw[key] !== 'string' || !raw[key].trim()) bad(`${key} must be a non-empty string`);
  for (const key of ['attempts', 'passed']) if (!Number.isInteger(raw[key]) || raw[key] < 0) bad(`${key} must be a whole number`);
  if (!ENGINES.includes(raw.engine)) bad(`engine must be ${ENGINES.join(' or ')}`);
  if (raw.passed > raw.attempts) bad('passed exceeds attempts');
  const value = key => {
    if (raw[key] == null) return null;
    if (typeof raw[key] !== 'number' || !Number.isFinite(raw[key]) || raw[key] < 0) bad(`${key} must be a non-negative number or null`);
    return raw[key];
  };
  const [median, p95, rss, rate] = ['median_ms', 'p95_ms', 'peak_rss_mib', 'pages_per_second'].map(value);
  const errors = reasons(raw.errors);
  const verified = raw.attempts > 0 && raw.passed === raw.attempts;
  if (!verified && (median !== null || p95 !== null)) bad('a row with a failed attempt must have null times');
  if (median !== null && p95 !== null && p95 < median) bad('p95_ms is below median_ms');
  const unsupported = !verified && raw.passed === 0 && errors.some(e => /unsupported|not supported|not implemented/i.test(e));
  return {
    task: sentence(clean(raw.task, 90).replace(/_/g, ' ')), engine: raw.engine, concurrency: raw.concurrency,
    attempts: raw.attempts, passed: raw.passed, errors, verified, unsupported,
    median, p95, rss: verified ? rss : null, rate: verified ? rate : null,
  };
}

function readSuite(name, data) {
  if (!data || !Array.isArray(data.rows) || !data.rows.length) throw new Error('rows must be a non-empty array');
  const rows = data.rows.map(readRow);
  const count = {};
  for (const r of rows) { const k = JSON.stringify([r.task, r.engine]); count[k] = (count[k] ?? 0) + 1; }
  const repeated = new Set(Object.keys(count).filter(k => count[k] > 1).map(k => JSON.parse(k)[0]));
  const tasks = new Map();
  for (const r of rows) {
    if (repeated.has(r.task) && r.concurrency != null) r.task += `, ${clean(r.concurrency, 20)} at once`;
    if (!tasks.has(r.task)) tasks.set(r.task, new Map());
    if (tasks.get(r.task).has(r.engine)) throw new Error(`two rows for "${r.task}" with ${r.engine}`);
    tasks.get(r.task).set(r.engine, r);
  }
  const notes = (Array.isArray(data.notes) ? data.notes : data.notes == null ? [] : typeof data.notes === 'object' ? flatten(data.notes) : [data.notes]).map(n => clean(n));
  const [label, about] = SUITES[name] ?? [sentence(name)];
  return { name, label, about, records: data.records, rows, tasks, notes, versions: flatten(data.versions) };
}

/** Compares one measure of one task. Null unless both engines verified and measured it. */
function compare(row, metric) {
  const [a, b] = ENGINES.map(e => row.get(e)?.[metric.key]);
  if (!(a > 0 && b > 0)) return null;
  const gain = metric.id === 'rate' ? a / b : b / a, ratio = Math.max(gain, 1 / gain);
  return { winner: ratio < 1.05 ? null : ENGINES[gain > 1 ? 0 : 1], ratio };
}

/** Speedup of one task: Obscura's median over Ichor's, or null when either is missing. */
function speedup(row) {
  const [a, b] = ENGINES.map(e => row.get(e));
  if (!(a?.median > 0 && b?.median > 0)) return null;
  const [fast, slow] = a.median <= b.median ? [a, b] : [b, a];
  return { value: b.median / a.median, met: b.median >= a.median * GOAL, overlap: fast.p95 !== null && fast.p95 >= slow.median };
}

/** Short status for a row that has no value to draw. */
function status(row) {
  if (!row) return ['–', 'Not tested'];
  if (row.verified) return ['–', 'Passed, not measured'];
  const why = row.errors.length ? `: ${row.errors.join('; ')}` : '';
  if (row.unsupported) return ['–', sentence(row.errors.join('; '))];
  if (!row.attempts) return ['–', `Not run${why}`];
  return ['✕', `Failed ${row.attempts - row.passed} of ${row.attempts}${why}`];
}

function details(row, engine) {
  if (!row) return `${engine}\nNot tested`;
  const lines = [engine, `${row.passed} of ${row.attempts} attempts verified`];
  if (row.median !== null) lines.push(`Median ${ms(row.median)}`);
  if (row.p95 !== null) lines.push(`p95 ${ms(row.p95)}`);
  if (row.rss !== null) lines.push(`Peak memory ${number(row.rss)} MiB`);
  if (row.rate !== null) lines.push(`${number(row.rate)} pages per second`);
  return [...lines, ...row.errors].join('\n');
}

const color = engine => `var(--c${ENGINES.indexOf(engine) + 1})`;

function chart(suite, metric) {
  const pages = [];
  let used = Infinity;
  for (const [task, row] of suite.tasks) {
    const values = ENGINES.map(e => row.get(e)?.[metric.key] ?? null);
    if (metric.id !== 'time' && values.every(v => v === null)) continue;
    const top = Math.max(...ENGINES.map((e, i) => Math.max(values[i] ?? 0, metric.id === 'time' ? row.get(e)?.p95 ?? 0 : 0))) || 1;
    const lines = ENGINES.map((engine, i) => {
      const r = row.get(engine), v = values[i];
      const open = `<div class="r" tabindex="0" data-tip="${esc(details(r, engine))}"><span class="n">${esc(engine)}</span>`;
      if (v === null) {
        const [icon, text] = status(r);
        return `${open}<span class="miss"><b class="${icon === '✕' ? 'bad' : ''}">${icon}</b> ${esc(text)}</span></div>`;
      }
      const at = x => `${(x / top * 100).toFixed(2)}%`;
      const whisker = metric.id === 'time' && r.p95 > v ? `<i class="w" style="left:${at(v)};width:${at(r.p95 - v)}"></i>` : '';
      return `${open}<span class="t"><i class="b" style="width:${at(v)};background:${color(engine)}"></i>${whisker}</span><span class="v">${metric.format(v)}</span></div>`;
    });
    const c = compare(row, metric);
    const versus = !c ? '' : `<small>${c.winner ? `${c.winner} ${times(c.ratio)} ${metric.word}` : 'About equal'}</small>`;
    const height = 38 + values.reduce((s, v) => s + (v === null ? 36 : 21), 0);
    if (used + height > PAGE_HEIGHT) { pages.push(''); used = 0; }
    used += height;
    pages[pages.length - 1] += `<section class="task"><h3><span>${esc(task)}</span>${versus}</h3>${lines.join('')}</section>`;
  }
  return pages;
}

function table(suite) {
  const has = key => suite.rows.some(r => r[key] !== null);
  const extra = [['rss', 'Memory, MiB'], ['rate', 'Pages/s']].filter(([key]) => has(key));
  const cell = v => `<td class="num">${v === null || v === undefined ? '–' : number(v)}</td>`;
  const body = [...suite.tasks].flatMap(([task, row]) => ENGINES.map(engine => {
    const r = row.get(engine);
    const note = r?.verified ? '' : `<small>${esc(status(r)[1])}</small>`;
    return `<tr><td>${esc(task)}</td><td>${esc(engine)}${note}</td><td class="num">${r ? `${r.passed}/${r.attempts}` : '–'}</td>${cell(r?.median)}${cell(r?.p95)}${extra.map(([key]) => cell(r?.[key])).join('')}</tr>`;
  }));
  return `<div class="scroll tall" tabindex="0" role="region" aria-label="${esc(suite.label)} data"><table><thead><tr><th>Task</th><th>Engine</th><th class="num">Verified</th><th class="num">Median, ms</th><th class="num">p95, ms</th>${extra.map(([, label]) => `<th class="num">${label}</th>`).join('')}</tr></thead><tbody>${body.join('')}</tbody></table></div>`;
}

/** Every task in one table, slowest Ichor result first. Rows without a ratio come last. */
function goals(suites) {
  const rows = suites.flatMap(suite => [...suite.tasks].map(([task, row]) => ({ suite, task, row, gain: speedup(row) })));
  rows.forEach((r, i) => { r.order = i; });
  rows.sort((a, b) => (a.gain?.value ?? Infinity) === (b.gain?.value ?? Infinity) ? a.order - b.order : (a.gain?.value ?? Infinity) - (b.gain?.value ?? Infinity));
  const cell = r => {
    if (r?.median != null) return `<b>${ms(r.median)}</b>${r.p95 === null ? '' : `<small>p95 ${ms(r.p95)}</small>`}`;
    if (!r) return 'Not tested';
    return r.verified ? 'Not measured' : r.unsupported ? 'Unsupported' : r.attempts ? `<span class="bad">✕</span> Failed ${r.attempts - r.passed}/${r.attempts}` : 'Not run';
  };
  const body = rows.map(({ suite, task, row, gain, order }) => {
    const why = ENGINES.filter(e => row.get(e)?.errors.length).map(e => `<small>${e}: ${esc(row.get(e).errors.join('; '))}</small>`).join('');
    const remark = gain && [gain.value < 1 && 'Ichor slower', gain.overlap && 'overlap'].filter(Boolean).join(', ');
    const [mark, word] = !gain ? ['–', 'Unmeasured'] : gain.met ? ['✓', 'Met'] : ['○', 'Unmet'];
    const keys = [order, ...ENGINES.map(e => row.get(e)?.median ?? ''), gain?.value ?? '', !gain ? 0 : gain.met ? 2 : 1];
    return `<tr data-keys="${keys.join()}"><td>${esc(task)}<small>${esc(suite.label)}</small>${why}</td>${ENGINES.map(e => `<td>${cell(row.get(e))}</td>`).join('')}<td>${gain ? `<b>${times(gain.value)}</b>` : '–'}${remark ? `<small>${sentence(remark)}</small>` : ''}</td><td class="nowrap"><span class="${gain?.met ? 'good' : 'mute'}">${mark}</span> ${word}</td></tr>`;
  });
  const heads = ['Task', ...ENGINES, 'Speedup', `${GOAL}× goal`].map((label, i) => `<th scope="col" aria-sort="${i === 3 ? 'ascending' : 'none'}"><button type="button" data-sort="${i}">${label}</button></th>`);
  return `<p class="soft">Speedup is Obscura’s median time divided by Ichor’s for that task alone. Below 1× means Ichor is slower. Select a heading to sort. Rows without a value stay last.</p>
<div class="scroll tall" tabindex="0" role="region" aria-label="Speedup for every task"><table class="goal"><thead><tr>${heads.join('')}</tr></thead><tbody>${body.join('')}</tbody></table></div>
<p class="soft">Unmeasured means at least one engine has no verified time, so there is no ratio. “Overlap” means the faster engine’s p95 reaches the slower engine’s median, so the difference may be noise. Delays and process startup count when a task includes them, which can cap its speedup.</p>`;
}

function attemptsNote(rows) {
  const timed = rows.filter(r => r.median !== null).map(r => r.attempts);
  if (!timed.length) return 'Neither engine has a timed result.';
  const [low, high] = [Math.min(...timed), Math.max(...timed)];
  return `${low === high ? low : `${low} to ${high}`} attempt${high === 1 ? '' : 's'} per timed result.${low < 20 ? ' With fewer than 20, p95 is close to the slowest one.' : ''}`;
}
function notesList(notes) {
  return notes.length ? `<details><summary>Notes and versions</summary><ul>${notes.map(n => `<li>${esc(n)}</li>`).join('')}</ul></details>` : '';
}
const legend = () => `<div class="key">${ENGINES.map(e => `<span><i style="background:${color(e)}"></i>${esc(e)}</span>`).join('')}</div>`;
const viewButtons = views => `<div class="views" role="group" aria-label="Measure">${views.map((v, i) => `<button type="button" data-view="${v.id}" aria-pressed="${!i}">${v.label}</button>`).join('')}</div>`;
const viewBodies = views => views.map((v, i) => `<div data-for="${v.id}"${i ? ' hidden' : ''}>${v.html}</div>`).join('\n');

function panel(suite) {
  const views = METRICS.filter(m => m.id === 'time' || suite.rows.some(r => r[m.key] !== null)).map(metric => {
    const pages = chart(suite, metric);
    const pager = pages.length > 1 ? `<div class="pager"><button type="button" data-step="-1">Previous</button><span aria-live="polite">1 of ${pages.length}</span><button type="button" data-step="1">Next</button></div>` : '';
    return { id: metric.id, label: metric.label, html: `<p class="soft">${metric.better} Bars are scaled within each task.</p>${pages.map((p, i) => `<div class="page"${i ? ' hidden' : ''}>${p}</div>`).join('')}${pager}` };
  });
  views.push({ id: 'table', label: 'Table', html: table(suite) });
  const runs = attemptsNote(suite.rows);
  const more = [...suite.notes.slice(1), ...suite.versions];
  return `<div class="bar">${legend()}${viewButtons(views)}</div>
${viewBodies(views)}
<p class="soft">${suite.about ? `${suite.about} ` : ''}${runs}${suite.notes.length ? ` ${esc(suite.notes[0])}` : ''}</p>
${notesList(more)}`;
}

function overview(suites) {
  const gains = suite => [...suite.tasks.values()].map(speedup).filter(Boolean);
  const passed = (suite, engine) => `<td><b>${suite.rows.filter(r => r.engine === engine && r.verified).length}/${suite.tasks.size}</b></td>`;
  const lines = suites.map(suite => {
    const values = gains(suite).map(g => g.value), [low, high] = [times(Math.min(...values)), times(Math.max(...values))];
    const range = !values.length ? '<span class="soft">Unmeasured</span>' : low === high ? low : `${low} to ${high}`;
    return `<tr><th scope="row">${esc(suite.label)}</th>${ENGINES.map(e => passed(suite, e)).join('')}<td><b>${gains(suite).filter(g => g.met).length}/${suite.tasks.size}</b></td><td>${range}</td></tr>`;
  });
  const all = suites.flatMap(gains), total = suites.reduce((n, s) => n + s.tasks.size, 0), met = all.filter(g => g.met).length;
  return `<p><b>Goal: Ichor at least ${GOAL}× faster than Obscura on every task.</b> ${met === total ? `Met on all ${total}.` : `Not met: ${met} of ${total} tasks reach it, ${all.length - met} are measured below it and ${total - all.length} are unmeasured.`}</p>
<div class="scroll"><table class="over"><thead><tr><th scope="col">Tasks</th>${ENGINES.map(e => `<th scope="col">${e} passed</th>`).join('')}<th scope="col">At ${GOAL}×</th><th scope="col">Speedup range</th></tr></thead><tbody>
${lines.join('\n')}</tbody></table></div>`;
}

const STYLE = `
:root{color-scheme:light dark;--ink:var(--foreground,light-dark(#191919,#efefef));--soft:var(--muted-foreground,light-dark(#666,#9c9c9c));
--line:var(--border,light-dark(#e3e3e3,#383838));--fill:var(--muted,light-dark(#f1f1f1,#2a2a2a));--bad:var(--destructive,light-dark(#c62f30,#eb6263));
--c1:var(--chart-1,light-dark(#257de0,#338ced));--c2:var(--chart-2,light-dark(#f47230,#e76624))}
*{box-sizing:border-box}[hidden]{display:none!important}
body{margin:0;color:var(--ink);font:14px/1.4 var(--font-sans,system-ui,sans-serif);position:relative}
main{max-width:960px;margin:auto}h1{font-size:18px;line-height:1.3;margin:0}h3{font-size:13px;margin:0 0 4px;overflow-wrap:anywhere}
p{margin:6px 0}.soft,small{color:var(--soft);font-size:12px}small{display:block;font-weight:400}
.scroll{overflow-x:auto}.tall{max-height:900px;overflow:auto}
table{border-collapse:collapse;width:100%;font-size:12px}th,td{text-align:left;vertical-align:top;padding:6px 10px 6px 0;border-bottom:1px solid var(--line)}
thead th{color:var(--soft);font-weight:500}.num,.v,.over b{font-variant-numeric:tabular-nums}.num{text-align:right;white-space:nowrap}
.over{margin-top:10px}.over b,.goal b{font-weight:600}.over th,.over td{padding-top:4px;padding-bottom:4px}
.goal td{overflow-wrap:anywhere;font-variant-numeric:tabular-nums}.goal td:first-child{min-width:104px}.goal .nowrap{white-space:nowrap}
.goal th{position:sticky;top:0;z-index:1;padding:0 8px 0 0;background:var(--background,Canvas)}.goal th button{padding:6px 0;font-size:12px;text-align:left}
.goal [aria-sort=ascending] button,.goal [aria-sort=descending] button{color:var(--ink);font-weight:600}
.goal [aria-sort=ascending] button::after{content:" ↑"}.goal [aria-sort=descending] button::after{content:" ↓"}
.bad{color:var(--bad)}.good{color:var(--success,light-dark(#008a17,#0aac23))}.mute{color:var(--soft)}
button{font:inherit;font-size:13px;color:var(--soft);background:none;border:0;padding:6px 10px;border-radius:6px;cursor:pointer}
button:hover{color:var(--ink)}button:disabled{opacity:.4;cursor:default}:focus-visible{outline:2px solid var(--ring,var(--c1));outline-offset:1px}
.tabs{display:flex;flex-wrap:wrap;gap:4px;margin:14px 0 10px}
.tabs [aria-selected=true]{color:var(--ink);background:var(--fill);font-weight:600}
.bar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:6px 16px}
.key{display:flex;flex-wrap:wrap;gap:4px 14px;font-size:12px}.key i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px}
.views{display:flex;background:var(--fill);border-radius:8px;padding:2px}.views button{padding:4px 9px;font-size:12px}
.views [aria-pressed=true]{color:var(--ink);font-weight:600;background:var(--background,light-dark(#fff,#191919))}
.page{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:14px 28px;margin:10px 0}
h3{display:flex;justify-content:space-between;gap:12px;align-items:baseline}h3 small{white-space:nowrap}
.r{display:grid;grid-template-columns:52px minmax(0,1fr) 62px;gap:8px;align-items:center;min-height:21px;font-size:12px;border-radius:4px}
.r:hover{background:var(--fill)}.n{color:var(--soft);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.t{position:relative;height:12px;border-left:1px solid var(--soft)}.b{display:block;height:100%;min-width:1px;border-radius:0 4px 4px 0}
.w{position:absolute;top:3px;height:6px;border-right:1px solid var(--ink);background:linear-gradient(var(--ink),var(--ink)) center/100% 1px no-repeat}
.v{text-align:right;white-space:nowrap}
.miss{grid-column:2/4;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden;overflow-wrap:anywhere}
.miss b{color:var(--soft)}.miss b.bad{color:var(--bad)}
.pager{display:flex;align-items:center;justify-content:center;gap:8px;font-size:12px}
summary{cursor:pointer;font-size:12px;color:var(--soft)}details ul{margin:6px 0;padding-left:18px;font-size:12px;max-height:160px;overflow:auto;overflow-wrap:anywhere}
.sweep{margin-top:14px}svg{display:block;width:100%;height:auto;overflow:visible}svg text{fill:var(--soft);font-size:11px;font-variant-numeric:tabular-nums}svg .end{fill:var(--ink)}
svg path{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round}svg .p95{stroke-width:1.5;opacity:.6}svg circle{stroke:var(--background,Canvas);stroke-width:1.5}
.grid{stroke:var(--line)}.goalline{stroke:var(--soft);stroke-width:1.5;stroke-dasharray:6 4}.hit{fill:transparent}.hit:hover,.hit:focus{fill:var(--soft);fill-opacity:.1}
#tip{position:absolute;z-index:1;pointer-events:none;white-space:pre-line;max-width:260px;padding:8px 10px;font-size:12px;border:1px solid var(--line);border-radius:6px;
color:var(--popover-foreground,var(--ink));background:var(--popover,light-dark(#fff,#242424));box-shadow:0 4px 14px #0003;overflow-wrap:anywhere}
#tip::first-line{font-weight:600}
@media (max-width:480px){.over th,.over td,.goal td{padding-right:6px}.views button{padding:4px 7px}}`;

const SCRIPT = `
function order(a,b,down){if(a===''||b==='')return (a==='')-(b==='');return down?b-a:a-b}
if(typeof document!=='undefined'){
const $$=(q,e=document)=>[...e.querySelectorAll(q)],tip=document.getElementById('tip'),tabs=$$('[role=tab]');
const hide=()=>{tip.hidden=true};
function select(tab){hide();for(const t of tabs){const on=t===tab;t.setAttribute('aria-selected',on);t.tabIndex=on?0:-1;document.getElementById(t.getAttribute('aria-controls')).hidden=!on}}
tabs.forEach((t,i)=>{t.onclick=()=>select(t);t.onkeydown=e=>{const to={ArrowRight:i+1,ArrowLeft:i-1,Home:0,End:tabs.length-1}[e.key];
if(to==null)return;e.preventDefault();const next=tabs[(to+tabs.length)%tabs.length];select(next);next.focus()}});
for(const b of $$('[data-view]'))b.onclick=()=>{hide();const p=b.closest('.panel');for(const x of $$('[data-view]',p))x.setAttribute('aria-pressed',x===b);
for(const v of $$('[data-for]',p))v.hidden=v.dataset.for!==b.dataset.view};
for(const pager of $$('.pager')){const pages=$$('.page',pager.parentNode),steps=$$('button',pager);let at=0;
const show=()=>{hide();pages.forEach((p,i)=>{p.hidden=i!==at});pager.querySelector('span').textContent=at+1+' of '+pages.length;steps[0].disabled=!at;steps[1].disabled=at===pages.length-1};
for(const b of steps)b.onclick=()=>{at+=+b.dataset.step;show()};show()}
for(const r of $$('[data-tip]')){const show=()=>{tip.textContent=r.dataset.tip;tip.hidden=false;const a=r.getBoundingClientRect(),o=document.body.getBoundingClientRect();
tip.style.left=Math.max(0,Math.min(a.left-o.left+(r.closest('svg')?0:60),o.width-tip.offsetWidth))+'px';
const below=a.bottom-o.top+4,above=a.top-o.top-tip.offsetHeight-4;tip.style.top=(below+tip.offsetHeight>o.height&&above>0?above:below)+'px'};
r.onmouseenter=r.onfocus=r.onclick=show;r.onmouseleave=r.onblur=hide}
for(const b of $$('[data-sort]'))b.onclick=()=>{const th=b.parentNode,down=th.getAttribute('aria-sort')==='ascending',at=+b.dataset.sort,body=b.closest('table').tBodies[0];
for(const x of $$('th',th.parentNode))x.setAttribute('aria-sort',x!==th?'none':down?'descending':'ascending');
const key=r=>r.dataset.keys.split(',')[at];body.append(...[...body.rows].sort((a,b)=>order(key(a),key(b),down)))};
document.addEventListener('keydown',e=>{if(e.key==='Escape')hide()})}`;

function shell(title, body) {
  return `<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${title}</title><style>${STYLE}</style></head>
<body><main><h1>${title}</h1>
<p class="soft">A result is measured only when every attempt was correct. Failed and unsupported tasks have no time and no ratio.</p>
${body}
</main><div id="tip" aria-hidden="true" hidden></div><script>${SCRIPT}</script></body></html>
`;
}

/** Live CDP leads when present. The goal table follows it, then the other suites in the order given. */
function page(given) {
  const live = given.filter(s => s.name === 'livebrowser'), suites = [...live, ...given.filter(s => !live.includes(s))];
  const tabs = suites.map(s => ({ label: s.label, html: panel(s) }));
  tabs.splice(live.length, 0, { label: `${GOAL}× goal`, html: goals(suites) });
  return shell('Ichor and Obscura benchmarks', `${overview(suites)}
<div class="tabs" role="tablist" aria-label="Benchmarks">${tabs.map((t, i) => `<button type="button" role="tab" id="tab-${i}" aria-controls="panel-${i}" aria-selected="${!i}" tabindex="${i ? -1 : 0}">${esc(t.label)}</button>`).join('')}</div>
${tabs.map((t, i) => `<div class="panel" role="tabpanel" id="panel-${i}" aria-labelledby="tab-${i}"${i ? ' hidden' : ''}>${t.html}</div>`).join('\n')}`);
}

const SWEEP = /^queries-(\d+)$/;
const WHOLE = 'Whole session'; // Contains the cold answer and every warm question, so it is never counted with them.

/** Checks that files differ only in page size, then returns them from small to large. */
function readSweep(suites) {
  for (const s of suites) {
    if (s.records !== Number(SWEEP.exec(s.name)[1]) || !s.records) throw new Error(`${s.name}.json: records does not match the file name`);
    if (s.versions.join() !== suites[0].versions.join()) throw new Error(`${s.name}.json: versions differ from ${suites[0].name}.json, so page sizes cannot be compared`);
    s.label = `${number(s.records)} records`;
  }
  if (new Set(suites.map(s => s.records)).size !== suites.length) throw new Error('the same page size is given twice');
  return [...suites].sort((a, b) => a.records - b.records);
}

/** Round tick values inside a log range: decades, or 1, 2 and 5 steps when the range is short. */
function logTicks(low, high) {
  const pick = steps => {
    const ticks = [];
    for (let e = Math.floor(Math.log10(low)); e <= Math.ceil(Math.log10(high)); e++) for (const s of steps) ticks.push(Number(`${s}e${e}`));
    return ticks.filter(v => v >= low && v <= high);
  };
  const decades = pick([1]);
  return decades.length > 1 ? decades : pick([1, 2, 5]);
}

/** One question kind across page sizes. Both axes are logarithmic. `series` holds {color, label, points: [{v, p95}|null]}. */
function sizeChart(suites, task, series, [low, high], format, goal) {
  const [W, H, L, R, T, B] = [340, 150, 46, 58, 10, 22];
  const sizes = suites.map(s => Math.log(s.records)), span = sizes[sizes.length - 1] - sizes[0] || 1;
  const x = i => L + 14 + (sizes[i] - sizes[0]) / span * (W - L - R - 14);
  const y = v => T + (Math.log(high) - Math.log(v)) / (Math.log(high) - Math.log(low)) * (H - T - B);
  const f = n => n.toFixed(1);
  const grid = logTicks(low, high).map(v => `<line class="grid" x1="${L}" x2="${W - R}" y1="${f(y(v))}" y2="${f(y(v))}"/><text x="${L - 6}" y="${f(y(v) + 4)}" text-anchor="end">${format(v)}</text>`).join('');
  const line = goal ? `<line class="goalline" x1="${L}" x2="${W - R}" y1="${f(y(goal))}" y2="${f(y(goal))}"/>` : '';
  const ends = [];
  const marks = series.map(({ color: c, points }, k) => {
    const at = i => x(i) + (series.length > 1 ? k * 6 - 3 : 0);
    const path = points.map((p, i) => p && `${points[i - 1] ? 'L' : 'M'}${f(at(i))} ${f(y(p.v))}`).filter(Boolean).join('');
    const last = points.length - 1;
    if (points[last]) ends.push({ y: y(points[last].v), text: format(points[last].v) });
    return `<path d="${path}" style="stroke:${c}"/>${points.map((p, i) => !p ? '' : `${p.p95 > p.v ? `<path class="p95" d="M${f(at(i))} ${f(y(p.v))}V${f(y(p.p95))}m-3 0h6" style="stroke:${c}"/>` : ''}<circle cx="${f(at(i))}" cy="${f(y(p.v))}" r="4" style="fill:${c}"/>`).join('')}`;
  }).join('');
  ends.sort((a, b) => a.y - b.y);
  if (ends.length > 1 && ends[1].y - ends[0].y < 13) { const mid = (ends[0].y + ends[1].y) / 2; ends[0].y = mid - 6.5; ends[1].y = mid + 6.5; }
  const labels = ends.map(e => `<text class="end" x="${W - R + 8}" y="${f(e.y + 4)}">${e.text}</text>`).join('');
  const hits = suites.map((s, i) => {
    const row = s.tasks.get(task), gain = row && speedup(row);
    const tip = [`${task}, ${s.label}`, ...ENGINES.map(e => details(row?.get(e), e)), gain ? `Speedup ${times(gain.value)}` : 'No speedup'].join('\n');
    const left = i ? (x(i - 1) + x(i)) / 2 : L, right = i < suites.length - 1 ? (x(i) + x(i + 1)) / 2 : W - R + 6;
    return `<text x="${f(x(i))}" y="${H - 5}" text-anchor="middle">${s.records >= 1000 ? `${number(s.records / 1000)}k` : s.records}</text><rect class="hit" x="${f(left)}" y="0" width="${f(right - left)}" height="${H}" tabindex="0" role="img" aria-label="${esc(tip)}" data-tip="${esc(tip)}"/>`;
  }).join('');
  return `<svg viewBox="0 0 ${W} ${H}" role="group" aria-label="${esc(task)} by page size">${grid}${line}${marks}${labels}${hits}</svg>`;
}

function sweepPage(given) {
  const suites = readSweep(given), tasks = [...new Set(suites.flatMap(s => [...s.tasks.keys()]))];
  const rowOf = (s, task, e) => s.tasks.get(task)?.get(e);
  const range = (values, floor = Infinity, top = 0) => [Math.min(floor, ...values) / 1.3, Math.max(top, ...values) * 1.3];
  const card = (task, body) => {
    const missing = suites.flatMap(s => ENGINES.filter(e => !(rowOf(s, task, e)?.median > 0)).map(e => `<small>${s.label}, ${e}: ${esc(status(rowOf(s, task, e))[1])}</small>`));
    return `<section class="task"><h3><span>${esc(task)}</span></h3>${task === WHOLE ? '<small>Contains the first answer and all warm questions</small>' : ''}${body ?? '<p class="soft">Nothing to compare</p>'}${missing.join('')}</section>`;
  };
  const time = tasks.map(task => {
    const series = ENGINES.map(e => ({ color: color(e), points: suites.map(s => { const r = rowOf(s, task, e); return r?.median > 0 ? { v: r.median, p95: r.p95 } : null; }) }));
    const values = series.flatMap(s => s.points).filter(Boolean).flatMap(p => [p.v, p.p95 ?? p.v]);
    return card(task, values.length ? sizeChart(suites, task, series, range(values), ms) : null);
  });
  const gains = task => suites.map(s => s.tasks.has(task) ? speedup(s.tasks.get(task)) : null);
  const shared = range(tasks.flatMap(gains).filter(Boolean).map(g => g.value), 1, GOAL); // One scale for every question kind.
  const ratio = tasks.map(task => {
    const points = gains(task).map(g => g && { v: g.value, p95: null });
    return card(task, points.some(Boolean) ? sizeChart(suites, task, [{ color: color('Ichor'), points }], shared, times, GOAL) : null);
  });
  const views = [
    { id: 'time', label: 'Time', html: `<p class="soft">Median time by page size. Lower is better, and the thin line reaches p95. Each chart has its own logarithmic scale.</p><div class="page">${time.join('')}</div>` },
    { id: 'speedup', label: 'Speedup', html: `<p class="soft">Obscura’s median divided by Ichor’s. Below 1× means Ichor is slower. All charts share one logarithmic scale, and the dashed line is the ${GOAL}× goal.</p><div class="page">${ratio.join('')}</div>` },
    { id: 'table', label: 'Table', html: goals(suites) },
  ];
  const separate = tasks.filter(t => t !== WHOLE), all = separate.flatMap(gains), met = all.filter(g => g?.met).length, unmeasured = all.filter(g => !g).length;
  const heads = suites.map(s => `<th scope="col">${s.label}</th>`).join('');
  const lines = tasks.map(task => `<tr><th scope="row">${esc(task)}</th>${gains(task).map(g => `<td>${g ? `<b>${times(g.value)}</b>${g.met ? ' <span class="good">✓</span>' : ''}${g.overlap ? '<small>Overlap</small>' : ''}` : '<span class="soft">Unmeasured</span>'}</td>`).join('')}</tr>`);
  const notes = [...new Set(suites.flatMap(s => s.notes))];
  return shell('Query speed by page size', `<p><b>Goal: Ichor at least ${GOAL}× faster than Obscura.</b> ${met} of ${all.length} results reach it${unmeasured ? `, with ${unmeasured} unmeasured` : ''}.${tasks.includes(WHOLE) ? ' The whole session is not counted, because it contains the other results.' : ''}</p>
<div class="scroll"><table class="over"><thead><tr><th scope="col">Speedup</th>${heads}</tr></thead><tbody>${lines.join('')}</tbody></table></div>
<p class="soft">“Overlap” means the faster engine’s p95 reaches the slower engine’s median, so the difference may be noise.</p>
<div class="panel sweep"><div class="bar">${legend()}${viewButtons(views)}</div>
${viewBodies(views)}
<p class="soft">${attemptsNote(suites.flatMap(s => s.rows))}</p>
${notesList([...notes, ...suites[0].versions])}</div>`);
}

function selfTest() {
  const assert = require('assert');
  const row = (engine, extra) => ({ task: 'load_page', engine, attempts: 2, passed: 2, median_ms: 10, p95_ms: 12, samples_ms: [8, 12], errors: [], ...extra });
  const failed = { median_ms: null, p95_ms: null };
  const suite = (rows, extra) => readSuite('http', { rows, ...extra });

  assert.deepStrictEqual([0, 0.004, 8.256, 15.52, 1234.5, 12345].map(ms), ['0 ms', '<0.01 ms', '8.26 ms', '15.5 ms', '1,235 ms', '12.3 s']);
  assert.strictEqual(clean('/Users/someone/x\n y'), '~/x y');
  assert.deepStrictEqual(reasons(['a', 'a', { reason: 'b' }]), ['a', 'b']);
  assert.deepStrictEqual(reasons({ timeout: 2, mismatch: 0 }), ['timeout']);
  assert.deepStrictEqual(reasons(null), []);

  for (const [bad, why] of [
    [{ engine: '' }, /engine/], [{ engine: 'Playwright Chromium' }, /Ichor or Obscura/], [{ passed: 3 }, /exceeds/], [{ attempts: '2' }, /attempts/], [{ median_ms: -1 }, /median_ms/],
    [{ median_ms: '9' }, /median_ms/], [{ p95_ms: 9 }, /below/], [{ passed: 1 }, /null times/], [{ passed: 0, attempts: 0 }, /null times/],
  ]) assert.throws(() => suite([row('Ichor', bad)]), why);
  assert.throws(() => suite([]), /non-empty/);
  assert.throws(() => suite([row('Ichor'), row('Ichor')]), /two rows/);
  assert.strictEqual(suite([row('Ichor', { concurrency: 1 }), row('Ichor', { concurrency: 8 })]).tasks.size, 2);

  const mixed = suite([
    row('Ichor', { peak_rss_mib: 20, pages_per_second: 9 }), row('Obscura', { median_ms: 40, p95_ms: 50, peak_rss_mib: 60, pages_per_second: 3 }),
    row('Ichor', { task: 'click', passed: 0, ...failed, errors: ['clicking is unsupported'], peak_rss_mib: 777 }), row('Obscura', { task: 'click', median_ms: 1, p95_ms: 1 }),
    row('Ichor', { task: 'slow' }), row('Obscura', { task: 'slow', passed: 1, ...failed, errors: ['timeout'], peak_rss_mib: 999 }),
    row('Ichor', { task: 'only one' }),
  ], { versions: { Ichor: { version: '1' } }, notes: '<img src=x onerror=alert(1)>' });
  assert.strictEqual(mixed.label, 'HTTP');
  const [load, click, slow, alone] = mixed.tasks.values();
  for (const [metric, want] of [[METRICS[0], 4], [METRICS[1], 3], [METRICS[2], 3]]) {
    const got = compare(load, metric);
    assert.strictEqual(got.winner, 'Ichor');
    assert.ok(Math.abs(got.ratio - want) < 1e-9);
  }
  for (const row of [click, slow, alone]) assert.deepStrictEqual([compare(row, METRICS[0]), speedup(row)], [null, null], 'a failed or missing result is never compared');
  const pair = (a, b, p95 = null) => suite([row('Ichor', { median_ms: a, p95_ms: p95 }), row('Obscura', { median_ms: b, p95_ms: null })]);
  const only = s => [...s.tasks.values()][0];
  assert.deepStrictEqual([[30, 10], [10, 10.2], [0, 5]].map(([a, b]) => compare(only(pair(a, b)), METRICS[0])?.winner), ['Obscura', null, undefined]);

  assert.deepStrictEqual([99.96, 100, 0.2349, 9.999, 0.001, 1234.9].map(times), ['99.9×', '100×', '0.23×', '9.99×', '<0.01×', '1,234×']);
  assert.deepStrictEqual([99.99, 100, 101].map(b => speedup(only(pair(1, b))).met), [false, true, true]);
  assert.deepStrictEqual([speedup(only(pair(10, 12, 12))).overlap, speedup(only(pair(10, 12, 11))).overlap], [true, false]);
  assert.strictEqual(speedup(only(pair(40, 10))).value, 0.25);
  const named = (name, ...tasks) => readSuite(name, { rows: tasks.flatMap(([task, a, b]) => [row('Ichor', { task, median_ms: a, p95_ms: a }), row('Obscura', { task, median_ms: b, p95_ms: b })]) });
  const ranked = goals([mixed, named('browser', ['far', 1, 250], ['behind', 50, 10]), named('livebrowser', ['near', 10, 999])]);
  const at = ['>Behind<', '>Load page<', '>Near<', '>Far<', '>Click<', '>Slow<', '>Only one<'].map(name => ranked.indexOf(name));
  assert.ok(at.every((x, i) => x > (at[i - 1] ?? 0)), 'slowest Ichor result first and unmeasured rows last');
  assert.deepStrictEqual([/> Met</g, /> Unmet</g, /> Unmeasured</g].map(x => ranked.match(x).length), [1, 3, 3]);
  assert.ok(ranked.includes('Static CDP') && ranked.includes('Live CDP') && ranked.includes('Ichor slower') && ranked.includes('Failed 1/2'));
  const top = overview([named('browser', ['a', 1, 200], ['b', 10, 5]), mixed]);
  assert.ok(top.includes('0.5× to 200×') && top.includes('1 of 6 tasks reach it, 2 are measured below it and 3 are unmeasured'), 'ranges, never averages');
  assert.ok(overview([named('load', ['a', 1, 100])]).includes('Met on all 1.'));
  const order = new Function(`${SCRIPT};return order`)();
  const sorted = down => ['5', '', '0.2', '30', ''].sort((a, b) => order(a, b, down));
  assert.deepStrictEqual([sorted(false), sorted(true)], [['0.2', '5', '30', '', ''], ['30', '5', '0.2', '', '']]);

  const html = page([mixed, readSuite('load', { rows: [row('Obscura', { median_ms: undefined, p95_ms: undefined, errors: undefined })] })]);
  assert.strictEqual(html.match(/class="b"/g).length, 9, 'five times, two memory and two throughput bars');
  for (const text of ['Failed 1 of 2: timeout', 'Clicking is unsupported', 'Not tested', 'Passed, not measured', 'Ichor 4× faster', 'Ichor 3× less', 'Ichor 3× more']) assert.ok(html.includes(text), text);
  assert.ok(!/777|999/.test(html), 'a failed row shows no measurement');
  assert.ok(!html.includes('<img') && html.includes('&lt;img'));
  assert.ok(!/https?:|\d(?:vh|vb|vmax)\b/.test(html), 'no network and no viewport heights');
  assert.ok(!/NaN|undefined|Infinity/.test(html.replace(SCRIPT, '')));
  const many = suite(Array.from({ length: 60 }, (_, i) => row('Ichor', { task: `t${i}` })));
  assert.ok(chart(many, METRICS[0]).length > 1, 'long suites are split into pages');

  const led = page([named('browser', ['a', 1, 2]), named('livebrowser', ['b', 1, 2])]);
  assert.deepStrictEqual([...led.matchAll(/id="tab-\d"[^>]*>([^<]+)/g)].map(m => m[1]), ['Live CDP', '100× goal', 'Static CDP']);
  assert.ok(led.indexOf('>Live CDP</th>') < led.indexOf('>Static CDP</th>'));
  assert.ok(/id="panel-0"[^>]*tab-0">/.test(led) && led.match(/role="tabpanel"[^>]* hidden>/g).length === 2);

  const size = (n, a, b, extra) => readSuite(`queries-${n}`, { records: n, versions: { Ichor: '1' }, notes: ['same note'], ...extra, rows: ['warm_count', 'whole_session'].flatMap(task => [
    row('Ichor', { task, median_ms: a, p95_ms: a && a * 2, passed: a ? 2 : 1, errors: a ? [] : ['timeout'] }), row('Obscura', { task, median_ms: b, p95_ms: b })]) });
  const swept = sweepPage([size(24000, 1, 100), size(1000, 4, 2), size(6000, null, 9)]);
  assert.deepStrictEqual([...swept.matchAll(/<th scope="col">([\d,]+ records)/g)].map(m => m[1]), ['1,000 records', '6,000 records', '24,000 records']);
  assert.ok(swept.includes('1 of 3 results reach it, with 1 unmeasured') && swept.includes('whole session is not counted'), 'the whole session is not counted again');
  assert.ok(swept.includes('6,000 records, Ichor: Failed 1 of 2: timeout') && swept.includes('<b>0.5×</b>') && swept.includes('<b>100×</b>'));
  assert.strictEqual(swept.match(/same note/g).length, 1);
  assert.strictEqual(swept.match(/<circle/g).length, 14, 'only verified medians and their ratios are drawn');
  assert.ok(!/NaN|undefined|Infinity/.test(swept.replace(SCRIPT, '')) && !/https?:|\d(?:vh|vb|vmax)\b/.test(swept));
  assert.throws(() => sweepPage([size(1000, 1, 2), size(1000, 1, 2)]), /given twice/);
  assert.throws(() => sweepPage([size(1000, 1, 2, { records: 6000 })]), /does not match/);
  assert.throws(() => sweepPage([size(1000, 1, 2), size(6000, 1, 2, { versions: { Ichor: '2' } })]), /versions differ/);
  assert.deepStrictEqual([logTicks(0.03, 5), logTicks(6, 60)], [[0.1, 1], [10, 20, 50]]);
  console.log('report.cjs self-test passed');
}

function main(args) {
  if (args.length === 1 && args[0] === '--self-test') return selfTest();
  if (!args.length || args.some(a => a.startsWith('-'))) {
    console.error('usage: node benchmarks/report.cjs FILE.json... > report.html\n       node benchmarks/report.cjs --self-test');
    process.exitCode = 2;
    return;
  }
  const suites = args.map(file => {
    try { return readSuite(path.basename(file, '.json'), JSON.parse(fs.readFileSync(file, 'utf8'))); }
    catch (error) { throw new Error(`${path.basename(file)}: ${clean(error.message)}`); }
  });
  const sweep = suites.filter(s => SWEEP.test(s.name)).length;
  if (sweep && sweep !== suites.length) throw new Error('give the queries-N.json files on their own, so queries are not counted twice');
  process.stdout.write(sweep ? sweepPage(suites) : page(suites));
}

try { main(process.argv.slice(2)); } catch (error) {
  console.error(process.argv[2] === '--self-test' ? error : `report: ${error.message}`);
  process.exitCode = 1;
}
