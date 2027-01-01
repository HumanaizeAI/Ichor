#!/usr/bin/env node
"use strict";

// Node 22. One warmup and N measured DOM interactions per fresh browser.
//   node benchmarks/playwright.cjs --runs 7 --json out.json
//   node benchmarks/playwright.cjs --trace-phases --runs 1 --json cdp.json   (counts only)
//   node benchmarks/playwright.cjs --self-test
// Engine failures are reported as data. CLI and harness errors exit nonzero.

const assert = require("node:assert/strict");
const { spawn, spawnSync } = require("node:child_process");
const { createHash } = require("node:crypto");
const { channel } = require("node:diagnostics_channel");
const fs = require("node:fs");
const http = require("node:http");
const net = require("node:net");
const path = require("node:path");
const os = require("node:os");
const { parseArgs } = require("node:util");
const { setTimeout: sleep } = require("node:timers/promises");
const { once } = require("node:events");

const ROOT = path.resolve(__dirname, "..");
const PW = path.join(ROOT, ".tools/pw/node_modules/playwright-core");
const HOST = "127.0.0.1";
const LIMIT = { startup: 15000, sample: 8000, cleanup: 3000 };
const ENGINES = [
  ["Ichor", ".tools/ichor-live"],
  ["Obscura", ".tools/obscura/obscura"],
  ["Chromium", null],
];

const HTML = `<!doctype html>
<meta charset="utf-8">
<input id="entry" autocomplete="off"
  style="position:fixed;left:20px;top:20px;width:200px;height:30px">
<button id="submit" type="button"
  style="position:fixed;left:20px;top:80px;width:120px;height:40px">Go</button>
<div id="result" style="position:fixed;left:20px;top:140px"></div>
<script>
document.getElementById("submit").addEventListener("click", function () {
  document.getElementById("result").textContent =
    "clicked:SAMPLE:" + document.getElementById("entry").value;
});
</script>`;

function readOptions(argv) {
  const { values } = parseArgs({ args: argv, options: {
    runs: { type: "string", default: "7" },
    json: { type: "string" },
    "trace-phases": { type: "boolean" },
    "self-test": { type: "boolean" },
  } });
  if (!/^[1-9]\d*$/.test(values.runs) || !Number.isSafeInteger(Number(values.runs)) || values.json === "")
    throw new Error("Invalid arguments");
  return { runs: Number(values.runs), json: values.json, selfTest: values["self-test"], trace: values["trace-phases"] };
}

class Timeout extends Error {}

async function bounded(promise, ms) {
  let timer;
  try {
    return await Promise.race([
      promise,
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Timeout()), ms);
      }),
    ]);
  } finally {
    clearTimeout(timer);
  }
}

async function listen(server) {
  server.listen(0, HOST);
  await once(server, "listening");
  return server.address().port;
}

async function freePort() {
  const server = net.createServer();
  const port = await listen(server);
  await new Promise((resolve) => server.close(resolve));
  return port;
}

function fixture() {
  return http.createServer((req, res) => {
    if (req.method !== "GET" || !/^\/sample\/\d+$/.test(req.url)) {
      res.writeHead(404).end();
      return;
    }
    res.writeHead(200, {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
    });
    res.end(HTML.replace("SAMPLE", req.url.slice("/sample/".length)));
  });
}

// Only emit numeric version components, never arbitrary process output.
function version(text) {
  return String(text ?? "").match(/\b\d+(?:\.\d+){1,4}\b/)?.[0] ?? null;
}

function binaryVersion(binary) {
  const result = spawnSync(binary, ["--version"], {
    encoding: "utf8",
    env: { PATH: process.env.PATH },
    timeout: 3000,
    killSignal: "SIGKILL",
    maxBuffer: 65536,
    stdio: ["ignore", "pipe", "ignore"],
  });
  return result.status === 0 ? version(result.stdout) : null;
}

// Playwright's executablePath() names full Chromium, but launch() uses the headless shell.
// Pin the file on spawn in case a rebuild replaces it. Read it only after shutdown.
async function withFingerprint(relative, run, launched = () => {}) {
  const launches = channel("child_process");
  let file;
  function observe({ process: child }) {
    child.once("spawn", () => {
      if (relative ? child.spawnfile !== path.join(ROOT, relative)
                   : !child.spawnargs.includes("--remote-debugging-pipe")) return;
      launched(child.spawnfile, child.spawnargs.slice(1));
      if (file !== undefined) fs.closeSync(file);
      try { file = fs.openSync(child.spawnfile, "r"); }
      catch { file = undefined; } // Let the browser shut down before failing the report.
    });
  }
  launches.subscribe(observe);
  let record;
  try {
    record = await run();
  } finally {
    launches.unsubscribe(observe);
    if (!record && file !== undefined) fs.closeSync(file);
  }
  if (file !== undefined) {
    const hash = createHash("sha256");
    for await (const chunk of fs.createReadStream(null, { fd: file })) hash.update(chunk);
    record.binary_sha256 = hash.digest("hex");
  } else if (record.outcome === "passed") {
    throw new Error("Browser executable not observed");
  }
  return record;
}

// The server runs in its own group so an interrupted run also kills any workers.
function killServer(pid) {
  try { process.kill(-pid, "SIGKILL"); }
  catch (error) { if (error.code !== "ESRCH") throw error; }
}

process.once("SIGINT", () => process.exit(130));
process.once("SIGTERM", () => process.exit(143));

// Replay the exact headless-shell executable and launch flags on a fresh profile.
function socketArgs(flags, port, home) {
  return flags.map(arg => arg === "--remote-debugging-pipe" ? "--remote-debugging-port=" + port :
    arg.startsWith("--user-data-dir=") ? "--user-data-dir=" + path.join(home, "profile") : arg);
}

async function start(state, chromium, engine, binary, origin, flags) {
  if (!binary) {
    state.browser = await chromium.launch({ headless: true, timeout: LIMIT.startup - 1000 });
  } else {
    const port = await freePort();
    if (state.stopped) throw new Timeout();
    const args = ["serve", "--port", String(port), "--allow-private-network"];
    if (engine === "Ichor") args.push("--trusted-origin", origin);
    const home = state.home = fs.mkdtempSync(path.join(os.tmpdir(), "pw-bench-"));
    const child = spawn(binary, flags ? socketArgs(flags, port, home) : args, {
      cwd: home, detached: true, stdio: "ignore",
      env: { PATH: process.env.PATH, HOME: home, TMPDIR: home },
    });
    child.once("error", () => { state.dead = true; });
    state.exited = new Promise((resolve) => child.once("close", resolve));
    if (!child.pid) throw new Error("Spawn failed");
    state.kill = () => killServer(child.pid);
    process.once("exit", state.kill);

    const endpoint = `http://${HOST}:${port}`;
    let socket;
    while (!state.stopped && !state.dead && child.exitCode === null && child.signalCode === null) {
      try {
        const response = await fetch(`${endpoint}/json/version`, {
          signal: AbortSignal.timeout(500), redirect: "error",
        });
        socket = new URL((await response.json()).webSocketDebuggerUrl);
        break;
      } catch { await sleep(50); }
    }
    if (state.stopped || socket?.protocol !== "ws:" || socket.host !== `${HOST}:${port}`)
      throw new Error("Server unavailable");
    state.browser = await chromium.connectOverCDP(socket.href, { timeout: 5000 });
  }

  if (state.stopped) {
    await state.browser.close();
    throw new Timeout();
  }
  const context = state.browser.contexts()[0] ?? await state.browser.newContext();
  const page = await context.newPage();
  state.phase = "attach";
  // Ichor copies values but cannot retain the remote handles page.evaluate needs.
  state.cdp = await context.newCDPSession(page);
  return page;
}

async function stop(state) {
  state.stopped = true;
  try {
    if (state.browser) await bounded(state.browser.close(), LIMIT.cleanup);
  } finally {
    if (state.kill) {
      state.kill();
      await bounded(state.exited, LIMIT.cleanup);
      process.off("exit", state.kill);
    }
    if (state.home) fs.rmSync(state.home, { recursive: true, force: true, maxRetries: 3 });
  }
}

async function evaluate(cdp, expression) {
  const { result, exceptionDetails } = await cdp.send("Runtime.evaluate", { expression, returnByValue: true });
  if (exceptionDetails) throw new Error("Page script failed");
  return result.value;
}

async function interaction(page, origin, index, state) {
  const value = `sample${String(index).padStart(4, "0")}`;
  const url = `${origin}/sample/${index}`;

  state.phase = "navigate";
  const begin = performance.now();
  await page.goto(url, { waitUntil: "load", timeout: LIMIT.sample });
  const loaded = performance.now();

  state.phase = "focus";
  await evaluate(state.cdp, 'document.getElementById("entry").focus(); true');
  const focused = performance.now();

  state.phase = "type";
  await page.keyboard.type(value);
  const typed = performance.now();

  state.phase = "click";
  await page.mouse.click(80, 100);
  const clicked = performance.now();

  state.phase = "read";
  const actual = await evaluate(state.cdp,
    '[document.getElementById("entry").value, document.getElementById("result").textContent]');
  const read = performance.now();

  state.phase = "assert";
  assert.deepEqual(actual, [value, `clicked:${index}:${value}`]);
  return {
    total: read - begin, navigate: loaded - begin, focus: focused - loaded,
    type: typed - focused, click: clicked - typed, read: read - clicked,
  };
}

function series(samples_ms) {
  const sorted = samples_ms.toSorted((a, b) => a - b);
  const n = sorted.length;
  return {
    samples_ms,
    median_ms: (sorted[(n - 1) >> 1] + sorted[n >> 1]) / 2,
    p95_ms: sorted[Math.ceil(n * 0.95) - 1],
  };
}

// Playwright 1.56.1's in-process CRConnection sees both Playwright's own commands
// and explicit CDPSession sends. Never enable protocol debug output or retain payloads.
function tracePhases(state, counts) {
  const browser = state.browser;
  const connection = browser._connection?.toImpl?.(browser)?._connection;
  if (typeof connection?._protocolLogger !== "function") throw new Error("Unsupported Playwright tracer");
  const previous = connection._protocolLogger;
  connection._protocolLogger = (direction, { method }) => {
    if (!method || typeof method !== "string" || !/^[A-Za-z]+\.[A-Za-z0-9_]+$/.test(method)) return;
    const iteration = counts[state.iteration];
    if (!iteration || state.phase === "assert") return;
    const bucket = direction === "send" ? iteration.commands : iteration.events;
    const methods = bucket[state.phase] ??= {};
    methods[method] = (methods[method] ?? 0) + 1;
  };
  return () => { connection._protocolLogger = previous; };
}

async function benchmark(chromium, engine, relative, origin, runs, trace = false, flags) {
  const binary = relative ? path.join(ROOT, relative) : null;
  const record = {
    engine,
    transport: binary ? "connectOverCDP (WebSocket)" : "launch (pipe)",
    binary: flags ? "playwright-bundled-chromium" : relative ?? "playwright-bundled-chromium",
    binary_version: binary ? binaryVersion(binary) : null,
    browser_version: null,
    outcome: "failed",
    warmup: "skipped",
    requested: runs,
  };
  const state = { phase: "startup", iteration: null, stopped: false };
  const samples = [];
  let untrace;

  try {
    const page = await bounded(start(state, chromium, engine, binary, origin, flags), LIMIT.startup);
    if (trace) {
      state.phase = "trace";
      record.cdp_counts = [];
      untrace = tracePhases(state, record.cdp_counts);
    }
    for (let i = 0; i <= runs; i++) {
      state.iteration = i;
      if (trace) record.cdp_counts.push({ iteration: i, commands: {}, events: {} });
      const elapsed = await bounded(interaction(page, origin, i, state), LIMIT.sample);
      if (trace && !record.cdp_counts[i].commands.read?.["Runtime.evaluate"]) {
        state.phase = "trace";
        throw new Error("No CDP read observed");
      }
      if (i === 0) record.warmup = "passed";
      else samples.push(elapsed);
    }
    record.outcome = "passed";
  } catch (error) {
    if (state.iteration === 0) record.warmup = "failed";
    record.failure = {
      phase: state.phase,
      iteration: state.iteration,
      reason: error instanceof Timeout || error.name === "TimeoutError"
        ? "timeout"
        : error instanceof assert.AssertionError ? "mismatch" : "error",
    };
  } finally {
    untrace?.();
    try { await stop(state); } catch {
      record.outcome = "failed";
      record.cleanup_failed = true;
    }
  }

  record.passed = samples.length;
  record.skipped = runs - record.passed - (record.failure?.iteration > 0 ? 1 : 0);
  if (state.browser) record.browser_version = version(state.browser.version());
  if (!binary) record.binary_version = record.browser_version;
  if (!trace && record.outcome === "passed") {
    Object.assign(record, series(samples.map(s => s.total)));
    record.phases = {};
    for (const phase of ["navigate", "focus", "type", "click", "read"])
      record.phases[phase] = series(samples.map(s => s[phase]));
  }
  return record;
}

async function selfTest() {
  assert.equal(readOptions([]).runs, 7);
  assert.equal(readOptions(["--trace-phases"]).trace, true);
  assert.equal(readOptions(["--runs", "2", "--json", "out.json"]).json, "out.json");
  for (const args of [["--runs"], ["--runs", "0"], ["--runs", "1.5"], ["--json"], ["--bad"]])
    assert.throws(() => readOptions(args));
  assert.equal(version("Chromium 140.0.7339.16"), "140.0.7339.16");
  await assert.rejects(bounded(new Promise(() => {}), 10), Timeout);
  assert.deepEqual(series([8, 1, 10, 2]), { samples_ms: [8, 1, 10, 2], median_ms: 5, p95_ms: 10 });
  assert.equal(series([10, 1, 3]).median_ms, 3);
  assert.equal(series(Array.from({ length: 20 }, (_, i) => 20 - i)).p95_ms, 19);
  assert.equal(series([2]).p95_ms, 2);

  // Verify both launch paths with a disposable stand-in, without starting a browser.
  assert.deepEqual(socketArgs(["--headless", "--user-data-dir=/old", "--remote-debugging-pipe"], 1234, "/new"),
    ["--headless", "--user-data-dir=/new/profile", "--remote-debugging-port=1234"]);
  const echo = "/bin/echo";
  const expected = createHash("sha256").update(fs.readFileSync(echo)).digest("hex");
  for (const relative of [null, path.relative(ROOT, echo)]) {
    const record = await withFingerprint(relative, async () => {
      const child = spawn(echo, relative ? ["serve"] : ["--remote-debugging-pipe"], { stdio: "ignore" });
      await once(child, "close");
      return { outcome: "passed" };
    });
    assert.equal(record.binary_sha256, expected);
  }

  // A stale click after a successful measurement must suppress the entire timing series.
  let index, typed, result, staleAt, closed = 0;
  const original = () => {};
  const wire = { _protocolLogger: original };
  const send = method => wire._protocolLogger("send", { method, params: { token: "must-stay-private" } });
  const page = {
    goto(url) {
      index = Number(url.split("/").pop());
      typed = result = "";
      send("Page.navigate");
      wire._protocolLogger("receive", { id: 1, result: { secret: "must-stay-private" } });
      wire._protocolLogger("receive", { method: "Page.loadEventFired", params: { url } });
    },
    keyboard: { type(value) { typed = value; send("Input.dispatchKeyEvent"); send("Input.dispatchKeyEvent"); } },
    mouse: { click() { send("Input.dispatchMouseEvent"); result = `clicked:${index}:${index === staleAt ? "stale" : typed}`; } },
  };
  const context = {
    newPage: () => page,
    newCDPSession: () => ({ send(method) { send(method); return { result: { value: [typed, result] } }; } }),
  };
  const chromium = { launch: async () => ({
    _connection: { toImpl: () => ({ _connection: wire }) },
    contexts: () => [], newContext: () => context, version: () => "140.0", close: async () => { closed++; },
  }) };
  const run = trace => benchmark(chromium, "Chromium", null, "http://127.0.0.1", 3, trace);
  const good = await run();
  assert.ok(!("cdp_counts" in good));
  assert.equal(good.warmup, "passed");
  assert.equal(good.samples_ms.length, 3);
  assert.equal(good.median_ms, series(good.samples_ms).median_ms);
  assert.equal(good.p95_ms, Math.max(...good.samples_ms));
  assert.deepEqual(Object.keys(good.phases), ["navigate", "focus", "type", "click", "read"]);
  const phases = Object.values(good.phases);
  for (const phase of phases) {
    assert.equal(phase.samples_ms.length, 3);
    assert.ok(phase.samples_ms.every(ms => ms >= 0));
    assert.deepEqual(phase, series(phase.samples_ms));
  }
  good.samples_ms.forEach((ms, i) => {
    const sum = phases.reduce((total, phase) => total + phase.samples_ms[i], 0);
    assert.ok(Math.abs(ms - sum) < 1e-6);
  });
  const diagnostic = await run(true);
  assert.equal(diagnostic.outcome, "passed");
  assert.deepEqual(diagnostic.cdp_counts.map(row => row.iteration), [0, 1, 2, 3]);
  assert.deepEqual(diagnostic.cdp_counts[1], {
    iteration: 1,
    commands: {
      navigate: { "Page.navigate": 1 }, focus: { "Runtime.evaluate": 1 },
      type: { "Input.dispatchKeyEvent": 2 }, click: { "Input.dispatchMouseEvent": 1 },
      read: { "Runtime.evaluate": 1 },
    },
    events: { navigate: { "Page.loadEventFired": 1 } },
  });
  assert.doesNotMatch(JSON.stringify(diagnostic), /must-stay-private|127\.0\.0\.1/);
  assert.equal(wire._protocolLogger, original);
  staleAt = 2;
  const partial = await run(true);
  assert.equal(partial.failure.iteration, 2);
  assert.equal(partial.cdp_counts.length, 3);
  assert.equal(wire._protocolLogger, original);
  const bad = await run();
  assert.equal(bad.failure.reason, "mismatch");
  assert.equal(bad.passed, 1);
  assert.equal(bad.skipped, 1);
  staleAt = 0;
  const cold = await run();
  assert.equal(cold.warmup, "failed");
  assert.equal(cold.skipped, 3);
  for (const record of [bad, cold, diagnostic, partial])
    for (const key of ["phases", "samples_ms", "median_ms", "p95_ms"]) assert.ok(!(key in record));
  assert.equal(closed, 5);
  console.log("Self-test passed");
}

async function main() {
  const options = readOptions(process.argv.slice(2));
  if (options.selfTest) return selfTest();

  // Prevent inherited Playwright debug settings from printing protocol data.
  delete process.env.DEBUG;
  delete process.env.PWDEBUG;
  const { chromium } = require(PW);
  const report = {
    node: process.version,
    system: `${os.platform()} ${os.release()} ${os.arch()}`,
    task: "Warm navigation, focus via CDP, keyboard.type, mouse.click, read input and click result via CDP",
    timing: "Client wall time including transport, excluding startup, one warmup and assertions. Fixed engine order. Nearest-rank p95.",
    playwright: require(path.join(PW, "package.json")).version,
    runs: options.runs,
    warmups: 1,
    engines: [],
  };

  const server = fixture();
  if (options.trace) {
    delete report.timing;
    report.diagnostic = "CDP commands sent and events received by active phase. Iteration 0 is warmup. Replies omitted. No timings.";
  }
  try {
    const port = await bounded(listen(server), LIMIT.startup);
    const origin = `http://${HOST}:${port}`;
    const engines = [...ENGINES];
    let pipeHash;
    for (const [engine, binary, flags] of engines) {
      const record = await withFingerprint(binary,
        () => benchmark(chromium, engine, binary, origin, options.runs, options.trace, flags),
        (file, args) => {
          if (!binary) engines.push(["Chromium CDP", path.relative(ROOT, file), args]);
        });
      if (!binary) pipeHash = record.binary_sha256;
      if (flags && record.binary_sha256 !== pipeHash) throw new Error("Different Chromium executables");
      if (record.outcome !== "passed") process.exitCode = 1;
      report.engines.push(record);
      if (record.cleanup_failed) {
        process.exitCode = 1;
        break;
      }
    }
  } finally {
    server.close();
    server.closeAllConnections();
  }

  fs.writeFileSync(options.json ?? 1, JSON.stringify(report, null, 2) + "\n");
}

module.exports = { withFingerprint, socketArgs, PW };
if (require.main === module) main().then(
  () => process.exit(process.exitCode ?? 0),
  () => {
    fs.writeSync(2, "Benchmark harness failed. Check arguments, installation and output path.\n");
    process.exit(1);
  }
);
