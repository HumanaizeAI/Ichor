#!/usr/bin/env node
// Run from the repo root. Read the fixtures directly from the pinned Git tree.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const http = require("node:http");
const {execFileSync, spawn} = require("node:child_process");
const {createHash} = require("node:crypto");
const {parseArgs} = require("node:util");
const pin = "2d7bc304fbb7ebefc44f770938192e3cede87dbd";
const tasks = ["static", "dom-build", "react", "preact", "vue", "async-render"];
const items = ["alpha", "beta", "gamma", "delta", "epsilon"];

function validate(task, source) {
  // These six controlled fixtures only use plain text inside the target nodes.
  const html = source.replace(/<!--[\s\S]*?-->|<script\b[^>]*>[\s\S]*?<\/script\s*>/gi, "");
  if (task === "static") return /<title>Static Page<\/title>/.test(html)
    && (html.match(/<p>Paragraph [^<]+<\/p>/g) || []).length === 5;
  if (task === "dom-build") {
    const cells = [...html.matchAll(/<td\b[^>]*\bdata-i="(\d+)"[^>]*>row (\d+)<\/td>/g)];
    return cells.length === 5000 && cells.every((m, i) => m[1] === String(i) && m[2] === String(i));
  }
  const rows = [...html.matchAll(/<li\b[^>]*>([^<]*)<\/li>/g)];
  const asyncList = task === "async-render";
  return rows.length === (asyncList ? items.length : 100)
    && rows.every((m, i) => m[1] === (asyncList ? items[i] : "Item " + i));
}

function fixtures(all = false) {
  const read = file => execFileSync("git", ["-C", ".tools/ob-bench", "show",
    pin + ":obstacle-course/" + file], {maxBuffer: 4000000});
  const manifest = JSON.parse(read("manifest.json"));
  const pages = all ? manifest.stages : tasks.map(t => manifest.stages.find(s => s.name === t));
  const files = new Map();
  for (const file of [...pages.map(p => p.file), "data/items.json", "vendor/react.min.js",
    "vendor/react-dom.min.js", "vendor/preact.umd.js", "vendor/vue.global.js",
    ...(all ? ["data/articles.json", "modules/lazy.js", "modules/util.js"] : [])]) {
    files.set("/" + file, read(file));
  }
  const server = http.createServer((req, res) => {
    const data = files.get(req.url);
    const type = req.url.endsWith(".js") ? "text/javascript" :
      req.url.endsWith(".json") ? "application/json" : "text/html";
    res.writeHead(data ? 200 : 404, {"content-type": type, "cache-control": "no-store"});
    res.end(data);
  });
  return {server, pages, files};
}

async function sample(engine, exe, base, page, chromium, check = validate, trace) {
  const url = base + "/" + page.file;
  const dir = fs.mkdtempSync(os.tmpdir() + "/obstacle-");
  const env = {...process.env, HOME: dir, TMPDIR: dir, XDG_CONFIG_HOME: dir,
    XDG_CACHE_HOME: dir, LIGHTPANDA_DISABLE_TELEMETRY: "true"};
  let start, elapsed, html = "";
  try {
    if (engine === "Playwright") {
      start = performance.now();
      const browser = await chromium.launch({headless:true, env, timeout:20000});
      try {
        const tab = await browser.newPage();
        await tab.goto(url, {timeout:20000});
        if (page.name === "async-render")
          await tab.waitForFunction(() => document.querySelectorAll("li").length === 5,
            null, {timeout:3000, polling: 5});
        html = await tab.content();
      } finally {
        await browser.close();
      }
    } else {
      const args = engine === "Chrome" ? ["--headless", "--no-first-run", "--disable-background-networking",
        "--disable-default-apps", "--use-mock-keychain", "--no-default-browser-check",
        "--disable-sync", "--user-data-dir=" + dir + "/profile", "--dump-dom",
        "--virtual-time-budget=3000", url] : ["fetch",
        ...(engine === "Lightpanda" ? [] : ["--allow-private-network", "--quiet"]),
        ...(engine === "Ichor" ? ["--trusted-origin", base] : []), "--dump", "html", url];
      start = performance.now();
      if (trace) trace.start = start;
      await new Promise((resolve, reject) => {
        const child = spawn(exe, args, {env, detached:true, stdio:["ignore", "pipe", "ignore"]});
        const timer = setTimeout(() => {
          try { process.kill(-child.pid, "SIGKILL"); } catch {}
        }, 20000);
        child.stdout.setEncoding("utf8").on("data", data => {
          if (trace) {
            trace.last = performance.now();
            trace.first ??= trace.last;
          }
          html += data;
        });
        child.on("error", reject);
        child.on("close", (code, signal) => {
          clearTimeout(timer);
          if (code === 0) resolve();
          else reject(new Error("exit " + (signal || code)));
        });
      });
    }
    elapsed = performance.now() - start;
    if (trace) trace.end = start + elapsed;
    return check(page.name, html) ? +elapsed.toFixed(3) : "DOM mismatch";
  } catch (e) {
    return /^exit /.test(e.message) ? e.message : e.name;
  } finally {
    fs.rmSync(dir, {recursive:true, force:true, maxRetries:3});
  }
}

function summarize(row) {
  const times = row.samples.filter(Number.isFinite).sort((a, b) => a - b);
  row.passed = times.length;
  if (row.warmup === "passed" && times.length === row.samples.length) {
    row.median_ms = (times[Math.floor((times.length-1)/2)] + times[Math.floor(times.length/2)]) / 2;
    row.p95_ms = times[Math.ceil(times.length * .95) - 1];
  }
  return row;
}

async function main() {
  const {values} = parseArgs({options:{"self-test":{type:"boolean"}, runs:{type:"string",default:"5"},
    json:{type:"string"}, engines:{type:"string"}}});
  if (values["self-test"]) {
    const li = Array.from({length:100}, (_,i) => "<li>Item " + i + "</li>").join("");
    assert(validate("react", li));
    for (const bad of ["<script>" + li + "</script>", "<!--" + li + "-->", li.slice(1), li.replace("42","43")])
      assert(!validate("react", bad));
    assert(!validate("dom-build", '<td data-i="0">row 0</td>'));
    assert(validate("async-render", items.map(x=>"<li>"+x+"</li>").join("")));
    assert.equal(summarize({warmup:"passed", samples:[9, 1, 3, 5]}).median_ms, 4);
    assert.equal(summarize({warmup:"passed", samples:[1, "DOM mismatch"]}).median_ms, undefined);
    assert.equal(summarize({warmup:"DOM mismatch", samples:[1]}).median_ms, undefined);
    return;
  }
  const runs = Number(values.runs);
  assert(Number.isSafeInteger(runs) && runs > 0 && values.json);
  const pw = "../.tools/pw/node_modules/playwright-core";
  const {chromium} = require(pw);
  const binaries = {Ichor:".tools/ichor-live", Obscura:".tools/obscura/obscura",
    Lightpanda:process.env.LIGHTPANDA || os.homedir() + "/.cache/lightpanda-node/lightpanda",
    Chrome:process.env.CHROME || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    Playwright:null};
  const engines = values.engines?.split(",") || Object.keys(binaries);
  const hashes = {};
  for (const engine of engines) {
    assert(Object.hasOwn(binaries, engine));
    if (engine !== "Playwright") hashes[engine] = createHash("sha256").update(fs.readFileSync(binaries[engine])).digest("hex");
  }
  const {server, pages} = fixtures();
  const rows = [];
  const report = {pin, runs, node:process.version, cpu:os.cpus()[0].model, platform:os.platform(),
    playwright:require(pw + "/package.json").version, sha256:hashes, rows,
    method:"Fresh process through shutdown, one warmup, rotated order. Chrome 3s virtual budget. Playwright Chromium waits for async list. CLI defaults without added sleep. Only complete DOM outputs count."};
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  const base = "http://127.0.0.1:" + server.address().port;
  try {
    for (const page of pages) {
      const group = engines.map(engine => ({task:page.name,engine,samples:[]}));
      for (let r = 0; r <= runs; r++) {
        for (let i = 0; i < group.length; i++) {
          const row = group[(r + i) % group.length];
          const value = await sample(row.engine, binaries[row.engine], base, page, chromium);
          if (r === 0) row.warmup = Number.isFinite(value) ? "passed" : value;
          else row.samples.push(value);
        }
      }
      rows.push(...group.map(summarize));
      console.log(page.name, group.map(x => x.engine + "=" + (x.median_ms ?? x.samples.find(s=>typeof s==="string") ?? x.warmup)).join(" "));
    }
    fs.writeFileSync(values.json, JSON.stringify(report, null, 2) + "\n");
  } finally { server.close(); }
}
module.exports = {fixtures, validate, sample, pin, tasks};
if (require.main === module) main().catch(err => {console.error(err); process.exitCode=1;});
