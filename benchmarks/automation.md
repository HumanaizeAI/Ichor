# Automation benchmarks

The six suites below compare Ichor with Obscura 0.3.0. See [loss profiles](profiling.md) for the separate Chrome, Lightpanda and Playwright comparisons. They need Node 22 or later and use only its
built-in modules, so there is nothing to install with npm.

| Script | Ichor build it times |
| --- | --- |
| `browser.cjs`, `http.cjs`, `queries.cjs`, `load.cjs` | `.tools/bench`, a release build |
| `browser.cjs --live`, `runtime.cjs` | `.tools/ichor-live`, the opt-in V8 version, built with `--release` |

## Run

On an idle machine, from the repository root:

```sh
make setup setup-oracle
make bench-browser
```

`make bench-browser` builds both release binaries. It then runs `browser`, `browser --live`,
`runtime`, `http`, `queries` and `load`, each with `--runs 7`, and rebuilds the chart. The live run is saved
as `livebrowser.json`. Only one runs at a time, even with `make -j`, and
`load` goes last because it is the heaviest. Do not run other builds, tests or benchmarks alongside it.

Results in `benchmarks/results/` are replaced only after every script has saved its data and the chart is
built. If a script reports failed rows, the rest still run, the chart shows the reasons and the command
exits with an error. `browser` is the exception: its failed rows, such as pages that need JavaScript,
appear only in its output and the chart.

### Static V8 on Apple Silicon

By default the V8 build links the shared library from Homebrew's `node`. On a Mac with Apple Silicon you can
link a pinned, prebuilt V8 15.8 instead, which starts much faster:

```sh
make bench-browser LIVE_FLAGS=--static-v8
```

This needs `cargo`, which compiles the library V8 uses for Temporal, and a network connection for the first
build. Downloads are checked against pinned hashes and kept in `.tools/`. `make live` and `make check-live`
accept `LIVE_FLAGS` too. Results published for the current optimization work use this option, so use it when
comparing with them.

### Run one script

With both binaries already built:

```sh
node benchmarks/queries.cjs --runs 7 --json benchmarks/results/queries.json
```

### Scripts in the live server

`browser.cjs --live` uses the V8 build's server, which runs page JavaScript only for an origin you name:

```sh
.tools/ichor-live serve --allow-private-network --trusted-origin http://127.0.0.1:PORT
```

The origin must be on loopback, and scripts from any other origin do not run. The benchmark authorizes only
its own local test site. Page scripts are not sandboxed, so authorize only pages you wrote or trust. Never use
this to run scripts from the public web.

`make check-live` replaces `.tools/ichor-live` with a build that is not a release. `make bench-browser`
rebuilds it. Before running `runtime.cjs` or `browser.cjs --live` on its own, use
`./scripts/build-live --release -o .tools/ichor-live`, and add `--static-v8` if you are comparing static builds.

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
(`.tools/ichor-live`), not the regular release build (`.tools/bench`). The runtime results below used
the same binary, which linked Homebrew's shared library. They are the starting point for `--static-v8`.

| Median on an Apple M2 Max | Ichor V8 build | Obscura 0.3.0 |
| --- | ---: | ---: |
| `--version` only | 52.9 ms | 9.0 ms |
| Runtime: `dom-mutation` | 55.5 ms | 13.0 ms |
| Runtime: `click-app` | 52.1 ms | 11.7 ms |
| Runtime: `timers-promises` | 51.8 ms | 21.8 ms |
| Runtime: `local-storage` | 51.1 ms | 10.1 ms |
| Runtime: `large-filter` | 160.1 ms | 50.5 ms |

On this Mac, startup is most of Ichor's time in the first four tasks. It does not explain
`large-filter`, where Ichor is also slower at the work itself.
The shared `libnode` loads more than 30 other libraries, and `scripts/build-live` puts the saving from
`--static-v8` at about 40 ms per start.
The `--version` row runs until the process exits, while the runtime rows stop at the last byte of output,
so subtracting one from the other gives only a rough figure.

## Self-tests

`make lint` and `make check` run every script with `--self-test`. A missing script, a failed self-test or
an older Node stops them. Self-tests are offline and need neither browser. They check the benchmark code
and do not measure speed. To run only these checks:

```sh
make bench-self-test
```
