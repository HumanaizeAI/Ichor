"""Render the four matched suites as a standalone comparison, rejecting mixed builds."""
from html import escape
from pathlib import Path
import json

root = Path(__file__).parent / "results"


def read(name):
    return json.loads((root / (name + ".json")).read_text())


cold, form, browser, runtime = map(read, ("obstacle", "playwright", "livebrowser", "runtime"))
for engine in ("Ichor", "Obscura"):
    digest = cold["sha256"][engine]
    if (next(r for r in form["engines"] if r["engine"] == engine)["binary_sha256"] != digest
            or runtime["versions"][engine.lower() + "_sha256"] != digest[:12]
            or digest[:12] not in browser["versions"][engine]):
        raise ValueError(f"Re-run all four suites with the same {engine} executable.")


def compare(group, count, series, title):
    out = [f'<h2>{title} <small>{count} trials</small></h2>']
    for task in dict.fromkeys(r.get("task", "Playwright form") for r in series):
        sides = {r["engine"]: r for r in series if r.get("task", "Playwright form") == task}
        a, b = (sides[name] for name in ("Ichor", "Obscura"))
        if not all(r.get("median_ms") and r["passed"] == count for r in (a, b)):
            out.append(f'<p>{escape(task)} · incomplete</p>')
            continue
        x, y = a["median_ms"], b["median_ms"]
        delta = x-y
        outcome = "ahead" if delta < 0 else "behind"
        group.append(delta)
        width = 47 * abs(delta)/max(x,y)
        out.append(f'<div class="row {outcome}"><span>{escape(task)}</span><b>{x:.2f}</b><b>{y:.2f}</b>'
                   f'<div class="axis"><i style="width:{width:.2f}%"></i></div><strong>{delta:+.2f}</strong></div>')
    return "".join(out)


gaps = []
body = "".join([compare(gaps, 31, browser["rows"], "Browser commands over CDP"),
                compare(gaps, form["runs"], form["engines"], "Playwright automation"),
                compare(gaps, cold["runs"], cold["rows"], "Cold page loads and HTML output"),
                compare(gaps, 31, runtime["rows"], "JavaScript from a fresh process")])
print("""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Ichor and Obscura | Matched browser tasks</title>
<style>
*{box-sizing:border-box}body{margin:0;color:#182a33;font:14px system-ui;background:#fafaf6}
main{max-width:920px;margin:auto;padding:22px 24px}h1{font-size:24px;letter-spacing:-.7px;margin:6px 0}
p{margin:5px 0 12px;color:#4f6266;line-height:1.5;font-size:12px}h2{font-size:13px;margin:13px 0 3px}
small{color:#59696c;font-size:11px;font-weight:500;padding-left:8px}.row{display:grid;align-items:center;
grid-template-columns:2.6fr .76fr .85fr 1.7fr .83fr;gap:6px;padding:4px 0;border-bottom:1px solid #dee4e1;font-size:12px}
b,strong{font-variant-numeric:tabular-nums;text-align:right}b{font-weight:500}
.axis{position:relative;height:12px;background:linear-gradient(90deg,transparent 49.6%,#9eaaaa 49.6% 50.4%,transparent 50.4%)}
i{position:absolute;top:2px;height:8px;background:currentColor;border-radius:2px}
.ahead i{right:50%}.behind i{left:50%}.ahead i,.ahead strong{color:#007360}.behind i,.behind strong{color:#af461e}
.head{font-size:11px;border-bottom:1px solid #9eaaaa;color:#516367}.head div{text-align:center}
.tag{font-size:10px;font-weight:700;letter-spacing:1.6px;color:#526866}
@media(max-width:530px){.row{grid-template-columns:1.9fr 1fr 1fr 1fr;font-size:11px}.row div{display:none}main{padding:12px}}
</style><main><div class="tag">ICHOR &nbsp; / &nbsp; OBSCURA 0.3.0</div>""")
print(f'<h1>Ichor led on {sum(d<0 for d in gaps)} of {len(gaps)} completed tasks</h1>')
print("""<p>Median milliseconds on an Apple M2 Max. Negative gaps favor Ichor. Bars show the difference
as a share of the slower time. Each browser ran separately.</p>
<div class="row head"><span>Workload</span><b>Ichor</b><b>Obscura</b><div>Faster ← → Slower</div><b>Gap, ms</b></div>""")
print(body)
print(f'<p>Trusted V8 build {cold["sha256"]["Ichor"][:12]}. A small lead can fall within run-to-run noise. '
      'Counts give every task equal weight. They do not measure overall browser speed.</p></main></html>')
