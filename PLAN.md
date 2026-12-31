# Ichor plan

Ichor is a complete rewrite of [Obscura](https://github.com/h4ckf0r0day/obscura), a headless
browser, in original [Blood](https://github.com/anomalyco/blood). Every area is in scope and
work runs in parallel. A lane waits only for the code listed under
[Hard dependencies](#hard-dependencies).

Status is as of 2026-12-31, from commit `5ebccb0`.

## Where it stands

| Part | On `main` |
| --- | --- |
| Static CLI | `fetch` and `scrape`, six output formats, redirects, three text encodings, private-network blocking |
| Tests | `make check` passes on Ubuntu 24.04 and macOS 15 in [hosted CI](https://github.com/HumanaizeAI/Ichor/actions/runs/53040678951). `make parity` has passed on macOS arm64 only. |
| Benchmarks | A static [baseline](benchmarks/results/baseline.html) and [guide](benchmarks/README.md), macOS arm64 only |
| V8 | A [standalone prototype](experiments/v8/README.md) with seven passing tests on macOS arm64. The CLI does not use it. |

Separately, a standalone C++ program using V8 from the packaged `libnode-dev` works on the
linked Linux machine. That does not yet show Blood and V8 working together there.

The rest is large. At the pinned commit, Obscura has 265,941 lines of Rust and 29,234 of
JavaScript, including tests and excluding vendored libraries. Rendering is 94,279 of the Rust
lines, the JavaScript runtime 64,428, CDP 34,961, browser and page 20,552, and WebGL 14,901.
It also relies on html5ever, V8 and Taffy.

## Lanes running now

These are in progress, not shipped. Each file has one owner. File names that do not exist yet
are planned, and the owner may change them.

| Lane | Delivers now | Owns |
| --- | --- | --- |
| HTML | Fixes for the [19 recorded differences](tests/html_mismatches.py) | `document.blood`, `document_tests.blood`, `tests/html_mismatches.py` |
| Selectors | CSS selector parsing and matching | `selector.blood` and its tests |
| Navigation | Cookies and robots.txt on the guarded request path | `transport.blood`, `charset.blood`, `net_cookies.blood`, `net_robots.blood` and their tests |
| MCP | stdio server for static pages | `mcp.blood`, `mcp_tests.blood`, `tests/mcp.py` |
| Protocols | CDP and WebDriver servers | `cdp.blood`, `webdriver.blood`, `tests/server.py` |
| Rendering | Screenshot layout, paint and PNG | `layout.blood`, `paint.blood` and their tests |
| V8 | Opt-in build for trusted scripts | `native/`, `scripts/build-live`, `tests/live.py`, `experiments/v8/` |
| Integration | Flags, routing, packages and feature tests | `main.blood`, `cli.blood`, `package.blood`, `package.lock`, `tests/cli.py`, `tests/features.py`, `README.md` |
| Evidence | Regression gate, Linux parity and benchmarks | `Makefile`, `.github/`, `scripts/` except `build-live`, `benchmarks/`, `tests/regressions.json` |

A lane that needs a change in someone else's file sends the owner the exact change. Only
Integration connects a finished module to the CLI, so other lanes never wait to edit
`main.blood`.

## Remaining scope

Each row can go to its own session, in new files. When a lane above finishes, its session
takes the next row in the same area. Split a row again at the commas if its parts use
different files.

| Area | Work packages |
| --- | --- |
| Document | HTML5 tree builder and editable DOM, forms and tables, shadow roots, templates, iframes with `srcdoc` and sandboxing |
| Network | HTTP proxies, SOCKS5 proxies, remaining encodings and Brotli, referrer and origin rules, tracker blocking, request interception |
| JavaScript core | DOM bindings, event loop with timers and microtasks, modules, events and observers, deadlines and memory limits |
| Web APIs | Fetch and XHR, Web Crypto, storage and IndexedDB, workers |
| Live CLI | `cookies` output, `--eval`, `--selector`, `--wait`, `--wait-until`, adaptive settling, `--file` batches, the JSON worker protocol |
| CDP | One package per group of domains, frames and sessions, file inputs, tokens and connection limits, worker recycling, ready file |
| Identity | Saved cookies and localStorage, isolation between connections, `identity` commands |
| MCP | HTTP transport, live `browser_*` tools, `--slim`, token and origin checks, images and PDF |
| Layout | Cascade, block and inline, flex, grid, tables, scrolling, animation, DOM geometry |
| Paint | Fonts and text shaping, images and SVG, PDF, screencast |
| WebDriver | The single-session subset in the reference documentation |
| Stealth | Matching TLS, HTTP and `navigator` profiles for each `--platform` |
| WebGL | Opt-in WebGL 1 on Linux in its own process |
| Library | Public Blood API for browser, page, element and cookies |
| Isolation | Restricted page processes, crash recovery, resource limits |
| Operations | Environment variables, V8 flags, preparation and compaction options, install packages, license file |

## Hard dependencies

Anything not listed here can start now against fixtures.

| Work | Needs | Until then |
| --- | --- | --- |
| DOM bindings, live geometry | Editable DOM with stable node IDs | Build the event loop, Web APIs without a DOM, and layout over the parsed tree |
| Selectors on live pages | Editable DOM | Match against the parsed tree |
| Page scripts and `fetch` in JavaScript | V8 build, guarded request path | Test with inline scripts |
| `--eval`, live waits, CDP `Runtime`, live MCP tools | V8 page that outlives one script | Build framing, routing, sessions and static methods |
| Screenshots over CDP, MCP and WebDriver | PNG capture function | Return a protocol error |
| JavaScript on untrusted pages | Isolation | Trusted scripts only, off by default |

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

The source and oracle differ. The source documents `obscura webdriver`, but the 0.3.0 binary has
no such command. Test source-only features against the documentation and the relevant
specification.

## Known risks

- **Untrusted JavaScript is unsafe today.** V8 shares the Blood process with no OS sandbox, and
  the prototype's V8 build has its own sandbox turned off. A script that exhausts the heap aborts
  the process. A deadline does not fix either problem. Keep V8 opt-in and trusted-only until
  pages run in separate, restricted processes and adversarial tests pass.
- **V8 packaging.** `libnode` is a development shortcut. Releases need a pinned V8 build for each
  platform.
- **V8 threads.** Blood tasks move between threads, and an isolate must not be used from two at
  once without a lock. One process per page or connection solves this along with isolation.
- **HTML parsing.** `html.parse` is not an HTML5 parser, fails past 128 levels and returns a tree
  that cannot be edited. Fixing known differences does not replace the new tree builder.
- **TLS.** Blood's own TLS is unaudited, so releases use `tls.awslc`.
- **Blood is pre-alpha.** Stay on the last working version if an upgrade fails.

## Tests

| Command | Contract |
| --- | --- |
| `make setup` | Installs the pinned, checksummed Blood toolchain and packages |
| `make check` | Compiles, lints and tests on loopback, without the internet or the oracle |
| `make parity OBSCURA=/absolute/path` | Compares output with a local Obscura binary |

- A bug fix starts with a test that fails for the original reason and stays in the
  [regression gate](tests/regressions.json).
- Compare bytes. Normalize only named, unstable fields such as ports and dates.
- Fuzz every parser of outside data, including HTML, CSS, URLs, cookies, WebSocket frames and
  JavaScript callback arguments.
- Benchmark before and after changing fetching, parsing, output or startup. Keep raw samples with
  the machine, versions and commit. Add peak memory, `--eval`, CDP navigation and screenshots as
  they land.
- Ichor does less work than Obscura today, so a faster static run does not make it a faster
  browser.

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
| Automation | 98% of what the baseline passes in pinned Puppeteer and Playwright suites, and every MCP tool on both transports |
| Rendering | 90% of fixtures differ in at most 1% of pixels at 1280×720 with pinned fonts, counting a pixel when any channel is off by more than 8. 95% of measured elements are within 1 CSS pixel. |
| Isolation | Endless scripts, heap exhaustion and page crashes end only their own page. File, network and process access from a page process is blocked. |
| Endurance | 1,000 navigations add under 10% memory after the first 100. 128 connections run for an hour without a crash or a cookie or storage leak. |
| Speed | Default time and peak memory at most 1.25 times the baseline, and median screenshots at most 2 times |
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
