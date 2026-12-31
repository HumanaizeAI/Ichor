#!/usr/bin/env node
"use strict";
/* Repeated questions about one large page over MCP stdio: Ichor and Obscura.
 *
 *   node benchmarks/queries.cjs --runs 7 --json queries.json   needs Node 22
 *   node benchmarks/queries.cjs --records 24000 --json big.json   same questions, other page size
 *   node benchmarks/queries.cjs --self-test                    no engines, network or packages
 *
 * One session is one engine process with an empty HOME. It is fully stopped before the next
 * starts. Exits 1 when a row has a failure (the JSON is still written) and 2 when the run
 * could not finish.
 */
const assert = require("node:assert");
const { execFileSync, spawn } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");

const ROOT = path.resolve(__dirname, "..");
const ENGINES = [
  { name: "Obscura", bin: path.join(ROOT, ".tools/obscura/obscura") },
  { name: "Ichor", bin: path.join(ROOT, ".tools/bench") },
];
const RECORDS = 6000, CATEGORIES = 40; // The default. --records changes only the length of the page.
const MAX_PAGE = 8 * 1024 * 1024; // The largest page Ichor accepts. Both engines get the same limit.
const COLD = "cold_first_answer", SESSION = "whole_session";
const WARM = ["warm_count", "warm_attribute", "warm_title", "warm_complex"];
const CALL_MS = 5000, SESSION_MS = 15000, RUN_MS = 45000, STOP_MS = 2000;
const NOTES = [
  "The page is a static catalog of records with random ids, titles and values. Every round has a new catalog and new questions. Both engines get the same ones in the same order.",
  `${COLD} runs from just before the process is spawned to the first checked answer: startup, MCP handshake, navigation, page load and one count. It has one sample per round.`,
  "warm_ rows time one tools/call each on the page that is already loaded, from writing the request to parsing the reply. Startup and navigation are not in them.",
  `${SESSION} runs from spawn to the last answer, so it includes ${COLD} and every warm question. Use it when startup matters.`,
  "warm_count uses browser_count, warm_attribute browser_get_attribute, warm_title browser_extract. warm_complex mixes both tools over :not, child, sibling and :nth-child selectors and lists.",
  "No selector repeats within a session and every session is a new process, so a cache of replies cannot help. Engines may keep the parsed page, which is part of what is measured.",
  "Every reply is compared with an answer computed from the generated records. A wrong, malformed or missing reply makes the times of its row null. Questions left over when a session dies count as failed.",
  "The page has no scripts or styles, so this does not measure JavaScript or layout.",
];

/** A failure whose message is safe to publish: no URLs, page content or engine text. */
class Fail extends Error {}
/** The session cannot answer anything more. */
class Dead extends Fail {}
const reason = (e) => (e instanceof Fail ? e.message : `internal error: ${e?.code ?? e?.name ?? "unknown"}`);
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
const round = (n) => Math.round(n * 1e6) / 1e6;

// Catalog and questions

const { randomInt } = crypto;
const pick = (list) => list[randomInt(list.length)];

function makeRecords(count) {
  return Array.from({ length: count }, (_, i) => {
    const key = `${crypto.randomBytes(5).toString("hex")}${i.toString(16)}`; // The index makes it unique.
    return { i, id: `r${key}`, sku: `sku-${crypto.randomBytes(4).toString("hex")}-${i}`, title: `Lampe é & ${key}`,
      cat: randomInt(CATEGORIES), price: String(randomInt(100, 1000)), stock: randomInt(50), sale: randomInt(4) === 0 };
  });
}

function toHtml(records) {
  const items = records.map((r) => `<article id="${r.id}" class="item cat-${r.cat}${r.sale ? " sale" : ""}" data-sku="${r.sku}" data-price="${r.price}" data-stock="${r.stock}">`
    + `<h2 class="title">${r.title.replace("&", "&amp;")}</h2><p class="note">In stock: <b>${r.stock}</b></p></article>`);
  return `<!DOCTYPE html><html><head><meta charset="utf-8"><title>Catalog</title></head><body><main>${items.join("\n")}</main></body></html>`;
}

/** Refuses an oversized page before any engine starts, so the limit cannot look like a slow or failed engine. */
function pageOf(records) {
  const html = Buffer.from(toHtml(records));
  if (html.length > MAX_PAGE) throw new Error(`--records ${records.length} makes a page over 8 MiB`);
  return html;
}

/** Shuffled questions with their answers. Values come from real records, so no answer is trivially empty. */
function makeQuestions(records, batch = 0) {
  const used = new Set();
  const questions = [];
  const add = (task, times, make) => {
    for (let n = 0; n < times;) {
      const question = { task, ...make(pick(records)) };
      const key = question.args.selector ?? Object.values(question.args.schema)[0];
      if (used.has(key) || question.want === null) continue;
      used.add(key);
      questions.push(question);
      n++;
    }
  };
  const count = (selector, test) => ({ tool: "browser_count", args: { selector }, want: records.filter(test).length });
  const extract = (field, selector, want) => ({ tool: "browser_extract", args: { schema: { [field]: selector } }, want });
  const inCat = (r) => (o) => o.cat === r.cat;

  add("warm_count", 2, (r) => count(`.cat-${r.cat}`, inCat(r)));
  add("warm_count", 1, (r) => count(`[data-price="${r.price}"]`, (o) => o.price === r.price));
  add("warm_count", 1, (r) => count(`article.sale.cat-${r.cat}`, (o) => o.sale && o.cat === r.cat));
  add("warm_count", 1, (r) => count(`[data-price^="${r.price.slice(0, 2)}"]`, (o) => o.price.startsWith(r.price.slice(0, 2))));
  add("warm_count", 1, (r) => count(`.cat-${r.cat}, [data-stock="${r.stock}"]`, (o) => o.cat === r.cat || o.stock === r.stock));
  add("warm_attribute", 6, (r) => ({ tool: "browser_get_attribute", args: { selector: `#${r.id}`, attribute: "data-sku" }, want: r.sku }));
  add("warm_title", 6, (r) => extract("title", `#${r.id} .title`, r.title));
  add("warm_complex", 1, (r) => count(`main > .cat-${r.cat}:not(.sale) > h2.title`, (o) => o.cat === r.cat && !o.sale));
  add("warm_complex", 1, (r) => count(`#${r.id} ~ .cat-${r.cat}`, (o) => o.cat === r.cat && o.i > r.i));
  add("warm_complex", 1, (r) => extract("next", `#${r.id} + article > .title`, records[r.i + 1]?.title ?? null));
  add("warm_complex", 1, (r) => {
    const step = randomInt(5, 20), offset = r.i % step + 1;
    return count(`article.sale:nth-child(${step}n+${offset})`, (o) => o.sale && o.i % step === offset - 1);
  });
  add("warm_complex", 2, (r) => extract("titles[]", `.cat-${r.cat}[data-price^="${r.price[0]}"] .title`,
    records.filter((o) => o.cat === r.cat && o.price[0] === r.price[0]).map((o) => o.title)));

  if (batch) questions.push(...batches(records, 6 * batch, batch, used));
  for (let i = questions.length - 1; i > 0; i--) {
    const j = randomInt(i + 1);
    [questions[i], questions[j]] = [questions[j], questions[i]];
  }
  return questions;
}

// Input is an unordered list of product IDs. Select without replacement, sharing
// exactly the same IDs, field names and call order between the two browsers.
function batches(records, total, width, used = new Set()) {
  const pool = records.filter(r => !used.has(`#${r.id} .title`));
  if (total > pool.length || width < 1) throw new Error("not enough distinct records for batch");
  const questions = [];
  for (let offset = 0; offset < total; offset += width) {
    const schema = {}, want = {};
    for (let i = 0; i < Math.min(width, total - offset); i++) {
      const index = randomInt(pool.length);
      const r = pool[index];
      pool[index] = pool[pool.length - 1];
      pool.pop();
      schema["title" + i] = `#${r.id} .title`;
      want["title" + i] = r.title;
    }
    questions.push({task:"warm_batch", tool:"browser_extract", args:{schema}, want});
  }
  return questions;
}

/** Accepts harmless differences in wrapping, such as words around a count or a quoted string. */
function check({ task, tool, args, want }, text) {
  const odd = () => new Fail(`${tool} reply has an unexpected format`);
  let got;
  if (task === "warm_batch") {
    try { got = JSON.parse(text); } catch { throw odd(); }
    if (!got || typeof got !== "object" || Array.isArray(got) ||
        Object.keys(got).length !== Object.keys(want).length ||
        Object.keys(want).some(key => got[key] !== want[key])) throw odd();
    return;
  }
  if (tool === "browser_count") {
    const numbers = text.match(/\d+/g) ?? [];
    if (numbers.length !== 1) throw odd();
    got = Number(numbers[0]);
  } else if (tool === "browser_get_attribute") {
    got = text.trim().replace(/^"(.*)"$/s, "$1");
  } else {
    try { got = JSON.parse(text)[Object.keys(args.schema)[0].replace("[]", "")]; } catch { throw odd(); }
    got = Array.isArray(got) ? got.map((item) => String(item).trim()) : typeof got === "string" ? got.trim() : got;
  }
  if (JSON.stringify(got) !== JSON.stringify(want)) throw new Fail(`${tool} gave a wrong answer`);
}

// MCP

class Client {
  constructor(write) { this.write = write; this.last = 0; this.pending = new Map(); this.parts = []; }

  /** Chunks are joined only at a newline, so a long reply is not copied over and over. */
  feed(chunk) {
    let from = 0;
    for (let at; (at = chunk.indexOf(10, from)) >= 0; from = at + 1) {
      const line = Buffer.concat([...this.parts, chunk.subarray(from, at)]).toString();
      this.parts = [];
      this.line(line);
    }
    if (from < chunk.length) this.parts.push(chunk.subarray(from));
  }

  line(line) {
    let message;
    try { message = JSON.parse(line); } catch { return; } // A log line. A lost reply still hits the deadline.
    const call = this.pending.get(message?.id);
    if (!call) return;
    this.pending.delete(message.id);
    call.resolve(message);
  }

  abort(why) {
    this.dead ??= why;
    for (const { reject } of this.pending.values()) reject(new Dead(this.dead));
    this.pending.clear();
  }

  async request(method, params, ms = CALL_MS) {
    if (this.dead) throw new Dead(this.dead);
    const id = ++this.last;
    const timer = setTimeout(() => this.abort("call deadline exceeded"), ms);
    try {
      return await new Promise((resolve, reject) => {
        this.pending.set(id, { resolve, reject });
        this.write(`${JSON.stringify({ jsonrpc: "2.0", id, method, params })}\n`);
      });
    } finally { clearTimeout(timer); }
  }

  async start(url) {
    const { result } = await this.request("initialize", { protocolVersion: "2024-11-05", capabilities: {}, clientInfo: { name: "bench", version: "1" } });
    if (!result) throw new Dead("MCP initialize failed");
    this.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n');
    try { await this.call("browser_navigate", { url }); } catch (e) { throw new Dead(reason(e)); }
  }

  async call(name, args, ms) {
    const { result, error } = await this.request("tools/call", { name, arguments: args }, ms);
    if (error) throw new Fail(`${name} failed with code ${Number(error.code)}`);
    const text = result?.content?.[0]?.text;
    if (result?.isError) throw new Fail(`${name} ${/unsupported|not supported|unknown tool/i.test(text) ? "is not supported" : "returned an error"}`);
    if (typeof text !== "string") throw new Fail(`${name} gave no text`);
    return text;
  }
}

/** Asks everything and returns one result per planned sample, whatever goes wrong. */
async function interview(client, url, records, questions, began) {
  const results = [];
  const until = began + (questions.every(q => q.task === "warm_batch") ? 90000 : SESSION_MS);
  let dead = null;
  const attempt = async (task, from, work) => {
    try {
      if (dead) throw dead;
      if (performance.now() > until) throw new Dead("session deadline exceeded");
      const ms = await work() - from();
      results.push({ task, ms });
    } catch (e) {
      if (e instanceof Dead) dead ??= new Dead(`session ended early: ${reason(e)}`);
      results.push({ task, error: reason(e) });
    }
  };
  /** Stops the clock when the reply is parsed. The check is not timed. */
  const ask = async (question) => {
    const text = await client.call(question.tool, question.args);
    const at = performance.now();
    check(question, text);
    return at;
  };
  await attempt(COLD, () => began, async () => {
    await client.start(url);
    return ask({ tool: "browser_count", args: { selector: "article.item" }, want: records });
  });
  for (const question of questions) {
    let from;
    await attempt(question.task, () => from, () => { from = performance.now(); return ask(question); });
  }
  const failed = results.find(({ error }) => error);
  results.push(failed ? { task: SESSION, error: failed.error } : { task: SESSION, ms: performance.now() - began });
  return results;
}

// Processes

let active = null; // The only engine that may exist.
const cleanEnv = (home) => ({ HOME: home, TMPDIR: home, PATH: "/usr/bin:/bin" });
const makeHome = () => fs.mkdtempSync(path.join(os.tmpdir(), "ichor-queries-"));

function groupAlive(pid) {
  try { process.kill(-pid, 0); return true; } catch (e) { return e.code !== "ESRCH"; }
}

function signal(pid, name) {
  try { process.kill(-pid, name); } catch { /* Already gone, groupAlive decides. */ }
}

/** Throws a plain Error, which ends the whole run, rather than let two engines overlap. */
async function stopEngine() {
  const { pid, home } = active;
  for (const name of pid ? ["SIGTERM", "SIGKILL"] : []) {
    signal(pid, name);
    for (const until = performance.now() + STOP_MS; groupAlive(pid) && performance.now() < until;) await sleep(5);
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

async function runSession(engine, url, records, questions) {
  if (active) throw new Error("an engine is already running");
  const home = makeHome();
  active = { home };
  try {
    const began = performance.now();
    const child = spawn(engine.bin, ["mcp", "--allow-private-network"], { cwd: home, env: cleanEnv(home), stdio: ["pipe", "pipe", "ignore"], detached: true });
    active.pid = child.pid;
    const client = new Client((line) => child.stdin.write(line));
    child.stdout.on("data", (chunk) => client.feed(chunk));
    child.stdin.on("error", () => client.abort("engine closed its input"));
    child.once("error", () => client.abort("engine did not start")).once("exit", () => client.abort("engine exited"));
    return await interview(client, url, records, questions, began);
  } finally { await stopEngine(); }
}

function refuseCompany() {
  const names = new Set(["ichor", "ichor-live", "obscura", "obscura-worker"]);
  const others = execFileSync("ps", ["-axo", "pid=,comm="], { encoding: "utf8", timeout: 5000, maxBuffer: 1 << 24 }).split("\n")
    .map((line) => /^\s*(\d+)\s+(.*)$/.exec(line)).filter((found) => found && (names.has(path.basename(found[2])) || found[2].endsWith(".tools/bench")));
  if (others.length) throw new Error(`stop the other engine processes first: pid ${others.map(([, pid]) => pid).join(", ")}`);
}

function version({ bin }) {
  if (!fs.existsSync(bin)) return null;
  const home = makeHome();
  try {
    const text = execFileSync(bin, ["--version"], { cwd: home, env: cleanEnv(home), timeout: 5000, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] });
    const hash = crypto.createHash("sha256").update(fs.readFileSync(bin)).digest("hex").slice(0, 12);
    return `${/\d+\.\d+\.\d+\S*/.exec(text)?.[0] ?? "unknown"} (sha256 ${hash})`;
  } catch { return null; } finally { fs.rmSync(home, { recursive: true, force: true }); }
}

// Report

function summarize(task, engine, results) {
  const own = results.filter((result) => result.task === task);
  const samples = own.filter(({ error }) => !error).map(({ ms }) => ms);
  const good = own.length > 0 && samples.length === own.length;
  const sorted = [...samples].sort((a, b) => a - b);
  const half = sorted.length >> 1;
  return {
    task, engine, attempts: own.length, passed: samples.length,
    median_ms: good ? round(sorted.length % 2 ? sorted[half] : (sorted[half - 1] + sorted[half]) / 2) : null,
    p95_ms: good ? round(sorted[Math.ceil(0.95 * sorted.length) - 1]) : null, // Nearest rank, always a measured value.
    samples_ms: samples.map(round),
    errors: [...new Set(own.flatMap(({ error }) => error ?? []))],
  };
}

async function main({ runs, json, records: count, batch = 0, lookup = 0 }) {
  refuseCompany();
  const versions = Object.fromEntries([...ENGINES.map((engine) => [engine.name, version(engine)]), ["Node", process.versions.node]]);
  let pageBytes = 0;
  const notes = [...NOTES, `Host: ${os.platform()} ${os.arch()}, ${os.cpus().length} CPUs, load average ${os.loadavg()[0].toFixed(1)} at start.`];
  if (lookup) notes.push(`Bulk job only. Read ${lookup} distinct titles, up to ${batch} per browser_extract. No mixed questions. All fields checked. Each session has 90 s, each call 5 s.`);
  else if (batch) notes.push(`Six additional warm_batch calls per round each extract ${batch} distinct titles with one browser_extract. Every field is checked. Whole sessions now have 30 warm calls.`);
  const results = Object.fromEntries(ENGINES.map(({ name }) => [name, []]));
  let html = Buffer.alloc(0);
  const server = http.createServer((request, response) => {
    response.writeHead(request.url.startsWith("/catalog/") ? 200 : 404, { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" });
    response.end(request.url.startsWith("/catalog/") ? html : "");
  });
  await new Promise((done, reject) => server.once("error", reject).listen(0, "127.0.0.1", done));
  const began = performance.now();
  try {
    for (let trial = 0; trial < runs; trial++) {
      // Only whole rounds count, so both engines always have the same questions.
      if (!lookup && performance.now() - began > RUN_MS) { notes.push(`Stopped after ${trial} of ${runs} rounds: the run passed ${RUN_MS / 1000} s.`); break; }
      const records = makeRecords(count);
      const questions = lookup ? batches(records, lookup, batch) : makeQuestions(records, batch);
      html = pageOf(records);
      pageBytes = Math.max(pageBytes, html.length);
      for (const engine of trial % 2 ? [...ENGINES].reverse() : ENGINES) {
        const session = await runSession(engine, `http://127.0.0.1:${server.address().port}/catalog/${trial}`, count, questions);
        results[engine.name].push(...session);
        const { ms, error } = session.at(-1);
        console.error(`${trial + 1}/${runs} ${engine.name}: ${error ?? `${ms.toFixed(0)} ms for the session`}`);
      }
    }
  } finally { server.closeAllConnections(); server.close(); }
  const rows = [COLD, ...(lookup ? [] : WARM), ...(batch ? ["warm_batch"] : []), SESSION].flatMap((task) => ENGINES.map(({ name }) => ({ ...summarize(task, name, results[name]), records: count })));
  notes.unshift(`${count} records per page, at most ${(pageBytes / 1e6).toFixed(2)} MB of HTML.`);
  if (json) fs.writeFileSync(json, `${JSON.stringify({ versions, notes, ...(batch ? { batch, lookup } : {}), records: count, page_bytes: pageBytes, rows }, null, 2)}\n`);
  console.table(rows.map(({ samples_ms, errors, ...row }) => ({ ...row, errors: errors.join("; ") })));
  return rows.every((row) => row.median_ms !== null) ? 0 : 1;
}

// Self-test

async function selfTest() {
  // Every page size gets the same number of questions of each kind, and the default stays 6000.
  const kinds = (size) => makeQuestions(makeRecords(size)).map(({ task, tool }) => `${task} ${tool}`).sort();
  for (const size of [1000, 24000]) assert.deepStrictEqual(kinds(size), kinds(RECORDS));
  assert(pageOf(makeRecords(24000)).length < MAX_PAGE);
  assert.throws(() => pageOf(makeRecords(50000)), /over 8 MiB/);

  const records = makeRecords(400);
  const job = batches(records, 399, 50);
  assert.equal(job.length, 8);
  assert.equal(Object.keys(job.at(-1).want).length, 49);
  assert.equal(new Set(job.flatMap(q => Object.values(q.args.schema))).size, 399);
  assert.throws(() => options(["--lookup", "10"]));
  assert.throws(() => options(["--batch", "20", "--lookup", "7000"]));
  const grouped = makeQuestions(records, 12).filter(q => q.task === "warm_batch");
  assert.equal(grouped.length, 6);
  assert.equal(new Set(grouped.flatMap(q => Object.values(q.args.schema))).size, 72);
  const one = grouped[0];
  check(one, JSON.stringify(Object.fromEntries(Object.entries(one.want).reverse())));
  assert.throws(() => check(one, JSON.stringify({...one.want, title11: "bad"})));
  assert.throws(() => check(one, JSON.stringify({...one.want, extra: "bad"})));
  assert.throws(() => check(one, JSON.stringify({...one.want, title1: undefined})));
  assert.throws(() => makeQuestions(records, 100));
  assert.throws(() => options(["--batch", "101"]));
  const html = toHtml(records);
  const questions = makeQuestions(records);
  assert.strictEqual(questions.length, 24);
  assert.strictEqual(new Set(questions.map(({ args }) => JSON.stringify(args))).size, 24);
  assert.deepStrictEqual(new Set(questions.map(({ task }) => task)), new Set(WARM));
  // The answers come from the records, so count a few of them in the markup as well.
  const seen = (pattern) => html.match(pattern)?.length ?? 0;
  assert.strictEqual(seen(/<article /g), 400);
  for (const { args: { selector }, want } of questions) {
    const [, cat] = /^\.cat-(\d+)$/.exec(selector) ?? [], [, price] = /^\[data-price="(\d+)"\]$/.exec(selector) ?? [];
    if (cat) assert.strictEqual(seen(new RegExp(`item cat-${cat}[ "]`, "g")), want);
    if (price) assert.strictEqual(seen(new RegExp(`data-price="${price}"`, "g")), want);
  }

  /** Plays an engine in memory. `spoil` may change the reply to the question at an index, or drop it with null. */
  const play = async (spoil) => {
    let asked = -2; // Navigation and the cold count come first.
    const client = new Client((line) => {
      const { id, method, params } = JSON.parse(line);
      if (!id) return;
      let result = {};
      if (method === "tools/call") {
        const index = asked++;
        const { want, args } = questions[index] ?? { want: records.length };
        const text = args?.schema ? JSON.stringify({ [Object.keys(args.schema)[0].replace("[]", "")]: want }) : String(want);
        result = spoil(index, { content: [{ type: "text", text }], isError: false }, client);
        assert(index < 0 || params.arguments === args || JSON.stringify(params.arguments) === JSON.stringify(args));
      }
      if (!result) return;
      const reply = Buffer.from(`${JSON.stringify({ jsonrpc: "2.0", id, ...(result.code ? { error: result } : { result }) })}\n`);
      const cut = reply.length >> 1; // Replies arrive in pieces.
      queueMicrotask(() => { client.feed(Buffer.from("log line\n")); client.feed(reply.subarray(0, cut)); client.feed(reply.subarray(cut)); });
    });
    const results = await interview(client, "http://x/", records.length, questions, performance.now());
    return [COLD, ...WARM, SESSION].map((task) => summarize(task, "Ichor", results));
  };
  const text = (value, isError = false) => ({ content: [{ type: "text", text: value }], isError });

  const good = await play((_, reply) => reply);
  assert.deepStrictEqual(good.map(({ attempts, passed }) => [attempts, passed]), [1, 6, 6, 6, 6, 1].map((n) => [n, n]));
  assert(good.every((row) => row.median_ms > 0 && row.p95_ms >= row.median_ms && !row.errors.length));

  const first = questions[0];
  const wrong = first.tool === "browser_extract" ? JSON.stringify({ [Object.keys(first.args.schema)[0].replace("[]", "")]: "no" }) : "987654321";
  for (const [spoiled, why] of [[text(wrong), /wrong answer/], [text("secret"), first.tool === "browser_get_attribute" ? /wrong answer/ : /unexpected format/],
    [text("Unknown tool: secret", true), /is not supported$/], [text("secret", true), /returned an error$/],
    [{ content: [] }, /gave no text$/], [{ code: -32602, message: "secret" }, /failed with code -32602$/]]) {
    const rows = await play((index, reply) => (index === 0 ? spoiled : reply));
    const bad = rows.find(({ task }) => task === first.task), session = rows.at(-1);
    assert.deepStrictEqual([bad.attempts, bad.passed, bad.median_ms, bad.p95_ms], [6, 5, null, null]);
    assert.match(bad.errors[0], why);
    assert.deepStrictEqual([session.passed, session.median_ms], [0, null]);
    assert.strictEqual(rows.filter((row) => row.median_ms !== null).length, 4); // Other rows stand.
  }
  // A session that dies fails every question still to come.
  const died = await play((index, reply, client) => (index === 0 ? client.abort("engine exited") : reply));
  assert.deepStrictEqual(died.map(({ passed }) => passed), [1, 0, 0, 0, 0, 0]);
  assert.deepStrictEqual(died.map(({ attempts }) => attempts), [1, 6, 6, 6, 6, 1]);
  const lost = await play((index, reply) => (index === -2 ? text("secret", true) : reply));
  assert(lost.every((row) => row.passed === 0 && row.median_ms === null));
  await assert.rejects(new Client(() => {}).request("ping", {}, 5), /call deadline exceeded/);

  const blank = summarize(COLD, "Ichor", []);
  assert.deepStrictEqual([blank.attempts, blank.median_ms, blank.p95_ms], [0, null, null]);
  assert.strictEqual(summarize(COLD, "Ichor", [10, 40, 20, 30].map((ms) => ({ task: COLD, ms }))).median_ms, 25);
  assert.strictEqual(reason(new TypeError("secret")), "internal error: TypeError");
  for (const bad of [["--runs", "0"], ["--json"], ["--other"], ["--records"], ["--records", "99"], ["--records", "1e4"]]) assert.throws(() => options(bad));
  assert.deepStrictEqual(options(["--runs", "3", "--json", "x"]), { runs: 3, json: "x", records: 6000 });
  assert.strictEqual(options(["--records", "24000"]).records, 24000);
  console.log("queries self-test passed");
}

function options(args) {
  const found = { runs: 7, json: null, records: RECORDS };
  for (let i = 0; i < args.length; i += 2) {
    const value = args[i + 1];
    if (args[i] === "--runs" && /^[1-9]\d?$/.test(value ?? "")) found.runs = Number(value);
    else if (args[i] === "--records" && /^[1-9]\d{2,4}$/.test(value ?? "")) found.records = Number(value);
    else if (args[i] === "--lookup" && /^[1-9]\d{0,4}$/.test(value ?? "")) found.lookup = Number(value);
    else if (args[i] === "--batch" && /^(?:[2-9]|[1-9]\d|100)$/.test(value ?? "")) found.batch = Number(value);
    else if (args[i] === "--json" && value) found.json = value;
    else throw new Error("usage: queries.cjs [--runs 1-99] [--records 100-99999] [--batch 2-100 [--lookup COUNT]] [--json FILE] | --self-test");
  }
  if (found.lookup && (!found.batch || found.lookup > found.records)) throw new Error("--lookup needs --batch and enough records");
  return found;
}

process.on("exit", emergencyStop);
for (const name of ["SIGINT", "SIGTERM", "SIGHUP"]) process.on(name, () => process.exit(130));
const args = process.argv.slice(2);
(async () => (args[0] === "--self-test" && args.length === 1 ? selfTest() : main(options(args))))()
  .then((code) => process.exit(code ?? 0), (e) => { console.error(`queries: ${e instanceof assert.AssertionError ? e.stack : e.message}`); process.exit(2); });
