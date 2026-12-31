# Ichor plan

Ichor is a complete rewrite of [Obscura](https://github.com/h4ckf0r0day/obscura), a headless
browser, in original [Blood](https://github.com/anomalyco/blood). Every area is in scope and
work runs in parallel. A lane waits only for the code listed under
[Hard dependencies](#hard-dependencies).

Status is as of 2026-12-31. The first set of parallel lanes was integrated in `96d5e1d`.

## Where it stands

| Part | State |
| --- | --- |
| Tests | `b3815a0` passed `make check` on Ubuntu 24.04 and macOS 15, `make parity` on Ubuntu and `make check-live` on macOS, all in [hosted CI](https://github.com/HumanaizeAI/Ichor/actions/runs/53046977801), as did `896b47e` in an [earlier run](https://github.com/HumanaizeAI/Ichor/actions/runs/53044714075). Both runs predate live pages and the static V8 build. Linux arm64 is untested. |
| Static pages | `fetch`, `scrape`, `--file`, `--selector`, robots.txt, exact-host cookies and user-agent identities. `--wait` is a fixed delay, and `--wait-until` accepts milestones that a static page has already reached. |
| HTML | An original parser based on the HTML Standard's insertion modes. All 37 [recorded outputs](tests/html_mismatches.py), including the original 19, match Obscura 0.3.0. No `html5lib-tests` run yet. |
| Agents | JSON worker, and MCP over stdio and loopback HTTP, for static pages |
| Screenshots | PNG from CSS and `data:` images inside the page. CDP and WebDriver can capture them too. |
| CDP and WebDriver | Loopback subsets, without scripts or input in the default build. Playwright's `connectOverCDP`, `newPage` and `goto` work for `http:` and `data:` URLs. `page.title()` fails because it needs scripts. |
| V8 | A separate build for trusted scripts only, with no OS sandbox. It runs inline scripts in HTML from stdin, and live pages over CDP. TurboFan is off so that deadlines work, which can slow long scripts. It links Homebrew's `libnode`, or a pinned static V8 on Apple Silicon. Untested on Linux. |
| Live pages | `serve --allow-private-network --trusted-origin http://127.0.0.1:PORT` in the V8 build. Script state and the DOM last between CDP commands. `Runtime.evaluate` with `awaitPromise` (10-second limit), mouse, wheel and key events, `Input.insertText`, classic external scripts and `fetch` work. Loading is limited to GET on the same origin, without redirects or cookies. Wheel events do not scroll. Tests are in [tests/session.py](tests/session.py). |
| Benchmarks | [Static pages](benchmarks/results/integrated.html) and [screenshots](benchmarks/results/render.json) on one busy macOS arm64 machine, and static pages on [hosted Linux x86-64](benchmarks/results/ubuntu-96d5e1d.json). Charts for [queries](benchmarks/results/queries.html) at three page sizes and the [browser suites](benchmarks/results/browser.html). |

On the three screenshot test pages, 0% (boxes), 0.5% (layout) and 2.8% (text) of pixels differ from
Obscura's. Three small pages do not show general rendering parity. `tests/coverage.py` prints the current
count of advertised and matching features.

## What still prevents switching

1. Pages from the public web cannot run JavaScript, because there is no isolated process to run it in.
   Only one trusted loopback origin can.
2. Live pages are partial. They have no scrolling, editing commands, module scripts, XHR, POST, remote objects
   or scripts in isolated worlds. Timers run only during a command or while a promise is awaited. WebDriver,
   MCP and the worker have no live pages.
3. HTML5 conformance is unmeasured beyond the recorded cases.
4. Screenshots do not load linked stylesheets, images or fonts.
5. There are no proxies, saved cookies or saved storage.
6. Most CDP methods are missing. Client libraries get only basic navigation.
7. There is no license or release package, and the pinned V8 covers only macOS on Apple Silicon.

All of these can progress in parallel, except that the remaining script and input parts of item 6 build on
the live pages in item 2.

The rest is large. At the pinned commit, Obscura has 265,941 lines of Rust and 29,234 of
JavaScript, including tests and excluding vendored libraries. Rendering is 94,279 of the Rust
lines, the JavaScript runtime 64,428, CDP 34,961, browser and page 20,552, and WebGL 14,901.
It also relies on html5ever, V8 and Taffy.

## File owners

Parallel lanes use these boundaries, so each file has one owner at a time.

| Lane | Owns |
| --- | --- |
| HTML | `parser*.blood`, `document.blood`, `document_tests.blood`, `tests/html_mismatches.py` |
| Selectors | `selectors.blood`, `selectors_tests.blood` |
| Navigation | `transport.blood`, `charset.blood`, `net_*.blood` |
| Agents | `mcp*.blood`, `worker.blood`, `tests/mcp.py`, `tests/worker.py` |
| Protocols | `cdp*.blood`, `driver.blood`, `tests/server.py` |
| Rendering | `render*.blood` |
| V8 | `live/`, `js.blood`, `scripts/build-live`, `tests/live.py`, `tests/platform.py`, `tests/session.py`, `experiments/v8/` |
| Integration | `main.blood`, `cli.blood`, `batch.blood`, `identity*.blood`, `package.blood`, `package.lock`, `tests/cli.py`, `tests/features.py`, `tests/identity.py`, `README.md` |
| Evidence | `Makefile`, `.github/`, `scripts/` except `build-live`, `benchmarks/`, `tests/coverage.py`, `tests/obscura.json`, `tests/regressions.json` |

A lane that needs a change in someone else's file sends the owner the exact change. Only
Integration connects a finished module to the CLI, so other lanes never wait to edit
`main.blood`.

## Remaining scope

Each row can go to its own session, in new files. Split a row again at the commas if its parts use
different files.

| Area | Work packages |
| --- | --- |
| Document | `html5lib-tests` run and fixes, one editable DOM for all modules, shadow roots, iframes with `srcdoc` and sandboxing |
| Network | HTTP proxies, SOCKS5 proxies, remaining encodings and Brotli, cookies shared across subdomains, referrer and origin rules, tracker blocking, request interception |
| JavaScript core | Module scripts, timers that run between commands, observers |
| Web APIs | Fetch beyond same-origin GET, XHR, Web Crypto, storage and IndexedDB, workers |
| Live CLI | `--eval` on web pages, waits that follow scripts and network activity, adaptive settling |
| CDP | One package per missing group of domains, remote objects and isolated worlds, scrolling and editing commands, child frames, file inputs, tokens, worker recycling, ready file |
| Profiles | Saved cookies and localStorage, isolation between connections |
| MCP | Live and input tools, access tokens, PDF |
| Layout | Linked stylesheets, remaining CSS, scrolling, animation, DOM geometry |
| Paint | Network images, web fonts and text shaping, PDF, screencast |
| WebDriver | Scripts, input, cookies and windows from the reference's single-session subset |
| Stealth | Matching TLS, HTTP and `navigator` profiles for each `--platform` |
| WebGL | Opt-in WebGL 1 on Linux in its own process |
| Library | Public Blood API for browser, page, element and cookies |
| Isolation | Restricted page processes, crash recovery, resource limits |
| Operations | Environment variables, V8 flags, preparation and compaction options, install packages, license file |

## Hard dependencies

Anything not listed here can start now against fixtures.

| Work | Needs | Until then |
| --- | --- | --- |
| DOM bindings on web pages, live geometry | One editable DOM for all modules | Extend the trusted-only DOM in `live/`. CDP and screenshots parse its HTML again after each change, so node IDs change. |
| Cross-origin `fetch` | Origin rules and isolation | Same-origin GET on the trusted loopback origin |
| JavaScript on public web pages | Isolation | Trusted HTML from stdin, or one trusted loopback origin, in a separate build |

Four shared interfaces keep the lanes compatible. Whoever needs one first writes the smallest
version, and its file owner keeps it.

- **DOM:** integer node IDs with a generation, so stale handles fail. One mutation function.
- **Request:** one function for every page request, so SSRF checks, blocking, cookies and size
  limits cannot be bypassed.
- **Page:** `navigate`, `evaluate`, `wait`, `snapshot`, `capture` and `close`, shared by the
  CLI, CDP, MCP and WebDriver.
- **V8 callbacks:** only handles, bytes and status codes cross. A Blood trap cannot unwind
  safely through V8, so callbacks validate arguments and return errors.

## Sessions and cloud

- Give each session its lane, owned files, starting commit and one finishing test. Link to this
  plan instead of pasting it. Ask for a short result: files, tests run, open problems.
- Sessions sharing a checkout edit only their own files and build with their own
  `BIN=/tmp/name`. Cloud sessions use one branch per lane.
- Run the lane's own tests while working and `make check` once before handoff. CI covers the
  platforms, so sessions do not repeat them.
- Merge each lane when it passes. Do not hold it for the others.
- GitHub Actions runs everything that needs this private repository on Linux. Pin actions by
  commit, and pin toolchains, V8 and the oracle by version and checksum. `check.yml` runs on
  pull requests and `main`, not on every branch push.
- The linked Linux machine cannot read the repository. Use it only for standalone public work,
  such as testing V8 packages. Do not copy private source or credentials to it.

## Rules

1. Product code is original Blood. The only exceptions are a thin C++ layer over V8 and original
   JavaScript for Web APIs. There is no Rust, sidecar or bundled Obscura.
2. Obscura is only a test oracle. It gets loopback fixtures and an empty home directory, never
   credentials, profiles or cookies. Do not copy or translate its source, including
   `bootstrap.js`.
3. Follow Ponytail. Use the standard library, then first-party Blood packages, then an
   established native library. Do not commit placeholder code.
4. Unsupported methods and flags return an error, never a false success.
5. Opus 5.6 owns all design and code.

| Pinned item | Version |
| --- | --- |
| Blood | v0.0.29 |
| Reference source | `5bafa46a8b52a0f55f7bc8b6fc79463decd2dfdd` |
| Test oracle | Obscura 0.3.0 release binary |
| Static V8, optional | V8 15.8 from [rusty_v8](https://github.com/denoland/rusty_v8/releases/tag/v158.1.0) 158.1.0, macOS on Apple Silicon |
| V8's Temporal library | `temporal_capi` 0.2.3 from crates.io, compiled with `cargo` |

The source and oracle differ. The source documents `obscura webdriver`, but the 0.3.0 binary has
no such command. Test source-only features against the documentation and the relevant
specification.

## Known risks

- **Untrusted JavaScript is unsafe today.** V8 shares the Blood process with no OS sandbox. Its time
  and heap limits do not contain a hostile script. Keep V8 in the separate build, for trusted HTML from
  stdin and one trusted loopback origin only, until pages run in separate, restricted processes and
  adversarial tests pass.
- **Local servers have no access tokens.** They listen on `127.0.0.1` and refuse browser origins, but any
  local program can connect. With `--trusted-origin`, it can also run code in a trusted page.
- **V8 packaging.** `libnode` is a development shortcut. `scripts/build-live --static-v8` pins V8 by
  checksum on Apple Silicon. Linux still needs a pinned build.
- **V8 threads.** Blood tasks move between threads, and an isolate must not be used from two at
  once. Each live page has its own isolate and takes a lock for every command, but all pages share one
  process, so a V8 crash ends them all.
- **HTML parsing.** Extraction uses Ichor's own parser. Selectors, screenshots and the protocol servers
  still read trees from the `html` package, which does not follow HTML5 and cannot be edited. Both
  parsers limit how deeply a page can nest.
- **TLS.** Blood's own TLS is unaudited, so releases use `tls.awslc`.
- **Blood is pre-alpha.** Stay on the last working version if an upgrade fails.

## Tests

| Command | Contract |
| --- | --- |
| `make setup` | Installs the pinned, checksummed Blood toolchain and packages |
| `make check` or `make lint` | One gate: compiles, lints and runs every offline test on loopback, then reports coverage |
| `make setup-oracle` | Installs the pinned, checksummed Obscura 0.3.0 binary |
| `make parity` | Compares static output with that binary, or with `OBSCURA=/absolute/path` |
| `make bench` | Times static pages against the same binary |
| `make check-live` | Builds and tests the opt-in V8 version, including its native Blood tests and live pages. `make check` does not run it. Add `LIVE_FLAGS=--static-v8` for the pinned V8. |

- A bug fix starts with a test that fails for the original reason and stays in the
  [regression gate](tests/regressions.json). The gate records new failures itself, a recorded test must
  exist and pass, and hosted CI rejects removing one from the list.
- The lint gate also checks that the original malformed-HTML cases have not been changed.
- `tests/coverage.py` reports advertised and matching features separately. Only IDs under `verified` in
  [tests/obscura.json](tests/obscura.json) count as done, and losing one fails `make check`.
- Compare bytes. Normalize only named, unstable fields such as ports and dates.
- Fuzz every parser of outside data, including HTML, CSS, URLs, cookies, WebSocket frames and
  JavaScript callback arguments.
- Benchmark before and after changing fetching, parsing, output or startup. Keep raw samples with
  the machine, versions and commit. Add peak memory, `--eval`, CDP navigation and screenshots as
  they land.
- The static benchmark runs no scripts or layout in Ichor, so a faster run does not make it a faster
  browser.

## Speed goal

The target is a median at least 100 times faster than Obscura 0.3.0 on every comparable workload. In other
words, Ichor's median is at most 1% of Obscura's. **It is not met yet.**

- Compare only with Obscura, on the same machine, with the same input and a release build of Ichor.
- Check every answer. A workload counts only when both engines give verified, equivalent results. A wrong,
  missing or failed answer leaves that row without a time.
- Report cold and warm separately. Cold runs from process start to the first checked answer. Warm times one
  request on a page that is already loaded.
- Show the median and p95 of both engines for every row. Judge each workload on its own, and never average
  them into one figure.

`benchmarks/queries.cjs` follows these rules for repeated questions about one static page over MCP. Run each
size alone on an idle machine:

```sh
make setup setup-oracle
.tools/blood/blood --frozen build --release --offline -o .tools/bench
node benchmarks/queries.cjs --runs 7 --records 1000 --json benchmarks/results/queries-1000.json
node benchmarks/queries.cjs --runs 7 --records 6000 --json benchmarks/results/queries-6000.json
node benchmarks/queries.cjs --runs 7 --records 24000 --json benchmarks/results/queries-24000.json
node benchmarks/report.cjs benchmarks/results/queries-{1000,6000,24000}.json > benchmarks/results/queries.html
```

In the output, `cold_first_answer` is cold and the `warm_` rows are warm. `whole_session` includes both, so
it is not a substitute for either. The [query chart](benchmarks/results/queries.html)
shows the latest saved results and marks each one against the goal.

`make bench-browser` runs six suites: static CDP, live CDP, local JavaScript, HTTP, queries and load. The
[browser chart](benchmarks/results/browser.html) shows the suites saved in its last run. The
[automation guide](benchmarks/automation.md) explains them.

## Evidence for full replacement

Lanes ship as they pass their own tests. Call Ichor a replacement for Obscura only when all of
this is recorded for one release commit, on macOS arm64, Linux x86-64 and Linux arm64. The
baseline is Obscura 0.3.0 on the same machine and fixtures. The numbers are targets and can
change with a recorded reason.

| Area | Evidence |
| --- | --- |
| Coverage | A manifest lists every reference command, flag, CDP method, MCP tool and Web API with its test. Every row passes. An exclusion means parity is partial, and the README says so. |
| HTML | 99% of a pinned `html5lib-tests` tree-construction suite, and 10 million fuzz inputs without a crash or hang |
| Web APIs | 95% of the tests the baseline passes in a pinned Web Platform Tests subset for DOM, HTML, URL, fetch and encoding |
| Automation | 98% of the CDP and WebDriver tasks that the baseline passes in a pinned suite run against both, and every MCP tool on both transports |
| Rendering | 90% of fixtures differ in at most 1% of pixels at 1280×720 with pinned fonts, counting a pixel when any channel is off by more than 8. 95% of measured elements are within 1 CSS pixel. |
| Isolation | Endless scripts, heap exhaustion and page crashes end only their own page. File, network and process access from a page process is blocked. |
| Endurance | 1,000 navigations add under 10% memory after the first 100. 128 connections run for an hour without a crash or a cookie or storage leak. |
| Speed | The [speed goal](#speed-goal): a median at least 100 times faster on every comparable workload |
| Memory | Peak memory at most 1.25 times the baseline |
| Security | No open critical or high finding. Adversarial tests cover TLS, SSRF with mixed DNS answers and redirects, file access and tokens. |
| Release | Checksummed packages with a license. Install, upgrade and rollback work on all three platforms. |

## Field research

View counts come from public X pages read on 2026-12-31. They measure attention, not demand for a
browser.

| Post | Views |
| --- | ---: |
| [Blood asks which first-party libraries to prioritize](https://x.com/blood_lang/status/2138027972590444895) | 188.5K |
| [Blood shares a launcher called Switchblade](https://x.com/blood_lang/status/2137776257266036954) | 86.8K |
| [Blood shares a graphics and audio demo](https://x.com/blood_lang/status/2138436087542608118) | 62.4K |
| [dax lists games, audio, backends, websites and video](https://x.com/thdxr/status/2138705344889069863) | 48K |

First-party packages may come to overlap with ours. Check at each Blood upgrade and delete our
version when theirs passes our tests.

[AdarshJ173's Ichor](https://github.com/AdarshJ173/ichor) is a separate desktop browser in Blood
that draws pages with WebKitGTK. This project is not the first browser in Blood. Use the full
repository path where the two could be confused, and check that a package name is free before
publishing.
