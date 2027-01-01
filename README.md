<img src="assets/ichor.svg" alt="" width="96">

# Ichor

**The blood of the gods, put to work on the web.**

Ichor is a headless browser written in [Blood](https://github.com/anomalyco/blood).
Use it to extract content, inspect documents and automate pages through a JSON worker, MCP, CDP or WebDriver.

Ichor is the blood of the gods. In [*Iliad* 5](https://www.theoi.com/Text/HomerIliad5.html)
it flows when Diomedes wounds Aphrodite. The mark is a drop of it, cut into a Greek helmet.

> [!WARNING]
> **Ichor does not replace [Obscura](https://github.com/h4ckf0r0day/obscura) yet.** The default build works
> on static pages and has no JavaScript engine. An [opt-in build](#run-trusted-scripts) runs scripts you trust,
> but not scripts from the public web. The [plan](PLAN.md) lists what is missing.

[AdarshJ173's Ichor](https://github.com/AdarshJ173/ichor) is a separate project with the same
name. It is a desktop browser for Linux, written in Blood, that draws pages with WebKitGTK. The
Ichor in this repository is a headless tool for scripts and agents.

## Get started

You need macOS 15 or later on Apple Silicon, or Linux on x86-64 or arm64. Install `make`,
`curl`, `shasum`, Python 3 and a C compiler. The compiler comes with Xcode Command Line Tools
on macOS, and Linux needs Clang 16 or later.

Run these commands from the repository root.

```sh
make setup
make build
./ichor fetch --dump markdown https://example.com
```

`make setup` downloads Blood 0.0.29 into `.tools/` and verifies its SHA-256 checksum.

## Commands

| Command | What it does |
| --- | --- |
| `fetch` | Loads one page, or HTML from stdin |
| `scrape` | Loads URLs concurrently and prints a report or JSON Lines |
| `identity` | Saves named user agents |
| `worker` | Answers JSON commands on stdin, one per line |
| `mcp` | Serves the Model Context Protocol over stdio or loopback HTTP |
| `serve` | Serves a subset of the Chrome DevTools Protocol (CDP) on loopback |
| `webdriver` | Serves a subset of WebDriver on loopback |

Run `./ichor --help` for all options.

### Extract content

```sh
./ichor fetch --dump links https://example.com
./ichor fetch --dump links --base-url https://example.com - < page.html
./ichor scrape --format text https://example.com https://example.org
./ichor scrape --dump text https://example.com https://example.org
```

Use `--base-url` to resolve relative links in HTML from stdin. A single `fetch` prints the page even on an
HTTP error such as 404. It warns on stderr unless you pass `-q`.

By default, `scrape` prints a JSON report with a result for each URL in input order. Check each result for
an `error`. Use `--format text` for a tab-separated report. Use `--dump` instead of `--format` to extract
content as JSON Lines. In this mode, a non-2xx response produces an error row and a failing exit status.

| `--dump` | Output |
| --- | --- |
| `html` | Parsed HTML (default) |
| `original` | The response body, byte for byte |
| `text` | Readable text |
| `markdown` | Markdown |
| `links` | Links and their text |
| `assets` | Scripts, styles, images and other files named in the HTML, as JSON Lines |
| `cookies` | Cookies the page set, as JSON |

### Fetch options

```sh
printf '<h1>Hello</h1>' | ./ichor fetch --selector h1 --dump text -
./ichor fetch --obey-robots --dump text https://example.com
./ichor fetch --file urls.txt
./ichor fetch --screenshot page.png --width 1280 --height 720 https://example.com
```

- `--obey-robots` checks `robots.txt` on every redirect. It also works with `scrape`.
- On a static page, `--selector` fails if no element matches. It leaves the output intact.
- `--file` reads one URL per line. Use `--file -` for a list on stdin. It prints one JSON status record
  per URL and never runs page scripts. Both the status records and scrape reports include the input URLs.
  Keep them private if the URLs contain sensitive data.
- `--concurrency` sets how many URLs `scrape` or `fetch --file` can load at once.
- `--screenshot` writes a PNG using the page's own `<style>`, `style` attributes and `data:` images.
  Add `--dump` or `--output` to get the page's content too.
- `--wait` delays output by up to 300 seconds. `--wait-until` accepts `load`, `domcontentloaded` and
  `networkidle`. Static pages reach all three on parsing. For content added by scripts, use a
  [trusted page](#run-trusted-scripts) and wait for a selector.

### Save a user agent

```sh
./ichor identity profiles
./ichor identity add work --user-agent "ExampleBot/1.0"
./ichor identity show work
./ichor fetch --identity work https://example.com
```

Use `identity add NAME --profile N` to choose a listed profile's user agent. An explicit `--user-agent`
takes precedence. Replacing a name requires `--force`. Settings live in
`~/.config/ichor/identities/NAME/identity.json`. An absolute `XDG_CONFIG_HOME` replaces `~/.config`.
An identity does not restore logins or reproduce a browser's network fingerprint.

### Connect other programs

The HTTP servers bind to `127.0.0.1` without access tokens. Any local program can connect, including
when you allow private requests or enable trusted scripts. Use them only on a machine you control.

```sh
printf '%s\n' '{"cmd":"navigate","url":"https://example.com"}' '{"cmd":"title"}' | ./ichor worker
./ichor mcp
./ichor mcp --http --port 3000
./ichor serve --port 9222
./ichor webdriver --port 4444
```

Run each service separately. The default build works with static documents.

| Interface | How to use it |
| --- | --- |
| [Worker](tests/worker.py) | Send one JSON command per line. `navigate` returns the final URL, title and status, including 404. `dump_html` returns the root element without a doctype. `dump_text` returns body text, including whitespace and script source. Use `close` to reset the page or `shutdown` to exit. |
| [MCP](tests/mcp.py) | Connect over stdio or at `http://127.0.0.1:3000/mcp`. Use `tools/list` to see the available tools. `--slim` shortens that list. Navigate tabs, inspect forms, extract content, take screenshots or call `browser_pdf`. |
| [CDP](tests/server.py) | Discover targets at `http://127.0.0.1:9222/json/list` and commands at `/json/protocol`. Inspect or edit the DOM, read layout and accessibility data, capture PNGs or call `Page.printToPDF`. Both builds support selected network controls and request interception. |
| [WebDriver](tests/webdriver.py) | Create a session at `POST /session` on port 4444. Each session can open, switch and close windows. Navigate, find elements, read properties and CSS, inspect bounds or take a screenshot. |

MCP tabs in one session share cookies. Separate clients have separate sessions. Use `browser_storage_state`
and `browser_set_storage_state` to transfer cookies and origin storage explicitly. Protect that JSON like
a login credential. CDP cookies belong to a browser context.

### Run trusted scripts

An opt-in build, `.tools/ichor-live`, adds the V8 JavaScript engine. It runs scripts only in HTML you pass
on stdin, or on pages from one local address that you name.

> [!CAUTION]
> Use it only with pages you wrote or trust. Scripts run inside the Ichor process with no operating system
> sandbox, and the time and memory limits do not contain a hostile script.

#### Build it

```sh
make live
```

This needs Homebrew's `node` on macOS (`brew install node`). The build script also accepts `libnode-dev` on
Linux, but that is untested.

On Apple Silicon, use this command for an optimized build with a pinned copy of V8.

```sh
make live LIVE_FLAGS="--release --static-v8"
```

This needs `cargo` (`brew install rust`) and, for the first build, a network connection. It does not need
`node`. The script downloads V8 15.8 from the Deno project's
[rusty_v8 158.1.0](https://github.com/denoland/rusty_v8/releases/tag/v158.1.0) and compiles `temporal_capi`
0.2.3, which V8 uses for dates and times. It checks both against pinned SHA-256 hashes and keeps the
result in `.tools/`.

#### Run scripts in HTML from stdin

```sh
.tools/ichor-live fetch --trusted-scripts --eval "document.title" - < page.html
```

Without `--eval`, it prints the changed page. Only inline scripts run here, and nothing is loaded over the
network. The heap limit is 512 MiB.

#### Run a trusted local page

Use only an HTTP server you control. The live build requires both `--allow-private-network` and
`--trusted-origin http://127.0.0.1:PORT`. The origin has no path or trailing slash. Ichor rejects
`localhost`, HTTPS and wildcards. It checks the final URL after redirects. A page on another port
can load as a static document, but it cannot run scripts or accept `evaluate`.

For a local example, start a server in one terminal.

```sh
site=$(mktemp -d)
printf '%s\n' '<title>Before</title><p>Hello</p><script>document.title="After"</script>' > "$site/index.html"
python3 -m http.server 8000 --bind 127.0.0.1 --directory "$site"
```

In another terminal, run these commands from the repository root. `fetch` prints `After`.
The worker returns the changed title, then `Hello` and `bye` in separate JSON replies.

```sh
origin=http://127.0.0.1:8000
.tools/ichor-live fetch --allow-private-network --trusted-origin "$origin" --eval document.title "$origin/"
printf '%s\n' '{"cmd":"navigate","url":"http://127.0.0.1:8000/"}' \
  '{"cmd":"evaluate","expression":"document.querySelector(\"p\").textContent"}' \
  '{"cmd":"shutdown"}' | .tools/ichor-live worker --allow-private-network --trusted-origin "$origin"
```

On trusted HTML, `fetch --selector` waits for a match and warns if it times out. Set the limit with
`--wait` in seconds. The default selector limit is five seconds. Without a selector, `--wait` lets
timers run for the requested interval. `scrape --eval` records each result in its report.
`--file`, `--dump original` and `--dump cookies` skip page scripts.

#### Keep a page live over CDP, WebDriver or MCP

With the same local server running, start one of these services. Point your client at the service
port and navigate to `http://127.0.0.1:8000/`.

```sh
.tools/ichor-live serve --port 9222 --allow-private-network --trusted-origin "$origin"
.tools/ichor-live webdriver --port 4444 --allow-private-network --trusted-origin "$origin"
.tools/ichor-live mcp --http --port 3000 --allow-private-network --trusted-origin "$origin"
```

The page keeps its variables and DOM between commands. Navigation, reload or closing the page ends
that script session. Stop the services and the example HTTP server with Ctrl+C when you finish.

- **CDP** supports `Runtime.evaluate`, `awaitPromise`, `Runtime.callFunctionOn`, object handles and
  property inspection on live pages. An awaited promise has a ten-second time limit. Use mouse and key events or `Input.insertText` for input.
  Look up nodes again if a change invalidates their IDs. On trusted pages, interception, URL blocking, extra headers
  and user-agent overrides also apply to script requests. Scripts stay on their original loopback origin.
- **WebDriver** adds synchronous script execution, clicks, typing, clearing fields, implicit waits
  and shadow-root queries on trusted pages.
- **MCP** adds clicks, form filling, keys, scrolling, evaluation, waits for page changes and console
  messages. Inspect requests with `browser_network_requests`. Omit `--http --port 3000` for stdio.

Classic external scripts and page `fetch()` calls use same-origin GET requests without cookies or
redirects. Each response must be UTF-8 text within the page size limit. Timers advance when Ichor
processes commands or waits for work. They do not run continuously in the background.

The V8 heap limit is 128 MiB per live page. Both script modes disable TurboFan so deadlines can
interrupt loops. Neither mode isolates page code from the Ichor process. The
[macOS process isolation experiment](experiments/isolation/README.md) runs separately.

## Limits

- Public pages remain static. Live pages lack module scripts, `XMLHttpRequest`, cross-origin
  `fetch()`, POST form submission and full frame support.
- CDP and WebDriver implement subsets. CDP lacks isolated script worlds and full event coverage.
  Wheel events reach listeners without scrolling the viewport. Do not assume every Playwright or
  Puppeteer call works because the client connects.
- Screenshots and PDFs use Ichor's layout engine. Linked stylesheets, remote images and web fonts
  do not contribute to the rendered page. Trusted MCP pages can request stylesheets and images
  for the network log.
- There is no proxy configuration or automatic persistent login profile. A single fetch keeps
  cookies for its redirect chain and sends them back only to the exact host.
- Pages can be up to 8 MiB. Parsed output requires UTF-8, Windows-1252 or Latin-1 text and HTML
  nested no more than 128 levels deep. The [malformed HTML fixtures](tests/html_mismatches.py)
  cover selected cases. Full HTML5 conformance remains unmeasured.
- Private network addresses are blocked by default. Grant access only to trusted targets.
  Blood is pre-alpha. HTTPS uses AWS-LC through a Blood wrapper that has not been audited separately.

## Develop

| Command | What it checks |
| --- | --- |
| `make check` or `make lint` | Default build, lint, Blood tests, loopback suites, malformed HTML fixtures, benchmark self-tests and the recorded static contract. Requires Node 22 or later. |
| `make check-live` | Separate V8 build, native live tests, live integration suites and the trusted contract. Requires Node even with `LIVE_FLAGS=--static-v8`. |
| `make setup-oracle` | Installs the pinned Obscura 0.3.0 binary for comparisons. |
| `make parity` | Compares selected static CLI outputs directly with that binary. |
| `make bench` | Times static pages against Obscura. |

After `make build` and `make live`, inspect each build's coverage.

```sh
CLI_BIN=./ichor python3 tests/coverage.py --full
CLI_BIN=.tools/ichor-live python3 tests/coverage.py --trusted-live --full
```

The [recorded contract](tests/obscura.json) distinguishes commands and methods a build offers from
cases that produce the expected result. Both builds must retain `verified` entries. The trusted run
also requires `verified_live`. Check `missing`, `different` and `not_measured` even when the gate passes.

The [test runner](scripts/gate.py) records failing tests in [tests/regressions.json](tests/regressions.json).
Keep the entries with the fix. Required tests must exist and pass. See the [plan](PLAN.md#tests)
for CI coverage and the [earlier hosted run](https://github.com/HumanaizeAI/Ichor/actions/runs/53046977801)
for results before the live-page work.

**Speed goal:** a median at least 100 times faster than Obscura 0.3.0 on every comparable workload, with
results checked to be equivalent. Cold and warm times are reported separately, each with its p95.
**Ichor does not meet this goal yet.** The [plan](PLAN.md#speed-goal) has the rules.

To time repeated questions about pages of 1,000, 6,000 and 24,000 records, run these one at a time on an
idle machine. They need Node 22 or later. The [query chart](benchmarks/results/queries.html) shows the latest
saved results for all three sizes.

```sh
make setup setup-oracle
.tools/blood/blood --frozen build --release --offline -o .tools/bench
node benchmarks/queries.cjs --runs 7 --records 1000 --json benchmarks/results/queries-1000.json
node benchmarks/queries.cjs --runs 7 --records 6000 --json benchmarks/results/queries-6000.json
node benchmarks/queries.cjs --runs 7 --records 24000 --json benchmarks/results/queries-24000.json
node benchmarks/report.cjs benchmarks/results/queries-{1000,6000,24000}.json > benchmarks/results/queries.html
```

Compare [Chromium, Chrome, Lightpanda, Obscura and Ichor](benchmarks/results/standings.html), [18 tasks against Obscura](benchmarks/results/comparison.html), [large catalog lookups](benchmarks/results/catalog/index.html) and [individual timing phases](benchmarks/profiling.md).

`make bench-browser` runs six suites: static CDP, live CDP, local JavaScript, HTTP, queries and load. The
[browser chart](benchmarks/results/browser.html) shows the suites saved in its last run.

**Other benchmarks:** see the [static page chart](benchmarks/results/integrated.html) and the
[screenshot data](benchmarks/results/render.json). Both were run on one busy Mac.
The static cases also ran on [hosted Linux](benchmarks/results/ubuntu-96d5e1d.json). The guides for
[static pages](benchmarks/README.md) and [screenshots](benchmarks/render.md) explain the limits. The
[automation guide](benchmarks/automation.md) covers the six suites.

Read [AGENTS.md](AGENTS.md) before changing code, and [PLAN.md](PLAN.md) for what comes next.
