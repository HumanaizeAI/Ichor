<img src="assets/ichor.svg" alt="" width="96">

# Ichor

**The blood of the gods, put to work on the web.**

Ichor fetches web pages and extracts their content from the command line. It is written in
[Blood](https://github.com/anomalyco/blood).

Ichor is the blood of the gods. In [*Iliad* 5](https://www.theoi.com/Text/HomerIliad5.html)
it flows when Diomedes wounds Aphrodite. The mark is a drop of it, cut into a Greek helmet.

> [!WARNING]
> **Ichor is an early tool for static pages.** JavaScript, CSS and screenshots are not supported
> yet. The [plan](PLAN.md) is to grow it into a full rewrite of
> [Obscura](https://github.com/h4ckf0r0day/obscura). Keep using Obscura for pages that need a
> browser.

[AdarshJ173's Ichor](https://github.com/AdarshJ173/ichor) is a separate project with the same
name. It is a desktop browser for Linux, written in Blood, that draws pages with WebKitGTK. The
Ichor in this repository is a command-line tool for scripts and agents.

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

## Use

List a page's links. Each line has the URL, a tab and the link text.

```sh
./ichor fetch --dump links https://example.com
```

Read HTML from a file. `--base-url` makes relative links absolute.

```sh
./ichor fetch --dump links --base-url https://example.com - < page.html
```

Fetch several pages at once and print one JSON object per line, in the order given.

```sh
./ichor scrape --dump text https://example.com https://example.org
```

| `--dump` | Output |
| --- | --- |
| `html` | Parsed HTML (default) |
| `original` | The response body, byte for byte |
| `text` | Readable text |
| `markdown` | Markdown |
| `links` | Links and their text |
| `assets` | Scripts, styles, images and other files named in the HTML, as JSON Lines |

Run `./ichor --help` for all options.

## Limits

- Content that a page adds with JavaScript is missing from the output.
- Pages can be up to 8 MiB. Every mode except `original` also needs UTF-8, Windows-1252 or
  Latin-1 text, and HTML nested no more than 128 levels deep.
- Badly formed HTML can come out differently from a browser's version. Overlapping tags, nested links
  and stray text in tables are the main cases. `html` output also drops comments and lowercases
  SVG names such as `viewBox`. Use `original` when you need the exact markup.
- An HTTP error status, such as 404, is reported as an error.
- Private network addresses are blocked. Use `--allow-private-network` only for targets you
  trust.
- Cookies, proxies, CDP, Puppeteer, Playwright and MCP are not supported.
- Blood is pre-alpha, so expect breaking changes. HTTPS uses AWS-LC through a Blood wrapper
  that has not been audited separately.

## Develop

```sh
make check
make parity OBSCURA=/absolute/path/to/obscura
```

`make check` compiles, lints and tests without using the internet. `make parity` compares
output with an Obscura 0.3.0 binary that you supply. Obscura is used only for comparison and
is never part of Ichor.

`make check` passes on Ubuntu 24.04 and macOS 15 in [hosted CI](https://github.com/HumanaizeAI/Ichor/actions/runs/53040678951). `make parity` has passed
locally on macOS arm64. Known differences from Obscura on
badly formed HTML are recorded in [tests/html_mismatches.py](tests/html_mismatches.py), and
required regression tests are listed in [tests/regressions.json](tests/regressions.json).

The [benchmark guide](benchmarks/README.md) explains how to compare speed and read the
[latest chart](benchmarks/results/baseline.html). Download the chart to view it in a browser.

The [V8 prototype](experiments/v8/README.md) runs JavaScript from Blood and has its own timings.
It is separate from the `ichor` command.

Read [AGENTS.md](AGENTS.md) before changing code, and [PLAN.md](PLAN.md) for what comes next.
