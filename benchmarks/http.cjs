#!/usr/bin/env node
"use strict";
/* Time Ichor and Obscura CLI processes on dynamic loopback HTTP workloads.

  node benchmarks/http.cjs --runs 7 --json FILE
  node benchmarks/http.cjs --self-test     (needs only Node: no engine, package or network)

One engine process runs at a time. It must be gone before the next starts, and each gets an empty HOME.
A sample runs from launch to exit with the body compared byte for byte. The server must also have seen
each expected request exactly once. One failure withholds that row's median and p95. */
const { spawn, spawnSync } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const zlib = require("node:zlib");

const ROOT = path.resolve(__dirname, "..");
const ICHOR = path.join(ROOT, ".tools/bench");
const OBSCURA = path.join(ROOT, ".tools/obscura/obscura");
const TOOL_SECONDS = 10; // Both engines get this limit.
const KILL_MS = 12_000; // Backstop for an engine that ignores its own limit.
const CHUNKS = 10;
const GAP_MS = 30;
const MAX_OUTPUT = 64 * 1024 * 1024;

const sections = (token, n) => `<!DOCTYPE html>\n<html><head><title>${token}</title></head><body>\n${Array.from({ length: n },
  (_, i) => `<h2>Section ${i}</h2><p>Row ${(i * 7919) % 10007} of ${token}, caf\u00e9 <a href="/item/${i}">link</a></p>\n`).join("")}</body></html>\n`;

const TASKS = {
  "redirect-cookie": { type: "text/html; charset=utf-8", hops: ["", "/2", "/3"], body: (t) => sections(t, 20),
    what: "3 requests: two 302s set, replace and path-scope cookies, and the last page needs exactly the right ones" },
  "gzip-html": { type: "text/html; charset=utf-8", gzip: true, body: (t) => sections(t, 10_000), what: "about 1 MB of HTML sent as gzip" },
  "slow-chunked": { type: "text/html; charset=utf-8", floor: (CHUNKS - 1) * GAP_MS, body: (t) => sections(t, 200),
    what: `${CHUNKS} chunks sent ${GAP_MS} ms apart, so no result can be faster than ${(CHUNKS - 1) * GAP_MS} ms` },
  "json-api": { type: "application/json", what: "5,000 JSON records", body: (t) => JSON.stringify({ token: t,
    items: Array.from({ length: 5000 }, (_, id) => ({ id, name: `Item ${id} \u2713`, price: (id * 37 % 9973) / 100, tags: ["a", `t${id % 17}`], ok: id % 3 === 0 })) }) },
  "binary-download": { type: "application/octet-stream", body: () => crypto.randomBytes(5 * 1024 * 1024), what: "5 MiB of random bytes" },
};

const cli = (file) => (url) => [file, "fetch", "--allow-private-network", "--quiet", "--timeout", `${TOOL_SECONDS}`, "--dump", "original", url];
const ENGINES = {
  Obscura: { argv: cli(OBSCURA), boundary: "CLI fetch, raw HTTP body (--dump original), which bypasses its browser and JavaScript layer" },
  Ichor: { argv: cli(ICHOR), boundary: "CLI fetch, raw HTTP body (--dump original), with no parsing or JavaScript" },
};

/* ---- Server ---- */
class Fixture {
  trials = new Map();
  server = http.createServer((req, res) => this.reply(req, res));

  async listen() {
    await new Promise((done, fail) => this.server.once("error", fail).listen(0, "127.0.0.1", done));
    this.base = `http://127.0.0.1:${this.server.address().port}`;
    return this;
  }

  close() {
    this.server.closeAllConnections();
    this.server.close();
  }

  /** Bodies hold a fresh token and are built and compressed before the clock starts. */
  prepare(name) {
    const token = crypto.randomBytes(8).toString("hex");
    const task = TASKS[name];
    const body = Buffer.from(task.body(token));
    const trial = { token, task, body, wire: task.gzip ? zlib.gzipSync(body) : body, hits: [], sent: 0, problem: "" };
    this.trials.set(token, trial);
    return { trial, url: `${this.base}/${token}` };
  }

  reply(req, res) {
    const [, token, rest = ""] = /^\/([0-9a-f]{16})(\/\d)?$/.exec(req.url) ?? [];
    const trial = this.trials.get(token);
    const hops = trial?.task.hops ?? [""];
    const hop = hops.indexOf(rest);
    const refuse = (status, why) => {
      if (trial) trial.problem ||= why;
      res.writeHead(status, { "Content-Length": 0 }).end();
    };
    if (!trial || hop < 0) return refuse(404, "requested an unknown path");
    trial.hits.push(rest);
    if (req.method !== "GET") return refuse(405, "sent a method other than GET");
    if (trial.task.hops) {
      const got = (req.headers.cookie ?? "").split("; ").filter(Boolean).sort().join("; ");
      if (got !== ["", `session=${token}; step=1`, `session=${token}; step=2`][hop]) return refuse(403, `sent wrong cookies on request ${hop + 1}`);
      if (hop < 2) {
        const cookies = [`step=${hop + 1}; Path=/`];
        if (hop === 0) cookies.push(`session=${token}; Path=/; HttpOnly`, "scoped=no; Path=/elsewhere");
        return res.writeHead(302, { Location: `/${token}${hops[hop + 1]}`, "Set-Cookie": cookies, "Content-Length": 0 }).end();
      }
    }
    if (trial.task.gzip && !/\bgzip\b/.test(req.headers["accept-encoding"] ?? "")) return refuse(406, "did not offer gzip");
    res.on("finish", () => { trial.sent++; });
    const headers = { "Content-Type": trial.task.type, "Cache-Control": "no-store" };
    if (trial.task.gzip) headers["Content-Encoding"] = "gzip";
    if (!trial.task.floor) return res.writeHead(200, { ...headers, "Content-Length": trial.wire.length }).end(trial.wire);
    res.writeHead(200, headers);
    const size = Math.ceil(trial.wire.length / CHUNKS);
    const started = performance.now();
    const send = (i) => {
      if (res.destroyed) return;
      res.write(trial.wire.subarray(i * size, (i + 1) * size));
      if (i + 1 === CHUNKS) res.end();
      // Timers can fire early, so wait against the clock to keep the floor true.
      else setTimeout(send, Math.max(0, Math.ceil(started + (i + 1) * GAP_MS - performance.now()) + 1), i + 1);
    };
    send(0);
  }
}

/* ---- One attempt ---- */
const active = new Set();
const signal = (child, name) => { try { process.kill(-child.pid, name); } catch { /* Already gone. */ } };

/** Processes whose command line names `folder`. That finds one that left the group. */
function strays(folder, group) {
  const { stdout, status } = spawnSync("/bin/ps", ["-Awwo", "pid=,pgid=,stat=,command="], { encoding: "utf8", maxBuffer: MAX_OUTPUT });
  if (status !== 0) throw new Error("ps failed, so leftover processes cannot be checked");
  return stdout.split("\n").map((line) => /^\s*(\d+)\s+(\d+)\s+(\S+)\s+(.*)$/.exec(line))
    .filter((m) => m && !m[3].startsWith("Z") && (Number(m[2]) === group || m[4].includes(folder))).map((m) => Number(m[1]));
}

async function reap(folder, group) {
  let left = strays(folder, group);
  for (let i = 0; left.length && i < 10; i++) {
    await new Promise((done) => setTimeout(done, 100));
    left = strays(folder, group);
  }
  for (const pid of left) try { process.kill(pid, "SIGKILL"); } catch { /* Already gone. */ }
  return left.length;
}

function run(argv, home, killMs) {
  return new Promise((done) => {
    const chunks = [];
    let size = 0, stopped = "", hard;
    const env = { HOME: home, TMPDIR: home, PATH: "/usr/bin:/bin", LANG: "en_US.UTF-8" };
    const start = performance.now();
    const child = spawn(argv[0], argv.slice(1), { cwd: home, env, detached: true, stdio: ["ignore", "pipe", "ignore"] });
    active.add(child);
    const stop = (why) => {
      if (stopped) return;
      stopped = why;
      signal(child, "SIGTERM");
      hard = setTimeout(() => { signal(child, "SIGKILL"); child.stdout.destroy(); }, 1000);
    };
    const timer = setTimeout(stop, killMs, `no result within ${killMs} ms`);
    const finish = (error) => {
      clearTimeout(timer);
      clearTimeout(hard);
      active.delete(child);
      done({ start, pid: child.pid, error, output: Buffer.concat(chunks) });
    };
    child.stdout.on("data", (data) => { chunks.push(data); if ((size += data.length) > MAX_OUTPUT) stop("printed over 64 MiB"); });
    child.once("error", (e) => finish(`could not start (${e.code}), check that the program is installed`));
    child.once("close", (code, sig) => finish(stopped || (sig ? `killed by ${sig}` : code ? `exited with status ${code}` : "")));
  });
}

/** Why the result is wrong, or "" when it is right. */
function judge(trial, output, same, ms) {
  if (trial.problem) return trial.problem;
  const hops = trial.task.hops ?? [""];
  if (trial.hits.length !== hops.length || trial.hits.join() !== hops.join()) return `server saw ${trial.hits.length} requests, expected ${hops.length} in order`;
  if (trial.sent !== 1) return "the response was not fully sent";
  if (output.length !== trial.body.length) return `wrong body: ${output.length} bytes, expected ${trial.body.length}`;
  if (!same) return "wrong body: same length, different bytes";
  if (ms < (trial.task.floor ?? 0)) return "faster than the server can send, so the timing is wrong";
  return "";
}

async function attempt(fixture, engine, task, folder, killMs = KILL_MS) {
  const { trial, url } = fixture.prepare(task);
  const home = fs.mkdtempSync(path.join(folder, "run-"));
  try {
    const result = await run(engine.argv(url), home, killMs);
    const same = result.output.equals(trial.body); // The timed part ends once the body is checked.
    const ms = performance.now() - result.start;
    // A refused request explains a failed exit better than its status does.
    let error = (result.error && trial.problem) || result.error || judge(trial, result.output, same, ms);
    const left = result.pid ? await reap(home, result.pid) : 0;
    if (left) error ||= `left ${left} processes running`;
    return { ms, error, hung: result.error.startsWith("no result") };
  } finally {
    fixture.trials.delete(trial.token);
    fs.rmSync(home, { recursive: true, force: true, maxRetries: 3 });
  }
}

/* ---- Results ---- */
const round = (n) => Math.round(n * 1000) / 1000;

function summarize(task, engine, boundary, results, warmupError) {
  const good = results.filter((r) => !r.error).map((r) => r.ms);
  const sorted = good.toSorted((a, b) => a - b);
  const n = sorted.length;
  const complete = n > 0 && n === results.length && !warmupError;
  const errors = results.filter((r) => r.error).map((r) => r.error);
  if (warmupError) errors.unshift(`warmup: ${warmupError}`);
  return { task, engine, attempts: results.length, passed: n,
    median_ms: complete ? round((sorted[(n - 1) >> 1] + sorted[n >> 1]) / 2) : null,
    p95_ms: complete ? round(sorted[Math.ceil(n * 0.95) - 1]) : null,
    samples_ms: good.map(round), errors, boundary };
}

const rotate = (list, by) => list.map((_, i) => list[(i + by) % list.length]);

async function measure(fixture, engines, tasks, runs, folder) {
  const names = Object.keys(engines), results = new Map(), warmups = new Map(), hung = new Set();
  for (let trial = -1; trial < runs; trial++) { // Trial -1 is the untimed warmup.
    for (const [t, task] of rotate(tasks, trial + 1).entries()) {
      for (const name of rotate(names, trial + 1 + t)) {
        const key = `${task}\n${name}`;
        if (hung.has(key)) continue; // One hang already withholds the row, so do not wait for more.
        const result = await attempt(fixture, engines[name], task, folder);
        if (result.hung) hung.add(key);
        if (trial < 0) warmups.set(key, result.error);
        else results.set(key, [...(results.get(key) ?? []), result]);
      }
    }
    if (trial >= 0) process.stderr.write(`trial ${trial + 1}/${runs} done\n`);
  }
  return tasks.flatMap((task) => names.map((name) =>
    summarize(task, name, engines[name].boundary, results.get(`${task}\n${name}`) ?? [], warmups.get(`${task}\n${name}`))));
}

function versions() {
  const first = (file, ...args) => {
    const r = spawnSync(file, args, { encoding: "utf8", timeout: 5000, stdio: ["ignore", "pipe", "ignore"] });
    return r.status === 0 ? r.stdout.split("\n")[0].trim() : "unavailable";
  };
  const digest = (file) => { try { return ` (sha256 ${crypto.hash("sha256", fs.readFileSync(file)).slice(0, 12)})`; } catch { return ""; } };
  return { Ichor: first(ICHOR, "--version") + digest(ICHOR), Obscura: first(OBSCURA, "--version").replace(/^obscura /, "") + digest(OBSCURA),
    Node: process.versions.node, system: `${os.platform()} ${os.release()} ${os.arch()}, ${os.cpus()[0]?.model ?? "unknown CPU"}` };
}

/* ---- Self-test ---- */
/** A tiny correct client, and broken variants of it that the benchmark must reject. */
async function fake(mode, url) {
  if (mode === "hang") return void setInterval(() => {}, 1000);
  if (mode === "skip") return void process.stdout.write("made up");
  const jar = new Map();
  let response;
  for (let next = url; next; next = response.headers.has("location") ? new URL(response.headers.get("location"), next).href : "") {
    const cookie = mode === "no-cookies" ? "" : [...jar].map((pair) => pair.join("=")).join("; ");
    response = await fetch(next, { redirect: "manual", headers: { ...(cookie && { cookie }), "accept-encoding": mode === "no-gzip" ? "identity" : "gzip" } });
    for (const line of response.headers.getSetCookie()) {
      const [, name, value] = /^(\w+)=(\w+)/.exec(line);
      if (!line.includes("/elsewhere") || mode === "all-cookies") jar.set(name, value);
    }
  }
  const body = Buffer.from(await response.arrayBuffer());
  if (mode === "twice") await (await fetch(url)).arrayBuffer();
  if (mode === "flip") body[body.length >> 1] ^= 1;
  if (mode === "stray") spawn(process.execPath, ["-e", "setTimeout(()=>{},30000)", process.env.HOME], { detached: true, stdio: "ignore" }).unref();
  process.stdout.write(mode === "cut" ? body.subarray(0, -1) : body);
  if (mode === "status") process.exitCode = 7;
}

async function selfTest(folder) {
  const assert = require("node:assert/strict");
  const row = (...results) => summarize("t", "e", "b", results, "");
  const ok = (ms) => ({ ms, error: "" });
  const full = row(ok(4), ok(1), ok(3), ok(2));
  assert.deepEqual([full.median_ms, full.p95_ms, full.passed, full.samples_ms], [2.5, 4, 4, [4, 1, 3, 2]]);
  assert.equal(row(...Array.from({ length: 20 }, (_, i) => ok(i + 1))).p95_ms, 19);
  const failed = row(ok(5), { ms: 0.1, error: "wrong" });
  assert.deepEqual([failed.median_ms, failed.p95_ms, failed.attempts, failed.passed, failed.samples_ms, failed.errors], [null, null, 2, 1, [5], ["wrong"]]);
  assert.equal(summarize("t", "e", "b", [ok(1)], "wrong").median_ms, null);
  assert.equal(row().median_ms, null);
  assert.deepEqual([0, 1, 2].map((by) => rotate(["a", "b", "c"], by)[0]), ["a", "b", "c"]);
  const slow = { task: TASKS["slow-chunked"], body: Buffer.from("x"), hits: [""], sent: 1, problem: "" };
  assert.match(judge(slow, slow.body, true, 1), /faster than/);
  assert.equal(judge(slow, slow.body, true, 1000), "");
  assert.match(judge({ ...slow, sent: 0 }, slow.body, true, 1000), /not fully sent/);

  const fixture = await new Fixture().listen();
  const cases = [
    ...Object.keys(TASKS).map((task) => ["ok", task, /^$/]),
    ["cut", "json-api", /wrong body: \d+ bytes/], ["flip", "binary-download", /different bytes/], ["skip", "json-api", /saw 0 requests/],
    ["twice", "json-api", /saw 2 requests/], ["status", "json-api", /status 7/], ["no-cookies", "redirect-cookie", /wrong cookies on request 2/],
    ["all-cookies", "redirect-cookie", /wrong cookies on request 2/], ["no-gzip", "gzip-html", /did not offer gzip/],
    ["hang", "json-api", /no result within/, 1000], ["stray", "json-api", /left 1 processes/],
  ];
  try {
    for (const [mode, task, want, limit] of cases) {
      const { error } = await attempt(fixture, { argv: (url) => [process.execPath, __filename, "--fake", mode, url] }, task, folder, limit);
      assert.match(error, want, `${mode} ${task}`);
    }
    assert.match((await attempt(fixture, { argv: () => [path.join(folder, "missing")] }, "json-api", folder)).error, /could not start \(ENOENT\)/);
    assert.equal(fixture.trials.size, 0);
    assert.deepEqual(fs.readdirSync(folder), []);
    assert.deepEqual(strays(folder, -1), []);
  } finally {
    fixture.close();
  }
  console.log(`http.cjs self-test: ${cases.length + 1} process cases passed`);
}

async function main(args) {
  if (args[0] === "--fake") return fake(args[1], args[2]);
  const usage = () => { console.error("usage: node benchmarks/http.cjs [--runs N] [--json FILE] | --self-test"); process.exit(2); };
  let runs = 7, file = "", test = false;
  for (let i = 0; i < args.length; i++) {
    if (args[i] === "--self-test") test = true;
    else if (args[i] === "--runs" && /^[1-9]\d{0,3}$/.test(args[i + 1] ?? "")) runs = Number(args[++i]);
    else if (args[i] === "--json" && args[i + 1]) file = path.resolve(args[++i]);
    else usage();
  }
  const folder = fs.mkdtempSync(path.join(fs.realpathSync(os.tmpdir()), "ichor-http-"));
  process.on("exit", () => {
    for (const child of active) signal(child, "SIGKILL");
    fs.rmSync(folder, { recursive: true, force: true, maxRetries: 3 });
  });
  for (const name of ["SIGINT", "SIGTERM"]) {
    process.once(name, () => {
      for (const child of active) signal(child, "SIGTERM");
      setTimeout(() => process.exit(130), active.size ? 1000 : 0);
    });
  }
  if (test) return selfTest(folder);
  const fixture = await new Fixture().listen();
  try {
    const report = { versions: versions(), notes: [
      "Each sample is a fresh process, timed from launch to exit with the body verified. Only one engine process runs at a time.",
      "Both engines act as plain HTTP clients here. This does not measure page rendering or JavaScript.",
      "Loopback HTTP/1.1 only: no DNS, TLS or real network delay. Each sample has its own empty HOME and TMPDIR.",
      `Both engines get a ${TOOL_SECONDS} s limit, and the harness stops it after ${KILL_MS / 1000} s. Engines may apply their limit per request or in total.`,
      "A row stops early after a hang. One untimed warmup per row, then the task and engine order rotates each trial. Any failure, warmup included, withholds median and p95.",
      "samples_ms lists passing attempts only. p95 is the nearest rank, so with under 20 runs it is the slowest sample.",
      ...Object.entries(TASKS).map(([name, task]) => `${name}: ${task.what}.`),
    ], rows: await measure(fixture, ENGINES, Object.keys(TASKS), runs, folder) };
    if (file) fs.writeFileSync(file, `${JSON.stringify(report, null, 2)}\n`);
    const cell = (n) => (n === null ? "-" : n.toFixed(1)).padStart(10);
    console.log(`${"task".padEnd(17)}${"engine".padEnd(9)}${"passed".padStart(7)}${"median ms".padStart(10)}${"p95 ms".padStart(10)}`);
    for (const r of report.rows) {
      console.log(`${r.task.padEnd(17)}${r.engine.padEnd(9)}${`${r.passed}/${r.attempts}`.padStart(7)}${cell(r.median_ms)}${cell(r.p95_ms)}${r.errors.length ? `  ${[...new Set(r.errors)].join("; ")}` : ""}`);
    }
    if (report.rows.some((r) => r.errors.length)) process.exitCode = 1;
  } finally {
    fixture.close();
  }
}

main(process.argv.slice(2)).catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
