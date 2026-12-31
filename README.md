<img src="assets/ichor.svg" alt="" width="96">

# Ichor

**The blood of the gods, put to work on the web.**

Ichor fetches web pages, extracts their content and serves static pages to scripts and agents. It
is written in [Blood](https://github.com/anomalyco/blood).

Ichor is the blood of the gods. In [*Iliad* 5](https://www.theoi.com/Text/HomerIliad5.html)
it flows when Diomedes wounds Aphrodite. The mark is a drop of it, cut into a Greek helmet.

> [!WARNING]
> **Ichor does not replace [Obscura](https://github.com/h4ckf0r0day/obscura) yet.** It does not run
> JavaScript from web pages. Commands marked "new" below are being integrated, and the full test
> suite has not yet passed with all of them together. The [plan](PLAN.md) lists what is missing.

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

| Command | What it does | Status |
| --- | --- | --- |
| `fetch` | Loads one page, or HTML from stdin | Tested, with new options |
| `scrape` | Loads several pages at once and prints JSON Lines | Tested |
| `identity` | Saves named user agents | New |
| `worker` | Answers JSON commands on stdin, one per line | New |
| `mcp` | Serves static page tools over stdio or loopback HTTP | New |
| `serve` | Serves a subset of the Chrome DevTools Protocol (CDP) on loopback | New |
| `webdriver` | Serves a subset of WebDriver on loopback | New |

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
| `cookies` | Cookies the page set, as JSON (new) |

### New fetch options

```sh
./ichor fetch --obey-robots --selector h1 --dump text https://example.com
./ichor fetch --file urls.txt
./ichor fetch --screenshot page.png --width 1280 --height 720 https://example.com
```

- `--obey-robots` follows `robots.txt` on every redirect. It also works with `scrape`.
- `--selector` fails unless a CSS selector matches. It does not wait or filter the output.
- `--file` fetches each listed URL and prints a status line for each, without the page.
- `--screenshot` writes a PNG using the page's own `<style>` and `style` attributes. It does not load
  linked stylesheets, images or fonts.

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
and WebDriver servers can load pages and read their elements, but cannot run page scripts, take
screenshots or send input. The servers listen only on `127.0.0.1` and do not use access tokens, so
other programs on the same machine can reach them.

### Run trusted scripts

An opt-in build uses V8 to run inline scripts in HTML that you supply on stdin.

```sh
make live
.tools/ichor-live fetch --trusted-scripts --eval "document.title" - < page.html
```

It needs Homebrew's `node` on macOS or `libnode-dev` on Linux. Without `--eval`, it prints the changed
page. External scripts and modules do not run.

> [!CAUTION]
> Use this only with HTML you trust. The scripts run inside the Ichor process with no sandbox.
> Ichor refuses to run scripts from pages it fetches.

## Limits

Keep using Obscura when you need any of these:

- JavaScript on web pages, or waiting for content that a script adds.
- Clicking, typing or submitting forms.
- Screenshots that match a browser, or PDF.
- Proxies, saved cookies or logged-in sessions.
- Puppeteer or Playwright. Neither has been shown to work with Ichor's CDP subset.

Other limits:

- Pages can be up to 8 MiB. Every mode except `original` and `cookies` also needs UTF-8, Windows-1252 or
  Latin-1 text, and HTML nested no more than 128 levels deep.
- Badly formed HTML can come out differently from a browser's version. Use `original` when you need the
  exact markup.
- `fetch` and `scrape` report an HTTP error status, such as 404, as an error.
- Private network addresses are blocked. Use `--allow-private-network` only for targets you
  trust.
- Blood is pre-alpha, so expect breaking changes. HTTPS uses AWS-LC through a Blood wrapper
  that has not been audited separately.

## Develop

| Command | What it does |
| --- | --- |
| `make check` | Compiles, lints and tests without the internet, then prints feature coverage |
| `make setup-oracle` | Downloads the pinned Obscura 0.3.0 binary, used only for comparison |
| `make parity` | Compares output with Obscura |
| `make bench` | Times static pages against Obscura |
| `make check-live` | Builds and tests the opt-in V8 version |

`python3 tests/coverage.py` compares Ichor's features with Obscura's. A feature that Ichor lists is not
counted as matching unless its test result also agrees.

**Test status:** an earlier version with only `fetch` and `scrape` passed `make check` on Ubuntu 24.04
and macOS 15 in [hosted CI](https://github.com/HumanaizeAI/Ichor/actions/runs/53040678951). Results for the
combined version are pending on both systems.

The [static benchmark](benchmarks/results/baseline.html) also measured that earlier version. Results for
the combined version are planned at `benchmarks/results/integrated.html`. The
[benchmark guide](benchmarks/README.md) explains what the times cover. Known HTML differences are in
[tests/html_mismatches.py](tests/html_mismatches.py), and required regression tests are in
[tests/regressions.json](tests/regressions.json).

Read [AGENTS.md](AGENTS.md) before changing code, and [PLAN.md](PLAN.md) for what comes next.
