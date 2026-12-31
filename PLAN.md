# Ichor plan

Ichor is a rewrite of [Obscura](https://github.com/h4ckf0r0day/obscura), a headless
browser, in original [Blood](https://github.com/anomalyco/blood).

This plan describes the project on 2026-12-31. The gates and their numbers are
recommendations. Change them when evidence supports it, and record why.

## Verdict

- **Static fetching works now.**
- **JavaScript pages over CDP look feasible.** A prototype runs V8 from Blood on macOS arm64.
  Linux, long runs and many isolates are untested.
- **Full parity is high risk.** Rendering is the largest part of Obscura, and Blood is
  pre-alpha.

Finish G0 and G1 first, then use their results to size the rest. There is no delivery date
because nothing yet shows the real rate of progress.

At the pinned commit, the reference has 265,941 lines of Rust and 29,234 lines of
JavaScript. That includes tests and excludes vendored libraries.

| Reference part | Rust lines |
| --- | ---: |
| Render | 94,279 |
| JavaScript runtime | 64,428, plus the JavaScript |
| CDP | 34,961 |
| Browser and page | 20,552 |
| WebGL | 14,901 |
| Network and SSRF | 9,978 |
| CLI | 9,723 |
| DOM | 8,613 |
| MCP | 4,917 |
| Library API and test support | 3,589 |

The count understates the work, because Obscura also relies on html5ever, V8, Taffy and
other libraries.

## Where it stands

| Part | State |
| --- | --- |
| Static CLI | `fetch` and `scrape` work, with six output formats, redirects, three text encodings and private-network blocking |
| Tests | `make check` passes on Ubuntu 24.04 and macOS 15 in [hosted CI](https://github.com/HumanaizeAI/Ichor/actions/runs/53040678951). `make parity` has passed locally on macOS arm64 only. |
| Benchmarks | Static pages have a [recorded baseline](benchmarks/results/baseline.html) and a [guide](benchmarks/README.md), run locally on macOS arm64 only |
| V8 | A [separate prototype](experiments/v8/README.md) has passing tests and first timings, run locally on macOS arm64 only. The CLI does not use it. |

## Rules

1. Product code is original Blood. There is no Rust, no sidecar, and no calling, linking
   or bundling of Obscura.
2. Obscura is only a test oracle. It gets loopback fixtures and an empty home directory,
   and never credentials, profiles or cookies.
3. Read the reference to learn behavior. Do not copy or translate its source, including
   `bootstrap.js`.
4. Two kinds of code may be something other than Blood. One is a thin C++ layer over V8.
   The other is original JavaScript, for Web APIs that are clearest when defined in it.
5. Follow Ponytail. Use the standard library first, then first-party Blood packages, then
   an established native library. Add a dependency only when the current gate needs it.
6. Opus 5.6 owns all design and code.

| Pinned item | Version |
| --- | --- |
| Blood | v0.0.29 |
| Reference source | `5bafa46a8b52a0f55f7bc8b6fc79463decd2dfdd` |
| Test oracle | Obscura 0.3.0 release binary |

The source and the oracle differ. The source documents `obscura webdriver`, for example,
but the 0.3.0 binary has no such command. Use the oracle for any behavior it can show. Test
source-only features against the documentation and the relevant specification.

### Dependencies

| Need | Choice | When |
| --- | --- | --- |
| HTTP, HTML entities, TLS | `http`, `html`, `tls`, `tls.awslc` | In use |
| JavaScript and WebAssembly | V8 | G1 |
| Brotli | First-party `brotli` | G2 |
| Images, fonts, SVG, PDF | First-party `image`, `text.font`, `svg`, `pdf`, if they pass the fixtures | G4 |
| Text shaping | HarfBuzz, if first-party shaping fails the fixtures | G4 |
| WebGL | A native graphics library, chosen in G5 | G5 |

`tls.awslc` is native code. Blood's own TLS is unaudited, so releases should not use it.

## V8

V8 has a C++ API and Blood calls C functions, so a thin C++ layer joins them.

```text
page task (Blood) -> extern service -> C++ layer -> V8
V8 callback -> C++ layer -> exported Blood function -> DOM, network, timers
```

**What the prototype shows.** Blood compiles the C++ file itself. JavaScript reads and
changes a DOM owned by Blood, exceptions come back as values, a deadline stops endless
scripts, and isolates do not share globals. All seven tests pass on macOS arm64 with V8 14.6
from Homebrew's Node 26. The tests cover one isolate at a time.

**What it does not show.**

- *Packaging.* The prototype borrows Node's library, and a release needs its own V8 build for
  each platform. Blood accepts only certain system paths, so those files must sit inside the
  package or come from a checksummed archive.
- *Traps.* A Blood trap inside a callback cannot unwind safely through V8. Callbacks must
  validate every argument and return an error status.
- *Threads.* Blood tasks run on a pool whose workers have 8 MiB stacks, and an isolate must
  not be used from two threads without a lock. The choices are a pinned thread,
  `v8::Locker`, or one process per CDP connection.
- *Untrusted pages.* Real pages are hostile input, but the prototype is for trusted scripts
  only. A script that exhausts V8's heap aborts the whole process, and nothing sandboxes it.
  Running pages in separate, restricted processes would also settle the thread question.
- *Lifetime.* The prototype creates an isolate per script. Pages need contexts, handles,
  modules, timers and an inspector that live as long as the page.

Keep browser behavior out of the C++ layer. Blood should see only integer handles, bytes
and status codes.

| Alternative | View |
| --- | --- |
| QuickJS-ng | The best second choice. It is C, so it links more easily. It lacks V8's flags, inspector and JIT speed, so choosing it lowers the parity target. |
| JavaScriptCore | The system copy exists only on macOS. |
| An engine written in Blood | A larger project than this one. |

## Known gaps in the static path

- `html.parse` is a tolerant parser and does not follow the HTML5 algorithm. It omits
  foster parenting and template contents, fails past 128 levels, and returns a tree that
  cannot be edited. Our own parser and DOM replace it in G1. The package still handles
  entities.
- Badly formed HTML is the main parity gap. [tests/html_mismatches.py](tests/html_mismatches.py)
  records 19 known differences from Obscura 0.3.0 across 12 cases. They include overlapping
  tags, nested links, stray table text, a stray `</p>`, dropped comments, raw text in
  `iframe` and `noscript`, lowercased SVG names such as `viewBox`, and a `<template>` before
  the body landing in the body. When a case starts to match, `make check` fails until the case
  moves to the passing tests.
- Only UTF-8, Windows-1252 and Latin-1 pages decode.
- The Blood packages include a cookie jar and WebSocket upgrades. Their v0.0.29 index lists
  no HTTP or SOCKS5 proxy client, so track B must build one.

## Scope

Each feature gets a row in a parity manifest with its source, test and status. A feature is
done when its test passes on every supported platform.

| Area | Features | Gate |
| --- | --- | --- |
| Static CLI | `html`, `text`, `links`, `markdown`, `original` and `assets` output, output file, quiet, timeout, user agent, stdin | G0 |
| Live CLI | `cookies` output, `--eval`, `--selector`, `--wait`, `--wait-until`, adaptive settling, `--file` batches | G2 |
| Network | Redirects, compression, encodings, cookies, HTTP and SOCKS5 proxies, robots.txt, referrer and origin rules, tracker blocking, SSRF checks at DNS time | G2 |
| DOM | HTML5 parsing, mutation, selectors, shadow roots, forms, tables, templates, iframes, `srcdoc`, sandboxing | G2 |
| JavaScript | Classic and module scripts, timers, microtasks, events, observers, fetch and XHR, Web Crypto, storage, IndexedDB, workers, deadlines | G2 |
| Scrape and worker | Parallel `scrape`, JSON and text output, the line-delimited JSON worker protocol, readiness modes | G2 |
| CDP server | Discovery, sessions, frames, all reference domains, interception, file inputs, tokens, connection limits, worker recycling, ready file | G3 |
| Storage and identity | Saved cookies and localStorage, isolation between connections, `identity` commands | G3 |
| MCP | stdio and HTTP, the `browser_*` tools, `--slim`, token and origin checks | G3, with images and PDF in G4 |
| Rendering | Cascade, block, inline, flex, grid and table layout, fonts, text, images, scrolling, animation, PNG screenshots, screencast, PDF, DOM geometry | G4 |
| WebDriver | The experimental single-session subset in the reference documentation | G5 |
| Stealth | Consistent TLS, HTTP and `navigator` profiles for each `--platform` | G5 |
| WebGL | Opt-in WebGL 1 on Linux, isolated in its own process | G5 |
| Library | A public Blood API for browser, page, element and cookies, in place of Obscura's Rust API | G5 |
| Operations | Environment variables, V8 flags, preparation and compaction options, install packages | G5 |

## Parallel tracks

Each track and each file has one owner.

| Track | Owns | Can start | Depends on |
| --- | --- | --- | --- |
| A. Document | Parser, DOM, selectors, serializers, extraction | Now | Nothing |
| B. Network | Requests, cookies, proxies, SSRF, robots, encodings, storage files | Now | Nothing |
| C. JavaScript | C++ layer, callbacks, event loop, Web APIs, workers, deadlines | Now, with the prototype | A's DOM and B's requests |
| D. Render | Cascade, layout, text, paint, capture | After A's DOM contract | A, then C for live geometry |
| E. Protocols | WebSocket framing, CDP, MCP, WebDriver, worker supervision, identity | Now, with framing and routing | The page contract, then C for live pages |
| F. Evidence | Fixtures, manifest, fuzzing, benchmarks, CI | Now | Nothing |

Four contracts let the tracks work at the same time. Agree on them first and keep them
small.

1. **DOM.** One page owns an arena of nodes with integer IDs. Each ID carries a generation,
   so a stale handle fails instead of finding another node. All changes go through one
   mutation function, which C and D use for invalidation.
2. **Request.** One function handles every page request. SSRF checks, blocking,
   interception, cookies and size limits therefore cannot be bypassed.
3. **Page.** The operations are `navigate`, `evaluate`, `wait`, `snapshot`, `capture` and
   `close`. The CLI, CDP, MCP and WebDriver all use them.
4. **JavaScript callbacks.** Only handles, bytes and status codes cross the boundary.

## Proposed gates

G0 and G1 run in parallel, and G2 follows. G3 and G4 then run in parallel, and G5 is last.

"Baseline" means Obscura 0.3.0 on the same machine and fixtures. "Stop" means pausing that
work to report the evidence and reconsider the plan.

### G0. Static baseline

Exit when all of these hold.

- `make check` passes on macOS arm64, Linux x86-64 and Linux arm64.
- Every `make parity` fixture matches byte for byte or is listed as a known difference with
  a reason.
- Every SSRF fixture is blocked, including mixed DNS answers and redirects.
- Benchmark results are recorded for each platform.

### G1. V8 and HTML5

Exit when all of these hold on macOS arm64 and Linux x86-64.

- The prototype's tests pass from a clean checkout with a pinned V8.
- 10,000 context create and destroy cycles add less than 5% resident memory after the first
  1,000.
- 1,000,000 callbacks finish without a crash, with a median round trip under 1 µs.
- An endless script stops within 100 ms of its deadline in 1,000 of 1,000 runs, and the
  isolate still works afterwards.
- A script that exhausts its memory limit ends only its own page, in 100 of 100 runs.
- 16 isolates run at once for 10 minutes without a crash or a thread failure.
- The parser passes 99% of a pinned `html5lib-tests` tree-construction suite with scripting
  off, and 10 million fuzz inputs cause no crash or hang.

Stop if two different designs fail the V8 checks on either platform. The choices would then
be QuickJS-ng with reduced parity, waiting for Blood, or keeping the static tool.

### G2. Pages with JavaScript

Exit when all of these hold.

- On a pinned Web Platform Tests subset for DOM, HTML, URL, fetch and encoding, we pass 95%
  of the tests the baseline passes.
- 95% of live-page fixtures match the baseline.
- `fetch --eval` takes at most 1.5 times the baseline's time and peak memory.
- 1,000 navigations in a row finish without a crash and add under 10% memory after the first
  100.

Stop if time or memory is still over 3 times the baseline after profiling, or if a Blood
ownership bug corrupts memory and cannot be contained.

### G3. Automation

Exit when all of these hold.

- Pinned Puppeteer and Playwright suites pass 98% of what the baseline passes.
- Every CDP method in the manifest has a test. An unsupported method returns a protocol
  error and never a false success.
- 128 connections run for an hour without a crash or any cookie or storage leak between them.
- Every MCP tool passes its contract test on both transports.

### G4. Rendering

Exit when all of these hold.

- 90% of rendering fixtures differ from the baseline in at most 1% of pixels at 1280×720 with
  pinned fonts. A pixel differs when any channel is off by more than 8.
- 95% of measured elements are within 1 CSS pixel of the baseline.
- The median screenshot takes at most 2 times the baseline's time.

Stop if block, inline and flex layout pass under 70% of their fixtures after the first full
implementation. The browser can ship without rendering while that work is planned again.

### G5. Full parity

Exit when all of these hold.

- Every manifest row passes or is listed as an exclusion with a reason.
- Default speed and memory are at most 1.25 times the baseline.
- No critical or high security finding is open. TLS verification, SSRF, file access and
  token checks have adversarial tests.
- Install, upgrade and rollback work on all three platforms.

Call Ichor a replacement for Obscura only after G5.

### At any time

- Stay on the last working Blood version if two attempts to upgrade fail.
- Pause feature work for a reproducible memory-safety bug, TLS bypass or SSRF bypass.

## Tests and benchmarks

| Command | Contract |
| --- | --- |
| `make setup` | Installs the pinned, checksummed Blood toolchain and packages |
| `make check` | Compiles, lints and tests on loopback, without the internet |
| `make parity OBSCURA=/absolute/path` | Compares output with a local Obscura binary |

- A bug fix starts with a test that fails for the original reason and stays in the
  regression gate. [tests/regressions.json](tests/regressions.json) lists 12 required tests,
  5 in Blood and 7 for the CLI. `make check` adds any new Blood or CLI test failure to that
  list, and the test must run and pass from then on.
- Comparisons are byte for byte. Normalize only named, unstable fields such as ports and
  dates.
- `make check` uses expected values stored in the repository, so it never runs the oracle.
- Fuzz every parser of outside data, including HTML, CSS, URLs, cookies, WebSocket frames and
  JavaScript callback arguments.

Benchmark as the work goes, not only at the gates. The harness checks that both programs
produce the expected bytes before it reports a time.

- Run it before and after any change to fetching, parsing, output or startup.
- Keep raw samples with the machine, versions and commit.
- Add cases as features land. Good next ones are peak memory, `--eval`, navigation over CDP
  and screenshots.

[benchmarks/README.md](benchmarks/README.md) explains the method, the results and their limits.
Ichor has no JavaScript engine or editable DOM yet, so it does less work than Obscura. A faster
static run does not make it a faster browser. Use the results to see what each feature costs.

## Next work

1. Track F runs `make parity` and the benchmark on Linux and starts the manifest.
2. Track C gives the prototype a pinned V8, runs it on Linux, then tests many isolates.
3. Track A builds the HTML5 parser and settles the DOM contract.
4. Track B adds cookies, proxies and more encodings.
5. The project still needs a license file.

## Field research

View counts come from public X pages read on 2026-12-31, and they change over time.

| Post | Views | What it shows |
| --- | ---: | --- |
| [Blood asks which first-party libraries to prioritize](https://x.com/blood_lang/status/2138027972590444895) | 188.5K | The team wants input. Visible replies ask for GPU, networking, FFmpeg and three.js. |
| [Blood shares a launcher called Switchblade](https://x.com/blood_lang/status/2137776257266036954) | 86.8K | A small, fast, open-source app gets attention. |
| [Blood shares a graphics and audio demo](https://x.com/blood_lang/status/2138436087542608118) | 62.4K | So does a visual demo. |
| [dax lists games, audio, backends, websites and video](https://x.com/thdxr/status/2138705344889069863) | 48K | The ambition is for the standard library to cover everything. |

**Views measure attention, not demand.** Three of the posts come from the language's own
account. X shows only some replies when signed out, and none of the captured ones ask for a
browser. The posts suggest that a real Blood application could interest this audience. They
do not show that people want this one.

The last post also carries a risk, because first-party packages may come to overlap with
ours. Check the package list at each Blood upgrade, and delete our version when theirs passes
our tests.

### The other Ichor

[AdarshJ173's Ichor](https://github.com/AdarshJ173/ichor) is also a browser project in Blood. It
is a desktop browser for Linux whose README calls it "day one" software. Its window, tabs and
address bar are Blood, and the system's WebKitGTK draws the pages.

| | AdarshJ173's Ichor | This Ichor |
| --- | --- | --- |
| For | People browsing on a Linux desktop | Scripts, scrapers and agents |
| Page engine | WebKitGTK | Original Blood, with V8 for JavaScript (planned) |
| Interface | A window | A CLI now, with CDP and MCP planned |

This project is not the first browser in Blood and should not claim to be. What sets it apart is
headless automation and its own DOM, network, layout and protocol code. The two projects share a
name, so the README says which one this is. Link to the full repository path wherever they could
be confused, and check that a package name is free before publishing.
