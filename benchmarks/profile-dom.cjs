#!/usr/bin/env node
// Diagnostic only. Group operations to avoid calling the clock inside the hot loop.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const {createHash} = require("node:crypto");
const {fixtures, pin, sample, validate} = require("./obstacle.cjs");
const {values} = require("node:util").parseArgs({options:{
  "self-test":{type:"boolean"}, runs:{type:"string",default:"21"}, json:{type:"string"}}});
const names = ["create", "text", "attribute", "append_cell", "append_row", "query", "innerHTML"];
const probe = String.raw`
(() => {
  const parent = document.getElementById("tb");
  const rows = [], cells = [], marks = [];
  function stamp() { marks.push(Date.now()); }
  stamp();
  for (let i=0;i<5000;i++) {
    rows.push(document.createElement("tr"));
    cells.push(document.createElement("td"));
  }
  stamp();
  for (let i=0;i<5000;i++) cells[i].textContent = "row " + i;
  stamp();
  for (let i=0;i<5000;i++) cells[i].setAttribute("data-i",String(i));
  stamp();
  for (let i=0;i<5000;i++) rows[i].appendChild(cells[i]);
  stamp();
  for (let i=0;i<5000;i++) parent.appendChild(rows[i]);
  stamp();
  const count = document.querySelectorAll("#t tr").length;
  stamp();
  const output = parent.innerHTML;
  stamp();
  if (count === 5000 && output.includes('data-i="4999">row 4999</td>'))
    parent.setAttribute("data-stamps", marks.join(","));
})();`;
function read(html) {
  const match = /<tbody\b[^>]* data-stamps="([0-9,]+)"/.exec(html);
  if (!match) return null;
  const times = match[1].split(",").map(Number);
  if (times.length !== names.length+1 || !times.every((x,i) => Number.isSafeInteger(x) && (!i || x>=times[i-1]))) return null;
  return names.map((_,i) => times[i+1]-times[i]);
}

async function main() {
  if (values["self-test"]) {
    assert.deepEqual(read('<tbody data-stamps="1,2,3,3,4,5,9,12">'), [1,1,0,1,1,4,3]);
    assert.equal(read('<tbody data-stamps="1,2,3,3,4,5,9,8">'),null);
    assert.equal(read('<tbody data-stamps="1,2,3">'),null);
    assert.equal(read(probe),null);
    return;
  }
  const runs = Number(values.runs);
  assert(Number.isSafeInteger(runs) && runs > 0 && values.json);
  const {server,pages,files} = fixtures();
  const page = pages.find(p=>p.name==="dom-build");
  const uri = "/" + page.file;
  files.set(uri,Buffer.from(files.get(uri).toString().replace(/<script>[\s\S]*?<\/script>/,
    () => "<script>" + probe + "</script>")));
  const bins = {Ichor:".tools/ichor-live",Obscura:".tools/obscura/obscura",
    Lightpanda:process.env.LIGHTPANDA || os.homedir()+"/.cache/lightpanda-node/lightpanda"};
  const rows = Object.keys(bins).map(engine=>({engine, observations:[]}));
  const sha256 = Object.fromEntries(rows.map(({engine}) =>
    [engine,createHash("sha256").update(fs.readFileSync(bins[engine])).digest("hex")]));
  await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));
  try {
    for(let r=0;r<=runs;r++) for(let i=0;i<rows.length;i++) {
      const row=rows[(i+r)%rows.length];
      let times;
      const value=await sample(row.engine,bins[row.engine],"http://127.0.0.1:"+server.address().port,page,null,
        (task,html)=>{times=read(html); return !!times && validate(task,html);});
      if(r===0) row.warmup=Number.isFinite(value)?"passed":value;
      else row.observations.push(Number.isFinite(value)?times:value);
    }
  } finally { server.close(); }
  for (const row of rows) {
    if (row.warmup==="passed" && row.observations.every(Array.isArray)) {
      row.mean_ms=names.map((_,i)=>+(row.observations.reduce((n,a)=>n+a[i],0)/runs).toFixed(3));
    } else process.exitCode=1;
    console.log(row.engine,row.mean_ms || row.warmup);
  }
  fs.writeFileSync(values.json, JSON.stringify({pin,runs,sha256,names,
    method:"Grouped operations on 5000 rows. Mean wall time from page Date.now(), 1 ms resolution. Extra innerHTML read measures serialization separately from the final CLI dump. No cross-clock subtraction.",rows},null,2)+"\n");
}
main().catch(error=>{console.error(error);process.exitCode=1;});
