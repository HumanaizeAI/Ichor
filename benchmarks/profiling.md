# Browser comparison and loss profiles

[All five browser configurations](results/standings.html) · [18 comparisons with Obscura](results/comparison.html) · [Catalog extraction](results/catalog/index.html)

## Browser results

The [cold pages](results/obstacle.json), [CDP commands](results/livebrowser.json),
[Playwright form](results/playwright.json) and [JavaScript tasks](results/runtime.json)
used Ichor release `f85d07b7e5a2` with static V8 on an Apple M2 Max. Each engine ran separately.
Scripts ran only on explicitly trusted fixtures. All timed replies passed their checks.
The [default build](results/browser.json) cannot execute the three scripted workloads.

Ichor recorded a lower median on 17 of 18 tasks against Obscura 0.3.0, up from
10 of 18 on the [earlier build](results/before-v8-cache/comparison.html). Each task gets one vote. React's difference was within
the uncertainty of the run. The timer test uses Ichor’s virtual clock, so elapsed time
there includes different waiting behavior. Excluding that test leaves 16 of 17 lower medians.
CDP and standalone JavaScript each had 31 trials, the cold pages had 11 and the form had 51.
Browser medians alone cannot establish API compatibility.

## Where Ichor lost time

The remaining gaps below are Ichor minus the competitor in milliseconds. Intervals are
descriptive 95% bootstrap intervals from `benchmarks/losses.py`. Summing phase medians
will not generally reproduce a complete run. Engine order can also affect the Playwright result.

| Job | Competitor | Ichor | Peer | Gap | Interval |
| --- | --- | ---: | ---: | ---: | ---: |
| Build and query 5,000 rows | Obscura | 22.831 | 21.294 | +1.537 | +0.932 to +2.491 |
| Playwright form | Chromium over a pipe | 7.312 | 6.567 | +0.746 | +0.532 to +1.002 |
| Playwright form | Chromium over CDP | 7.312 | 6.768 | +0.544 | +0.242 to +0.838 |

On the DOM page Ichor fell from [34.78 ms](results/before-v8-cache/obstacle.json) to 22.83 ms.
The [cold trace](results/profiles/profile-cold.json) puts the main gap after the last HTTP response
and before first output, at 16.45 ms against 13.71 ms. In the separate [DOM probe](results/profiles/profile-dom.json)
the mean for creating rows and cells was 3.24 ms against 2.71 ms. Querying them took 1.52 ms
against 0.86 ms. This probe groups operations to work around the 1 ms clock resolution.
It reads innerHTML separately. [Framework](results/profiles/profile-frameworks.json) and
[runtime](results/profiles/profile-runtime.json) controls report the incremental cost of each stage.

On the form, Chromium used the same headless executable in both runs. The default pipe led
Ichor by 0.36 ms typing, 0.33 ms clicking, 0.20 ms focusing and 0.04 ms reading. Over a WebSocket
Chromium led by 0.33 ms clicking, 0.21 ms focusing and 0.02 ms reading. Ichor led on typing and
navigation. Obscura led Ichor on focus by 0.12 ms and read by 0.02 ms.
The [command trace](results/profiles/playwright-trace.json) runs separately from timings.

A 100× win on the static page would require 0.115 ms from launch to shutdown. The
[empty process control](results/integrated.json) took 2.23 ms at the median on this host.
That target requires a different execution model. A persistent process would be a separate test.

## Catalog extraction

The [MCP sessions](results/catalog/index.html) used the default release `194e83db0d3b`
with static HTML, no scripts or layout. A fresh randomized catalog and questions are shared
by the pair each round. Whole sessions include startup, handshake, navigation, a count
and every checked answer. For 36,000 records and 50 titles per request, 100 titles gave
6.1×, 1,000 gave 35.9× and 5,000 gave 145.1× over Obscura. The last job took 125.55 ms
versus 18,218.78 ms. These are medians of five runs per engine. The 24 mixed queries on
the same size page gave 5.4× across 11 trials. No Chromium comparison was made over MCP.

The [first 36,000-record run](results/catalog/before-node-limit-36000.json) hit the parser's
node limit. MCP now allows 393,216 nodes with the same 8 MiB input cap. A large document
can therefore use more memory. The CLI retains its old node limit. Lint checks both success
on this catalog and recovery after exceeding the new cap.

```sh
.tools/blood/blood --frozen build --release --offline -o .tools/bench
node benchmarks/queries.cjs --runs 11 --records 36000 --json .tools/mixed.json
node benchmarks/queries.cjs --runs 11 --records 36000 --batch 12 --json .tools/titles.json
node benchmarks/queries.cjs --runs 5 --records 36000 --batch 50 --lookup 5000 --json .tools/bulk.json
python3 benchmarks/catalog.py > .tools/catalog.html  # render the committed samples
```

## All 33 Obscura stages

Run the complete obstacle course from the repository root after installing the
fixtures, browser and binaries below.

```sh
node benchmarks/course.cjs --runs 11 --json .tools/course.json
```

The four extraction stages launch the CLI once per sample and verify every
required and excluded string. The other 29 stages reuse a browser and time
navigation through the first nonempty result supplied by the page. The runner
checks that the page was fetched exactly once, matches the pinned manifest
result and, for the six cold fixtures, checks the DOM separately. It uses a
1280 × 720 viewport so the last infinite-scroll sentinel fits on screen.
Direct CDP runs for Ichor, Obscura and Chromium use the same client. Playwright
uses the same Chromium executable over a pipe. All engines run sequentially.

The JSON includes navigation and readiness times for every successful warm
sample. A failed warmup or sample suppresses the median and p95 for the
whole row. Exit 1 saves a report with failed checks. Exit 2 signals a harness
error. A mismatch with the manifest can also reflect a browser-specific
expectation. Check the behavior before counting wins or changing the engine.

## Reproduce

The upstream [head-to-head comparison](https://github.com/h4ckf0r0day/obscura-benchmark/tree/2d7bc304fbb7ebefc44f770938192e3cede87dbd/compare)
uses fresh Chrome and Obscura processes. These runs use six of its obstacle-course pages.
We validate the rendered content and use default CLI settling without an extra three-second wait.
Chrome gets a 3 s virtual time budget. Playwright waits for the async list. Times include shutdown.
The separate warm Playwright run measures navigation, focus, typing, clicking and reading in an
already running browser. Keep these two comparisons separate.

Install Node 22 or newer, Chrome, Lightpanda, Git and the build prerequisites. Set `CHROME` and
`LIGHTPANDA` to the executables. These commands use static V8 on Apple Silicon. Run on an idle host.

```sh
make setup setup-oracle
./scripts/build-live --release --static-v8
npm install --prefix .tools/pw --ignore-scripts --no-audit --no-fund playwright-core@1.56.1
node .tools/pw/node_modules/playwright-core/cli.js install chromium
git clone --filter=blob:none --no-checkout https://github.com/h4ckf0r0day/obscura-benchmark.git .tools/ob-bench
git -C .tools/ob-bench fetch origin 2d7bc304fbb7ebefc44f770938192e3cede87dbd
export LIGHTPANDA="${LIGHTPANDA:-$HOME/.cache/lightpanda-node/lightpanda}"
# For a fresh guarded run, use python3 benchmarks/peers.py --static-v8.
# Individual commands below reproduce the committed report layout.
out=benchmarks/results
mkdir -p "$out/profiles"
node benchmarks/profile-dom.cjs --runs 21 --json "$out/profiles/profile-dom.json"
node benchmarks/profile-cold.cjs --runs 15 --json "$out/profiles/profile-cold.json"
node benchmarks/playwright.cjs --trace-phases --runs 3 --json "$out/profiles/playwright-trace.json"
node benchmarks/profile-runtime.cjs --runs 31 --json "$out/profiles/profile-runtime.json"
node benchmarks/profile-frameworks.cjs --runs 11 --json "$out/profiles/profile-frameworks.json"
node benchmarks/playwright.cjs --runs 51 --json "$out/playwright.json"
node benchmarks/browser.cjs --live --runs 31 --json "$out/livebrowser.json"
node benchmarks/runtime.cjs --runs 31 --json "$out/runtime.json"
node benchmarks/obstacle.cjs --runs 11 --json "$out/obstacle.json"
python3 benchmarks/losses.py
python3 benchmarks/standings.py > "$out/standings.html"
python3 benchmarks/comparison.py > "$out/comparison.html"
```

The loss inventory in `.tools/losses.json` separates build hashes, failures, missing measurements and
diagnostic runs. The four older startup losses belong to the shared libnode build. See
[the static V8 comparison](results/optimized-startup.json). The Playwright trace depends on
1.56.1 internals and captures method counts only. The profiler self-tests run offline in `make lint`.
