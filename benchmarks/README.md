# Benchmarks

Times fresh CLI processes, spawn to exit, on static loopback pages. Python standard
library only, no network access.

```sh
.tools/blood/blood --frozen build --release --offline -o .tools/bench
python3 benchmarks/run.py --candidate .tools/bench --reference .tools/obscura/obscura \
  --json benchmarks/results/baseline.json
python3 benchmarks/chart.py benchmarks/results/baseline.json > benchmarks/results/baseline.html
```

The run takes under 15 seconds. Write to another file to keep the baseline.
To compare two of our own builds, pass the old one as `--reference` with `--reference-args=`.

## What is checked

- 21 timed runs per side after 3 warmups (`--runs`, `--warmups`). Sides swap order every round and cases rotate.
- Each run gets an empty home and a minimal environment.
- Output must match bytes written in `run.py`, so neither binary is the oracle.
- The server must see exactly one complete request, tagged with that run's token.
- Errors, timeouts, mismatches and missing requests are counted separately. Any of them withholds the verdict and exits 1.
- A verdict needs a rank-sum p below 0.01. Otherwise it reads "no measurable difference".

## Reading the numbers

The two programs do different work. Ichor parses static HTML and has no JavaScript
engine or renderer yet. Obscura loads its browser layer for `markdown`. These results
describe this phase and do not predict the finished rewrite. `original` is the closer
comparison, since both sides fetch and copy the body.

Obscura runs its shipped 0.3.0 binary with `--wait 0` for `markdown`, so no settle delay is timed.

What bounds each case:

- **Startup and `original`:** process startup. A 244 KB body costs about the same as a 0.7 KB one,
  the server spends about 0.1 ms per request, and spawning `/usr/bin/true` is a large share of our time.
- **Large `markdown`:** CPU. CPU time is most of Ichor's wall time. For Obscura it is higher than wall time, so more than one core is busy.
  An unreported profile of Obscura on a larger page found its busy samples concentrated at a few
  addresses in its own stripped code, so the function is unnamed.

Not covered: real networks, TLS, scripts, rendering, memory, concurrency and other hosts.
Compare medians only between runs on the same idle machine. The baseline host was busy
(load average about 6 on 12 cores), so sides were interleaved. Load averages are in the JSON.

## When to rerun

- Before a push that touches transport, parsing, output or startup.
- After a Blood or dependency upgrade.
- When JavaScript or rendering lands. Add a scripted page then, and give both sides equivalent wait flags.

`results/baseline.json` holds every sample, the flags, versions, binary hashes and host details.
