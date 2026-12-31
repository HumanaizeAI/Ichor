"""Summarize verified MCP jobs. Every measurement must use the same binaries."""
import json
import math
from pathlib import Path
from statistics import median

root = Path(__file__).parent / "results/catalog"
versions = json.loads((root / "bulk-5000.json").read_text())["versions"]


def compare(name, n, batch, lookup, task):
    data = json.loads((root / f"{name}.json").read_text())
    if (data["versions"], data["records"], data.get("batch", 0), data.get("lookup", 0)) != (versions, n, batch, lookup):
        raise ValueError(f"{name}: incompatible run")
    runs = 5 if lookup else 11
    times = {}
    for row in data["rows"]:
        count = runs if row["task"] in ("cold_first_answer", "whole_session") else runs * (math.ceil(lookup / batch) if lookup else 6)
        samples = row["samples_ms"]
        if (row["passed"] != count or row["attempts"] != count or len(samples) != count or row["errors"]
                or not all(t > 0 for t in samples) or abs(median(samples) - row["median_ms"]) > .000002):
            raise ValueError(f"{name}: incomplete or inconsistent {row['task']}")
        if row["task"] == task:
            times[row["engine"]] = row
    a, b = times["Ichor"], times["Obscura"]
    ratio = b["median_ms"] / a["median_ms"]
    size = min(100, ratio)
    return (f'<tr><td>{lookup or n:,}</td><td>{a["median_ms"]:,.3f}</td><td>{b["median_ms"]:,.3f}</td>'
            f'<td>{a["p95_ms"]:,.3f}</td><td>{b["p95_ms"]:,.3f}</td>'
            f'<td><b>{ratio:.1f}×</b><div><i style="width:{size:.2f}%"></i></div></td></tr>')


def section(title, note, rows):
    print(f'<h2>{title}</h2><p>{note}</p><section><table><thead><tr>'
          f'<th>{"Titles" if "Bulk" in title else "Records"}</th><th>Ichor</th><th>Obscura</th>'
          '<th>Ichor p95</th><th>Obscura p95</th><th>Speedup</th></tr></thead><tbody>')
    print("".join(rows), "</tbody></table></section>")


print("""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Catalog lookups | Ichor and Obscura</title><style>
body{margin:0;background:#fafaf6;color:#182a33;font:13px system-ui}main{max-width:920px;margin:auto;padding:20px}
h1{font-size:23px;letter-spacing:-.6px;margin:6px 0}h2{font-size:15px;margin:18px 0 4px}
p{font-size:12px;color:#50626a;line-height:1.45;margin:6px 0}small{font-weight:700;letter-spacing:1.5px;color:#476766}
section{overflow-x:auto}table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums;text-align:right;font-size:12px}
td,th{border-bottom:1px solid #d7dfdd;padding:5px 6px}th{font-weight:500;color:#54646a}th:first-child,td:first-child{text-align:left}
td:last-child{width:18%;color:#006655}div,i{display:block;background:#dbe7e5;height:4px}i{background:#007360}div{margin-top:3px}
</style><main><small>ICHOR &nbsp; / &nbsp; MCP CATALOG</small><h1>How much does each lookup save?</h1>
<p>Median and 95th percentile in milliseconds. Each bar fills at 100× the speed of Obscura.
Both browsers get the same random data and run separately in alternating order. Every answer is checked.</p>""")
section("Bulk title extraction · whole session", "36,000 records. Five trials per job, 50 distinct titles per request. Includes startup, navigation and a count.",
        [compare(f"bulk-{k}", 36000, 50, k, "whole_session") for k in (100, 1000, 5000)])
for title, note, prefix, width, task in [
    ("Mixed queries · whole session", "11 trials per size. Start, navigate, count and answer 24 mixed queries.", "queries", 0, "whole_session"),
    ("Mixed queries plus six batches · whole session", "11 trials per size. Same workload plus six requests for 12 titles each.", "titles", 12, "whole_session"),
    ("12 titles · one warm request", "66 calls per size in the preceding sessions. Excludes startup and page load.", "titles", 12, "warm_batch")]:
    section(title, note, [compare(f"{prefix}-{n}", n, width, 0, task) for n in (1000,6000,24000,36000)])
print(f'<p>Static local HTML. No layout or scripts. Ichor {versions["Ichor"]} and Obscura {versions["Obscura"]}.</p></main></html>')
