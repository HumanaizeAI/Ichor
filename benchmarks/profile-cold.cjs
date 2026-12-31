#!/usr/bin/env node
// One process at a time. All timestamps use the parent process monotonic clock.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const {createHash} = require("node:crypto");
const {parseArgs} = require("node:util");
const {fixtures, sample, pin} = require("./obstacle.cjs");

const bins = {
  Ichor: process.env.ICHOR || ".tools/ichor-live",
  Obscura: ".tools/obscura/obscura",
  Lightpanda: process.env.LIGHTPANDA || os.homedir() + "/.cache/lightpanda-node/lightpanda"
};
const phaseNames = ["launch_to_request", "requests", "last_response_to_output", "stdout", "exit"];
function split(trace) {
  const events = [trace.start, trace.request, trace.response, trace.first, trace.last, trace.end];
  if (!events.every((n, i) => Number.isFinite(n) && (!i || events[i-1] <= n))) return null;
  return phaseNames.map((_, i) => +(events[i+1] - events[i]).toFixed(4));
}
function median(xs) {
  const a = xs.toSorted((a,b)=>a-b);
  return (a[Math.floor((a.length-1)/2)]+a[Math.floor(a.length/2)])/2;
}
async function main() {
  const {values} = parseArgs({options:{"self-test":{type:"boolean"}, runs:{type:"string",default:"15"},
    json:{type:"string"}}});
  if (values["self-test"]) {
    const example = {start:2,request:3,response:7,first:9,last:9,end:10};
    assert.deepEqual(split(example), [1,4,2,0,1]);
    assert.equal(split({...example,first:6}),null);
    assert.equal(split({...example,request:undefined}),null);
    assert.equal(median([3,9,4,1]),3.5);
    return;
  }
  const runs = Number(values.runs);
  assert(Number.isSafeInteger(runs) && runs > 0 && values.json);
  const engines = Object.keys(bins);
  const sha256 = Object.fromEntries(engines.map(key =>
    [key, createHash("sha256").update(fs.readFileSync(bins[key])).digest("hex")]));
  const {server,pages} = fixtures();
  let trace;
  server.prependListener("request", (req,res) => {
    const t = trace;
    t.request ??= performance.now();
    t.count++;
    res.on("finish", () => { t.response = performance.now(); });
  });
  const rows = [];
  await new Promise(resolve => server.listen(0,"127.0.0.1",resolve));
  const base = "http://127.0.0.1:" + server.address().port;
  try {
    for (const page of pages) {
      const group = engines.map(engine => ({task:page.name,engine,observations:[]}));
      for (let r=0; r<=runs; r++) for (let i=0; i<group.length; i++) {
        const row = group[(i+r)%group.length];
        trace = {count:0};
        const ms = await sample(row.engine,bins[row.engine],base,page,null,undefined,trace);
        const phases = split(trace);
        const error = !Number.isFinite(ms) ? ms : !phases ? "missing or overlapping events" : null;
        if (r === 0) row.warmup = error || "passed";
        else row.observations.push(error ? {error} : {ms,requests:trace.count,phases});
      }
      for (const row of group) {
        if (row.warmup === "passed" && row.observations.every(o => !o.error)) {
          row.median_ms = median(row.observations.map(o=>o.ms));
          row.phase_medians_ms = phaseNames.map((_,i)=>median(row.observations.map(o=>o.phases[i])));
        } else process.exitCode = 1;
        rows.push(row);
        console.log(row.task, row.engine, row.median_ms, row.phase_medians_ms?.map(n=>n.toFixed(2)).join(" "));
      }
    }
  } finally { server.close(); }
  fs.writeFileSync(values.json, JSON.stringify({pin, sha256, runs, phaseNames,
    notes:["Each observation is a fresh process. One warmup per row. Rotating order.",
      "The request interval includes any engine work between document and subresource requests.",
      "First stdout follows rendering, serialization and buffering. A single chunk spans zero measured milliseconds.",
      "Independent phase medians do not sum to the median total."],rows},null,2)+"\n");
}
main().catch(e=>{ console.error(e); process.exitCode=1; });
