# Browser comparison and loss profiles

[View the comparison](results/comparison.html) or inspect [the cold samples](results/obstacle.json),
[CDP](results/livebrowser.json), [Playwright](results/playwright.json) and [the JavaScript runtime](results/runtime.json).
These four reports used the same Ichor executable, SHA-256 prefix `5422449f2802`, on one Apple M2 Max.
All engines ran sequentially. The live Ichor build had permission to execute scripts on one trusted
loopback origin. Claims about arbitrary public sites would need a separate test.

Ichor had the lower median in 10 of 18 comparisons with Obscura 0.3.0. The DOM mutation lead was
0.32 ms and the bootstrap interval crossed zero. No overall throughput multiplier follows from counting wins.
The [default build](results/browser.json) cannot execute the three scripted tasks. Those failures remain in the data.

## Where Ichor lost time

Every gap is Ichor minus its peer in milliseconds. Each independently timed control estimates the
cost of adding one operation. A difference can be negative. Medians across phases do not add up to
the median end-to-end time. Five trials per cold page give limited information about tail latency.

| Task | Gap vs Obscura | What the controls showed |
| --- | ---: | --- |
| Build and query 5,000 rows | +14.11 | The incremental work after the baseline cost 11.45 ms more. Element creation and insertion still dominate. |
| React | +4.66 | The shell cost 1.84 ms more. The small-script control added 0.38 ms more. Vendor initialization was close. |
| Async JSON list | +2.87 | The shell cost 2.17 ms more. Adding the JSON request changed the gap by only 0.03 ms. |
| Preact | +2.81 | The shell cost 1.95 ms more, and the vendor step cost 0.80 ms more. |
| Static HTML with an inline query | +2.74 | The shell cost 1.84 ms more. The first HTTP request arrived sooner in Ichor. |
| Vue | +2.73 | The shell cost 2.44 ms more. The additional rendering step cost 1.31 ms more. |
| Local storage | +0.50 | Minimal page startup and evaluation cost 1.06 ms more, partly offset by faster process launch. |
| Click app | +0.26 | Minimal page startup and evaluation cost 1.12 ms more. The final expression ran faster. |

The [DOM probe](results/profiles/profile-dom.json) groups operations so a millisecond clock can
measure them without one clock read per row. It also reads innerHTML once, so its time is separate
from the main score. Reusing the ancestor match for siblings reduced the query mean from
[6.10 ms](results/before-sibling-cache/profile-dom.json) to 2.10 ms over 21 runs. The unmodified
page median fell from [38.81 ms](results/before-sibling-cache/obstacle.json) to 34.78 ms.
Next, measure the cost of object allocation and calls between V8 and Blood during creation and insertion.

In [Playwright](results/playwright.json) Ichor took 7.92 ms, Obscura 8.96 ms and bundled Chromium
6.29 ms. Typing cost 0.79 ms more and clicking cost 0.51 ms more than Chromium. Focus and reading
also cost 0.11 and 0.04 ms more than Obscura. The [separate trace](results/profiles/playwright-trace.json)
shows 20 key commands and three mouse commands on each engine. Check the cost per command, including
the V8 watchdog, before changing input handling. Chromium used a pipe. The other engines used WebSockets.

Lightpanda led Ichor on all five small cold pages by 0.38 to 3.54 ms and trailed on the 5,000-row page.
The [cold trace](results/profiles/profile-cold.json) separates launch, requests, time until output,
stdout and exit. Lightpanda emitted large output over many chunks, so comparing only time to the
first byte would miss much of the work. [Framework controls](results/profiles/profile-frameworks.json)
and [runtime controls](results/profiles/profile-runtime.json) retain trial-level estimates and failures.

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
out=benchmarks/results
mkdir -p "$out/profiles"
node benchmarks/profile-dom.cjs --runs 21 --json "$out/profiles/profile-dom.json"
node benchmarks/profile-cold.cjs --runs 15 --json "$out/profiles/profile-cold.json"
node benchmarks/playwright.cjs --trace-phases --runs 3 --json "$out/profiles/playwright-trace.json"
node benchmarks/profile-runtime.cjs --runs 31 --json "$out/profiles/profile-runtime.json"
node benchmarks/profile-frameworks.cjs --runs 11 --json "$out/profiles/profile-frameworks.json"
node benchmarks/playwright.cjs --runs 31 --json "$out/playwright.json"
node benchmarks/browser.cjs --live --runs 31 --json "$out/livebrowser.json"
node benchmarks/runtime.cjs --runs 31 --json "$out/runtime.json"
node benchmarks/obstacle.cjs --runs 5 --json "$out/obstacle.json"
python3 benchmarks/losses.py
python3 benchmarks/comparison.py > "$out/comparison.html"
```

The loss inventory in `.tools/losses.json` separates build hashes, failures, missing measurements and
diagnostic runs. The four older startup losses belong to the shared libnode build. See
[the static V8 comparison](results/optimized-startup.json). The Playwright trace depends on
1.56.1 internals and captures method counts only. The profiler self-tests run offline in `make lint`.
