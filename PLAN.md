# Ichor plan

Ichor is a complete rewrite of [Obscura](https://github.com/h4ckf0r0day/obscura), a headless
browser, in original [Blood](https://github.com/anomalyco/blood). Every area is in scope and
work runs in parallel. A lane waits only for the code listed under
[Hard dependencies](#hard-dependencies).

Status is as of 2026-12-31, as the first set of parallel lanes is being integrated.

## Where it stands

"Integrating" means the code exists but `make check` has not yet passed with all lanes together.

| Part | State |
| --- | --- |
| Static `fetch` and `scrape` | Passed `make check` on Ubuntu 24.04 and macOS 15 in [hosted CI](https://github.com/HumanaizeAI/Ichor/actions/runs/53040678951), before this integration |
| Exact-host cookies, robots.txt, `--selector`, `--file`, user-agent identities | Integrating |
| JSON worker, and MCP over stdio and loopback HTTP | Integrating, static pages only |
| Screenshots | Integrating. First styles and layout, using only CSS inside the page. |
| CDP and WebDriver | Integrating. Loopback subsets for static pages, without scripts, input or screenshots. |
| V8 | Integrating as a separate local build for inline scripts in trusted HTML from stdin |
| Feature coverage | [`tests/coverage.py`](tests/coverage.py) compares the build with recorded Obscura 0.3.0 results |
| Benchmarks | A [static baseline](benchmarks/results/baseline.html) from before the integration. Combined results are planned at `benchmarks/results/integrated.html`. |

**Still needed for this integration:** `make check` on macOS and Linux, `make parity` and the static
benchmark on Linux, `make check-live` locally, and the combined benchmark.

## What still prevents switching

1. Pages from the network cannot run JavaScript, and there is no isolated process to run it in.
2. There is no page that stays live between commands, so there are no waits, clicks, typing or form
   submission.
3. The HTML parser does not follow the HTML5 algorithm.
4. Screenshots do not load linked stylesheets, images or fonts, and have not been compared with
   Obscura's.
5. There are no proxies, saved cookies or saved storage.
6. Puppeteer and Playwright suites have not been run.
7. There is no license, release package or release build of V8.

Items 1, 3, 4, 5 and 7 can progress in parallel now. Item 2 needs a V8 page that outlives one script.
Client suites in item 6 can run now to find gaps, but need item 2 to pass.

The rest is large. At the pinned commit, Obscura has 265,941 lines of Rust and 29,234 of
JavaScript, including tests and excluding vendored libraries. Rendering is 94,279 of the Rust
lines, the JavaScript runtime 64,428, CDP 34,961, browser and page 20,552, and WebGL 14,901.
It also relies on html5ever, V8 and Taffy.

## Lanes being integrated

Each file has one owner until its lane is merged.

| Lane | Owns |
| --- | --- |
| HTML | `document.blood`, `document_tests.blood`, `tests/html_mismatches.py` |
| Selectors | `selectors.blood`, `selectors_tests.blood` |
| Navigation | `transport.blood`, `charset.blood`, `net_*.blood` |
| Agents | `mcp*.blood`, `worker.blood`, `tests/mcp.py`, `tests/worker.py` |
| Protocols | `cdp*.blood`, `driver.blood`, `tests/server.py` |
| Rendering | `render*.blood` |
| V8 | `live/`, `js.blood`, `scripts/build-live`, `tests/live.py`, `tests/platform.py`, `experiments/v8/` |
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
| Document | HTML5 tree builder and editable DOM, forms and tables, shadow roots, templates, iframes with `srcdoc` and sandboxing |
| Network | HTTP proxies, SOCKS5 proxies, remaining encodings and Brotli, cookies shared across subdomains, referrer and origin rules, tracker blocking, request interception |
| JavaScript core | Pages that outlive one script, external and module scripts, real-time event loop, observers |
| Web APIs | Fetch and XHR, Web Crypto, storage and IndexedDB, workers |
| Live CLI | `--eval` on web pages, `--wait`, `--wait-until`, adaptive settling |
| CDP | One package per missing group of domains, input, screenshots, child frames, file inputs, tokens, worker recycling, ready file |
| Profiles | Saved cookies and localStorage, isolation between connections |
| MCP | Live and input tools, access tokens, PDF |
| Layout | Linked stylesheets, remaining CSS, scrolling, animation, DOM geometry |
| Paint | Network images, web fonts and text shaping, PDF, screencast |
| WebDriver | Scripts, input, cookies, windows and screenshots from the reference's single-session subset |
| Stealth | Matching TLS, HTTP and `navigator` profiles for each `--platform` |
| WebGL | Opt-in WebGL 1 on Linux in its own process |
| Library | Public Blood API for browser, page, element and cookies |
| Isolation | Restricted page processes, crash recovery, resource limits |
| Operations | Environment variables, V8 flags, preparation and compaction options, install packages, license file |

## Hard dependencies

Anything not listed here can start now against fixtures.

| Work | Needs | Until then |
| --- | --- | --- |
| DOM bindings on web pages, live geometry | HTML5 tree builder and editable DOM | Extend the trusted-only DOM in `live/`, and layout over the parsed tree |
| `fetch` in JavaScript | V8 page and guarded request path | Test with inline scripts |
| Live waits, input, CDP `Runtime`, live MCP tools | V8 page that outlives one script | Build protocol handling and static methods |
| Screenshots over CDP and WebDriver | PNG capture merged | Return a protocol error |
| JavaScript on web pages | Isolation | Trusted HTML from stdin only, in a separate build |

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

- **Untrusted JavaScript is unsafe today.** V8 shares the Blood process with no OS sandbox. Its time
  and heap limits do not contain a hostile script. Keep V8 in the separate build, for trusted HTML from
  stdin only, until pages run in separate, restricted processes and adversarial tests pass.
- **Local servers have no access tokens.** They listen on `127.0.0.1` and refuse browser origins, but any
  local program can connect.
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
| `make check` | Compiles, lints and tests on loopback, without the internet or the oracle, then reports coverage |
| `make setup-oracle` | Installs the pinned, checksummed Obscura 0.3.0 binary |
| `make parity` | Compares static output with that binary, or with `OBSCURA=/absolute/path` |
| `make bench` | Times static pages against the same binary |
| `make check-live` | Builds and tests the opt-in V8 version. `make check` does not run it. |

- A bug fix starts with a test that fails for the original reason and stays in the
  [regression gate](tests/regressions.json).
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
