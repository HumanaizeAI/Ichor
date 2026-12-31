#!/usr/bin/env python3
"""Print a standalone HTML chart of a run.py --json report: chart.py REPORT > chart.html"""
import json
import sys
from html import escape

LABELS = {"candidate": "Ichor", "reference": "Obscura"}
STYLE = """
:root { color-scheme: light dark; --a: var(--chart-1, light-dark(#2a78d6, #3987e5));
  --b: var(--chart-2, light-dark(#eb6834, #d95926)); --ink: var(--foreground, light-dark(#191919, #efefef));
  --soft: var(--muted-foreground, light-dark(#666, #9c9c9c)) }
body { margin: 0; background: transparent; color: var(--ink); font: 14px/1.4 system-ui, sans-serif }
h1 { font-size: 16px; margin: 0 } h2 { font-size: 14px; margin: 14px 0 2px }
p { margin: 4px 0; color: var(--soft); font-size: 12px }
.key { display: inline-block; width: 10px; height: 10px; border-radius: 2px; margin-right: 5px }
.candidate { background: var(--a) } .reference { background: var(--b) }
.legend span { margin-right: 14px; color: var(--ink) }
.row { margin: 5px 0 } .label { display: flex; justify-content: space-between; gap: 8px; font-size: 12px }
.label b { font-variant-numeric: tabular-nums; text-align: right } .label i { font-style: normal; font-weight: 400; color: var(--soft) }
.track { position: relative; height: 12px; border-left: 1px solid var(--soft) }
.bar { height: 100%; border-radius: 0 4px 4px 0 }
.range { position: absolute; top: 3px; height: 6px; box-sizing: border-box; border: solid var(--ink); border-width: 0 1px;
  background: linear-gradient(var(--ink), var(--ink)) center / 100% 1px no-repeat }
"""


def main():
    with open(sys.argv[1], encoding="utf-8") as file:
        report = json.load(file)
    cases = report["cases"]
    scale = max(c[s]["wall_ms"]["max"] for c in cases.values() for s in LABELS if "wall_ms" in c[s])
    total = failed = 0
    rows = ""
    for name, case in cases.items():
        mode, _, size = name.partition(" ")
        title = f"{mode.capitalize()}, {size} page ({report['page_bytes'][size] / 1000:.1f} KB)" if size else "Startup (--version, no page)"
        rows += f"<h2>{escape(title)}</h2>\n"
        for side, label in LABELS.items():
            data = case[side]
            errors = sum(data["failures"].values())
            total, failed = total + data["runs"], failed + errors
            wall = data.get("wall_ms")
            text, marks = "no valid runs", ""
            if wall:
                low, high = wall["min"], wall["max"]
                text = f"{wall['median']:.1f} ms <i>({low:.1f}–{high:.1f})</i>"
                marks = (f'<div class="bar {side}" style="width:{wall["median"] / scale:.2%}"></div>'
                         f'<div class="range" style="left:{low / scale:.2%};width:{(high - low) / scale:.2%}"></div>')
            rows += (f'<div class="row" title="{label}: {errors} errors in {data["runs"]} runs"><div class="label"><span>{label}</span>'
                     f'<b>{text}</b></div><div class="track">{marks}</div></div>\n')
    host, versions = report["host"], report["binaries"]
    legend = "".join(f'<span><span class="key {side}"></span>{label}</span>' for side, label in LABELS.items())
    print(f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>CLI latency on static pages</title><style>{STYLE}</style></head><body>
<h1>CLI latency on static pages</h1>
<p>Median wall time in milliseconds, spawn to exit. Lower is better. Lines and brackets show min–max.</p>
<p class="legend">{legend}</p>
{rows}<p style="margin-top:14px"><b>{failed} errors in {total} timed runs</b> ({report['runs']} per bar), counting timeouts, wrong output and missing requests.</p>
<p>Not equal work: these cases only start the program, copy a page or convert static HTML to Markdown. Ichor runs no
scripts and does no layout in them, while Obscura loads its browser layer for markdown. Pages are served locally, so
internet latency is excluded. These times do not predict speed on pages that need a browser.</p>
<p>{escape(host['cpu'])}, {escape(host['os'])}, {report['date']}. {escape(versions['reference']['version'])} with <span style="white-space:nowrap">{escape(' '.join(report['flags']['reference markdown'][5:]) or 'default flags')}</span> for markdown.</p>
</body></html>""")


if __name__ == "__main__":
    main()
