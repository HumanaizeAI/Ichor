"""Render completed peer comparisons. Reject incomplete or mixed builds."""
from html import escape
import json
from pathlib import Path
import sys

root = Path(sys.argv[1]) if len(sys.argv)>1 else Path(__file__).parent / "results"


def read(name):
    return json.loads((root / (name + ".json")).read_text())


cold, form = map(read, ("obstacle", "playwright"))
for row in form["engines"]:
    if row["engine"] in cold["sha256"] and row["binary_sha256"] != cold["sha256"][row["engine"]]:
        raise ValueError("Expected the same builds for both runs")


def cells(values, engines, field, n):
    by_name = {v["engine"]: v for v in values}
    if len(by_name) != len(values) or set(by_name) != set(engines):
        raise ValueError("Duplicate or missing engine")
    if any(v["passed"] != n or v["warmup"] != "passed" or not v[field] for v in values):
        raise ValueError("Incomplete comparison")
    best = min(v[field] for v in values)
    return "".join(f'<td class="{"best" if by_name[k][field] == best else ""}">{by_name[k][field]:.2f}</td>' for k in engines)


print("""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width"><title>Ichor | Browser standings</title>
<style>
body{margin:0;background:#fafaf6;color:#182a33;font:13px system-ui}main{max-width:920px;margin:auto;padding:20px}
h1{font-size:23px;letter-spacing:-.7px;margin:5px 0}h2{font-size:15px;margin:20px 0 6px}
p{font-size:12px;color:#50626a;line-height:1.45;margin:6px 0}small{font-weight:700;letter-spacing:1.5px;color:#476766}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums;text-align:right;font-size:12px}
td,th{border-bottom:1px solid #d7dfdd;padding:6px}th{font-weight:500;color:#54646a}th:first-child,td:first-child{text-align:left}
.best{font-weight:700;color:#006655;background:#dfefe9}section{overflow-x:auto}
</style><main><small>ICHOR &nbsp; / &nbsp; APPLE M2 MAX</small><h1>Which browser finished first?</h1>
<p>Milliseconds per task. Green marks the fastest time in each comparison. Each browser ran separately.</p>
<h2>Playwright · warm form interaction</h2><section><table><tr><th>Time</th><th>Ichor</th><th>Obscura</th><th>Chromium pipe</th><th>Chromium CDP</th></tr>""")
for field, label in (("median_ms","Median"),("p95_ms","95th percentile")):
    print(f'<tr><td>{label}</td>'+cells(form["engines"], ["Ichor","Obscura","Chromium","Chromium CDP"], field, form["runs"])+'</tr>')
print(f"""</table></section><p>{form['runs']} runs per engine. Navigate, focus, type, click and read the result.
The same Chromium binary ran over a pipe and a WebSocket. Ichor and Obscura used WebSockets.</p>
<h2>Obscura obstacle course · cold median</h2><section><table><tr><th>Page</th><th>Ichor</th><th>Obscura</th>
<th>Lightpanda</th><th>Chrome</th><th>Playwright¹</th></tr>""")
for task in dict.fromkeys(v["task"] for v in cold["rows"]):
    rows = [v for v in cold["rows"] if v["task"] == task]
    print(f'<tr><td>{escape(task)}</td>'+cells(rows, ["Ichor","Obscura","Lightpanda","Chrome","Playwright"], "median_ms", cold["runs"])+'</tr>')
print(f"""</table></section><p>{cold['runs']} runs per engine per page, from launch through shutdown. All outputs checked.
¹ Playwright launches Chromium for each page and waits for the async list. Chrome uses a 3 s virtual budget.
Different wait policies affect these cold times.</p><p>Trusted V8 build {cold['sha256']['Ichor'][:12]} · local fixtures</p></main></html>""")
