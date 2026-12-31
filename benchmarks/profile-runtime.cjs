#!/usr/bin/env node
/* Run alone, with the same binaries as runtime.cjs.
   node benchmarks/profile-runtime.cjs --runs 7 --json /tmp/profile-runtime.json
   node benchmarks/profile-runtime.cjs --self-test     no binaries or clocks */
'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { parseArgs } = require('node:util');
const { TASKS, ENGINES, sample, median, versions } = require('./runtime.cjs');

// Each probe reads a result of the original inline script, before the workload's final expression.
const probes = {
  'dom-mutation': answer => ["document.getElementById('list').firstElementChild.textContent", answer[3][0]],
  'click-app': answer => ["document.querySelector('output').textContent", answer[0]],
  'local-storage': answer => ["localStorage.getItem('key1')", JSON.stringify({ i: 1, v: answer[3][0] })],
};
const stages = ['launch', 'minimal', 'markup', 'ready', 'full'];
const notes = [
  'All timings in ms. Each control starts a fresh process, with empty HOME and no network. Ichor reads stdin, Obscura opens a file.',
  'launch is --version through last stdout. minimal_v8 adds fetch, input, a minimal page, V8, DOM bindings and a small evaluation.',
  'fixture_html adds the original body and a byte-matched blank script. fixture_script restores the inline script and checks its side effects.',
  'execution_answer replaces the setup probe with the original expression, including answer serialization and delivery.',
  'Only exit is measured within the same process, from the full answer to close. It is outside the runtime.cjs score.',
  'These are paired differences of cold processes, not internal timers. Probe work and noise can shift time between phases. Negative differences are retained.',
  'Each trial sums to through_exit. Medians need not add. gap is Ichor minus Obscura within a trial, positive when Ichor took longer.',
  'Trial 0 warms each control. Its raw results are kept. Any failure, including warm-up, suppresses the task summary.',
];

function controls(task, seed) {
  const full = TASKS[task](seed);
  const [expression, expected] = probes[task](JSON.parse(full.expected));
  const match = full.page.match(/^(.*?<body>)(.*?)<script>(.*?)<\/script>(<\/body><\/html>)$/s);
  assert.ok(match && !match[3].includes('</script>'), 'expected a single inline script');
  const [, head, body, script, tail] = match;
  const inert = (content, code) => ({
    page: head + content + '<script>' + code + '</script>' + tail,
    expression: "document.body.firstElementChild.tagName + ':" + seed + "'",
    expected: (content.match(/^<(\w+)/)?.[1] ?? 'script').toUpperCase() + ':' + seed,
  });
  return {
    minimal: inert('', ''),
    markup: inert(body, ' '.repeat(Buffer.byteLength(script))),
    ready: { page: full.page, expression, expected },
    full,
  };
}

async function attempt(engine, job, build, run) {
  const cwd = fs.mkdtempSync(path.join(os.tmpdir(), 'ichor-phase-'));
  try {
    const env = { PATH: process.env.PATH, TMPDIR: cwd, HOME: cwd };
    const file = path.join(cwd, 'page.html');
    const command = engine.command(file, job ?? {});
    const options = { cwd, env, missing: engine.missing };
    if (!job) {
      const expected = build[engine.name.toLowerCase()];
      if (!expected) return { error: 'could not verify --version' };
      return await run([command[0], '--version'], { ...options, expected });
    }
    fs.writeFileSync(file, job.page);
    return await run(command, { ...options, expected: job.expected, input: engine.stdin && file });
  } finally {
    fs.rmSync(cwd, { recursive: true, force: true, maxRetries: 5 });
  }
}

function phases({ launch, minimal, markup, ready, full }) {
  return {
    launch: launch.ms,
    minimal_v8: minimal.ms - launch.ms,
    fixture_html: markup.ms - minimal.ms,
    fixture_script: ready.ms - markup.ms,
    execution_answer: full.ms - ready.ms,
    exit: full.exitMs - full.ms,
    last_byte: full.ms,
    through_exit: full.exitMs,
  };
}

function stats(values) {
  const sorted = [...values].sort((a, b) => a - b);
  return { median_ms: median(sorted), p95_ms: sorted[Math.ceil(sorted.length * 0.95) - 1],
    min_ms: sorted[0], max_ms: sorted.at(-1) };
}

function summary(trials) {
  const rows = trials.slice(1).map(t => t.phases);
  return Object.fromEntries(Object.keys(rows[0].Ichor).map(key => {
    const gap = rows.map(row => row.Ichor[key] - row.Obscura[key]);
    return [key, { Ichor: stats(rows.map(r => r.Ichor[key])), Obscura: stats(rows.map(r => r.Obscura[key])),
      gap: stats(gap), ichor_slower: gap.filter(value => value > 0).length }];
  }));
}

async function profile(task, runs, build, run = sample) {
  const at = Object.keys(TASKS).indexOf(task);
  const trials = [];
  let failures = 0;
  for (let trial = 0; trial <= runs; trial++) {
    const seed = 1000 + trial * 37 + at; // Match runtime.cjs, including its task index.
    const jobs = controls(task, seed);
    const raw = { Ichor: {}, Obscura: {} };
    const order = [];
    const before = failures;
    // Rotate controls against drift. Alternate the engine that goes first in each pair.
    for (let i = 0; i < stages.length; i++) {
      const stage = stages[(i + trial + at) % stages.length];
      const engines = (trial + at + stages.indexOf(stage)) % 2 ? [...ENGINES].reverse() : ENGINES;
      for (const engine of engines) {
        order.push([stage, engine.name]);
        const result = await attempt(engine, jobs[stage], build, run);
        if (result.error) failures++;
        raw[engine.name][stage] = result;
      }
    }
    const split = failures === before ? { Ichor: phases(raw.Ichor), Obscura: phases(raw.Obscura) } : null;
    trials.push({ trial, seed, order, raw, phases: split });
  }
  return { task, runs, failures, summary: failures ? null : summary(trials), trials };
}

// Inject outcomes instead of launching engines. These numbers only test the arithmetic.
async function selfTest() {
  const build = { ichor: 'version A', obscura: 'version B' };
  const seen = new Set();
  let pending = false;
  async function fake(argv, options) {
    assert.equal(pending, false);
    pending = true;
    await Promise.resolve();
    assert.equal(seen.has(options.cwd), false);
    seen.add(options.cwd);
    assert.deepEqual(options.env, { PATH: process.env.PATH, HOME: options.cwd, TMPDIR: options.cwd });
    if (argv[1] === '--version') {
      assert.ok(Object.values(build).includes(options.expected));
      assert.deepEqual(fs.readdirSync(options.cwd), []);
    } else {
      const file = options.input || new URL(argv.at(-1));
      assert.ok(fs.readFileSync(file, 'utf8').includes('<body>'));
      assert.ok(options.expected && argv.includes('--eval'));
    }
    pending = false;
    return { ms: 10, exitMs: 11 };
  }
  for (const task of Object.keys(probes)) {
    const jobs = controls(task, 1037);
    assert.deepEqual(jobs.full, TASKS[task](1037));
    assert.equal(jobs.ready.page, jobs.full.page);
    assert.equal(Buffer.byteLength(jobs.markup.page), Buffer.byteLength(jobs.full.page));
    assert.match(jobs.markup.page, /<script> +<\/script>/);
    assert.equal(jobs.minimal.expression, jobs.markup.expression);
    for (const key of Object.keys(jobs)) assert.notEqual(jobs[key].expected, controls(task, 1074)[key].expected);
    const row = await profile(task, 2, build, fake);
    assert.equal(row.trials.length, 3);
    assert.equal(row.failures, 0);
    assert.equal(row.summary.exit.Ichor.median_ms, 1);
    assert.equal(row.summary.last_byte.gap.median_ms, 0);
    for (const stage of stages) {
      const first = row.trials.map(t => t.order.find(([s]) => s === stage)[1]);
      assert.notEqual(first[0], first[1]);
      assert.equal(first[0], first[2]);
    }
  }
  assert.deepEqual(phases({ launch: { ms: 4 }, minimal: { ms: 8 }, markup: { ms: 7 },
    ready: { ms: 12 }, full: { ms: 14, exitMs: 17 } }), {
    launch: 4, minimal_v8: 4, fixture_html: -1, fixture_script: 5, execution_answer: 2,
    exit: 3, last_byte: 14, through_exit: 17,
  });
  let calls = 0;
  const failed = await profile('click-app', 2, build, async (...args) => {
    const good = await fake(...args);
    return [1, 13, 14].includes(++calls) ? { error: 'wrong result' } : good;
  });
  assert.equal(calls, 30);
  assert.equal(failed.failures, 3);
  assert.equal(failed.summary, null);
  assert.equal(failed.trials[0].phases, null);
  assert.equal(failed.trials[1].phases, null);
  assert.ok(failed.trials[2].phases);
  assert.equal(JSON.stringify(failed).match(/wrong result/g).length, 3);
  for (const dir of seen) assert.ok(!fs.existsSync(dir));
  console.log('profile-runtime.cjs: self-test passed');
}

async function main() {
  const { values } = parseArgs({ options: {
    'self-test': { type: 'boolean' }, runs: { type: 'string', default: '7' }, json: { type: 'string' },
  } });
  if (values['self-test']) return selfTest();
  if (!/^[1-9]\d{0,3}$/.test(values.runs)) throw new Error('--runs must be between 1 and 9999');
  const report = { versions: versions(), notes, rows: [] };
  for (const task of Object.keys(probes)) {
    const row = await profile(task, Number(values.runs), report.versions);
    report.rows.push(row);
    if (row.failures) {
      console.error(task, row.failures, 'failed attempts, summary withheld');
      process.exitCode = 1;
    } else {
      const gaps = Object.entries(row.summary).map(([key, value]) => key + '=' + value.gap.median_ms.toFixed(3));
      console.error(task, 'paired median gaps in ms (Ichor minus Obscura)', gaps.join(' '));
    }
  }
  const json = JSON.stringify(report, null, 2) + '\n';
  if (values.json) fs.writeFileSync(values.json, json);
  else process.stdout.write(json);
}

main().catch(error => { console.error(error); process.exitCode = 1; });
