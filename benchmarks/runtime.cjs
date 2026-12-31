#!/usr/bin/env node
/* Time cold processes that run a trusted page's JavaScript: Obscura against Ichor.

   node benchmarks/runtime.cjs --runs 7 --json out.json
   node benchmarks/runtime.cjs --self-test     needs nothing but Node

Everything is sequential: one engine process starts, answers and is gone before the next starts.
A sample counts only when the process exits 0 and prints the exact answer, which this file
computes without a browser. One failure withholds that row's timings and makes the run exit 1. */
'use strict';
const assert = require('node:assert/strict');
const { execFileSync, spawn } = require('node:child_process');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { pathToFileURL } = require('node:url');

const ROOT = path.resolve(__dirname, '..');
const DEADLINE_S = 10;
const TIMER_MS = 10; // The longest timer in the timers task.
const ROWS = 5000;

const html = (body, script) =>
  `<!DOCTYPE html>\n<html><head><meta charset="utf-8"><title>Fixture</title></head><body>${body}<script>${script}</script></body></html>`;

// Each task turns a per-trial number into a page, an expression and the only accepted output.
const TASKS = {
  'dom-mutation'(n) {
    const items = Array.from({ length: 200 }, (_, i) => i).filter(i => i % 3).reverse();
    return {
      page: html('<ul id="list"></ul>', `
        const list = document.getElementById('list');
        for (let i = 0; i < 200; i++) {
          const item = document.createElement('li');
          item.className = i % 2 ? 'odd' : 'even';
          item.setAttribute('data-key', i);
          item.textContent = 'item ' + (i + ${n});
          list.insertBefore(item, list.firstChild);
        }
        for (const item of list.querySelectorAll('li')) if (item.getAttribute('data-key') % 3 === 0) item.remove();
        const note = document.createElement('p');
        note.innerHTML = '<b>a &amp; b</b> <i>é</i>';
        document.body.appendChild(note);`),
      expression: `JSON.stringify([document.querySelectorAll('#list > li.odd').length, document.querySelector('p > b').textContent,
        document.querySelector('p').innerHTML, Array.from(document.querySelectorAll('li'), e => e.textContent)])`,
      expected: JSON.stringify([items.filter(i => i % 2).length, 'a & b', '<b>a &amp; b</b> <i>é</i>', items.map(i => `item ${i + n}`)]),
    };
  },
  'click-app'(n) {
    return {
      page: html('<main id="app"></main>', `
        const app = document.getElementById('app');
        const state = { count: ${n}, log: [] };
        const render = () => {
          app.innerHTML = '<button class="add" data-step="3"><span>Add</span></button><output>' + state.count + '</output>' +
            '<ol>' + state.log.map(line => '<li>' + line + '</li>').join('') + '</ol>';
        };
        app.addEventListener('click', event => {
          const button = event.target.closest('button');
          state.count += Number(button.dataset.step);
          state.log.push(event.type + ' ' + event.target.tagName + ' ' + state.count);
          render();
        });
        render();`),
      expression: `(() => {
        const before = document.querySelector('output').textContent;
        for (let i = 0; i < 5; i++) document.querySelector('.add span').dispatchEvent(new Event('click', { bubbles: true }));
        document.querySelector('.add').click();
        return JSON.stringify([before, document.querySelector('output').textContent,
          Array.from(document.querySelectorAll('li'), e => e.textContent)]);
      })()`,
      expected: JSON.stringify([`${n}`, `${n + 18}`,
        [1, 2, 3, 4, 5, 6].map(i => `click ${i < 6 ? 'SPAN' : 'BUTTON'} ${n + 3 * i}`)]),
    };
  },
  'timers-promises'(n) {
    return {
      page: html('', `
      var log = [], done = false;
      setTimeout(() => { log.push('last'); done = true; }, ${TIMER_MS});
      setTimeout(() => { log.push('timer'); Promise.resolve().then(() => log.push('job in timer')); }, 0);
      setTimeout(() => log.push('next timer'), 0);
      (async () => { for (let i = 0; i < 100; i++) await null; log.push('async ' + ${n}); })();
      Promise.all([1, Promise.resolve(2)]).then(v => log.push('all ' + v));
      log.push('sync');`),
      expression: 'done ? JSON.stringify(log) : null',
      expected: JSON.stringify(['sync', 'all 1,2', `async ${n}`, 'timer', 'job in timer', 'next timer', 'last']),
    };
  },
  'local-storage'(n) {
    const kept = Array.from({ length: 50 }, (_, i) => i).filter(i => i % 5);
    return {
      page: html('', `
        const before = localStorage.length;
        for (let i = 0; i < 50; i++) localStorage.setItem('key' + i, JSON.stringify({ i, v: i * ${n} }));
        for (let i = 0; i < 50; i += 5) localStorage.removeItem('key' + i);`),
      expression: `JSON.stringify([before, localStorage.length, localStorage.getItem('key0'),
        Object.keys(localStorage).map(k => JSON.parse(localStorage.getItem(k))).sort((a, b) => a.i - b.i).map(o => o.v)])`,
      expected: JSON.stringify([0, kept.length, null, kept.map(i => i * n)]),
    };
  },
  'large-filter'(n) {
    const words = ['Oak', 'Pine', 'Elm', 'Ash', 'Fir'];
    const rows = Array.from({ length: ROWS }, (_, i) =>
      ({ id: i, name: `${words[i % 5]} table ${i + n}`, price: (i * 7919 + n) % 1000, stock: i % 4 }));
    const shown = rows.filter(r => r.name.includes('Pine') && r.price < 300 && r.stock);
    return {
      page: html(`<p id="count"></p><table><tbody>${rows.map(r => `<tr class="row" data-id="${r.id}"><td class="name">${r.name}</td>` +
        `<td class="price">${r.price}</td><td class="stock">${r.stock}</td></tr>`).join('\n')}</tbody></table>`, `
        let shown = 0;
        for (const row of document.querySelectorAll('tr.row')) {
          const text = name => row.querySelector('.' + name).textContent;
          const match = text('name').includes('Pine') && Number(text('price')) < 300 && text('stock') !== '0';
          row.classList.toggle('match', match);
          row.hidden = !match;
          if (match) shown++;
        }
        document.getElementById('count').textContent = shown + ' of ' + document.querySelectorAll('tr.row').length;`),
      expression: `JSON.stringify([document.getElementById('count').textContent, document.querySelectorAll('tr[hidden]').length,
        Array.from(document.querySelectorAll('tr.match'), e => Number(e.getAttribute('data-id')))])`,
      expected: JSON.stringify([`${shown.length} of ${ROWS}`, ROWS - shown.length, shown.map(r => r.id)]),
    };
  },
};

const OBSCURA = path.join(ROOT, '.tools/obscura/obscura');
const ICHOR = path.join(ROOT, '.tools/ichor-live');
const ENGINES = [
  { name: 'Obscura', missing: 'install it with make setup-oracle', command: (file, job) =>
    [OBSCURA, 'fetch', '-q', '--timeout', `${DEADLINE_S}`, '--eval', job.expression, pathToFileURL(file).href] },
  { name: 'Ichor', missing: 'build it with scripts/build-live', stdin: true, command: (file, job) =>
    [ICHOR, 'fetch', '-q', '--timeout', `${DEADLINE_S}`, '--trusted-scripts', '--eval', job.expression, '-'] },
];
const NOTES = [
  'Each sample is a cold process, timed from spawn to its last byte of output. exit_median_ms also covers shutdown.',
  'Both engines get the same page bytes and expression with nothing on the network. Obscura opens a file URL, Ichor reads stdin.',
  `Every sample gets an empty home folder, different page values and a ${DEADLINE_S} s limit. Processes never overlap. Engine order alternates. One warm-up per row is discarded.`,
  `Timer clocks differ. Ichor skips timer delays on a virtual clock, so it never waits out the ${TIMER_MS} ms timer in timers-promises. Obscura may.`,
  'Clicks are DOM events sent by script, not real mouse input.',
  'Ichor is the opt-in V8 build for trusted pages. The default Ichor build does not run JavaScript.',
  'If any attempt fails, median_ms and p95_ms are null. samples_ms holds passing samples only.',
];

const active = new Set();
const killGroup = pid => { try { process.kill(-pid, 'SIGKILL'); return true; } catch { return false; } };

/* Run one process group. Resolves to { ms, exitMs } or { error } and never leaves the group running. */
function sample(argv, { expected, input, cwd, env, missing = 'not found', deadline = (DEADLINE_S + 5) * 1000 }) {
  return new Promise(resolve => {
    const stdin = input ? fs.openSync(input) : 'ignore';
    const chunks = [];
    let last = 0, timedOut = false, failed = null, linger, leaked = false;
    const start = performance.now();
    const child = spawn(argv[0], argv.slice(1), { cwd, env, detached: true, stdio: [stdin, 'pipe', 'ignore'] });
    if (input) fs.closeSync(stdin);
    if (child.pid) active.add(child.pid);
    const timer = setTimeout(() => {
      timedOut = true;
      killGroup(child.pid);
    }, deadline);
    child.stdout.on('data', chunk => { last = performance.now(); chunks.push(chunk); });
    child.on('error', error => { failed = error.code === 'ENOENT' ? `binary missing, ${missing}` : `could not start (${error.code})`; });
    // A leftover child holding stdout open would delay close until the deadline.
    child.on('exit', () => { linger = setTimeout(() => { leaked = killGroup(child.pid); }, 1000); });
    child.on('close', (code, signal) => {
      const end = performance.now();
      clearTimeout(timer);
      clearTimeout(linger);
      if (child.pid && killGroup(child.pid)) leaked = true;
      active.delete(child.pid);
      const output = Buffer.concat(chunks).toString().replace(/\r?\n$/, '');
      const error = failed ?? (timedOut ? `no result within ${deadline / 1000} s`
        : signal ? `killed by ${signal}` : code ? `exit status ${code}`
        : output === expected ? (leaked ? 'left a process running' : null)
        : output === '' || output === 'null' ? 'no result' : 'wrong result');
      resolve(error ? { error } : { ms: last - start, exitMs: end - start });
    });
  });
}

const round = ms => Math.round(ms * 100) / 100;
function median(values) {
  const s = [...values].sort((a, b) => a - b), mid = s.length >> 1;
  return s.length % 2 ? s[mid] : (s[mid - 1] + s[mid]) / 2;
}
const p95 = values => [...values].sort((a, b) => a - b)[Math.ceil(values.length * 0.95) - 1];

function summarize(task, engine, results) {
  const good = results.filter(r => !r.error);
  const complete = results.length > 0 && good.length === results.length;
  const counts = new Map();
  for (const { error } of results) if (error) counts.set(error, (counts.get(error) ?? 0) + 1);
  const figure = (f, key) => complete ? round(f(good.map(r => r[key]))) : null;
  return {
    task, engine, attempts: results.length, passed: good.length,
    median_ms: figure(median, 'ms'), p95_ms: figure(p95, 'ms'), samples_ms: good.map(r => round(r.ms)),
    errors: [...counts].map(([reason, count]) => count > 1 ? `${reason} (${count} times)` : reason),
    exit_median_ms: figure(median, 'exitMs'),
  };
}

const rotate = (list, by) => list.map((_, i) => list[(i + by) % list.length]);

/* Trial 0 is the warm-up. Returns rows in task, then engine order. */
async function measure(tasks, engines, runs, folder, progress = () => {}) {
  const rows = [];
  for (const [at, [task, make]] of Object.entries(tasks).entries()) {
    const results = new Map(engines.map(e => [e, []]));
    for (let trial = 0; trial <= runs; trial++) {
      const job = make(1000 + trial * 37 + at);
      for (const engine of rotate(engines, trial + at)) {
        const cwd = fs.mkdtempSync(path.join(folder, 'sample-'));
        const file = path.join(cwd, 'page.html');
        fs.writeFileSync(file, job.page);
        const env = { PATH: process.env.PATH, TMPDIR: cwd, HOME: cwd }; // No proxies or saved profile.
        const result = await sample(engine.command(file, job), { cwd, env, expected: job.expected,
          input: engine.stdin && file, missing: engine.missing });
        fs.rmSync(cwd, { recursive: true, force: true, maxRetries: 5 });
        if (trial > 0) results.get(engine).push(result);
      }
    }
    for (const [engine, list] of results) {
      rows.push(summarize(task, engine.name, list));
      progress(rows.at(-1));
    }
  }
  return rows;
}

function versions() {
  const ask = (file, args) => {
    try { return execFileSync(file, args, { encoding: 'utf8', timeout: 10000, stdio: ['ignore', 'pipe', 'ignore'] }).trim(); } catch { return null; }
  };
  const build = file => {
    try { return crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex').slice(0, 12); } catch { return null; }
  };
  return {
    obscura: ask(OBSCURA, ['--version']), obscura_sha256: build(OBSCURA), ichor: ask(ICHOR, ['--version']), ichor_sha256: build(ICHOR),
    node: process.version, os: `${os.type()} ${os.release()} ${os.arch()}`, cpu: os.cpus()[0]?.model ?? null,
  };
}

function options(argv) {
  const o = { runs: 7, json: null, selfTest: false };
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === '--self-test') o.selfTest = true;
    else if (argv[i] === '--runs' && /^[1-9]\d{0,3}$/.test(argv[i + 1])) o.runs = Number(argv[++i]);
    else if (argv[i] === '--json' && argv[i + 1]) o.json = argv[++i];
    else return null;
  }
  return o;
}

async function selfTest(folder) {
  assert.deepEqual(options(['--runs', '3', '--json', 'x']), { runs: 3, json: 'x', selfTest: false });
  for (const bad of [['--runs', '0'], ['--runs'], ['--json'], ['--nope']]) assert.equal(options(bad), null);
  assert.deepEqual([0, 1, 2, 3].map(i => rotate(['a', 'b', 'c'], i).join('')), ['abc', 'bca', 'cab', 'abc']);
  assert.equal(median([9, 1, 5, 3]), 4);
  assert.equal(p95(Array.from({ length: 20 }, (_, i) => 20 - i)), 19);

  // One failure, however fast, must withhold every figure for the row.
  const row = summarize('t', 'e', [{ ms: 5, exitMs: 6 }, { error: 'wrong result' }, { error: 'wrong result' }]);
  assert.deepEqual(row, { task: 't', engine: 'e', attempts: 3, passed: 1, median_ms: null, p95_ms: null, samples_ms: [5],
    errors: ['wrong result (2 times)'], exit_median_ms: null });
  assert.equal(summarize('t', 'e', []).median_ms, null);

  // Answers must change with the trial, so a cached or hardcoded result cannot pass.
  for (const [name, make] of Object.entries(TASKS)) assert.notEqual(make(1001).expected, make(1038).expected, name);

  // Real processes that misbehave, through the same path as the engines.
  const node = code => () => [process.execPath, '-e', code];
  const pidFile = path.join(folder, 'pid');
  const hang = `require('fs').writeFileSync(${JSON.stringify(pidFile)}, '' + require('child_process').spawn(process.execPath,
    ['-e', 'setInterval(() => {}, 1e3)']).pid); process.on('SIGTERM', () => {}); console.log('right'); setInterval(() => {}, 1e3)`;
  const cases = [
    ['good', node('console.log("right")'), null],
    ['wrong', node('console.log("wrong")'), 'wrong result'],
    ['silent', node(''), 'no result'],
    ['unsupported', node('console.log(null)'), 'no result'],
    ['crash', node('console.log("right"); process.exit(7)'), 'exit status 7'],
    ['absent', () => [path.join(folder, 'absent')], 'binary missing, build it'],
    ['hang', node(hang), 'no result within 0.7 s'],
  ];
  const outcomes = [];
  for (const [name, command] of cases) {
    outcomes.push(await sample(command(), { expected: 'right', cwd: folder, env: { PATH: process.env.PATH }, missing: 'build it',
      deadline: name === 'hang' ? 700 : 5000 }));
  }
  cases.forEach(([name, , error], i) => assert.equal(outcomes[i].error ?? null, error, name));
  assert.ok(outcomes[0].ms > 0 && outcomes[0].exitMs >= outcomes[0].ms);
  // The hung process also started a grandchild. Killing the group must end both.
  const grandchild = Number(fs.readFileSync(pidFile, 'utf8'));
  const alive = () => { try { process.kill(grandchild, 0); return true; } catch { return false; } };
  for (let i = 0; i < 50 && alive(); i++) await new Promise(done => setTimeout(done, 20));
  assert.ok(!alive(), 'a grandchild outlived its group');

  // Two stand-in engines through the whole loop. One answers from its input, the other repeats an old answer.
  const echo = 'process.stdout.write(require("fs").readFileSync(0))';
  const fake = { sum: n => ({ page: `${n}`, expression: '', expected: `${n}` }) };
  const order = [];
  const stand = (name, command) => ({ name, stdin: true, command: () => { order.push(name); return command(); } });
  const [fresh, stale] = await measure(fake, [stand('A', node(echo)), stand('B', node('console.log(1000)'))], 2, folder);
  assert.deepEqual([fresh.passed, fresh.attempts, fresh.samples_ms.length, fresh.errors], [2, 2, 2, []]);
  assert.deepEqual([stale.passed, stale.median_ms, stale.errors], [0, null, ['wrong result (2 times)']]);
  assert.equal(order.join(''), 'ABBAAB');
  assert.equal(active.size, 0);
  console.log('runtime.cjs: self-test passed');
}

async function main() {
  const o = options(process.argv.slice(2));
  if (!o) {
    console.error('usage: runtime.cjs [--runs 1..9999] [--json FILE] | --self-test');
    return 2;
  }
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'ichor-runtime-'));
  process.on('exit', () => {
    for (const pid of active) killGroup(pid);
    fs.rmSync(folder, { recursive: true, force: true, maxRetries: 5 });
  });
  for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) process.on(signal, () => process.exit(130));
  if (o.selfTest) return selfTest(folder);
  const report = { versions: versions(), notes: NOTES, rows: [] };
  report.rows = await measure(TASKS, ENGINES, o.runs, folder, r => console.log(
    `${r.task.padEnd(16)} ${r.engine.padEnd(8)} ${`${r.passed}/${r.attempts}`.padStart(7)} ` +
    (r.median_ms === null ? r.errors.join(', ') : `median ${r.median_ms.toFixed(1)} ms  p95 ${r.p95_ms.toFixed(1)} ms`)));
  if (o.json) fs.writeFileSync(o.json, JSON.stringify(report, null, 2) + '\n');
  return report.rows.some(r => r.passed !== r.attempts) ? 1 : 0;
}

module.exports = {TASKS, ENGINES, sample, median, summarize, measure, versions, ROWS};
if (require.main === module) main().then(code => { process.exitCode = code; }, error => {
  console.error(error);
  process.exitCode = 1;
});
