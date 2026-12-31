#!/usr/bin/env node
"use strict";
/* Concurrent warm navigation and process-tree memory: Ichor and Obscura over raw CDP.
 *
 *   node benchmarks/load.cjs --runs 7 --json load.json   run from anywhere, needs Node 22
 *   node benchmarks/load.cjs --self-test                 no engines, network or packages
 *
 * One block is one engine process with an empty HOME, one task and one trial. It is fully
 * stopped before the next block starts, so two engines never run together. Exits 1 when a
 * row has a failure (the JSON is still written) and 2 when the run could not finish.
 */
const assert = require("node:assert");
const { execFile, execFileSync, spawn } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");

const ROOT = path.resolve(__dirname, "..");
const SERVE = (port) => ["serve", "--port", String(port), "--allow-private-network"];
const ENGINES = [
  { name: "Obscura", bin: path.join(ROOT, ".tools/obscura/obscura") },
  { name: "Ichor", bin: path.join(ROOT, ".tools/bench") },
];
const TASKS = [1, 4, 8].map((pages) => ({ task: `load-${pages}`, pages }));
const WARMUP = 2, TIMED = 10, MEMORY = 3; // Batches per block.
const START_MS = 8000, BATCH_MS = 5000, BLOCK_MS = 30000, STOP_MS = 3000;
const HOLD_MS = 20; // Response delay in the untimed memory batches only.
const NOTES = [
  "A batch navigates every open page once, at the same time, each to a URL never used before. Its latency runs from the first command until the last page passed its checks.",
  "Each page has its own CDP WebSocket. A client that puts all pages on one connection may see less concurrency.",
  "Checks per page: HTTP 200, final URL, and exact outer HTML of an early and the last element. After the clock stops, every page is read again to catch content that changed or leaked between pages.",
  "Odd pages go through a 302 redirect. Bodies are static HTML of about 3 to 14 KB with no scripts, styles or subresources, so this does not measure JavaScript or layout.",
  "Any failure makes the speed and memory of that row null. samples_ms lists only batches that passed.",
  `Each block has ${WARMUP} checked warmup, ${TIMED} timed and ${MEMORY} untimed memory batches. pages_per_second is correct pages over the summed time of timed batches.`,
  `RSS is sampled with ps every 50 ms over the engine's process tree, so short peaks can be missed and memory shared between processes is counted once per process. Memory batches hold each response for ${HOLD_MS} ms.`,
  "idle_rss_mib is the median over trials with the task's blank pages open. peak_rss_mib is the highest sample of any trial.",
  "peak_server_inflight is the most requests the fixture held at once during memory batches. A value below the page count means the engine did not load all pages in parallel.",
  "The fixture server and the CDP client share one Node process, which adds the same kind of overhead to both engines.",
];

/** A failure whose message is safe to publish: no URLs, page content or engine text. */
class Fail extends Error {}
const reason = (e) => (e instanceof Fail ? e.message : `internal error: ${e?.code ?? e?.name ?? "unknown"}`);
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
const round = (n) => Math.round(n * 1000) / 1000;

function within(promise, ms, why) {
  let timer;
  const late = new Promise((_, reject) => { timer = setTimeout(() => reject(new Fail(why)), ms); });
  return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}

// Fixture

const proof = (id) => `<h1 id="proof">page ${id}</h1>`;
const tail = (id) => `<li id="tail">end ${id}</li>`;

function body(id) {
  const rows = Array.from({ length: 50 + (id % 5) * 50 }, (_, i) => `<li class="row">item ${id}-${i} <b>text</b></li>`);
  return `<!DOCTYPE html><html><head><title>${id}</title></head><body>${proof(id)}<ul>${rows.join("")}${tail(id)}</ul></body></html>`;
}

async function startFixture() {
  const state = { hold: 0, inflight: 0, peak: 0, next: 1 };
  const server = http.createServer((request, response) => {
    const [, kind, id] = /^\/([pr])\/(\d+)$/.exec(request.url) ?? [];
    state.peak = Math.max(state.peak, ++state.inflight);
    response.once("close", () => state.inflight--);
    const answer = () => {
      const text = kind === "p" ? body(Number(id)) : "";
      const headers = { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store", "Content-Length": Buffer.byteLength(text) };
      if (kind === "r") headers.Location = `/p/${id}`;
      response.writeHead({ p: 200, r: 302 }[kind] ?? 404, headers).end(text);
    };
    if (state.hold) setTimeout(answer, state.hold); else answer();
  });
  await new Promise((done, reject) => server.once("error", reject).listen(0, "127.0.0.1", done));
  state.base = `http://127.0.0.1:${server.address().port}`;
  state.close = () => { server.closeAllConnections(); server.close(); };
  return state;
}

// CDP

/** One page on its own socket. The socket is anything with the browser WebSocket interface. */
class Page {
  constructor(socket) {
    this.socket = socket;
    this.last = 0;
    this.pending = new Map();
    this.visit = null;
    socket.addEventListener("message", ({ data }) => this.receive(data));
    for (const name of ["close", "error"]) socket.addEventListener(name, () => this.abort("CDP connection closed"));
  }

  static async open(url) {
    const socket = new WebSocket(url);
    const page = new Page(socket);
    await new Promise((done, reject) => {
      socket.addEventListener("open", done);
      socket.addEventListener("error", () => reject(new Fail("CDP connection refused")));
    });
    await page.attach();
    return page;
  }

  async attach() {
    const { targetId } = await this.send("Target.createTarget", { url: "about:blank" });
    this.session = (await this.send("Target.attachToTarget", { targetId, flatten: true })).sessionId;
    if (!this.session) throw new Fail("Target.attachToTarget gave no session");
    await this.send("Page.enable");
    await this.send("Network.enable");
  }

  abort(why) {
    this.closed = why;
    for (const { reject } of this.pending.values()) reject(new Fail(why));
    this.pending.clear();
    this.visit?.reject(new Fail(why));
  }

  send(method, params = {}) {
    if (this.closed) return Promise.reject(new Fail(this.closed));
    return new Promise((resolve, reject) => {
      const id = ++this.last;
      this.pending.set(id, { method, resolve, reject });
      this.socket.send(JSON.stringify({ id, method, params, sessionId: this.session }));
    });
  }

  receive(data) {
    let message;
    try { message = JSON.parse(data); } catch { return this.abort("CDP message is not JSON"); }
    const { id, method, params, result, error, sessionId } = message;
    const call = this.pending.get(id);
    if (call) {
      this.pending.delete(id);
      if (error) call.reject(new Fail(`${call.method} failed with code ${Number(error.code)}`));
      else call.resolve(result ?? {});
    } else if (this.visit && sessionId === this.session) this.observe(this.visit, method, params);
  }

  /** Events can come before the reply to Page.navigate. A load only counts after its own document. */
  observe(visit, method, params) {
    if (method === "Network.responseReceived" && params.response.url === visit.url) visit.status = params.response.status;
    if (method === "Page.frameNavigated" && !params.frame.parentId && params.frame.url !== "about:blank") visit.landed = params.frame.url;
    if (method === "Page.loadEventFired" && visit.landed) visit.resolve();
  }

  async read(selector) {
    const { root } = await this.send("DOM.getDocument", { depth: 0 });
    const { nodeId } = await this.send("DOM.querySelector", { nodeId: root?.nodeId, selector });
    if (!nodeId) throw new Fail("expected element is missing");
    return (await this.send("DOM.getOuterHTML", { nodeId })).outerHTML;
  }

  async check(id) {
    if (await this.read("#proof") !== proof(id)) throw new Fail("page content is wrong");
  }

  async load(base, id, redirect) {
    const visit = { url: `${base}/p/${id}` };
    const loaded = new Promise((resolve, reject) => Object.assign(visit, { resolve, reject }));
    this.visit = visit;
    const started = this.send("Page.navigate", { url: redirect ? `${base}/r/${id}` : visit.url }).then(({ errorText }) => {
      if (errorText) throw new Fail(`navigation failed: ${/^net::ERR_[A-Z_]+$/.exec(errorText)?.[0] ?? "engine error"}`);
    });
    await Promise.all([started, loaded]);
    this.visit = null;
    if (visit.landed !== visit.url) throw new Fail("final URL is wrong");
    if (visit.status !== 200) throw new Fail(visit.status ? `HTTP status ${Number(visit.status)}` : "no HTTP status reported");
    await this.check(id);
    if (await this.read("#tail") !== tail(id)) throw new Fail("end of page is wrong");
  }
}

/** Loads one new URL in every page and returns the time taken. The second read is not timed. */
async function batch(pages, fixture) {
  const ids = pages.map(() => fixture.next++);
  const began = performance.now();
  await within(Promise.all(pages.map((page, i) => page.load(fixture.base, ids[i], i % 2 === 1))), BATCH_MS, "batch deadline exceeded");
  const ms = performance.now() - began;
  await within(Promise.all(pages.map((page, i) => page.check(ids[i]))), BATCH_MS, "second read deadline exceeded");
  return ms;
}

// Processes

const PS = ["-axo", "pid=,ppid=,rss=,comm="];

function parsePs(text) {
  return text.split("\n").flatMap((line) => {
    const found = /^\s*(\d+)\s+(\d+)\s+(\d+)\s+(.*)$/.exec(line);
    return found ? [{ pid: +found[1], ppid: +found[2], kib: +found[3], command: found[4] }] : [];
  });
}

/** Summed RSS in MiB of `root` and its descendants, or null when the process is gone. */
function treeRss(processes, root) {
  if (!processes.some(({ pid }) => pid === root)) return null;
  const tree = new Set([root]);
  for (let size = 0; size !== tree.size;) {
    size = tree.size;
    for (const { pid, ppid } of processes) if (tree.has(ppid)) tree.add(pid);
  }
  return processes.reduce((sum, { pid, kib }) => sum + (tree.has(pid) ? kib : 0), 0) / 1024;
}

function sampleRss(root) {
  return new Promise((resolve, reject) => {
    execFile("ps", PS, { timeout: 2000, maxBuffer: 1 << 24 }, (error, stdout) => {
      const mib = error ? null : treeRss(parsePs(stdout), root);
      if (mib) resolve(mib); else reject(new Fail("could not sample memory"));
    });
  });
}

let active = null; // The only engine that may exist.

function groupAlive(pid) {
  try { process.kill(-pid, 0); return true; } catch (e) { return e.code !== "ESRCH"; }
}

function signal(pid, name) {
  try { process.kill(-pid, name); } catch { /* Already gone, groupAlive decides. */ }
}

function freePort() {
  return new Promise((resolve, reject) => {
    const probe = net.createServer().once("error", reject).listen(0, "127.0.0.1", () => {
      const { port } = probe.address();
      probe.close(() => resolve(port));
    });
  });
}

const cleanEnv = (home) => ({ HOME: home, TMPDIR: home, PATH: "/usr/bin:/bin" });
const makeHome = () => fs.mkdtempSync(path.join(os.tmpdir(), "ichor-load-"));

async function startEngine(engine) {
  if (active) throw new Error("an engine is already running");
  if (!fs.existsSync(engine.bin)) throw new Fail("engine binary is missing");
  const port = await freePort();
  const home = makeHome();
  const child = spawn(engine.bin, SERVE(port), { cwd: home, env: cleanEnv(home), stdio: "ignore", detached: true });
  active = { pid: child.pid, home };
  let gone = false;
  child.once("error", () => { gone = true; }).once("exit", () => { gone = true; });
  for (const until = performance.now() + START_MS; performance.now() < until; await sleep(20)) {
    if (gone) throw new Fail("engine exited during startup");
    try {
      const reply = await fetch(`http://127.0.0.1:${port}/json/version`, { signal: AbortSignal.timeout(1000) });
      const url = new URL((await reply.json()).webSocketDebuggerUrl);
      if (url.hostname !== "127.0.0.1" || +url.port !== port) throw new Fail("engine gave a CDP address that is not its own");
      return { pid: child.pid, url: url.href };
    } catch (e) { if (e instanceof Fail) throw e; }
  }
  throw new Fail("engine was not ready in time");
}

/** Throws a plain Error, which ends the whole run, rather than let two engines overlap. */
async function stopEngine() {
  if (!active) return;
  const { pid, home } = active;
  for (const name of pid ? ["SIGTERM", "SIGKILL"] : []) {
    signal(pid, name);
    for (const until = performance.now() + STOP_MS; groupAlive(pid) && performance.now() < until;) await sleep(10);
  }
  if (pid && groupAlive(pid)) throw new Error("engine did not stop");
  fs.rmSync(home, { recursive: true, force: true, maxRetries: 3 });
  active = null;
}

function emergencyStop() {
  if (!active) return;
  if (active.pid) signal(active.pid, "SIGKILL");
  try { fs.rmSync(active.home, { recursive: true, force: true }); } catch { /* A leftover temp folder is harmless. */ }
}

// Measurement

async function memoryPass(pages, fixture, pid, spend) {
  let running = true;
  let peak = 0;
  const sampler = (async () => {
    do {
      peak = Math.max(peak, await sampleRss(pid));
      await sleep(50);
    } while (running);
  })();
  sampler.catch(() => {}); // Awaited below, after the batches.
  Object.assign(fixture, { hold: HOLD_MS, peak: 0 });
  try {
    for (let i = 0; i < MEMORY; i++) { spend(); await batch(pages, fixture); }
  } finally {
    running = false;
    fixture.hold = 0;
  }
  const inflight = fixture.peak;
  await sampler;
  return { peak: Math.max(peak, await sampleRss(pid)), inflight };
}

/** Every timed batch is one attempt. A failure anywhere else also counts as one failed attempt. */
async function runBlock(engine, count, fixture) {
  const block = { attempts: 0, samples: [], errors: [], idle: null, peak: null, inflight: null };
  const until = performance.now() + BLOCK_MS;
  const spend = () => { if (performance.now() > until) throw new Fail("block deadline exceeded"); };
  const pages = [];
  let counted = false;
  try {
    const { pid, url } = await startEngine(engine);
    for (let i = 0; i < count; i++) pages.push(await within(Page.open(url), BATCH_MS, "opening a page timed out"));
    block.idle = await sampleRss(pid);
    for (let i = 0; i < WARMUP; i++) { spend(); await batch(pages, fixture); }
    for (let i = 0; i < TIMED; i++) {
      spend();
      block.attempts++;
      counted = true;
      block.samples.push(await batch(pages, fixture));
      counted = false;
    }
    Object.assign(block, await memoryPass(pages, fixture, pid, spend));
  } catch (e) {
    if (!counted) block.attempts++;
    block.errors.push(reason(e));
  } finally {
    for (const page of pages) page.socket.close();
    await stopEngine();
  }
  return block;
}

/** Nearest rank, so the result is always a measured value. */
const percentile = (sorted, p) => sorted[Math.max(0, Math.ceil(p * sorted.length) - 1)];

function median(values) {
  const sorted = [...values].sort((a, b) => a - b);
  const half = sorted.length >> 1;
  return sorted.length % 2 ? sorted[half] : (sorted[half - 1] + sorted[half]) / 2;
}

function summarize({ task, pages }, engine, blocks) {
  const samples = blocks.flatMap((block) => block.samples);
  const attempts = blocks.reduce((sum, block) => sum + block.attempts, 0);
  const good = samples.length > 0 && samples.length === attempts && blocks.every((block) => !block.errors.length);
  const when = (value) => (good ? round(value()) : null);
  return {
    task, engine, pages, attempts, passed: samples.length,
    median_ms: when(() => median(samples)),
    p95_ms: when(() => percentile([...samples].sort((a, b) => a - b), 0.95)),
    pages_per_second: when(() => (samples.length * pages * 1000) / samples.reduce((a, b) => a + b, 0)),
    idle_rss_mib: when(() => median(blocks.map((block) => block.idle))),
    peak_rss_mib: when(() => Math.max(...blocks.map((block) => block.peak))),
    peak_server_inflight: when(() => Math.max(...blocks.map((block) => block.inflight))),
    samples_ms: samples.map(round),
    errors: [...new Set(blocks.flatMap((block) => block.errors))],
  };
}

/** Engines swap places from one task to the next and from one trial to the next. */
const order = (trial, index) => ((trial + index) % 2 ? [...ENGINES].reverse() : ENGINES);

function version(engine) {
  if (!fs.existsSync(engine.bin)) return null;
  const home = makeHome();
  try {
    const text = execFileSync(engine.bin, ["--version"], { cwd: home, env: cleanEnv(home), timeout: 5000, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] });
    const hash = crypto.createHash("sha256").update(fs.readFileSync(engine.bin)).digest("hex").slice(0, 12);
    return `${/\d+\.\d+\.\d+\S*/.exec(text)?.[0] ?? "unknown"} (sha256 ${hash})`;
  } catch { return null; } finally { fs.rmSync(home, { recursive: true, force: true }); }
}

function refuseCompany() {
  const names = new Set(["ichor", "ichor-live", "obscura", "obscura-worker"]);
  const others = parsePs(execFileSync("ps", PS, { encoding: "utf8", timeout: 5000, maxBuffer: 1 << 24 }))
    .filter(({ command }) => names.has(path.basename(command)) || command.endsWith(".tools/bench"));
  if (others.length) throw new Error(`stop the other engine processes first: pid ${others.map(({ pid }) => pid).join(", ")}`);
}

async function main({ runs, json }) {
  if (typeof WebSocket !== "function") throw new Error("Node 22 or later is required");
  refuseCompany();
  const versions = Object.fromEntries([...ENGINES.map((engine) => [engine.name, version(engine)]), ["Node", process.versions.node]]);
  const host = `Host: ${os.platform()} ${os.arch()}, ${os.cpus().length} CPUs, load average ${os.loadavg()[0].toFixed(1)} at start.`;
  const fixture = await startFixture();
  const blocks = new Map();
  try {
    for (let trial = 0; trial < runs; trial++) {
      for (const [index, { task, pages }] of TASKS.entries()) {
        for (const engine of order(trial, index)) {
          const key = `${task} ${engine.name}`;
          const block = await runBlock(engine, pages, fixture);
          blocks.set(key, [...(blocks.get(key) ?? []), block]);
          console.error(`${trial + 1}/${runs} ${key}: ${block.errors[0] ?? `${median(block.samples).toFixed(1)} ms`}`);
        }
      }
    }
  } finally { fixture.close(); }
  const rows = TASKS.flatMap((task) => ENGINES.map(({ name }) => summarize(task, name, blocks.get(`${task.task} ${name}`))));
  if (json) fs.writeFileSync(json, `${JSON.stringify({ versions, notes: [...NOTES, host], rows }, null, 2)}\n`);
  console.table(rows.map(({ samples_ms, errors, ...row }) => ({ ...row, errors: errors.join("; ") })));
  return rows.every((row) => row.median_ms !== null) ? 0 : 1;
}

// Self-test

/** Plays a CDP server in memory. `fault` picks what it gets wrong. */
class FakeSocket extends EventTarget {
  constructor(fault) { super(); this.fault = fault; this.id = 0; }
  emit(message) { this.dispatchEvent(Object.assign(new Event("message"), { data: JSON.stringify(message) })); }
  event(method, params) { this.emit({ method, params, sessionId: "S" }); }
  close() { this.dispatchEvent(new Event("close")); }
  send(text) {
    const { id, method, params } = JSON.parse(text);
    const { fault } = this;
    if (fault === "hang" && method === "Page.navigate") return;
    queueMicrotask(() => {
      if (fault === "close" && method === "Page.navigate") return this.close();
      if (fault === "unsupported" && method === "DOM.querySelector") return this.emit({ id, error: { code: -32601, message: "secret" } });
      this.emit({ id, result: this.answer(method, params) });
    });
  }
  answer(method, { url, selector }) {
    const { fault } = this;
    if (method === "Target.createTarget") return { targetId: "T" };
    if (method === "Target.attachToTarget") return { sessionId: "S" };
    if (method === "DOM.getDocument") return { root: { nodeId: 1 } };
    if (method === "DOM.querySelector") return { nodeId: fault === "missing" ? 0 : selector === "#proof" ? 2 : 3 };
    if (method === "DOM.getOuterHTML") {
      this.reads = (this.reads ?? 0) + 1;
      if (fault === "content" || (fault === "changed" && this.reads > 2)) return { outerHTML: proof(999) };
      return { outerHTML: this.reads % 3 === 2 ? (fault === "cut" ? "" : tail(this.id)) : proof(this.id) };
    }
    if (method !== "Page.navigate") return {};
    if (fault === "refused") return { errorText: "secret http://x/" };
    this.id = Number(url.split("/").pop());
    const final = fault === "url" ? url : url.replace("/r/", "/p/");
    this.event("Page.loadEventFired", {}); // Left over from the blank page, must not count.
    if (fault !== "silent") this.event("Network.responseReceived", { response: { url: final, status: fault === "status" ? 503 : 200 } });
    this.event("Page.frameNavigated", { frame: { url: final } });
    this.event("Page.loadEventFired", {});
    return {};
  }
}

async function selfTest() {
  const outcome = async (fault) => {
    const page = new Page(new FakeSocket(fault));
    await page.attach();
    const visit = page.load("http://x", 7, true).then(() => page.check(7));
    try { await within(visit, 50, "deadline"); return "ok"; } catch (e) { return reason(e); }
  };
  const faults = {
    none: "ok", hang: "deadline", close: "CDP connection closed", unsupported: "DOM.querySelector failed with code -32601",
    missing: "expected element is missing", content: "page content is wrong", changed: "page content is wrong", cut: "end of page is wrong",
    refused: "navigation failed: engine error", url: "final URL is wrong", status: "HTTP status 503", silent: "no HTTP status reported",
  };
  for (const [fault, want] of Object.entries(faults)) assert.strictEqual(await outcome(fault), want, fault);

  const single = new Page(new FakeSocket("none"));
  await single.attach();
  assert(await batch([single], { base: "http://x", next: 1 }) > 0);
  assert.strictEqual(reason(new TypeError("secret http://x/")), "internal error: TypeError");

  const block = (samples, more) => ({ attempts: samples.length, samples, errors: [], idle: 10, peak: 20, inflight: 2, ...more });
  const task = { task: "load-4", pages: 4 };
  const good = summarize(task, "Ichor", [block([10, 30]), block([20, 40], { idle: 12, peak: 25 })]);
  assert.deepStrictEqual([good.attempts, good.passed, good.median_ms, good.p95_ms, good.pages_per_second], [4, 4, 25, 40, 160]);
  assert.deepStrictEqual([good.idle_rss_mib, good.peak_rss_mib, good.errors], [11, 25, []]);
  const speeds = ["median_ms", "p95_ms", "pages_per_second", "idle_rss_mib", "peak_rss_mib"];
  for (const bad of [
    [block([1, 1]), block([1], { attempts: 2, errors: ["x"] })], // One failure in many.
    [block([], { attempts: 1, errors: ["x"], idle: null, peak: null })], // Never started.
    [block([1, 1], { attempts: 3, errors: ["x"], peak: null })], // Failed after the timed batches.
    [block([])],
  ]) {
    const row = summarize(task, "Ichor", bad);
    for (const key of speeds) assert.strictEqual(row[key], null, key);
  }
  assert.strictEqual(percentile(Array.from({ length: 100 }, (_, i) => i + 1), 0.95), 95);

  const table = parsePs("  10  1 1024 /a/engine\n  12 11 1024 leaf\n  11 10 2048 child of it\n  20  1 9999 other\nnoise");
  assert.strictEqual(treeRss(table, 10), 4);
  assert.strictEqual(treeRss(table, 99), null);
  assert.deepStrictEqual([order(0, 0)[0], order(1, 0)[0], order(0, 1)[0]].map(({ name }) => name), ["Obscura", "Ichor", "Ichor"]);
  assert.notStrictEqual(body(1), body(6));
  assert.throws(() => options(["--runs", "0"]));
  assert.throws(() => options(["--json"]));
  assert.throws(() => options(["--other"]));
  assert.deepStrictEqual(options(["--runs", "7", "--json", "x"]), { runs: 7, json: "x" });
  console.log("load self-test passed");
}

function options(args) {
  const found = { runs: 7, json: null };
  for (let i = 0; i < args.length; i += 2) {
    const value = args[i + 1];
    if (args[i] === "--runs" && /^[1-9]\d?$/.test(value ?? "")) found.runs = Number(value);
    else if (args[i] === "--json" && value) found.json = value;
    else throw new Error("usage: load.cjs [--runs 1-99] [--json FILE] | --self-test");
  }
  return found;
}

process.on("exit", emergencyStop);
for (const name of ["SIGINT", "SIGTERM", "SIGHUP"]) process.on(name, () => process.exit(130));
const args = process.argv.slice(2);
(async () => (args[0] === "--self-test" && args.length === 1 ? selfTest() : main(options(args))))()
  .then((code) => process.exit(code ?? 0), (e) => { console.error(`load: ${e.message}`); process.exit(2); });
