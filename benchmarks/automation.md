# Automation benchmarks

These compare Ichor with Obscura 0.3.0 and nothing else. They need Node 22 or later and use only its
built-in modules, so there is nothing to install with npm.

| Script | Ichor build it times |
| --- | --- |
| `browser.cjs`, `load.cjs`, `http.cjs` | `.tools/bench`, a release build |
| `runtime.cjs` | `.tools/ichor-live`, the opt-in V8 version, built with `--release` |

## Run

From the repository root, build everything first.

```sh
make setup setup-oracle
.tools/blood/blood --frozen build --release --offline -o .tools/bench
make check-live
./scripts/build-live --release -o .tools/ichor-live
```

`make check-live` leaves a build that is not a release, so run the last command after it every time.

Then run the benchmarks one at a time on the same idle machine. Running two at once distorts both.
The load test goes last because it is the heaviest.

```sh
node benchmarks/browser.cjs --runs 7 --json benchmarks/results/browser.json
node benchmarks/runtime.cjs --runs 7 --json benchmarks/results/runtime.json
node benchmarks/http.cjs --runs 7 --json benchmarks/results/http.json
node benchmarks/load.cjs --runs 7 --json benchmarks/results/load.json
node benchmarks/report.cjs benchmarks/results/{browser,load,runtime,http}.json \
  > benchmarks/results/browser.html
```

Compare results only when all four files come from the same machine and the same commit.

## Results

Open the [chart](results/browser.html), or read the raw samples for [runtime](results/runtime.json) and
[HTTP](results/http.json).

`runtime.cjs` starts a new process for each sample and stops the clock when the verified answer has
arrived. Each page is one local HTML file with its scripts inline, so no network is involved. Ichor runs
timers on a virtual clock and skips their delays. Obscura may wait for them.

### Startup of the V8 build

This control shows how much of a runtime result is spent before any page work.

```sh
python3 benchmarks/run.py --candidate .tools/ichor-live --reference .tools/obscura/obscura \
  --runs 9 --json benchmarks/results/live-startup.json
```

In [live-startup.json](results/live-startup.json), `candidate` is the release V8 build
(`.tools/ichor-live`), not the regular release build (`.tools/bench`). The runtime results used the same
binary.

| Median on an Apple M2 Max | Ichor V8 build | Obscura 0.3.0 |
| --- | ---: | ---: |
| `--version` only | 49.2 ms | 7.3 ms |
| Runtime: `dom-mutation` | 60.0 ms | 15.1 ms |
| Runtime: `click-app` | 56.2 ms | 13.0 ms |
| Runtime: `timers-promises` | 55.7 ms | 23.4 ms |
| Runtime: `local-storage` | 54.6 ms | 12.0 ms |
| Runtime: `large-filter` | 175.3 ms | 53.6 ms |

On this Mac, startup is most of Ichor's time in the first four tasks. It does not explain
`large-filter`, where Ichor is also slower at the work itself. We have not traced what makes startup slow.
The `--version` row runs until the process exits, while the runtime rows stop at the last byte of output,
so subtracting one from the other gives only a rough figure.

## Self-tests

`make lint` and `make check` run every script with `--self-test`. A missing script, a failed self-test or
an older Node stops them. Self-tests are offline and need neither browser. They check the benchmark code
and do not measure speed. To run only these checks:

```sh
make bench-self-test
```
