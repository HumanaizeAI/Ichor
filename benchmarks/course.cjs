#!/usr/bin/env node
"use strict";
// The complete pinned course, including failed and unsupported stages.
// node benchmarks/course.cjs --runs 11 --json .tools/course.json
const assert = require("node:assert/strict");
const { execFile } = require("node:child_process");
const { createHash } = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { parseArgs, promisify } = require("node:util");
const { setTimeout: sleep } = require("node:timers/promises");
const { fixtures, pin, tasks, validate } = require("./obstacle.cjs");
const { start, stop, deadline, summarize } = require("./browser.cjs");
const { withFingerprint, PW, socketArgs } = require("./playwright.cjs");

const run = promisify(execFile);
const budget = 3000;
// The intersection fixture observes a sentinel below 500px of accumulated rows.
const viewport = {width:1280, height:720};
const receipt = "JSON.stringify(String(window.__obstacle||''))";

function checkDump(stage, output) {
  return stage.expect_contains.length > 0 && stage.expect_contains.every(s => output.includes(s))
    && stage.expect_excludes.every(s => !output.includes(s));
}

async function dump(engine, binary, stage, base) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "course-"));
  const args = ["fetch", "--allow-private-network", "--quiet", "--dump", stage.mode];
  if (engine === "Ichor") args.push("--trusted-origin", base);
  try {
    const begin = performance.now();
    const {stdout} = await run(binary, [...args, base + "/" + stage.file], {
      cwd: home, env: {PATH: process.env.PATH, HOME: home, TMPDIR: home}, timeout: 8000,
      killSignal: "SIGKILL",
    });
    const ms = performance.now() - begin;
    return checkDump(stage, stdout) ? ms : "incorrect extraction";
  } finally {
    fs.rmSync(home, {recursive:true, force:true});
  }
}

async function visit(page, stage, base, phases) {
  const begin = performance.now();
  await page.goto(base + "/" + stage.file);
  const loaded = performance.now(), end = loaded + budget;
  let value;
  let reads = 0;
  do {
    value = await page.evaluate(receipt);
    reads++;
    if (value !== '""') break;
    await sleep(2);
  } while (performance.now() < end);
  const done = performance.now();
  if (value === '""') return "no result";
  if (value !== JSON.stringify(stage.expect)) return "incorrect result";
  // Verify the rendered DOM outside the timer in addition to the page's own check.
  if (tasks.includes(stage.name) &&
      !validate(stage.name, await page.evaluate("document.documentElement.outerHTML"))) return "incorrect DOM";
  phases?.push({navigate_ms:loaded - begin, readiness_ms:done - loaded, reads});
  return done - begin;
}

// A failed warmup or timed attempt disqualifies the whole row. A failed engine
// is still visible and cannot earn a speedup by returning early.
async function measure(stage, engine, runs, sample) {
  const samples = [], failures = [];
  let warmup = false;
  for (let i = 0; i <= runs; i++) {
    let result;
    try { result = await sample(i); }
    catch { result = "command failed"; }
    if (!Number.isFinite(result) || result <= 0) {
      failures.push(typeof result === "string" ? result : "invalid sample");
      break;
    }
    if (i) samples.push(result);
    else warmup = true;
  }
  const row = summarize(stage.name, engine, samples, failures, runs - samples.length - Number(warmup && failures.length > 0));
  if (!warmup) row.attempts = 0;
  return {...row, warmup, boundary: stage.type === "dump" ? "cold CLI dump" : "warm page to verified result"};
}

async function block(engine, stages, runs, open, close, base, seen) {
  let page;
  try {
    page = await open();
    const rows = [];
    for (const stage of stages) {
      const phases = [];
      const row = await measure(stage, engine, runs, async i => {
        const before = seen.get(stage.file) || 0;
        const ms = await deadline(visit(page, stage, base, i ? phases : null), 8000, "stage timeout");
        if (seen.get(stage.file) !== before + 1) return "missing or repeated navigation";
        return ms;
      });
      if (row.median_ms !== null) {
        assert.equal(phases.length, runs);
        row.phases = phases;
      }
      rows.push(row);
    }
    return rows;
  } finally { await close(); }
}

async function main({runs, json, ichor}) {
  delete process.env.DEBUG;
  delete process.env.PWDEBUG;
  const {chromium} = require(PW);
  const {server, pages} = fixtures(true);
  const stages = pages.filter(s => s.type !== "dump");
  const dumps = pages.filter(s => s.type === "dump");
  assert.equal(new Set(pages.map(s => s.name)).size, 33);
  assert.equal(dumps.length, 4);
  assert(stages.every(s => s.check === receipt && s.expect));
  const binaries = {Ichor:path.resolve(ichor), Obscura:path.resolve(".tools/obscura/obscura")};
  const digest = file => createHash("sha256").update(fs.readFileSync(file)).digest("hex");
  const report = {
    pin, node:process.version, platform:os.platform(), arch:os.arch(), cpu:os.cpus()[0].model,
    playwright:require(PW + "/package.json").version, viewport, runs, warmups:1, sha256:{},
    method:"Serial engines. Direct CDP and Playwright pipe use the same Chromium executable. Warm navigation through manifest receipt. CLI extraction includes process startup. Failed checks suppress medians.",
    rows:[],
  };
  const seen = new Map();
  server.on("request", req => {
    const key = req.url.slice(1);
    seen.set(key, (seen.get(key) || 0) + 1);
  });
  await new Promise((resolve, reject) => server.on("error", reject).listen(0, "127.0.0.1", resolve));
  const base = "http://127.0.0.1:" + server.address().port;
  function add(rows) {
    report.rows.push(...rows);
    const failed = rows.filter(r => r.median_ms === null);
    console.log(rows[0].engine, rows.length - failed.length, "/", rows.length, "passed",
      ...failed.map(r => r.task));
  }
  try {
    for (const [engine, file] of Object.entries(binaries)) {
      report.sha256[engine] = digest(file);
      const rows = [];
      for (const stage of dumps)
        rows.push(await measure(stage, engine, runs, () => dump(engine, file, stage, base)));
      add(rows);
    }
    let executable, flags, browser;
    const observed = await withFingerprint(null, async () => {
      const open = async () => {
        browser = await chromium.launch({headless:true});
        const tab = await browser.newPage({viewport});
        const cdp = await tab.context().newCDPSession(tab);
        return {
          goto:url => tab.goto(url, {waitUntil:"load", timeout:3000}),
          async evaluate(expression) {
            const {result, exceptionDetails} = await cdp.send("Runtime.evaluate", {expression, returnByValue:true});
            if (exceptionDetails) throw new Error("evaluation");
            return result.value;
          },
        };
      };
      add(await block("Playwright", stages, runs, open, () => browser?.close(), base, seen));
      return {outcome:"passed"};
    }, (file, args) => { executable = file; flags = args; });
    report.sha256.Playwright = observed.binary_sha256;
    const commands = {
      Ichor:[binaries.Ichor, "serve", "--allow-private-network", "--trusted-origin", base],
      Obscura:[binaries.Obscura, "serve", "--allow-private-network", "--quiet"],
      Chromium:(port, home) => [executable, ...socketArgs(flags, port, home)],
    };
    report.sha256.Chromium = digest(executable);
    assert.equal(report.sha256.Playwright, report.sha256.Chromium);
    for (const [engine, command] of Object.entries(commands)) {
      const state = {};
      add(await block(engine, stages, runs, () => deadline(start(state, command, viewport), 8000, "startup"),
        () => stop(state), base, seen));
    }
    for (const [engine, file] of Object.entries({...binaries, Chromium:executable}))
      assert.equal(report.sha256[engine], digest(file));
    assert.equal(report.rows.length, 124);
    fs.writeFileSync(json, JSON.stringify(report, null, 2) + "\n");
    if (report.rows.some(r => !r.median_ms)) process.exitCode = 1;
  } finally {
    server.close();
    server.closeAllConnections();
  }
}

async function selfTest() {
  assert(viewport.height >= 520, "the last intersection sentinel must fit on the page");
  const stage = {name:"fixture", expect:"done", file:"fixture.html"};
  const sample = async values => measure(stage, "engine", 2, async () => values.shift());
  const pass = await sample([8, 2, 4]);
  assert.deepEqual(pass.samples_ms, [2, 4]);
  assert.equal(pass.median_ms, 3);
  for (const values of [["failure"], [2, 3, "bad"], [1, null], [2, 3, Infinity]]) {
    const failed = await sample(values);
    assert.equal(failed.median_ms, null);
    assert.equal(failed.p95_ms, null);
    assert.equal(failed.attempts + failed.skipped_runs, 2);
    assert(failed.errors.length);
  }
  const output = {expect_contains:["a","b"],expect_excludes:["c"]};
  assert(checkDump(output,"ab"));
  assert(!checkDump(output,"a"));
  assert(!checkDump(output,"abc"));
  const tab = {goto:async () => {}, evaluate:async () => '"done"'};
  assert.equal(await visit(tab, {...stage, expect:"new"}, ""), "incorrect result");
  assert.equal(await visit(tab, {...stage, name:"static"}, ""), "incorrect DOM");
  let closed = false;
  const [stale] = await block("engine", [stage], 2, async () => tab,
    async () => { closed = true; }, "", new Map());
  assert.equal(stale.median_ms, null);
  assert.deepEqual(stale.errors, ["missing or repeated navigation"]);
  assert(closed);
  const seen = new Map();
  tab.goto = async () => seen.set(stage.file, (seen.get(stage.file) || 0) + 1);
  const [fresh] = await block("engine", [stage], 2, async () => tab, async () => {}, "", seen);
  assert.equal(fresh.phases.length, 2);
  fresh.phases.forEach(({navigate_ms, readiness_ms, reads}, i) => {
    assert.equal(reads, 1);
    assert(Math.abs(navigate_ms + readiness_ms - fresh.samples_ms[i]) < .001);
  });
  console.log("course.cjs self-test passed");
}

if (require.main === module) {
  const {values} = parseArgs({options:{
    runs:{type:"string",default:"11"}, json:{type:"string"}, ichor:{type:"string",default:".tools/ichor-live"},
    "self-test":{type:"boolean"},
  }});
  if (!values["self-test"] && (!values.json || !/^[1-9]\d{0,3}$/.test(values.runs)))
    throw new Error("Pass --json PATH and a positive integer --runs (1–9999).");
  (values["self-test"] ? selfTest() : main({...values, runs:Number(values.runs)})).catch(error => {
    console.error("Course harness failed:", error.code || error.name);
    process.exitCode = 2;
  });
}
module.exports = {visit, viewport};
