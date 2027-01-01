#!/usr/bin/env node
"use strict";
// Drives Obscura and Ichor through the same Chrome DevTools Protocol commands and times both.
// Needs Node 22 or newer and nothing else. Pages come from a loopback server.
//
//   node benchmarks/browser.cjs --runs 7 --json out.json
//   node benchmarks/browser.cjs --live --json live.json   (Ichor's V8 build, page scripts on)
//   node benchmarks/browser.cjs --self-test      (no browser needed)
//
// Only one browser runs at a time. A sample counts only when its result is right, and one failure
// removes that browser's median and p95 for the task. Failures are data, so they still exit 0.
const childProcess = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const zlib = require("node:zlib");

const VIEW = { width: 320, height: 200 };
const LIMIT = { command: 3000, warm: 5000, cold: 8000, stop: 3000 }; // Milliseconds, the same for both browsers.
const MAX_FAILURES = 2; // Then the result is settled, so the remaining runs are skipped.
const ENGINES = ["Obscura", "Ichor"];

const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

/** A failure whose message is written here, so it is safe to report as it is. */
class Failure extends Error {}

function check(ok, reason) {
  if (!ok) throw new Failure(reason);
}

async function deadline(promise, ms, reason) {
  let timer;
  promise.catch(() => {}); // It may still fail after the deadline has reported.
  try {
    return await Promise.race([promise, new Promise((_, fail) => { timer = setTimeout(() => fail(new Failure(reason)), ms); })]);
  } finally {
    clearTimeout(timer);
  }
}

function summarize(task, engine, samples, reasons, skipped = 0) {
  const sorted = [...samples].sort((a, b) => a - b), n = sorted.length;
  const valid = n > 0 && reasons.length === 0;
  const round = (value) => Math.round(value * 1000) / 1000;
  return {
    task, engine, attempts: n + reasons.length, passed: n,
    median_ms: valid ? round((sorted[(n - 1) >> 1] + sorted[n >> 1]) / 2) : null,
    p95_ms: valid ? round(sorted[Math.ceil(n * 0.95) - 1]) : null, // Nearest rank.
    samples_ms: samples.map(round), errors: [...new Set(reasons)], skipped_runs: skipped,
  };
}

// The protocol client.

/** Says why a command failed without repeating the browser's message, which can hold page data. */
function commandError(method, { code, message = "" }) {
  const why = /JavaScript is not supported/i.test(message) ? "page JavaScript is not supported"
    : code === -32601 || /not supported|not implemented|wasn't found|unknown method/i.test(message) ? "not supported" : "returned an error";
  return new Failure(`${method}: ${why}`);
}

class Cdp {
  constructor(socket) {
    this.socket = socket;
    this.last = 0;
    this.pending = new Map();
    this.watchers = new Set();
    socket.onmessage = ({ data }) => this.receive(JSON.parse(data));
    socket.onclose = socket.onerror = () => {
      this.closed = true;
      for (const { fail } of [...this.pending.values(), ...this.watchers]) fail(new Failure("the browser closed the connection"));
    };
  }

  receive(message) {
    const call = this.pending.get(message.id);
    if (call) {
      this.pending.delete(message.id);
      if (message.error) call.fail(commandError(call.method, message.error)); else call.done(message.result);
    } else if (message.method) {
      for (const watcher of this.watchers) if (watcher.sees(message)) { this.watchers.delete(watcher); watcher.done(); }
    }
  }

  send(method, params = {}, sessionId = undefined) {
    if (this.closed) return Promise.reject(new Failure("the browser closed the connection"));
    const id = ++this.last;
    const answer = new Promise((done, fail) => this.pending.set(id, { method, done, fail }));
    this.socket.send(JSON.stringify({ id, method, params, sessionId }));
    return deadline(answer, LIMIT.command, `${method}: no answer within ${LIMIT.command} ms`);
  }

  /** Resolves once an event makes `sees` return true. */
  watch(sees, reason) {
    const seen = new Promise((done, fail) => this.watchers.add({ sees, done, fail }));
    const result = deadline(seen, LIMIT.command, reason);
    result.catch(() => {}); // The caller may fail before it waits for this.
    return result;
  }
}

class Page {
  static async open(cdp, viewport = VIEW) {
    const { browserContextId } = await cdp.send("Target.createBrowserContext");
    const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank", browserContextId });
    const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
    const page = new Page();
    page.cdp = cdp;
    page.session = sessionId;
    await page.send("Page.enable");
    await page.send("Page.setLifecycleEventsEnabled", { enabled: true });
    await page.send("Runtime.enable");
    await page.send("Emulation.setDeviceMetricsOverride", { ...viewport, deviceScaleFactor: 1, mobile: false });
    return page;
  }

  send(method, params) {
    return this.cdp.send(method, params, this.session);
  }

  /** Loads a page and waits for its load event. Events of the page before it do not count. */
  async goto(url) {
    let arrived = false;
    const loaded = this.cdp.watch(({ method, params, sessionId }) => {
      if (sessionId !== this.session) return false;
      if (method === "Page.frameNavigated" && params.frame.url === url) arrived = true;
      return arrived && (method === "Page.loadEventFired" || (method === "Page.lifecycleEvent" && params.name === "load"));
    }, `Page.navigate: no load event within ${LIMIT.command} ms`);
    const { errorText } = await this.send("Page.navigate", { url });
    check(!errorText, "Page.navigate: the page did not load");
    await loaded;
  }

  /** The markup of one element, read without page JavaScript. */
  async markup(selector) {
    const { root } = await this.send("DOM.getDocument");
    const { nodeId } = await this.send("DOM.querySelector", { nodeId: root.nodeId, selector });
    check(nodeId, "DOM.querySelector: element not found");
    return (await this.send("DOM.getOuterHTML", { nodeId })).outerHTML;
  }

  async evaluate(expression) {
    const { result, exceptionDetails } = await this.send("Runtime.evaluate", { expression, returnByValue: true });
    check(!exceptionDetails, "Runtime.evaluate: the script threw an error");
    return result.value;
  }

  /** Evaluates every 2 ms until the value is not empty. */
  async until(expression) {
    const end = Date.now() + LIMIT.command;
    for (;;) {
      const value = await this.evaluate(expression);
      if (value) return value;
      check(Date.now() < end, `the page content did not appear within ${LIMIT.command} ms`);
      await sleep(2);
    }
  }

  async fill(selector, text) {
    check(await this.evaluate(`(() => { const e = document.querySelector("${selector}"); if (e) e.focus(); return !!e; })()`), "field not found");
    await this.send("Input.insertText", { text });
  }

  async click(selector) {
    const at = await this.evaluate(`(() => { const r = document.querySelector("${selector}").getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2, r.width]; })()`);
    check(Array.isArray(at) && at[2] > 0, "the button has no size");
    for (const [type, buttons] of [["mouseMoved", 0], ["mousePressed", 1], ["mouseReleased", 0]]) {
      await this.send("Input.dispatchMouseEvent", { type, x: at[0], y: at[1], button: buttons || type === "mouseReleased" ? "left" : "none", buttons, clickCount: type === "mouseMoved" ? 0 : 1 });
    }
  }
}

// PNG checking.

function crc32(data) {
  let crc = ~0;
  for (const byte of data) {
    crc ^= byte;
    for (let k = 0; k < 8; k++) crc = (crc >>> 1) ^ (crc & 1 ? 0xedb88320 : 0);
  }
  return ~crc >>> 0;
}

/** Decodes an 8-bit RGB or RGBA PNG. Returns its size and a pixel reader. */
function decodePng(data) {
  check(data.subarray(0, 8).equals(Buffer.from("89504e470d0a1a0a", "hex")), "screenshot is not a PNG");
  const parts = [];
  let head, ended = false;
  for (let at = 8; at < data.length;) {
    check(!ended && at + 12 <= data.length, "screenshot PNG is damaged");
    const size = data.readUInt32BE(at), end = at + 8 + size;
    check(end + 4 <= data.length && crc32(data.subarray(at + 4, end)) === data.readUInt32BE(end), "screenshot PNG is damaged");
    const kind = data.toString("latin1", at + 4, at + 8), body = data.subarray(at + 8, end);
    if (kind === "IHDR") head = body;
    if (kind === "IDAT") parts.push(body);
    ended = kind === "IEND";
    at = end + 4;
  }
  check(head && ended, "screenshot PNG is damaged");
  const width = head.readUInt32BE(0), height = head.readUInt32BE(4), step = { 2: 3, 6: 4 }[head[9]];
  check(head[8] === 8 && step && head[12] === 0, "screenshot PNG has an unexpected pixel format");
  const stride = width * step;
  let raw;
  try { raw = zlib.inflateSync(Buffer.concat(parts)); } catch { throw new Failure("screenshot PNG is damaged"); }
  check(raw.length === height * (stride + 1), "screenshot PNG is damaged");
  const out = Buffer.alloc(height * stride);
  for (let y = 0; y < height; y++) {
    const mode = raw[y * (stride + 1)];
    check(mode < 5, "screenshot PNG is damaged");
    for (let i = 0; i < stride; i++) {
      const at = y * stride + i;
      const a = i >= step ? out[at - step] : 0, b = y ? out[at - stride] : 0, c = i >= step && y ? out[at - stride - step] : 0;
      const p = a + b - c, pa = Math.abs(p - a), pb = Math.abs(p - b), pc = Math.abs(p - c);
      const guess = [0, a, b, (a + b) >> 1, pa <= pb && pa <= pc ? a : pb <= pc ? b : c][mode];
      out[at] = raw[y * (stride + 1) + 1 + i] + guess;
    }
  }
  return { width, height, pixel: (x, y) => [...out.subarray(y * stride + x * step, y * stride + x * step + 3)] };
}

/** The fixture is an 80 by 60 box in a random color on a solid background. */
function checkScreenshot(data, box, back) {
  const png = decodePng(data);
  check(png.width === VIEW.width && png.height === VIEW.height, "screenshot has the wrong size");
  const near = (x, y, want) => png.pixel(x, y).every((value, i) => Math.abs(value - want[i]) <= 3); // Allows color management.
  for (const [x, y, want] of [[1, 1, box], [78, 58, box], [82, 30, back], [40, 62, back], [318, 198, back]]) {
    check(near(x, y, want), "screenshot has the wrong pixels");
  }
}

// Fixtures. Every sample has its own token, so an old or cached page cannot pass.

const hex = (color) => `#${Buffer.from(color).toString("hex")}`;
const BACK = [20, 60, 200];

const PAGES = {
  static: (t) => `<h1 id="title">Hello ${t.id}</h1><ul>${"<li>row</li>".repeat(100)}</ul><p id="last">${t.secret}</p>`,
  inline: (t) => `<ul id="list"></ul><script>
    for (let i = 0; i < 20; i++) { const li = document.createElement("li"); li.textContent = i * i; document.getElementById("list").append(li); }
    const out = document.createElement("p"); out.id = "out"; out.textContent = "${t.secret}".split("").reverse().join(""); document.body.append(out);
    </script>`,
  deferred: (t) => `<script defer src="/app.js?${t.id}"></script><p>Loading</p>`,
  form: () => `<form id="form"><input id="name" name="name"><button id="go">Go</button></form><p id="result"></p><script>
    document.getElementById("form").addEventListener("submit", (event) => {
      event.preventDefault();
      document.getElementById("result").textContent = "Hello " + document.getElementById("name").value.toUpperCase();
    });</script>`,
  paint: (t) => `<style>body{margin:0;background:${hex(BACK)}}div{width:80px;height:60px;background:${hex(t.color)}}</style><div></div>`,
};

async function startSite() {
  const tokens = new Map();
  const server = http.createServer((request, response) => {
    const [route, id] = request.url.slice(1).split("?"), token = tokens.get(id);
    let type = "text/html; charset=utf-8", body;
    if (token && Object.hasOwn(PAGES, route)) {
      body = `<!DOCTYPE html><html><head><title>${route} ${id}</title></head><body>${PAGES[route](token)}</body></html>`;
    } else if (token && route === "app.js") {
      type = "text/javascript";
      body = `fetch("/data.json?${id}").then((r) => r.json()).then((data) => {
        const p = document.createElement("p"); p.className = "ready"; p.textContent = data.items.join("-"); document.body.append(p); });`;
    } else if (token && route === "data.json") {
      type = "application/json";
      body = JSON.stringify({ items: [token.secret, "loaded"] });
    }
    if (token) token.seen.push(route);
    response.writeHead(body ? 200 : 404, { "Content-Type": type, "Cache-Control": "no-store", "Content-Length": Buffer.byteLength(body || "") });
    response.end(body);
  });
  await new Promise((done) => server.listen(0, "127.0.0.1", done));
  return {
    server,
    origin: `http://127.0.0.1:${server.address().port}`,
    token() {
      const id = crypto.randomBytes(8).toString("hex");
      const token = { id, secret: crypto.randomBytes(8).toString("hex"), color: [200 + crypto.randomInt(50), crypto.randomInt(100), crypto.randomInt(100)], seen: [] };
      tokens.set(id, token);
      token.url = (route) => `http://127.0.0.1:${server.address().port}/${route}?${id}`;
      return token;
    },
  };
}

// Tasks. `run` is timed and returns what it read. `verify` is not timed.

const readStatic = {
  async run(page, token) {
    await page.goto(token.url("static"));
    return page.markup("#last");
  },
  verify: (got, token) => check(got === `<p id="last">${token.secret}</p>`, "wrong element"),
};

const TASKS = [
  { name: "cold start to first page", cold: true, ...readStatic },
  { name: "warm load + DOM read", ...readStatic },
  {
    name: "inline script DOM changes",
    async run(page, token) {
      await page.goto(token.url("inline"));
      return page.until(`(() => { const out = document.querySelector("#out"); return out && [out.textContent, ...Array.from(document.querySelectorAll("#list li"), (li) => li.textContent)]; })()`);
    },
    verify([out, ...rows], token) {
      check(out === [...token.secret].reverse().join(""), "wrong script output");
      check(rows.join() === Array.from({ length: 20 }, (_, i) => i * i).join(), "wrong list");
    },
  },
  {
    name: "network script + fetch JSON",
    async run(page, token) {
      await page.goto(token.url("deferred"));
      return page.until(`(() => { const ready = document.querySelector(".ready"); return ready && ready.textContent; })()`);
    },
    verify(got, token) {
      check(got === `${token.secret}-loaded`, "wrong fetched content");
      check(token.seen.includes("app.js") && token.seen.includes("data.json"), "the script or its data was never requested");
    },
  },
  {
    name: "form fill + click",
    async run(page, token) {
      await page.goto(token.url("form"));
      await page.fill("#name", token.secret);
      await page.click("#go");
      return page.until(`document.querySelector("#result").textContent`);
    },
    verify: (got, token) => check(got === `Hello ${token.secret.toUpperCase()}`, "wrong form result"),
  },
  {
    name: "load + PNG screenshot",
    async run(page, token) {
      await page.goto(token.url("paint"));
      return Buffer.from((await page.send("Page.captureScreenshot", { format: "png" })).data, "base64");
    },
    verify: (got, token) => checkScreenshot(got, token.color, BACK),
  },
];

// Browser processes.

const running = new Set(); // Process group ids. Never more than one.
const homes = new Set(); // Temporary folders.

function groupAlive(pid) {
  try { process.kill(-pid, 0); return true; } catch (error) { return error.code === "EPERM"; }
}

function killAll() {
  for (const pid of running) try { process.kill(-pid, "SIGKILL"); } catch { /* Already gone. */ }
}

function removeHome(home) {
  fs.rmSync(home, { recursive: true, force: true, maxRetries: 5 });
  homes.delete(home);
}

const freePort = () => new Promise((done, fail) => {
  const probe = net.createServer().once("error", fail).listen(0, "127.0.0.1", () => {
    const { port } = probe.address();
    probe.close(() => done(port));
  });
});

/** The browser's WebSocket address, or null while it is not listening yet. */
const discover = (port) => new Promise((done) => {
  http.get({ host: "127.0.0.1", port, path: "/json/version", agent: false, timeout: 1000 }, (response) => {
    let body = "";
    response.setEncoding("utf8").on("data", (part) => { body += part; }).on("error", () => done(null)).on("end", () => {
      try { done(JSON.parse(body).webSocketDebuggerUrl); } catch { done(null); }
    });
  }).on("timeout", function () { this.destroy(); }).on("error", () => done(null));
});

/** Starts a browser with an empty home folder. `s` is filled in as it goes, so `stop` works at any point. */
async function start(s, command, viewport) {
  const port = await freePort();
  check(running.size === 0, "another browser is still running");
  check(!s.stopped, "stopped");
  homes.add(s.home = fs.mkdtempSync(path.join(os.tmpdir(), "browser-bench-")));
  const [executable, ...args] = typeof command === "function" ? command(port, s.home)
    : [...command, "--port", String(port)];
  const child = childProcess.spawn(executable, args,
    { detached: true, stdio: "ignore", cwd: s.home, env: { PATH: process.env.PATH, HOME: s.home, TMPDIR: s.home } });
  child.once("error", () => { s.exited = true; });
  child.once("exit", () => { s.exited = true; });
  if (child.pid) running.add(s.pid = child.pid);
  let address;
  while (!(address = await discover(port))) {
    check(!s.exited, "the browser exited while starting");
    check(!s.stopped, "stopped");
    await sleep(2);
  }
  check(!s.stopped, "stopped");
  check(new URL(address).hostname === "127.0.0.1", "the browser gave an unexpected address");
  s.socket = new WebSocket(address);
  await new Promise((done, fail) => { s.socket.onopen = done; s.socket.onerror = () => fail(new Failure("the browser refused the WebSocket")); });
  s.page = await Page.open(new Cdp(s.socket), viewport);
  return s.page;
}

/** Kills the browser and its children, and returns only once they are gone. */
async function stop(s) {
  s.stopped = true;
  if (s.socket) s.socket.close();
  if (s.pid) {
    const end = Date.now() + LIMIT.stop;
    killAll();
    while (!s.exited || groupAlive(s.pid)) {
      if (Date.now() > end) throw new Error("a browser process could not be stopped");
      await sleep(2);
    }
    running.delete(s.pid);
    s.pid = null;
  }
  if (s.home) removeHome(s.home);
}

// Measuring.

/** Runs one sample on `s`, starting the browser when it is not running. A failure stops it. */
async function sample(task, s, command, token) {
  try {
    if (!task.cold && !s.page) await deadline(start(s, command), LIMIT.cold, `the browser did not start within ${LIMIT.cold} ms`);
    const limit = task.cold ? LIMIT.cold : LIMIT.warm;
    const began = process.hrtime.bigint();
    const work = async () => task.run(task.cold ? await start(s, command) : s.page, token);
    const got = await deadline(work(), limit, `no result within ${limit} ms`);
    const ms = Number(process.hrtime.bigint() - began) / 1e6;
    task.verify(got, token);
    check(token.seen.length > 0, "the page was never requested");
    return { ms };
  } catch (error) {
    return { reason: error instanceof Failure ? error.message : "unexpected reply" };
  }
}

/** Measures one task on one browser, which has stopped completely when this returns. */
async function block(task, engine, command, runs, newToken) {
  const samples = [], reasons = [];
  let s = {};
  try {
    for (let run = -1; run < runs && reasons.length < MAX_FAILURES; run++) { // Run -1 is the warmup. Its result is not used.
      const { ms, reason } = await sample(task, s, command, newToken());
      if (task.cold || reason !== undefined) { // The next sample must not inherit a broken page.
        await stop(s);
        s = {};
      }
      if (run < 0) continue;
      if (reason === undefined) samples.push(ms); else reasons.push(reason);
    }
  } finally {
    await stop(s);
  }
  return summarize(task.name, engine, samples, reasons, runs - samples.length - reasons.length);
}

/** One block at a time. The browser that goes first alternates between tasks. */
async function measure(tasks, engines, take) {
  const rows = [];
  for (const [index, task] of tasks.entries()) {
    const pair = new Map();
    for (const engine of index % 2 ? [...engines].reverse() : engines) pair.set(engine, await take(task, engine));
    for (const engine of engines) rows.push(pair.get(engine));
  }
  return rows;
}

function describe(binary) {
  const { stdout, status } = childProcess.spawnSync(binary, ["--version"], { encoding: "utf8", timeout: 5000 });
  check(status === 0, `cannot run ${path.basename(binary)}`);
  const digest = crypto.createHash("sha256").update(fs.readFileSync(binary)).digest("hex").slice(0, 12);
  return `${(/\d+\.\d+\.\d+\S*/.exec(stdout) || ["unknown"])[0]} (sha256 ${digest})`;
}

const NOTES = [
  "Both browsers get the same Chrome DevTools Protocol commands over a WebSocket, with a 320x200 page.",
  "One browser runs at a time. Each task starts it with an empty home folder and stops it fully before the other one starts. The browser that goes first alternates between tasks.",
  "Cold samples start a new process and end when an element of its first page has been read. Startup is polled every 2 ms. Stopping is not timed.",
  "Warm samples reuse one process and page. A browser that fails is restarted, untimed.",
  "Each task has one unmeasured warmup. Checking a result is not timed.",
  "The DOM read needs no page JavaScript. The script and form tasks do, so a browser without it fails them.",
  `Limits: ${LIMIT.command} ms per command, ${LIMIT.warm} ms per warm sample, ${LIMIT.cold} ms per cold sample.`,
  `One failure sets median_ms and p95_ms to null. samples_ms holds passing samples only. After ${MAX_FAILURES} failures the remaining runs are skipped and counted in skipped_runs.`,
  "Obscura gets --quiet, so neither browser spends time on logs. Both get --allow-private-network, which loopback pages need.",
];

function parseArgs(argv) {
  const options = { runs: 7, json: null, selfTest: false, live: false, ichor: null, obscura: ".tools/obscura/obscura" };
  for (let i = 0; i < argv.length; i++) {
    const key = { "--runs": "runs", "--json": "json", "--ichor": "ichor", "--obscura": "obscura" }[argv[i]];
    if (argv[i] === "--self-test") options.selfTest = true;
    else if (argv[i] === "--live") options.live = true;
    else if (key && argv[i + 1] !== undefined) options[key] = argv[++i];
    else throw new Failure(`unknown or incomplete option ${argv[i]}`);
  }
  options.ichor ??= options.live ? ".tools/ichor-live" : ".tools/bench";
  options.runs = Number(options.runs);
  check(Number.isInteger(options.runs) && options.runs > 0 && options.runs <= 1000, "--runs must be 1 to 1000");
  return options;
}

/** Only `--live` changes how a browser starts, and only for Ichor. Tasks, checks and limits stay the same. */
const commandsFor = (binaries, live, origin) => ({
  Obscura: [binaries.Obscura, "serve", "--allow-private-network", "--quiet"],
  Ichor: [binaries.Ichor, "serve", "--allow-private-network", ...(live ? ["--trusted-origin", origin] : [])],
});

async function main(options) {
  const binaries = { Obscura: path.resolve(options.obscura), Ichor: path.resolve(options.ichor) };
  const versions = {
    Obscura: describe(binaries.Obscura), Ichor: describe(binaries.Ichor), node: process.version,
    system: `${os.platform()} ${os.release()} ${os.arch()}`, cpu: `${os.cpus()[0].model} x${os.cpus().length}`,
  };
  const notes = [...NOTES, options.live
    ? "Ichor is the opt-in V8 build with --trusted-origin set to the fixture's exact origin, so it runs page scripts there and nowhere else."
    : "Ichor is the static build, which runs no page scripts."];
  const site = await startSite();
  const commands = commandsFor(binaries, options.live, site.origin);
  let rows;
  try {
    rows = await measure(TASKS, ENGINES, async (task, engine) => {
      const row = await block(task, engine, commands[engine], options.runs, site.token);
      const result = row.median_ms === null ? `FAILED ${row.passed}/${row.attempts}  ${row.errors.join("; ")}` : `${row.median_ms.toFixed(1)} ms  p95 ${row.p95_ms.toFixed(1)}`;
      console.log(`${row.task.padEnd(28)} ${row.engine.padEnd(8)} ${result}`);
      return row;
    });
  } finally {
    site.server.closeAllConnections();
    site.server.close();
  }
  if (options.json) fs.writeFileSync(options.json, `${JSON.stringify({ versions, notes, runs: options.runs, rows }, null, 2)}\n`);
}

/** Answers protocol commands from a table, in place of a browser. */
class FakeSocket {
  constructor(answers) { this.answers = answers; }
  send(text) {
    const { id, method, params, sessionId } = JSON.parse(text);
    const answer = this.answers[method];
    if (answer === undefined) return;
    const { events = [], ...reply } = typeof answer === "function" ? answer(params) : answer;
    setImmediate(() => {
      for (const event of events) this.onmessage({ data: JSON.stringify({ sessionId, ...event }) });
      this.onmessage({ data: JSON.stringify({ id, sessionId, ...reply }) });
    });
  }
}

async function selfTest() {
  const assert = require("node:assert/strict");
  const normal = { ...LIMIT };
  const good = summarize("t", "e", [3, 1, 2, 10], []);
  assert.deepEqual([good.median_ms, good.p95_ms, good.attempts, good.passed], [2.5, 10, 4, 4]);
  const mixed = summarize("t", "e", [1, 1, 1], ["bad", "bad"], 4);
  assert.deepEqual([mixed.median_ms, mixed.p95_ms, mixed.attempts, mixed.passed, mixed.errors, mixed.skipped_runs], [null, null, 5, 3, ["bad"], 4]);
  assert.equal(summarize("t", "e", [], []).median_ms, null);

  // Browsers never overlap, and the one that goes first alternates.
  const order = [];
  let active = 0;
  await measure([{ name: "1" }, { name: "2" }], ["A", "B"], async (task, engine) => {
    assert.equal(active++, 0);
    await sleep(1);
    active--;
    order.push(task.name + engine);
  });
  assert.equal(order.join(), "1A,1B,2B,2A");

  // Protocol errors are short and never repeat the browser's text.
  const page = (answers) => Object.assign(new Page(), { cdp: new Cdp(new FakeSocket(answers)), session: "S" });
  const failing = (error) => page({ "Runtime.evaluate": { error } }).evaluate("1");
  await assert.rejects(failing({ code: -32000, message: "JavaScript is not supported: secret" }), { message: "Runtime.evaluate: page JavaScript is not supported" });
  await assert.rejects(failing({ code: -32601, message: "secret" }), { message: "Runtime.evaluate: not supported" });
  await assert.rejects(failing({ code: -32000, message: "secret" }), { message: "Runtime.evaluate: returned an error" });
  await assert.rejects(page({ "Runtime.evaluate": { result: { result: {}, exceptionDetails: {} } } }).evaluate("1"), /threw an error/);
  const silent = page({}), lost = assert.rejects(silent.evaluate("1"), /closed the connection/);
  silent.cdp.socket.onclose();
  await lost;
  await assert.rejects(silent.evaluate("1"), /closed the connection/);

  // Only the load event of the requested page ends a navigation. A silent browser times out.
  LIMIT.command = 30;
  const load = { method: "Page.loadEventFired", params: {} };
  const moved = (url) => ({ method: "Page.frameNavigated", params: { frame: { url } } });
  const visit = (events, result = {}) => page({ "Page.navigate": { events, result } }).goto("http://x/new");
  await visit([load, moved("http://x/new"), load]);
  await visit([moved("http://x/new"), { method: "Page.lifecycleEvent", params: { name: "load" } }]);
  await assert.rejects(visit([moved("http://x/old"), load]), /no load event/);
  await assert.rejects(visit([moved("http://x/new"), { ...load, sessionId: "other" }]), /no load event/);
  await assert.rejects(visit([], { errorText: "secret" }), { message: "Page.navigate: the page did not load" });
  await assert.rejects(page({}).evaluate("1"), /no answer within 30 ms/);
  await assert.rejects(page({ "Runtime.evaluate": { result: { result: { value: null } } } }).until("x"), /did not appear/);

  // Wrong answers and hangs are failures, however fast. Good samples beside them set no time.
  LIMIT.warm = 20;
  const acts = { right: async () => 42, wrong: async () => 41, throws: async () => { throw new Error("secret"); }, hangs: () => new Promise(() => {}) };
  const task = { run: (act) => act(), verify: (got) => check(got === 42, "wrong value") };
  const take = (act, seen = ["static"]) => sample(task, { page: acts[act] }, [], { seen });
  assert.ok((await take("right")).ms >= 0);
  assert.deepEqual(await take("wrong"), { reason: "wrong value" });
  assert.deepEqual(await take("throws"), { reason: "unexpected reply" });
  assert.deepEqual(await take("hangs"), { reason: "no result within 20 ms" });
  assert.deepEqual(await take("right", []), { reason: "the page was never requested" });

  // Real processes: a program that exits, one that is missing, and one that never listens and has a child.
  LIMIT.cold = 400;
  const cold = { name: "t", cold: true, ...readStatic }, token = () => ({ seen: [] });
  const attempt = (command) => block(cold, "e", command, 5, token);
  for (const command of [[process.execPath, "-e", "0", "--"], ["/nonexistent/browser"]]) {
    assert.deepEqual((await attempt(command)).errors, ["the browser exited while starting"]);
  }
  const hung = {};
  const script = `require("child_process").spawn(process.execPath, ["-e", "setInterval(() => {}, 1000)"]); setInterval(() => {}, 1000)`;
  assert.deepEqual(await sample(cold, hung, [process.execPath, "-e", script, "--"], token()), { reason: "no result within 400 ms" });
  const { pid, home } = hung;
  assert.ok(groupAlive(pid));
  await assert.rejects(start({}, [process.execPath]), /another browser is still running/);
  await stop(hung);
  assert.ok(!groupAlive(pid) && !fs.existsSync(home) && running.size === 0);
  const stuck = await attempt([process.execPath, "-e", script, "--"]);
  assert.deepEqual([stuck.median_ms, stuck.passed, stuck.attempts, stuck.skipped_runs, running.size], [null, 0, 2, 3, 0]);
  Object.assign(LIMIT, normal);

  // Screenshots must be intact, of the right size and show the right colors.
  const chunk = (kind, body) => {
    const out = Buffer.alloc(12 + body.length);
    out.writeUInt32BE(body.length, 0);
    out.write(kind, 4, "latin1");
    body.copy(out, 8);
    out.writeUInt32BE(crc32(out.subarray(4, 8 + body.length)), 8 + body.length);
    return out;
  };
  const box = [210, 40, 50];
  const png = (width, height, color, up = false) => {
    const lines = Array.from({ length: height }, (_, y) => Buffer.concat(Array.from({ length: width }, (_, x) => Buffer.from(x < 80 && y < 60 ? color : BACK))));
    const rows = lines.map((line, y) => (up && y ? Buffer.concat([Buffer.from([2]), line.map((v, i) => v - lines[y - 1][i])]) : Buffer.concat([Buffer.from([0]), line])));
    const head = Buffer.alloc(13);
    head.writeUInt32BE(width, 0);
    head.writeUInt32BE(height, 4);
    head.set([8, 2], 8);
    return Buffer.concat([Buffer.from("89504e470d0a1a0a", "hex"), chunk("IHDR", head), chunk("IDAT", zlib.deflateSync(Buffer.concat(rows))), chunk("IEND", Buffer.alloc(0))]);
  };
  const image = png(320, 200, box);
  assert.equal(crc32(Buffer.from("123456789")), 0xcbf43926);
  checkScreenshot(image, box, BACK);
  checkScreenshot(png(320, 200, box, true), box, BACK);
  const damaged = Buffer.from(image);
  damaged[60] ^= 1;
  for (const [data, want] of [[Buffer.from("GIF89a"), /not a PNG/], [damaged, /damaged/], [image.subarray(0, -12), /damaged/], [png(200, 320, box), /wrong size/], [png(320, 200, BACK), /wrong pixels/]]) {
    assert.throws(() => checkScreenshot(data, box, BACK), want);
  }
  for (const bad of [["--runs", "0"], ["--runs", "x"], ["--runs"], ["--nope"]]) assert.throws(() => parseArgs(bad), Failure);
  assert.equal(parseArgs(["--runs", "2", "--json", "f"]).runs, 2);

  // Live mode adds one flag to Ichor and nothing to Obscura.
  const picked = (argv) => { const { live, ichor } = parseArgs(argv); return [live, ichor]; };
  assert.deepEqual(picked([]), [false, ".tools/bench"]);
  assert.deepEqual(picked(["--live"]), [true, ".tools/ichor-live"]);
  assert.deepEqual(picked(["--live", "--ichor", "x"]), [true, "x"]);
  const names = { Obscura: "o", Ichor: "i" }, fixed = commandsFor(names, false, "http://x:1"), live = commandsFor(names, true, "http://x:1");
  assert.deepEqual(live.Obscura, fixed.Obscura);
  assert.deepEqual(fixed.Ichor, ["i", "serve", "--allow-private-network"]);
  assert.deepEqual(live.Ichor, [...fixed.Ichor, "--trusted-origin", "http://x:1"]);
  console.log("browser.cjs self-test passed");
}

process.once("exit", () => {
  killAll();
  for (const home of homes) removeHome(home);
});
for (const signal of ["SIGINT", "SIGTERM", "SIGHUP"]) process.once(signal, () => process.exit(130));

module.exports = { start, stop, deadline, summarize };
if (require.main === module) (async () => {
  check(typeof WebSocket === "function", "Node 22 or newer is needed");
  const options = parseArgs(process.argv.slice(2));
  await (options.selfTest ? selfTest() : main(options));
})().then(() => process.exit(0), (error) => {
  console.error(error instanceof Failure ? `browser.cjs: ${error.message}` : error);
  process.exit(1);
});
