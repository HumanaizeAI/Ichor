# Ichor plan

Ichor aims to replace [Obscura](https://github.com/h4ckf0r0day/obscura) with a headless browser
written in original [Blood](https://github.com/anomalyco/blood). The [usage guide](README.md)
describes what you can run today. The [release criteria](#evidence-for-full-replacement) are targets.

This status describes the working tree on 2026-12-31. The first parallel changes landed in
`96d5e1d`. For historical CI results, see [Tests](#tests).

## Where it stands

The default build has no JavaScript engine. The opt-in V8 build also keeps network pages static
unless the caller gives both `--allow-private-network` and `--trusted-origin http://127.0.0.1:PORT`.
The final URL after redirects must match that origin for scripts to run. Only `fetch` from stdin
accepts the separate `--trusted-scripts` flag.

| Area | Current behavior and tests |
| --- | --- |
| [CLI](tests/cli.py) | `fetch` prints HTTP error pages. `fetch --file` reports status without running scripts. `scrape` produces JSON or text reports, or JSON Lines with `--dump`. [Identities](tests/identity.py) select user agents. |
| [Live CLI](tests/features.py) | Trusted `fetch` runs scripts, processes timers, waits for selectors and evaluates expressions, including promises. Trusted `scrape` can evaluate each page. |
| [HTML](tests/html_mismatches.py) | The parser implements HTML insertion modes. Selected malformed inputs have recorded outputs. We have no full `html5lib-tests` result. |
| [Live DOM](tests/live.py) | Blood owns mutable nodes. JavaScript can query, move and edit them, dispatch events, attach shadow roots and use template contents. [Geometry tests](tests/session.py) compare live boxes, clicks and screenshots after edits. |
| [Worker](tests/worker.py) | One document per JSON Lines stream. Navigation returns the final HTTP status. A trusted page keeps a script session across `evaluate`, queries and dumps. Closing or replacing the page releases it. |
| [MCP](tests/mcp.py) | Stdio and loopback HTTP support tabs, history, extraction, PNG and PDF. [Session state](tests/storage.py) includes cookies and per-origin storage that clients can export and restore. [Live tools](tests/mcp_live.py) cover input, forms, scrolling, waits, console output and requests. |
| [WebDriver](tests/webdriver.py) | Each session opens, switches and closes its own windows. Static pages support navigation, element queries, CSS, bounds and screenshots. Trusted pages add synchronous execution, form input, implicit waits and shadow-root queries. |
| [CDP](tests/server.py) | Target discovery, contexts, history, DOM reads and edits, accessibility data, layout, cookies, PNG screencasts and PDF streams. Both builds support selected network controls and interception. Trusted pages support runtime handles, function calls, promises, mouse and keyboard input. |
| [Rendering](render.blood) | PNG and [PDF](pdf.blood) share layout. PDF uses vector drawing and selectable text. The renderer uses inline CSS and embedded images. MCP can fetch linked assets on a trusted origin for request reporting. |
| [V8](scripts/build-live) | The separate build links `libnode` or a pinned V8 on Apple Silicon. TurboFan is off so deadlines can interrupt loops. The [isolation experiment](#process-isolation) is separate from both builds. |
| Benchmarks | [Static pages](benchmarks/results/integrated.html) and [screenshots](benchmarks/results/render.json) on one busy macOS arm64 machine, and static pages on [hosted Linux x86-64](benchmarks/results/ubuntu-96d5e1d.json). Charts for [queries](benchmarks/results/queries.html) at three page sizes and the [browser suites](benchmarks/results/browser.html). |

The [screenshot comparison](benchmarks/results/render.json) covers a small set of pages.
Run the [coverage checks](#tests) for the current differences by build. A successful protocol
probe only shows that a command is reachable. It does not establish its behavior.

## What still prevents switching

1. Public sites cannot run scripts. The shipping V8 build shares one process across pages.
2. The live runtime lacks module scripts, cross-origin requests, XHR, POST submission and full frame
   documents. Timers need a command or an active wait. Classic scripts and `fetch()` use same-origin
   GET without resource redirects or cookies.
3. Protocol behavior varies by build. CDP has gaps in event delivery, file input, debugging and isolated
   JavaScript worlds. Trusted scripts can request resources only from their own loopback origin. A client connecting successfully does not establish Playwright or Puppeteer compatibility.
4. HTML conformance and rendering fidelity need broader tests. Linked CSS, remote images and web
   fonts do not feed the renderer. Wheel events reach CDP listeners without scrolling the viewport.
5. Session storage export does not give the CLI a persistent login profile. Proxy support, fingerprint
   matching and authenticated server access are still missing.
6. Release packaging, a license and pinned V8 builds outside macOS on Apple Silicon remain open.

At the pinned source revision, Obscura has 265,941 lines of Rust and 29,234 of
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
| Agents | `mcp*.blood`, `worker.blood`, `tests/mcp.py`, `tests/mcp_live.py`, `tests/storage.py`, `tests/worker.py` |
| Protocols | `cdp*.blood`, `driver.blood`, `tests/server.py`, `tests/webdriver.py` |
| Rendering | `render*.blood`, `layout_boxes*.blood`, `pdf*.blood` |
| V8 | `live/`, `js.blood`, `scripts/build-live`, `tests/live.py`, `tests/platform.py`, `tests/session.py`, `experiments/v8/`, `experiments/isolation/` |
| Integration | `main.blood`, `cli.blood`, `batch.blood`, `identity*.blood`, `package.blood`, `package.lock`, `tests/cli.py`, `tests/features.py`, `tests/identity.py`, `README.md`, `PLAN.md` |
| Evidence | `Makefile`, `.github/`, `scripts/` except `build-live`, `benchmarks/`, `tests/coverage.py`, `tests/obscura.json`, `tests/regressions.json` |

A lane that needs a change in someone else's file sends the owner the exact change. Only
Integration connects a finished module to the CLI, so other lanes never wait to edit
`main.blood`.

## Remaining scope

| Area | Work still needed |
| --- | --- |
| Document | Run `html5lib-tests`, unify the editable DOM with the trees used for extraction and layout, extend shadow DOM behavior and load frame documents with sandbox rules. |
| Network | HTTP and SOCKS5 proxies, remaining encodings and Brotli, cookie domain rules, referrers, tracker blocking and interception for page resources. |
| JavaScript and Web APIs | Modules, independent timer scheduling, observers, XHR, broader Fetch support, Web Crypto, IndexedDB and web workers. |
| CLI and worker | Test network-idle semantics, delayed navigation, engine failures and the worker's remaining wait behavior. |
| CDP | Fill behavior gaps in events, execution contexts, frames, file input, editing commands and network controls on live pages. |
| Profiles and MCP | Persist identity state, isolate sessions across sites, extend HTTP session and streaming behavior and add access controls. |
| Rendering | Use linked resources in layout and paint, expand CSS and font shaping, improve viewport scrolling, animation and print fidelity. |
| WebDriver | Extend session handling, window sizing, cookies and actions. Test behavior beyond route discovery. |
| Stealth | Check TLS, HTTP and `navigator` behavior independently of the selected user agent. |
| WebGL | Opt-in WebGL 1 on Linux in its own process. |
| Library | Public Blood API for browser, page, element and cookies. |
| Isolation | Integrate restricted page processes, request mediation, crash recovery and resource limits. |
| Operations | Server tokens, worker recycling, ready file, environment variables, V8 flags, installation packages and license. |

## Hard dependencies

Anything not listed here can start now against fixtures.

| Work | Needs | Until then |
| --- | --- | --- |
| Consistent node identity across protocols and rendering | Shared DOM and mutation tracking | [Live geometry](live/geometry.blood) maps layout boxes back to editable nodes. Some consumers reparse serialized HTML, which can invalidate node IDs. |
| Cross-origin `fetch` | Origin rules and isolation | Same-origin GET on the trusted loopback origin |
| JavaScript on public web pages | Isolation | Trusted HTML from stdin, or one trusted loopback origin, in a separate build |

The long-term design needs four shared interfaces.

- Give DOM handles a generation so stale references fail. Route mutations through one implementation.
- Route every page request through the guarded network path for address checks, cookies and size limits.
- Share navigation, evaluation, waits, snapshots, capture and cleanup across the CLI and protocol servers.
- Pass only handles, bytes and status codes through V8 callbacks. Validate arguments before use because a
  Blood trap cannot safely unwind through V8.

## Process isolation

The [V8 embedding experiment](experiments/v8/README.md) tested calls between Blood and V8.
The [macOS isolation experiment](experiments/isolation/README.md) runs the live engine for one
trusted document in a child process. The child enters a sandbox, checks that restricted operations
fail and applies resource limits before reading the document. The parent limits the reply and
terminates the child at the deadline. If confinement fails, the child refuses the document.

Run `python3 experiments/isolation/test.py` separately on macOS with Homebrew Node and the Blood
toolchain. The experiment tests denied operations and failure containment. Neither `ichor` nor
`ichor-live` uses this sandbox. The proof depends on a deprecated macOS API and has no Linux backend.

Before enabling public scripts, keep sessions in restricted processes, mediate their network requests
through the parent, and keep cookies and storage scoped to each site. Review the native restrictions,
fuzz the message parser and test crash recovery on each supported platform.

## Sessions and cloud

- Give each session its lane, owned files, starting commit and one finishing test. Link to this
  plan instead of pasting it. Ask for a short result: files, tests run, open problems.
- Sessions sharing a checkout edit only their own files and build with their own
  `BIN=/tmp/name`. Cloud sessions use one branch per lane.
- Run the lane's own tests while working and `make check` once before handoff. CI covers the
  platforms, so sessions do not repeat them.
- Merge each lane when it passes. Do not hold it for the others.
- Pin actions by commit and toolchains, V8 and the oracle by version and checksum.
  [Hosted checks](.github/workflows/check.yml) run on pull requests and pushes to `main`.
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
- **HTML parsing.** Extraction uses Ichor's parser and trusted scripts edit [LiveDom](live/dom.blood).
  Selectors, screenshots and protocol commands still use the Blood `html` package for some reads.
  Rebuilding trees can change markup and invalidate references. Both parsers bound nesting.
- **TLS.** Blood's own TLS is unaudited, so releases use `tls.awslc`.
- **Blood is pre-alpha.** Stay on the last working version if an upgrade fails.

## Tests

| Command | Contract |
| --- | --- |
| `make setup` | Installs the pinned, checksummed Blood toolchain and packages. |
| `make check` or `make lint` | Runs benchmark self-tests, compile and lint checks, Blood tests and the default build's integration suites, malformed HTML fixtures and static contract. Requires Node 22 or later. |
| `make check-live` | Builds the V8 version and runs native live tests, the live integration suites and the trusted contract. Add `LIVE_FLAGS=--static-v8` on Apple Silicon. The platform tests still need Node. |
| `make setup-oracle` | Installs the pinned, checksummed Obscura 0.3.0 binary. |
| `make parity` | Compares selected static CLI outputs with that binary. Override it with `OBSCURA=/absolute/path`. |
| `make bench` | Times static pages against the same binary. |

The [workflow](.github/workflows/check.yml) runs default checks on Ubuntu and macOS, live checks
on macOS and the oracle comparison on Ubuntu. The [run for `b3815a0`](https://github.com/HumanaizeAI/Ichor/actions/runs/53046977801)
and [earlier run for `896b47e`](https://github.com/HumanaizeAI/Ichor/actions/runs/53044714075)
passed those checks before live pages and static V8 landed. Neither run covers the current tree.
Linux arm64 and Linux V8 still need separate evidence.

- Start each fix with a failing test. The [gate](scripts/gate.py) adds failed tests to
  [tests/regressions.json](tests/regressions.json). Keep the entries with the fix. Missing and skipped
  tests fail the gate. CI also checks for removed contract entries and required regressions.
- The [coverage runner](tests/coverage.py) compares loopback behavior with
  [tests/obscura.json](tests/obscura.json). It reports availability, matching cases and unmeasured areas
  separately. Both builds must keep `verified`. The `--trusted-live` run also requires `verified_live`.
  A `promotable` match becomes a requirement only after review. See the [commands](README.md#develop).
- The lint gate also checks that the original malformed HTML cases have not changed.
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
