<img src="assets/ichor.svg" alt="" width="96">

# Ichor

**The blood of the gods, put to work on the web.**

Ichor fetches web pages, extracts their content and serves static pages to scripts and agents. It
is written in [Blood](https://github.com/anomalyco/blood).

Ichor is the blood of the gods. In [*Iliad* 5](https://www.theoi.com/Text/HomerIliad5.html)
it flows when Diomedes wounds Aphrodite. The mark is a drop of it, cut into a Greek helmet.

> [!WARNING]
> **Ichor does not replace [Obscura](https://github.com/h4ckf0r0day/obscura) yet.** It works on static
> pages and does not run JavaScript from the web. The [plan](PLAN.md) lists what is missing.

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
page scripts or send input.

Playwright can connect with `connectOverCDP`, open a page and go to `http:` and `data:` URLs.
`page.title()` and other calls that run scripts in the page do not work.

The servers listen only on `127.0.0.1` and do not use access tokens, so other programs on the same
machine can reach them.

### Run trusted scripts

An opt-in build uses V8 to run inline scripts in HTML that you supply on stdin.

```sh
make live
.tools/ichor-live fetch --trusted-scripts --eval "document.title" - < page.html
```

It needs Homebrew's `node` on macOS. The build script also accepts `libnode-dev` on Linux, but that is
untested. Without `--eval`, it prints the changed page. External scripts and modules do not run.

V8's heap is limited to 512 MiB. Its TurboFan compiler is off so that time limits stop endless loops,
which can make long scripts slower.

> [!CAUTION]
> Use this only with HTML you trust. The scripts run inside the Ichor process with no sandbox.
> Ichor refuses to run scripts from pages it fetches.

## Limits

Keep using Obscura when you need any of these:

- JavaScript on web pages, or waiting for content that a script adds.
- Clicking, typing or submitting forms.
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
| `make check-live` | Builds and tests the opt-in V8 version. Needs `node`. |
| `make setup-oracle` | Downloads the pinned Obscura 0.3.0 binary, used only for comparison |
| `make parity` | Compares output with Obscura |
| `make bench` | Times static pages against Obscura |

When a test fails, the gate adds it to [tests/regressions.json](tests/regressions.json). From then on it
must exist and pass, and hosted CI rejects a change that removes it from the list.

**Test status:** commit `896b47e` passed `make check` on Ubuntu 24.04 and macOS 15, `make parity` on
Ubuntu and `make check-live` on macOS, all in [hosted CI](https://github.com/HumanaizeAI/Ichor/actions/runs/53044714075).

All 37 recorded outputs for badly formed HTML match Obscura 0.3.0. They are in
[tests/html_mismatches.py](tests/html_mismatches.py) and cover chosen cases, not all of HTML5.
`python3 tests/coverage.py` lists which Obscura features are still missing.

**Benchmarks:** see the [static page chart](benchmarks/results/integrated.html) and the
[screenshot data](benchmarks/results/render.json). Both were run on one busy Mac.
The static cases also ran on [hosted Linux](benchmarks/results/ubuntu-96d5e1d.json). The guides for
[static pages](benchmarks/README.md) and [screenshots](benchmarks/render.md) explain the limits. The
[automation guide](benchmarks/automation.md) covers browser, load, runtime and HTTP benchmarks.

Read [AGENTS.md](AGENTS.md) before changing code, and [PLAN.md](PLAN.md) for what comes next.
