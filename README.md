<img src="assets/ichor.svg" alt="" width="96">

# Ichor

**The blood of the gods, put to work on the web.**

Ichor fetches web pages, extracts their content and serves static pages to scripts and agents. It
is written in [Blood](https://github.com/anomalyco/blood).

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
| `scrape` | Loads several pages at once and prints JSON Lines |
| `identity` | Saves named user agents |
| `worker` | Answers JSON commands on stdin, one per line |
| `mcp` | Serves static page tools over stdio or loopback HTTP |
| `serve` | Serves a subset of the Chrome DevTools Protocol (CDP) on loopback |
| `webdriver` | Serves a subset of WebDriver on loopback |

Run `./ichor --help` for all options.

### Extract content

```sh
./ichor fetch --dump links https://example.com
./ichor fetch --dump links --base-url https://example.com - < page.html
./ichor scrape --dump text https://example.com https://example.org
```

`--base-url` makes relative links absolute when HTML comes from stdin. `scrape` prints results in the
order given.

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

- `--obey-robots` follows `robots.txt` on every redirect. It also works with `scrape`.
- `--selector` fails unless a CSS selector matches. It does not wait or filter the output.
- `--file` fetches each listed URL and prints a status line for each, without the page.
- `--screenshot` writes a PNG using the page's own `<style>` and `style` attributes. It draws
  images embedded as `data:` URLs, but does not load linked stylesheets, images or fonts.
  Add `--dump` or `--output` to get the page's content too.
- `--wait` pauses for 0 to 300 seconds after the page loads. `--wait-until` accepts `load`,
  `domcontentloaded` or `networkidle`, which a static page reaches as soon as it is parsed. Neither one
  makes scripts run.

Cookies last for one fetch and return only to the exact host that set them.

### Save a user agent

```sh
./ichor identity add work --user-agent "ExampleBot/1.0"
./ichor fetch --identity work https://example.com
```

An identity is only a name and a `User-Agent` value, stored in `~/.ichor/identities.json`. It does not
save cookies or logins, or change anything else that a site can see.

### Connect other programs

```sh
printf '%s\n' '{"cmd":"navigate","url":"https://example.com"}' '{"cmd":"title"}' | ./ichor worker
./ichor mcp
./ichor mcp --http --port 3000
./ichor serve --port 9222
./ichor webdriver --port 4444
```

MCP over HTTP is at `http://127.0.0.1:3000/mcp`. All of these commands work on static pages. The CDP
and WebDriver servers can load pages, read their elements and take PNG screenshots. They cannot run
page scripts or send input, except on [trusted pages in the opt-in build](#keep-a-page-live-over-cdp).

Playwright can connect with `connectOverCDP`, open a page and go to `http:` and `data:` URLs.
`page.title()` and other calls that run scripts in the page do not work.

The servers listen only on `127.0.0.1` and do not use access tokens, so other programs on the same
machine can reach them.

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

On a Mac with Apple Silicon, you can link a pinned V8 into an optimized build instead:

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

#### Keep a page live over CDP

Serve your page on `127.0.0.1`, then name that exact address:

```sh
python3 -m http.server 8000 --bind 127.0.0.1 --directory site
```

```sh
# In another terminal
.tools/ichor-live serve --port 9222 --allow-private-network --trusted-origin http://127.0.0.1:8000
```

Connect a CDP client to port 9222 and open `http://127.0.0.1:8000/`. The page keeps its scripts, variables and
DOM between commands until it navigates, reloads or closes. You can:

- run code with `Runtime.evaluate`, and see its changes in later DOM reads and screenshots
- wait for a promise by setting `awaitPromise` in `Runtime.evaluate`
- send mouse moves, clicks and wheel events with `Input.dispatchMouseEvent`
- send keys with `Input.dispatchKeyEvent`, or insert text into the focused field with `Input.insertText`

Wheel events reach the page's listeners but do not scroll. Keys fire their events, and text, Enter, Tab,
Backspace and Delete also act on the focused element. Arrow keys do not move the caret.

**What is trusted.** `--trusted-origin` accepts only `http://127.0.0.1:PORT`, and it needs
`--allow-private-network`. `localhost`, HTTPS and other addresses are rejected. Pages from any other origin,
including one reached by a redirect, still load as static pages. While the server runs, any program on your
machine can connect and run code in a trusted page.

**What a page can load.** Classic external scripts and `fetch()` use GET, on the page's own origin only.
Redirects, other methods and cookies are not supported. Each file must be UTF-8 text of at most 8 MiB.

**What does not work yet:**

- Module scripts, `XMLHttpRequest`, and form submission with POST
- Scrolling, and editing `commands` such as `selectAll` in key events
- Running functions with `Runtime.callFunctionOn`, and running scripts in isolated worlds
- Objects and arrays from `Runtime.evaluate`, unless you set `returnByValue`
- Timers between commands. Those that are due run with the next command, or while a promise is awaited.

Each command, including its downloads, has 10 seconds. An awaited promise that has not settled after
10 seconds returns an error. Other clients can use the page while it waits. A page's heap limit is 128 MiB, and up to 64 pages can
be open. When a script changes the page, DOM node IDs change, so look elements up again.

Both modes turn off V8's TurboFan compiler so that time limits can stop endless loops. This can make long
scripts slower.

## Limits

Keep using Obscura when you need any of these:

- JavaScript on public web pages, or waiting for content that a script adds.
- Clicking, typing or submitting forms on any page other than a [trusted local one](#keep-a-page-live-over-cdp).
- Screenshots that match a browser, or PDF.
- Proxies, saved cookies or logged-in sessions.
- Puppeteer, or Playwright beyond the basic navigation described above.

Other limits:

- Pages can be up to 8 MiB. Every mode except `original` and `cookies` also needs UTF-8, Windows-1252 or
  Latin-1 text, and HTML nested no more than 128 levels deep.
- Badly formed HTML can still come out differently from a browser's version, because the parser has not
  been run against a full HTML5 test suite. Use `original` when you need the exact markup.
- `fetch` and `scrape` report an HTTP error status, such as 404, as an error.
- Private network addresses are blocked. Use `--allow-private-network` only for targets you
  trust.
- Blood is pre-alpha, so expect breaking changes. HTTPS uses AWS-LC through a Blood wrapper
  that has not been audited separately.

## Develop

| Command | What it does |
| --- | --- |
| `make check` or `make lint` | Compiles, lints and runs every offline test. Both names run the same gate. Needs Node 22 or later. |
| `make check-live` | Builds and tests the opt-in V8 version, including its native Blood tests and live pages over CDP. Needs `node`, even with `LIVE_FLAGS=--static-v8`. |
| `make setup-oracle` | Downloads the pinned Obscura 0.3.0 binary, used only for comparison |
| `make parity` | Compares output with Obscura |
| `make bench` | Times static pages against Obscura |

When a test fails, the gate adds it to [tests/regressions.json](tests/regressions.json). From then on it
must exist and pass, and hosted CI rejects a change that removes it from the list.

**Test status:** commit `b3815a0` passed `make check` on Ubuntu 24.04 and macOS 15, `make parity` on
Ubuntu and `make check-live` on macOS, all in [hosted CI](https://github.com/HumanaizeAI/Ichor/actions/runs/53046977801).
That run came before live pages over CDP and the static V8 build, so it covers neither. The tests for live pages
are in [tests/session.py](tests/session.py).

All 37 recorded outputs for badly formed HTML match Obscura 0.3.0. They are in
[tests/html_mismatches.py](tests/html_mismatches.py) and cover chosen cases, not all of HTML5.
`python3 tests/coverage.py` lists which Obscura features are still missing.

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

`make bench-browser` runs six suites: static CDP, live CDP, local JavaScript, HTTP, queries and load. The
[browser chart](benchmarks/results/browser.html) shows the suites saved in its last run.

**Other benchmarks:** see the [static page chart](benchmarks/results/integrated.html) and the
[screenshot data](benchmarks/results/render.json). Both were run on one busy Mac.
The static cases also ran on [hosted Linux](benchmarks/results/ubuntu-96d5e1d.json). The guides for
[static pages](benchmarks/README.md) and [screenshots](benchmarks/render.md) explain the limits. The
[automation guide](benchmarks/automation.md) covers the six suites.

Read [AGENTS.md](AGENTS.md) before changing code, and [PLAN.md](PLAN.md) for what comes next.
