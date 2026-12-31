#!/usr/bin/env node
'use strict';
// Builds one self-contained HTML dashboard comparing Ichor and Obscura from benchmark JSON files.
//   node benchmarks/report.cjs benchmarks/results/{browser,load,runtime,http}.json > benchmarks/results/browser.html
//   node benchmarks/report.cjs --self-test
// A time is shown only when every attempt was verified. Anything else gets its reason and no bar.
const fs = require('fs');
const path = require('path');

const ENGINES = ['Ichor', 'Obscura'];
const PAGE_HEIGHT = 900; // Estimated phone pixels of chart per page, so the report stays under 1800.
const METRICS = [
  { id: 'time', label: 'Time', key: 'median', words: ['faster', 'Faster'], better: 'Median time. Lower is better. The thin line reaches p95.', format: ms },
  { id: 'memory', label: 'Memory', key: 'rss', words: ['less', 'Less memory'], better: 'Peak resident memory. Lower is better.', format: v => `${number(v)} MiB` },
  { id: 'rate', label: 'Throughput', key: 'rate', words: ['more', 'More pages/s'], better: 'Pages per second. Higher is better.', format: v => `${number(v)}/s` },
];

function number(v) {
  if (v > 0 && v < 0.01) return '<0.01';
  return v.toLocaleString('en-US', { maximumFractionDigits: v < 10 ? 2 : v < 100 ? 1 : 0 });
}
function ms(v) { return v >= 10000 ? `${number(v / 1000)} s` : `${number(v)} ms`; }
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
  return { name, label: name.length <= 4 ? name.toUpperCase() : sentence(name), rows, tasks, notes, versions: flatten(data.versions) };
}

/** Compares one measure over tasks that both engines verified, as a geometric mean of ratios. */
function compare(rows, metric) {
  const logs = [];
  for (const row of rows) {
    const [a, b] = ENGINES.map(e => row.get(e)?.[metric.key]);
    if (a > 0 && b > 0) logs.push(Math.log(metric.id === 'rate' ? a / b : b / a));
  }
  if (!logs.length) return null;
  const mean = logs.reduce((s, x) => s + x, 0) / logs.length, ratio = Math.exp(Math.abs(mean));
  return { winner: ratio < 1.05 ? null : ENGINES[mean > 0 ? 0 : 1], ratio, shared: logs.length };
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
    const c = compare([row], metric);
    const versus = !c ? '' : `<small>${c.winner ? `${c.winner} ${number(c.ratio)}× ${metric.words[0]}` : 'About equal'}</small>`;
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

function panel(suite, index) {
  const views = METRICS.filter(m => m.id === 'time' || suite.rows.some(r => r[m.key] !== null)).map(metric => {
    const pages = chart(suite, metric);
    const pager = pages.length > 1 ? `<div class="pager"><button type="button" data-step="-1">Previous</button><span aria-live="polite">1 of ${pages.length}</span><button type="button" data-step="1">Next</button></div>` : '';
    return { id: metric.id, label: metric.label, html: `<p class="soft">${metric.better} Bars are scaled within each task.</p>${pages.map((p, i) => `<div class="page"${i ? ' hidden' : ''}>${p}</div>`).join('')}${pager}` };
  });
  views.push({ id: 'table', label: 'Table', html: table(suite) });
  const timed = suite.rows.filter(r => r.median !== null).map(r => r.attempts);
  const [low, high] = [Math.min(...timed), Math.max(...timed)];
  const runs = timed.length ? `${low === high ? low : `${low} to ${high}`} attempt${high === 1 ? '' : 's'} per timed result.${low < 20 ? ' With fewer than 20, p95 is close to the slowest one.' : ''}` : 'Neither engine has a timed result.';
  const more = [...suite.notes.slice(1), ...suite.versions];
  return `<div class="panel" role="tabpanel" id="panel-${index}" aria-labelledby="tab-${index}"${index ? ' hidden' : ''}>
<div class="bar"><div class="key">${ENGINES.map(e => `<span><i style="background:${color(e)}"></i>${esc(e)}</span>`).join('')}</div>
<div class="views" role="group" aria-label="Measure">${views.map((v, i) => `<button type="button" data-view="${v.id}" aria-pressed="${!i}">${v.label}</button>`).join('')}</div></div>
${views.map((v, i) => `<div data-for="${v.id}"${i ? ' hidden' : ''}>${v.html}</div>`).join('\n')}
<p class="soft">${runs}${suite.notes.length ? ` ${esc(suite.notes[0])}` : ''}</p>
${more.length ? `<details><summary>Notes and versions</summary><ul>${more.map(n => `<li>${esc(n)}</li>`).join('')}</ul></details>` : ''}
</div>`;
}

function overview(suites) {
  const line = (label, cell) => `<tr><th scope="row">${label}</th>${suites.map(s => `<td>${cell(s)}</td>`).join('')}</tr>`;
  const verified = engine => line(`${engine} verified`, suite => {
    const good = suite.rows.filter(r => r.engine === engine && r.verified).length, total = suite.tasks.size;
    return `<b>${good}/${total}</b><small>tasks</small><span class="meter"><i style="width:${(good / total * 100).toFixed(2)}%;background:${color(engine)}"></i></span>`;
  });
  const measures = METRICS.filter(m => suites.some(s => s.rows.some(r => r[m.key] !== null))).map(metric => line(metric.words[1], suite => {
    const c = compare(suite.tasks.values(), metric);
    if (!c) return '<span class="soft">–</span>';
    const result = c.winner ? `<i class="dot" style="background:${color(c.winner)}"></i>${c.winner} <b>${number(c.ratio)}×</b>` : 'About equal';
    return `${result}<small>${c.shared} shared</small>`;
  }));
  return `<div class="scroll"><table class="over"><thead><tr><td></td>${suites.map(s => `<th scope="col">${esc(s.label)}</th>`).join('')}</tr></thead><tbody>
${[...ENGINES.map(verified), ...measures].join('\n')}</tbody></table></div>
<p class="soft">Ratios are geometric means over shared tasks, meaning those that both engines passed and measured. Within 5% counts as about equal.</p>`;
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
.over{margin-top:10px}.over td{min-width:68px}.over b{font-size:14px;font-weight:600}
.meter{display:block;height:4px;max-width:120px;margin:3px 0;border-radius:2px;background:var(--fill);overflow:hidden}.meter i{display:block;height:100%}
button{font:inherit;font-size:13px;color:var(--soft);background:none;border:0;padding:6px 10px;border-radius:6px;cursor:pointer}
button:hover{color:var(--ink)}button:disabled{opacity:.4;cursor:default}:focus-visible{outline:2px solid var(--ring,var(--c1));outline-offset:1px}
.tabs{display:flex;gap:4px;margin:14px 0 10px;border-bottom:1px solid var(--line);overflow-x:auto}
.tabs button{border-radius:0;border-bottom:2px solid transparent;padding:8px 12px;font-size:14px}
.tabs [aria-selected=true]{color:var(--ink);border-color:var(--ink);font-weight:600}
.tabs button:focus-visible{outline-offset:-2px}
.bar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:6px 16px}
.key{display:flex;flex-wrap:wrap;gap:4px 14px;font-size:12px}.key i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px}
.views{display:flex;background:var(--fill);border-radius:8px;padding:2px}.views button{padding:4px 9px;font-size:12px}
.views [aria-pressed=true]{color:var(--ink);font-weight:600;background:var(--background,light-dark(#fff,#191919))}
.page{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:14px 28px;margin:10px 0}
h3{display:flex;justify-content:space-between;gap:12px;align-items:baseline}h3 small{white-space:nowrap}
.dot{display:inline-block;width:8px;height:8px;border-radius:2px;margin-right:4px}
.r{display:grid;grid-template-columns:52px minmax(0,1fr) 62px;gap:8px;align-items:center;min-height:21px;font-size:12px;border-radius:4px}
.r:hover{background:var(--fill)}.n{color:var(--soft);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.t{position:relative;height:12px;border-left:1px solid var(--soft)}.b{display:block;height:100%;min-width:1px;border-radius:0 4px 4px 0}
.w{position:absolute;top:3px;height:6px;border-right:1px solid var(--ink);background:linear-gradient(var(--ink),var(--ink)) center/100% 1px no-repeat}
.v{text-align:right;white-space:nowrap}
.miss{grid-column:2/4;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2;overflow:hidden;overflow-wrap:anywhere}
.miss b{color:var(--soft)}.miss .bad{color:var(--bad)}
.pager{display:flex;align-items:center;justify-content:center;gap:8px;font-size:12px}
summary{cursor:pointer;font-size:12px;color:var(--soft)}details ul{margin:6px 0;padding-left:18px;font-size:12px;max-height:160px;overflow:auto;overflow-wrap:anywhere}
#tip{position:absolute;z-index:1;pointer-events:none;white-space:pre-line;max-width:260px;padding:8px 10px;font-size:12px;border:1px solid var(--line);border-radius:6px;
color:var(--popover-foreground,var(--ink));background:var(--popover,light-dark(#fff,#242424));box-shadow:0 4px 14px #0003;overflow-wrap:anywhere}
#tip::first-line{font-weight:600}
@media (max-width:480px){.over th,.over td{padding-right:6px}.tabs button{padding:8px 10px}}`;

const SCRIPT = `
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
tip.style.left=Math.max(0,Math.min(a.left-o.left+60,o.width-tip.offsetWidth))+'px';
const below=a.bottom-o.top+4,above=a.top-o.top-tip.offsetHeight-4;tip.style.top=(below+tip.offsetHeight>o.height&&above>0?above:below)+'px'};
r.onmouseenter=r.onfocus=r.onclick=show;r.onmouseleave=r.onblur=hide}
document.addEventListener('keydown',e=>{if(e.key==='Escape')hide()});`;

function page(suites) {
  return `<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Ichor and Obscura benchmarks</title><style>${STYLE}</style></head>
<body><main><h1>Ichor and Obscura benchmarks</h1>
<p class="soft">A result is measured only when every attempt was correct. Failed and unsupported tasks have no time.</p>
${overview(suites)}
<div class="tabs" role="tablist" aria-label="Benchmarks">${suites.map((s, i) => `<button type="button" role="tab" id="tab-${i}" aria-controls="panel-${i}" aria-selected="${!i}" tabindex="${i ? -1 : 0}">${esc(s.label)}</button>`).join('')}</div>
${suites.map(panel).join('\n')}
</main><div id="tip" aria-hidden="true" hidden></div><script>${SCRIPT}</script></body></html>
`;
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
  for (const [metric, want] of [[METRICS[0], 4], [METRICS[1], 3], [METRICS[2], 3]]) {
    const got = compare(mixed.tasks.values(), metric);
    assert.deepStrictEqual([got.winner, got.shared], ['Ichor', 1], 'a failed or missing result is never compared');
    assert.ok(Math.abs(got.ratio - want) < 1e-9);
  }
  const against = (a, b) => compare(suite([row('Ichor', { median_ms: a, p95_ms: null }), row('Obscura', { median_ms: b, p95_ms: null })]).tasks.values(), METRICS[0])?.winner;
  assert.deepStrictEqual([against(30, 10), against(10, 10.2), against(0, 5)], ['Obscura', null, undefined]);

  const html = page([mixed, readSuite('load', { rows: [row('Obscura', { median_ms: undefined, p95_ms: undefined, errors: undefined })] })]);
  assert.strictEqual(html.match(/class="b"/g).length, 9, 'five times, two memory and two throughput bars');
  for (const text of ['Failed 1 of 2: timeout', 'Clicking is unsupported', 'Not tested', 'Passed, not measured', 'Ichor 4× faster', 'Ichor 3× less', 'Ichor 3× more']) assert.ok(html.includes(text), text);
  assert.ok(!/777|999/.test(html), 'a failed row shows no measurement');
  assert.ok(!html.includes('<img') && html.includes('&lt;img'));
  assert.ok(!/https?:|\d(?:vh|vb|vmax)\b/.test(html), 'no network and no viewport heights');
  assert.ok(!/NaN|undefined|Infinity/.test(html));
  const many = suite(Array.from({ length: 60 }, (_, i) => row('Ichor', { task: `t${i}` })));
  assert.ok(chart(many, METRICS[0]).length > 1, 'long suites are split into pages');
  new Function(SCRIPT);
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
  process.stdout.write(page(suites));
}

try { main(process.argv.slice(2)); } catch (error) {
  console.error(process.argv[2] === '--self-test' ? error : `report: ${error.message}`);
  process.exitCode = 1;
}
