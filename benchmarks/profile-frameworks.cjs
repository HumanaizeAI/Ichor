#!/usr/bin/env node
// Run from the repo root. Only "original" is the upstream workload.
"use strict";
const assert = require("node:assert/strict");
const {createHash} = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const {parseArgs} = require("node:util");
const {fixtures, validate, sample, pin} = require("./obstacle.cjs");

const external = /<script src="([^"]+)"><\/script>/g;
const inline = /<script>([\s\S]*?)<\/script>/g;
const ready = {
  react: 'typeof React.createElement === "function" && typeof ReactDOM.render === "function"',
  preact: 'typeof preact.h === "function" && typeof preact.render === "function"',
  vue: 'typeof Vue.createApp === "function"',
};
const mark = 'document.body.setAttribute("data-control", "done");';
const resolvePath = (file, ref) => new URL(ref, "http://localhost/" + file).pathname;

function variants(page, files) {
  const {file, name} = page;
  const source = files.get("/" + file).toString();
  const controls = [];
  function add(stage, html) {
    const path = stage === "original" ? file : file.replace(/\.html$/, "." + stage + ".html");
    if (stage !== "original") {
      assert(!files.has("/" + path));
      files.set("/" + path, Buffer.from(html));
    }
    const resources = ["/" + path];
    for (const m of html.matchAll(external)) resources.push(resolvePath(path, m[1]));
    for (const m of html.matchAll(/\bfetch\(['"]([^'"]+)['"]\)/g)) resources.push(resolvePath(path, m[1]));
    assert(resources.every(key => files.has(key)));
    controls.push({stage, page:{...page, file:path}, resources});
  }

  // Keep one inline script in each control so startup still enters the JS runtime.
  assert.equal([...source.matchAll(inline)].length, 1);
  const shell = source.replace(inline, () => "<script>" + mark + "</script>");
  add("baseline", shell.replace(external, ""));
  const count = [...source.matchAll(external)].length;
  if (count) {
    assert(ready[name]);
    let n = 0;
    const tiny = shell.replace(external, () => {
      const key = "/vendor/probe-" + name + "-" + ++n + ".js";
      files.set(key, Buffer.from("window.loaded = (window.loaded || 0) + 1;"));
      return '<script src="' + key + '"></script>';
    });
    add("tiny", tiny.replace(mark, "if (window.loaded === " + count + ") " + mark));
    add("vendor", shell.replace(mark, "if (" + ready[name] + ") " + mark));
  } else if (name === "async-render") {
    const ref = source.match(/fetch\('([^']+)'\)/)[1];
    const items = JSON.parse(files.get(resolvePath(file, ref))).items;
    add("data", shell.replace(mark, () => `fetch('${ref}').then(r => r.json()).then(data => {
      if (JSON.stringify(data.items) === '${JSON.stringify(items)}') ${mark}
    });`));
  }
  add("original", source);
  return controls;
}

function checkDOM(task, html, stage, result) {
  const body = html.replace(/<!--[\s\S]*?-->|<script\b[^>]*>[\s\S]*?<\/script\s*>/gi, "");
  const tag = task === "static" ? "p" : task === "dom-build" ? "td" : "li";
  result.nodes = (body.match(new RegExp("<" + tag + "\\b", "gi")) || []).length;
  if (stage === "original") return validate(task, html);
  return /<body\b[^>]*\sdata-control="done"/i.test(body)
    && (task === "static" ? validate(task, html) : result.nodes === 0);
}

async function run(engine, exe, base, variant, server, files) {
  const {page, stage, resources} = variant;
  const result = {requests:0, scripts:0, script_bytes:0, data:0};
  const missing = new Set(resources);
  function record(req) {
    result.requests++;
    missing.delete(req.url);
    if (req.url.endsWith(".js")) {
      result.scripts++;
      result.script_bytes += files.get(req.url)?.length || 0;
    }
    if (req.url.endsWith(".json")) result.data++;
  }
  server.on("request", record);
  try {
    const value = await sample(engine, exe, base, page, undefined,
      (task, html) => checkDOM(task, html, stage, result));
    if (!Number.isFinite(value)) result.error = value;
    else if (missing.size || result.requests !== resources.length) result.error = "request mismatch";
    else result.ms = value;
    return result;
  } finally {
    server.off("request", record);
  }
}

function stats(values) {
  const sorted = values.sort((a,b) => a-b);
  const mid = Math.floor(values.length / 2);
  const median = (sorted[mid] + sorted[Math.floor((values.length-1)/2)]) / 2;
  return {median:+median.toFixed(4), min:+sorted[0].toFixed(3), max:+sorted.at(-1).toFixed(3)};
}

function summarize(row, previous) {
  row.passed = row.samples.filter(s => Number.isFinite(s.ms)).length;
  if (!Number.isFinite(row.warmup.ms) || row.passed !== row.samples.length) return;
  row.total_ms = stats(row.samples.map(s => s.ms));
  if (previous?.total_ms) {
    row.minus = previous.stage;
    row.estimate_ms = stats(row.samples.map((s, i) => s.ms - previous.samples[i].ms));
  }
}

async function main() {
  const {values} = parseArgs({options:{"self-test":{type:"boolean"}, runs:{type:"string",default:"7"},
    json:{type:"string"}}});
  if (values["self-test"]) {
    // No Git checkout, browser or network is needed in the offline lint job.
    const files = new Map([["/data/items.json", Buffer.from('{"items":["a"]}')],
      ["/vendor/lib.js", Buffer.from("")]]);
    const pages = ["react", "preact", "vue", "async-render", "static", "dom-build"].map(name => {
      const file = "fixtures/" + name + ".html";
      const scripts = '<script src="../vendor/lib.js"></script>'.repeat(name === "react" ? 2 : ready[name] ? 1 : 0);
      const body = name === "async-render" ? "fetch('../data/items.json')" : "";
      const content = name === "static" ? "<title>Static Page</title>" + "<p>Paragraph test.</p>".repeat(5) : "";
      files.set("/" + file, Buffer.from(scripts + "<body>" + content + "<script>" + body + "</script></body>"));
      return {name, file};
    });
    return selfTest(pages, files);
  }
  const {server, pages, files} = fixtures();
  const runs = Number(values.runs);
  assert(Number.isSafeInteger(runs) && runs > 0 && values.json, "Pass --json FILE [--runs N]");
  const binaries = {Ichor:process.env.ICHOR || ".tools/ichor-live", Obscura:".tools/obscura/obscura"};
  if (process.env.LIGHTPANDA) binaries.Lightpanda = process.env.LIGHTPANDA;
  const engines = Object.keys(binaries);
  const sha256 = {};
  for (const engine of engines)
    sha256[engine] = createHash("sha256").update(fs.readFileSync(binaries[engine])).digest("hex");
  const rows = [];
  const report = {pin, runs, sha256, node:process.version, cpu:os.cpus()[0].model, platform:os.platform(),
    method:"Fresh CLI through exit. One warmup per cell. Rotated rounds, sequential. Only original uses unchanged upstream HTML. Estimates are paired same-round differences, including noise and control overhead. Phase medians need not sum. Any failed cell suppresses estimates involving it.",
    phases:{
      baseline:"Page shell and inline marker, including startup, HTML fetch, parse, JS startup, dump and exit.",
      tiny:"Additional tiny external requests and execution with the original script count.",
      vendor:"Additional vendor bytes, compile and top-level execution over tiny. Lazy compilation may remain in render.",
      data:"JSON fetch, decode and verification over baseline.",
      original:"Actual application, queries and serialized DOM over the preceding control, including output and shutdown differences."
    }, rows};
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  const base = "http://127.0.0.1:" + server.address().port;
  try {
    for (const page of pages) {
      const stages = variants(page, files);
      const groups = engines.map(engine => stages.map(({stage}) => ({task:page.name, engine, stage, samples:[]})));
      for (let r = 0; r <= runs; r++) {
        for (let i = 0; i < stages.length; i++) {
          const index = (r + i) % stages.length;
          for (let j = 0; j < engines.length; j++) {
            const row = groups[(r + index + j) % engines.length][index];
            const result = await run(row.engine, binaries[row.engine], base, stages[index], server, files);
            if (r === 0) row.warmup = result;
            else row.samples.push(result);
          }
        }
      }
      for (const group of groups) {
        group.forEach((row, i) => summarize(row, group[i-1]));
        rows.push(...group);
        console.log(page.name, group[0].engine, "median ms (change vs previous control)",
          group.map(row => row.stage + "=" + (row.total_ms?.median ?? "incomplete")
            + (row.estimate_ms ? " (" + row.estimate_ms.median + ")" : "")).join(" "));
      }
    }
    fs.writeFileSync(values.json, JSON.stringify(report, null, 2) + "\n");
    const failed = rows.filter(row => !row.total_ms);
    console.log(rows.length, "cells,", failed.length, "incomplete");
    if (failed.length) process.exitCode = 1;
  } finally { server.close(); }
}

async function selfTest(pages, files) {
  const vm = require("node:vm");
  const originals = new Map([...files].map(([key, value]) => [key, Buffer.from(value)]));
  for (const page of pages) {
    const stages = variants(page, files);
    const original = stages.pop();
    assert.equal(original.page.file, page.file);
    assert.equal(original.stage, "original");
    if (ready[page.name]) {
      const [, tiny, vendor] = stages;
      assert.deepEqual(vendor.resources.slice(1), original.resources.slice(1));
      assert.equal(tiny.resources.length, page.name === "react" ? 3 : 2);
      assert.equal(vendor.resources.length, tiny.resources.length);
    }
    for (const {stage, resources} of stages) {
      const html = files.get(resources[0]).toString();
      assert(!checkDOM(page.name, html, stage, {}));
      let completed = false;
      const context = vm.createContext({
        document:{body:{setAttribute(k, v) { completed = k === "data-control" && v === "done"; }}},
        fetch:async ref => ({json:() => JSON.parse(files.get(resolvePath(page.file, ref)))}),
        React:{createElement(){}}, ReactDOM:{render(){}}, preact:{h(){},render(){}}, Vue:{createApp(){}}
      });
      context.window = context;
      const script = [...html.matchAll(inline)][0][1];
      if (stage === "tiny") {
        for (const key of resources.slice(1)) {
          vm.runInContext(script, context);
          assert(!completed);
          vm.runInContext(files.get(key).toString(), context);
        }
      }
      await vm.runInContext(script, context);
      assert(completed);
      assert(checkDOM(page.name, html.replace("<body>", '<body data-control="done">'), stage, {}));
    }
  }
  for (const [key, bytes] of originals) assert(files.get(key).equals(bytes));
  const list = Array.from({length:100}, (_, i) => "<li>Item " + i + "</li>").join("");
  const result = {};
  assert(checkDOM("react", list, "original", result));
  assert.equal(result.nodes, 100);
  assert(!checkDOM("react", list.replace("Item 1", "bad"), "original", {}));
  const a = {stage:"baseline", warmup:{ms:1}, samples:[{ms:5},{ms:2},{ms:10}]};
  summarize(a);
  const b = {warmup:{ms:2}, samples:[{ms:3},{ms:4},{ms:20}]};
  summarize(b, a);
  assert.deepEqual(b.estimate_ms, {median:2, min:-2, max:10});
  for (const bad of [{warmup:{error:"exit 1"}}, {samples:[{ms:1},{error:"DOM mismatch"}]}]) {
    const row = {warmup:a.warmup, samples:a.samples, ...bad};
    summarize(row, a);
    assert(!row.total_ms && !row.estimate_ms);
  }
  console.log("Offline framework controls passed");
}

main().catch(err => { console.error(err); process.exitCode = 1; });
