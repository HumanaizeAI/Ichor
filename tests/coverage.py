#!/usr/bin/env python3
"""Parity inventory: what Obscura 0.3.0 offers, what this Ichor build advertises, what it matches.

Prints one JSON summary. Set CLI_BIN to test another build. Everything runs on loopback.

Advertised means the feature appears in --help, tools/list or a protocol probe. Behavioral means
a case in tests/obscura.json gives the same result as Obscura. Neither implies the other.

Exits 1 only when an ID in "verified" is lost, the self-check fails, or --oracle finds the
recorded reference stale.
Everything else missing is reported and does not fail. Move IDs from "promotable" to "verified"
by hand once a feature is finished.

--full     list every ID instead of counts for the long areas
--oracle   also check the recorded reference and results against a real Obscura binary
--refresh  rewrite the recorded reference and results from that binary
--self-check  only test the comparison and the verified floors, without any binary. Every run does this first
--trusted-live  let Ichor run the scripts of the fixture origin, for the V8 build. Its score is separate and
           it must also keep the IDs in "verified_live". Obscura always gets the plain commands
"""
import argparse
import base64
import contextlib
import http.client
import json
import os
import pathlib
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
REFERENCE = ROOT / "tests/obscura.json"
ORACLE = ROOT / ".tools/obscura/obscura"
LIMIT = 5  # Seconds any child process or server probe may take.
EVENT_LIMIT = 2  # Seconds to wait for a CDP event. On loopback Obscura sends every recorded one far sooner.
BUDGET = time.monotonic() + 120  # After this every remaining process is stopped at once.
TRUSTED = ("fetch", "scrape", "mcp", "serve", "webdriver", "worker")  # Commands that take --trusted-origin.

# Verified IDs, kept here too so that editing tests/obscura.json alone cannot drop one.
FLOOR = {
    "case:cdp browser version",
    "case:cdp detach",
    "case:cdp dom query",
    "case:cdp history",
    "case:cdp history static",
    "case:cdp screenshot",
    "case:cdp targets",
    "case:cdp viewport image",
    "case:fetch blocks private network",
    "case:fetch dump assets",
    "case:fetch dump cookies",
    "case:fetch dump html",
    "case:fetch dump links",
    "case:fetch dump markdown",
    "case:fetch dump original",
    "case:fetch dump text",
    "case:fetch http error",
    "case:fetch output",
    "case:fetch output short",
    "case:fetch quiet",
    "case:fetch robots",
    "case:fetch screenshot",
    "case:fetch screenshot short",
    "case:fetch timeout",
    "case:fetch user agent",
    "case:fetch wait until",
    "case:identity list",
    "case:identity profiles",
    "case:mcp browser_back",
    "case:mcp browser_clear_cookies",
    "case:mcp browser_close",
    "case:mcp browser_count",
    "case:mcp browser_detect_forms",
    "case:mcp browser_extract",
    "case:mcp browser_forward",
    "case:mcp browser_get_attribute",
    "case:mcp browser_get_cookies",
    "case:mcp browser_interactive_elements",
    "case:mcp browser_links",
    "case:mcp browser_markdown",
    "case:mcp browser_navigate",
    "case:mcp browser_pdf",
    "case:mcp browser_reload",
    "case:mcp browser_screenshot",
    "case:mcp browser_search",
    "case:mcp browser_set_cookie",
    "case:mcp browser_set_storage_state",
    "case:mcp browser_snapshot",
    "case:mcp browser_snapshot form",
    "case:mcp browser_storage_state",
    "case:mcp browser_tab_close",
    "case:mcp browser_tab_list",
    "case:mcp browser_tab_new",
    "case:mcp browser_tab_switch bad id",
    "case:mcp browser_wait_for",
    "case:mcp browser_wait_for_text",
    "case:mcp cookie sent back",
    "case:mcp limits",
    "case:mcp over http",
    "case:scrape concurrency",
    "case:scrape json",
    "case:scrape timeout",
    "cdp:Browser.getVersion",
    "cdp:DOM.describeNode",
    "cdp:DOM.getAttributes",
    "cdp:DOM.getDocument",
    "cdp:DOM.getOuterHTML",
    "cdp:DOM.querySelector",
    "cdp:DOM.querySelectorAll",
    "cdp:Emulation.setDeviceMetricsOverride",
    "cdp:Page.captureScreenshot",
    "cdp:Page.getFrameTree",
    "cdp:Page.getNavigationHistory",
    "cdp:Page.navigate",
    "cdp:Page.navigateToHistoryEntry",
    "cdp:Page.reload",
    "cdp:Target.attachToTarget",
    "cdp:Target.closeTarget",
    "cdp:Target.createBrowserContext",
    "cdp:Target.createTarget",
    "cdp:Target.detachFromTarget",
    "cdp:Target.disposeBrowserContext",
    "cdp:Target.getTargetInfo",
    "cmd:fetch",
    "cmd:scrape",
    "dump:assets",
    "dump:cookies",
    "dump:html",
    "dump:links",
    "dump:markdown",
    "dump:original",
    "dump:text",
    "flag:* --allow-private-network",
    "flag:* --help",
    "flag:* --obey-robots",
    "flag:* --user-agent",
    "flag:* -h",
    "flag:fetch --dump",
    "flag:fetch --output",
    "flag:fetch --quiet",
    "flag:fetch --screenshot",
    "flag:fetch --timeout",
    "flag:fetch -o",
    "flag:fetch -q",
    "flag:fetch -s",
    "flag:mcp --http",
    "flag:mcp --port",
    "flag:root --version",
    "flag:root -V",
    "flag:scrape --concurrency",
    "flag:scrape --quiet",
    "flag:scrape --timeout",
    "flag:scrape -q",
    "mcp:browser_back",
    "mcp:browser_clear_cookies",
    "mcp:browser_close",
    "mcp:browser_count",
    "mcp:browser_detect_forms",
    "mcp:browser_extract",
    "mcp:browser_forward",
    "mcp:browser_get_attribute",
    "mcp:browser_get_cookies",
    "mcp:browser_interactive_elements",
    "mcp:browser_links",
    "mcp:browser_markdown",
    "mcp:browser_navigate",
    "mcp:browser_pdf",
    "mcp:browser_reload",
    "mcp:browser_screenshot",
    "mcp:browser_search",
    "mcp:browser_set_cookie",
    "mcp:browser_set_storage_state",
    "mcp:browser_snapshot",
    "mcp:browser_storage_state",
    "mcp:browser_tab_close",
    "mcp:browser_tab_list",
    "mcp:browser_tab_new",
    "mcp:browser_tab_switch",
    "mcp:browser_wait_for",
    "mcp:browser_wait_for_text",
    "webdriver:DELETE /session/{id}",
    "webdriver:GET /session/{id}/element/active",
    "webdriver:GET /session/{id}/element/{element}/attribute/{name}",
    "webdriver:GET /session/{id}/element/{element}/css/{name}",
    "webdriver:GET /session/{id}/element/{element}/displayed",
    "webdriver:GET /session/{id}/element/{element}/enabled",
    "webdriver:GET /session/{id}/element/{element}/name",
    "webdriver:GET /session/{id}/element/{element}/property/{name}",
    "webdriver:GET /session/{id}/element/{element}/rect",
    "webdriver:GET /session/{id}/element/{element}/selected",
    "webdriver:GET /session/{id}/element/{element}/text",
    "webdriver:GET /session/{id}/screenshot",
    "webdriver:GET /session/{id}/timeouts",
    "webdriver:GET /session/{id}/title",
    "webdriver:GET /status",
    "webdriver:POST /session",
    "webdriver:POST /session/{id}/element",
    "webdriver:POST /session/{id}/element/{element}/element",
    "webdriver:POST /session/{id}/element/{element}/elements",
    "webdriver:POST /session/{id}/elements",
    "webdriver:POST /session/{id}/timeouts",
    "webdriver:POST /session/{id}/url",
}
# The same for verified_live, which only --trusted-live requires.
LIVE_FLOOR = {
    "case:cdp mouse click",
    "case:cdp navigate and evaluate",
    "case:cdp typing",
    "case:fetch eval",
    "case:fetch eval short",
    "case:fetch http error",
    "case:fetch runs scripts",
    "case:fetch selector",
    "case:fetch wait",
    "case:mcp browser_click",
    "case:mcp browser_console_messages",
    "case:mcp browser_evaluate",
    "case:mcp browser_fill",
    "case:mcp browser_fill_form",
    "case:mcp browser_press_key",
    "case:mcp browser_scroll",
    "case:mcp browser_select_option",
    "case:mcp browser_type",
    "case:mcp browser_wait_for_function",
    "case:scrape concurrency",
    "case:scrape eval",
    "case:scrape eval short",
    "case:scrape json",
    "case:scrape text",
    "case:scrape timeout",
    "cdp:Runtime.enable",
    "flag:fetch --eval",
    "flag:fetch --wait",
    "flag:fetch -e",
    "flag:scrape --eval",
    "flag:scrape --format",
    "flag:scrape -e",
    "mcp:browser_click",
    "mcp:browser_console_messages",
    "mcp:browser_evaluate",
    "mcp:browser_fill",
    "mcp:browser_fill_form",
    "mcp:browser_press_key",
    "mcp:browser_scroll",
    "mcp:browser_select_option",
    "mcp:browser_type",
    "mcp:browser_wait_for_function",
    "webdriver:GET /session/{id}/element/active",
    "webdriver:GET /session/{id}/element/{element}/css/{name}",
    "webdriver:GET /session/{id}/element/{element}/displayed",
    "webdriver:GET /session/{id}/element/{element}/enabled",
    "webdriver:GET /session/{id}/element/{element}/property/{name}",
    "webdriver:GET /session/{id}/element/{element}/rect",
    "webdriver:GET /session/{id}/element/{element}/selected",
    "webdriver:GET /session/{id}/element/{element}/shadow",
    "webdriver:POST /session/{id}/element/{element}/clear",
    "webdriver:POST /session/{id}/element/{element}/click",
    "webdriver:POST /session/{id}/element/{element}/value",
    "webdriver:POST /session/{id}/execute/sync",
    "webdriver:POST /session/{id}/shadow/{shadow}/element",
    "webdriver:POST /session/{id}/shadow/{shadow}/elements",
}
COOKIE_CASES = ("mcp browser_set_cookie", "mcp browser_set_storage_state")

PAGES = {
    "/page": """<!DOCTYPE html>
<html><head><title>Shop</title><link rel="stylesheet" href="/s.css"></head><body><h1>Shop</h1>
<p>Fresh <strong>tea</strong> and <a href="/two">more</a>.</p><ul><li>One</li><li>Two</li></ul>
<img src="i.png" alt="Pic"></body></html>""",
    "/two": "<!DOCTYPE html><html><head><title>Two</title></head><body><p>Second page</p></body></html>",
    "/js": "<!DOCTYPE html><html><head><title>Old</title></head><body><p id=a>static</p><script>"
           "document.title='New';document.getElementById('a').textContent='scripted';"
           "console.log('hello');</script></body></html>",
    "/form": """<!DOCTYPE html><html><head><title>Form</title></head><body><form action="/two">
<label for="n">Name</label><input id="n" name="n"><select id="c" name="c"><option value="r">Red</option>
<option value="b">Blue</option></select><button id="go" type="button"
onclick="document.title='Clicked'">Go</button></form></body></html>""",
    "/late": "<!DOCTYPE html><html><body><p>early</p><script>setTimeout(() => { document.body.innerHTML += "
             "'<p id=late>late</p>'; }, 300)</script></body></html>",
    "/driver": "<!DOCTYPE html><html><head><title>Driver</title></head><body><form><input id=n name=n value=v>"
               "<button id=go type=button>Go</button></form><div id=host></div><script>"
               "document.getElementById('host').attachShadow({mode: 'open'}).innerHTML = '<b>in</b>';"
               "</script></body></html>",
    "/edit": "<!DOCTYPE html><html><head><title>Edit</title></head><body><div id=box class=a>"
             "<p id=x>one</p><p id=y>two</p></div><input id=n value=v></body></html>",
    "/s.css": "h1 { color: red }",
    "/robots.txt": "User-agent: *\nDisallow: /blocked\n",
    "/blocked": "<p>blocked</p>",
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = re.sub(r"^http://[^/]+", "", self.path)  # A proxied request has an absolute URL.
        if path == "/slow":
            time.sleep(4)
        body = self.headers.get("User-Agent", "") if path == "/ua" else PAGES.get(path)
        if path == "/echo":  # What the client sent, for headers and cookies.
            body = f"x={self.headers.get('X-Cov', '')} cookie={self.headers.get('Cookie', '')}"
        self.send_response(404 if body is None else 200)
        self.send_header("Content-Type", "text/plain" if path in ("/ua", "/echo", "/robots.txt") else
                         "text/css" if path == "/s.css" else "text/html; charset=utf-8")
        if path == "/page":
            self.send_header("Set-Cookie", "sid=1; Path=/; HttpOnly")
        data = (body or "missing").encode()
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        with contextlib.suppress(OSError):
            self.wfile.write(data)

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, address):
        pass  # A client that times out drops its connection.


def stop(process):
    """Kill the whole process group, since workers can outlive their parent."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)


@contextlib.contextmanager
def spawn(binary, *args, stderr=subprocess.DEVNULL, home=None, env=None):
    # An empty home and environment keep profiles, cookies, proxies and credentials out.
    with contextlib.nullcontext(home) if home else tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        env = {"HOME": home, "PATH": "/usr/bin:/bin", "TMPDIR": home, **(env or {})}
        process = subprocess.Popen([str(binary), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=stderr, cwd=home, env=env, start_new_session=True)
        try:
            yield process, pathlib.Path(home)
        finally:
            stop(process)
            process.communicate()


def run(binary, *args, stdin="", home=None, env=None):
    """Return (exit code, stdout, stderr, bytes written to ./out). The exit code is None after a timeout."""
    with spawn(binary, *args, stderr=subprocess.PIPE, home=home, env=env) as (process, home):
        try:
            out, err = process.communicate(stdin.encode(), timeout=max(0.01, min(LIMIT, BUDGET - time.monotonic())))
            code = process.returncode
        except subprocess.TimeoutExpired:
            code, out, err = None, b"", b""
        saved = home / "out"
        return code, out.decode("utf-8", "replace"), err, saved.read_bytes() if saved.is_file() else None


def mcp(binary, calls, *flags):
    """Send requests to one stdio server and return results by position, None where missing."""
    opening = [("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                               "clientInfo": {"name": "coverage", "version": "1"}})]
    lines = [{"jsonrpc": "2.0", "id": i, "method": m, "params": p} for i, (m, p) in enumerate(opening + calls)]
    lines.insert(1, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    _, out, _, _ = run(binary, "mcp", *flags, stdin="".join(json.dumps(line) + "\n" for line in lines))
    replies = {}
    for line in out.splitlines():
        with contextlib.suppress(ValueError, AttributeError):
            reply = json.loads(line)
            replies[reply.get("id")] = reply.get("result")
    return [replies.get(i) for i in range(1, len(lines) - 1)]


# Advertised surface.

def flags(text):
    return sorted({flag for line in re.findall(r"^ +(-.*)", text, re.M)
                   for flag in re.findall(r"(?:^|(?<=, ))--?[A-Za-z][\w-]*", line.split("  ")[0])})


def commands(text):
    """Read a clap command list, or the command words on Ichor's usage lines."""
    listed = re.search(r"^Commands:\n((?: .*\n)+)", text, re.M)
    if listed:
        return [c for c in re.findall(r"^  ([a-z][\w-]*)", listed[1], re.M) if c != "help"]
    usage = re.search(r"^Usage: (\S+)", text, re.M)
    words = usage and re.findall(rf"^(?:Usage:)? *{re.escape(usage[1])} ([a-z][\w-]*(?: [a-z][\w-]*)*)", text, re.M)
    return sorted(set(words or []))


def surface(binary, *access):
    """What help and tools/list offer. Tools that need scripts may be listed only with trusted access."""
    root = run(binary, "--help")[1]
    pages = {"root": root}
    for command in commands(root):
        code, text, _, _ = run(binary, *command.split(), "--help")
        pages[command] = text if code == 0 else ""
        if text != root and "Commands:" in text:
            for child in commands(text):
                pages[f"{command} {child}"] = run(binary, command, child, "--help")[1]
    dump = re.search(r"^ +--dump .*\n(?:(?! +(?:-\w, )?--\w).*\n)*", pages.get("fetch", ""), re.M)
    tools, slim = (mcp(binary, [("tools/list", {})], *access, *extra)[0] or {} for extra in ([], ["--slim"]))
    return {
        "version": run(binary, "--version")[1].strip(),
        "flat_help": len(pages) > 1 and all(text == root for text in pages.values()),
        "flags": {name: flags(text) for name, text in pages.items()},
        "dump": re.findall(r"^ +- (\w+)", dump[0], re.M) or re.findall(r"\w+", dump[0]) if dump else [],
        "mcp": {tool["name"]: {"args": sorted(tool["inputSchema"].get("properties", {})),
                               "required": sorted(tool["inputSchema"].get("required") or [])}
                for tool in tools.get("tools", [])},
        "slim": sorted(tool["name"] for tool in slim.get("tools", [])),
    }


def surface_ids(seen, shared):
    """Turn a surface into IDs. A flag every reference command shares is counted once, under *."""
    ids = {"cmd:" + name for name in seen["flags"] if name != "root"}
    for name, found in seen["flags"].items():
        ids |= {f"flag:{'*' if flag in shared else name} {flag}" for flag in found}
    ids |= {"dump:" + mode for mode in seen["dump"]}
    ids |= {"slim:" + name for name in seen["slim"]}
    for name, schema in seen["mcp"].items():
        ids |= {"mcp:" + name} | {f"mcp-arg:{name}.{arg}" for arg in schema["args"]}
    return ids


# Protocol probes. CDP shows that a method is routed, and the cdp cases show whether it works.
# WebDriver checks one simple call per route.

@contextlib.contextmanager
def listening(binary, command, *extra):
    """Yield a port served by the command, or None when it does not start."""
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    with spawn(binary, command, "--port", str(port), *extra) as (process, _):
        # Drain output so a chatty server cannot block on a full pipe.
        threading.Thread(target=lambda: [None for _ in iter(lambda: os.read(process.stdout.fileno(), 65536), b"")],
                         daemon=True).start()
        deadline = time.monotonic() + LIMIT
        while time.monotonic() < deadline and process.poll() is None:
            with contextlib.suppress(OSError):
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                yield port
                return
            time.sleep(0.05)
        yield None


def request(port, method, path, body=None):
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        link.request(method, path, body, {"Content-Type": "application/json"} if body else {})
        reply = link.getresponse()
        return reply.status, json.loads(reply.read())
    except (OSError, ValueError, http.client.HTTPException):
        return None, None
    finally:
        link.close()


def read_frame(stream):
    """Return (opcode, payload) of one whole WebSocket message, joining its fragments."""
    kind, payload = 0, b""
    while True:
        head = stream.read(2)
        if len(head) < 2:
            raise ConnectionError("WebSocket closed")
        size = head[1] & 127
        if size > 125:
            size = int.from_bytes(stream.read(2 if size == 126 else 8), "big")
        mask = stream.read(4) if head[1] & 128 else bytes(4)
        data = stream.read(size)
        if len(data) < size:
            raise ConnectionError("WebSocket closed")
        # Everything sent here has a zero mask, so only a check is needed.
        if any(mask):
            data = bytes(byte ^ mask[i % 4] for i, byte in enumerate(data))
        kind, payload = head[0] & 15 or kind, payload + data
        if head[0] & 128:
            return kind, payload


def text_frame(message, masked):
    data = json.dumps(message).encode()
    size, extra = (len(data), b"") if len(data) < 126 else (126, struct.pack("!H", len(data)))
    return bytes([0x81, size | (128 if masked else 0)]) + extra + (bytes(4) if masked else b"") + data


class Cdp:
    """One WebSocket client. Closing it ends its sessions."""

    def __init__(self, port):
        version = request(port, "GET", "/json/version")[1] or {}
        path = re.sub(r"^ws://[^/]+", "", str(version.get("webSocketDebuggerUrl") or "/devtools/browser"))
        self.last, self.events, self.replies = 0, [], {}
        self.link = socket.create_connection(("127.0.0.1", port), LIMIT)
        self.stream = self.link.makefile("rb")
        key = base64.b64encode(os.urandom(16)).decode()
        self.link.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n"
                          f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                          "Sec-WebSocket-Version: 13\r\n\r\n".encode())
        if b" 101 " not in self.stream.readline():
            raise ConnectionError("WebSocket refused")
        while self.stream.readline().strip():
            pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.stream.close()
        self.link.close()

    def send(self, method, params, session=None):
        self.last += 1
        self.link.sendall(text_frame({"id": self.last, "method": method, "params": params,
                                      **({"sessionId": session} if session else {})}, True))
        return self.last

    def until(self, ready, limit=LIMIT):
        """Read messages until ready() returns something. Raises TimeoutError after the limit."""
        deadline = time.monotonic() + limit
        while (found := ready()) is None:
            self.link.settimeout(max(0.01, min(deadline, BUDGET) - time.monotonic()))
            kind, data = read_frame(self.stream)
            if kind == 8:
                raise ConnectionError("WebSocket closed")
            if kind == 1:
                message = json.loads(data)
                if "id" in message:
                    self.replies[message["id"]] = message
                else:
                    self.events.append(message)
        return found

    def call(self, method, params, session=None):
        number = self.send(method, params, session)
        return self.until(lambda: self.replies.pop(number, None))

    def event(self, name):
        def take():
            for i, event in enumerate(self.events):
                if event["method"] == name:
                    return self.events.pop(i)
        return self.until(take, EVENT_LIMIT)

    def page(self):
        """Open a page as Puppeteer does and return its session."""
        target = self.call("Target.createTarget", {"url": "about:blank"})["result"]["targetId"]
        reply = self.call("Target.attachToTarget", {"targetId": target, "flatten": True})
        return target, reply["result"]["sessionId"]


def is_routed(method, reply):
    """A complaint about parameters or page state shows the method exists. Only one about the method does not."""
    message = str(reply.get("error", {}).get("message", ""))
    return not re.search(rf"^unknown (\w+ )?(method|domain)|'?{re.escape(method)}'? (wasn't found|is not (supported|"
                         r"implemented))|^JavaScript is not supported", message, re.I)


def cdp_routes(port, source):
    """Return (IDs, note). Each domain gets a fresh page, so one domain's state cannot affect another."""
    ids = {"cdp-http:" + name for name in source["cdp_http"] if request(port, "GET", name)[0] == 200}
    last = ("Page.close", "Target.closeTarget", "Target.disposeBrowserContext")  # These end the page.
    domains = {}
    for method in sorted(source["cdp"], key=lambda m: m in last):
        domains.setdefault(method.partition(".")[0], []).append(method)
    silent = []
    for domain, methods in domains.items():
        try:
            with Cdp(port) as client:
                _, session = client.page()
                for fake in ("Page.noSuchMethodForCoverage", domain + ".noSuchMethodForCoverage"):
                    # Obscura accepts anything in the domains it ignores, so only Page must refuse.
                    if fake.startswith("Page.") and is_routed(fake, client.call(fake, {}, session)):
                        return ids, "inconclusive: a made-up method was not rejected as unknown"
                for method in methods:
                    # Browser-wide commands may live only on the browser endpoint.
                    if any(is_routed(method, client.call(method, {}, where)) for where in (session, None)):
                        ids.add("cdp:" + method)
        except (OSError, ValueError, KeyError) as error:
            silent.append(f"{domain} ({type(error).__name__})")
    return ids, f"stopped early in {', '.join(silent)}" if silent else "ok"


def probe_cdp(binary, source, trust=()):
    with listening(binary, "serve", "--allow-private-network", *trust) as port:
        return cdp_routes(port, source) if port else (set(), "serve did not start")


def pick(value, path):
    """Follow a dotted path. * maps over a list. |len, |sorted and |blob reduce what is found."""
    path, _, reduce = path.partition("|")
    keys = path.split(".") if path else []
    for i, key in enumerate(keys):
        if key == "*":
            value = [pick(item, ".".join(keys[i + 1:])) for item in value]
            break
        value = value[int(key)] if isinstance(value, list) else value[key]
    if reduce == "blob":
        return blob(base64.b64decode(value))
    return len(value) if reduce == "len" else sorted(value, key=json.dumps) if reduce == "sorted" else value


def settle(reply):
    """Chrome reports a refused navigation as a result with errorText. Clients raise for both forms."""
    failed = reply.get("result", {}).get("errorText")
    return {"error": {"message": failed}} if failed else reply


def converse(port, steps, base):
    """Run recorded CDP steps on a new page. Returns what each step picked, and stops when the server does."""
    results, saved = [], {"base": base}

    def fill(value):
        if isinstance(value, dict):
            return {key: fill(item) for key, item in value.items()}
        if isinstance(value, list):
            return [fill(item) for item in value]
        if not isinstance(value, str):
            return value
        whole = re.fullmatch(r"\{(\w+)\}", value)
        if whole and whole[1] in saved:
            return saved[whole[1]]
        return re.sub(r"\{(\w+)\}", lambda m: str(saved.get(m[1], m[0])), value)

    try:
        with Cdp(port) as client:
            saved["target"], session = client.page()
            client.call("Page.enable", {}, session)
            for step in steps:
                if "event" in step:
                    reply = {"result": client.event(step["event"])["params"]}
                else:
                    method, where = step["call"], None if step.get("browser") else fill(step.get("session", session))
                    moves = method in ("Page.navigate", "Page.reload", "Page.navigateToHistoryEntry")
                    if moves:
                        client.events = [e for e in client.events if e["method"] != "Page.loadEventFired"]
                    if step.get("nowait"):
                        client.send(method, fill(step.get("params", {})), where)
                        continue
                    reply = settle(client.call(method, fill(step.get("params", {})), where))
                    if moves and "error" not in reply:
                        client.event("Page.loadEventFired")
                got = {"ok": "error" not in reply}
                for name, path in step.get("pick", {}).items():
                    try:
                        got[name] = pick(reply.get("result"), path)
                    except (KeyError, IndexError, TypeError, ValueError):
                        got[name] = "<missing>"
                for name, path in step.get("save", {}).items():
                    with contextlib.suppress(KeyError, IndexError, TypeError, ValueError):
                        saved[name] = pick(reply.get("result"), path)
                results.append(got)
    except (OSError, ValueError, KeyError) as error:
        results.append({"stopped": type(error).__name__})
    return results


ELEMENT, SHADOW = (kind + "-6066-11e4-a52e-4f735466cecf" for kind in ("element", "shadow"))
CSS = "css selector"
ROUTE = "/session/{id}"
NODE = ROUTE + "/element/{element}"
# Route: (body, test of the returned value). Sent in this order on /driver, where {element} is
# <input id=n name=n value=v>. The first three set up the page and the IDs the others need.
DRIVER_ROUTES = {
    f"POST {ROUTE}/url": ({"url": "{base}/driver"}, lambda v: v is None),
    f"POST {ROUTE}/element": ({"using": CSS, "value": "#n"}, lambda v: ELEMENT in v),
    f"GET {NODE}/shadow": (None, lambda v: SHADOW in v),
    "GET /status": (None, lambda v: isinstance(v["ready"], bool)),
    f"GET {ROUTE}/title": (None, lambda v: v == "Driver"),
    f"POST {ROUTE}/timeouts": ({"pageLoad": 4000}, lambda v: v is None),
    f"GET {ROUTE}/timeouts": (None, lambda v: v["pageLoad"] == 4000),
    f"POST {ROUTE}/elements": ({"using": CSS, "value": "form > *"}, lambda v: len(v) == 2 and ELEMENT in v[0]),
    f"POST {NODE}/element": ({"using": CSS, "value": "button"}, lambda v: ELEMENT in v),
    f"POST {NODE}/elements": ({"using": CSS, "value": "input, button"}, lambda v: len(v) == 2 and ELEMENT in v[0]),
    f"POST {ROUTE}/shadow/{{shadow}}/element": ({"using": CSS, "value": "b"}, lambda v: ELEMENT in v),
    f"POST {ROUTE}/shadow/{{shadow}}/elements": ({"using": CSS, "value": "b"},
                                                lambda v: len(v) == 1 and ELEMENT in v[0]),
    f"GET {NODE}/name": (None, lambda v: v.lower() == "input"),
    f"GET {NODE}/text": (None, lambda v: v == "Go"),
    f"GET {NODE}/attribute/{{name}}": (None, lambda v: v == "n"),
    f"GET {NODE}/property/{{name}}": (None, lambda v: v == "n"),
    f"GET {NODE}/css/{{name}}": (None, lambda v: v not in ("", "none")),
    f"GET {NODE}/rect": (None, lambda v: v["width"] > 0),
    f"GET {NODE}/enabled": (None, lambda v: v is True),
    f"GET {NODE}/selected": (None, lambda v: v is False),
    f"GET {NODE}/displayed": (None, lambda v: v is True),
    f"POST {NODE}/click": ({}, lambda v: v is None),
    f"GET {ROUTE}/element/active": (None, lambda v: ELEMENT in v),
    f"POST {NODE}/value": ({"text": "x"}, lambda v: v is None),
    f"POST {NODE}/clear": ({}, lambda v: v is None),
    f"POST {ROUTE}/execute/sync": ({"script": "return 1 + 1", "args": []}, lambda v: v == 2),
    f"GET {ROUTE}/screenshot": (None, lambda v: base64.b64decode(v).startswith(b"\x89PNG")),
    f"DELETE {ROUTE}": (None, lambda v: v is None),
}
# Routes that need another node than the input.
DRIVER_NODES = {f"POST {NODE}/element": "form", f"POST {NODE}/elements": "form", f"GET {NODE}/text": "#go",
                f"GET {NODE}/shadow": "#host"}


def webdriver_routes(port, base):
    """Return (routes that work in a real session, note). An error reply never counts as support."""
    def call(route, body=None, **ids):
        method, path = route.split(" ")
        path = re.sub(r"\{(\w+)\}", lambda m: ids.get(m[1], "x"), path)
        if method == "POST":
            body = json.dumps(body or {}).replace("{base}", base)
        status, reply = request(port, method, path, body)
        value = reply.get("value", KeyError) if isinstance(reply, dict) else KeyError
        return status == 200 and value is not KeyError, value

    def error(result):
        return result[1].get("error") if not result[0] and isinstance(result[1], dict) else None

    made, value = call("POST /session", {"capabilities": {"alwaysMatch": {}}})
    session = value.get("sessionId") if made and isinstance(value, dict) else None
    if not session:
        return set(), "inconclusive: could not create a session"
    ids = {"id": session, "name": "id"}

    def find(selector):
        found, value = call(f"POST {ROUTE}/element", {"using": CSS, "value": selector}, **ids)
        return value.get(ELEMENT, "x") if found and isinstance(value, dict) else "x"

    working, deadline = {"POST /session"}, time.monotonic() + 2 * LIMIT
    try:
        # Servers may check the session before the route, so the made-up route needs the real session.
        if error(call(f"GET {ROUTE}/no-such-route", **ids)) != "unknown command":
            return set(), "inconclusive: a made-up route was not rejected as an unknown command"
        if error(call(f"GET {ROUTE}/title", id="no-such-session")) != "invalid session id":
            return set(), "inconclusive: a made-up session was not rejected as invalid"
        for route, (body, correct) in DRIVER_ROUTES.items():
            if time.monotonic() > deadline:
                return working, "out of time: later routes were not tried"
            extra = {"element": find(DRIVER_NODES[route])} if route in DRIVER_NODES else {}
            if route.endswith("/css/{name}"):
                extra["name"] = "display"
            worked, value = call(route, body, **{**ids, **extra})
            with contextlib.suppress(TypeError, KeyError, ValueError, AttributeError, IndexError):
                if worked and correct(value):
                    working.add(route)
                    if route == f"POST {ROUTE}/element":
                        ids["element"] = value[ELEMENT]
                    elif route == f"GET {NODE}/shadow":
                        ids["shadow"] = value[SHADOW]
    finally:
        call(f"DELETE {ROUTE}", **ids)
    return working, "ok"


def probe_webdriver(binary, base, trust=()):
    with listening(binary, "webdriver", "--allow-private-network", *trust) as port:
        if not port:
            return set(), "webdriver did not start"
        working, note = webdriver_routes(port, base)
        return {"webdriver:" + route for route in working}, note


class DriverStub(BaseHTTPRequestHandler):
    """A static WebDriver server. Like Ichor, it checks the session before the route."""
    answers = {"GET /status": {"ready": True}, "POST /session": {"sessionId": "s1"}, "GET /session/s1/title": "Driver",
               "POST /session/s1/url": None, "POST /session/s1/element": {ELEMENT: "e1"},
               "GET /session/s1/element/e1/name": "input", "GET /session/s1/element/e1/text": "wrong"}
    unsupported = "GET /session/s1/screenshot"

    def answer(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        key, mode = f"{self.command} {self.path}", self.server.mode
        status, value = 404, {"error": "unknown command"}
        if key in self.answers:
            status, value = 200, self.answers[key]
        elif mode == "accepts all":
            status, value = 200, None
        elif self.path.startswith("/session/") and not self.path.startswith("/session/s1"):
            value = {"error": "invalid session id" if mode != "ignores session" else "no such window"}
        elif key == self.unsupported:
            status, value = 500, {"error": "unsupported operation"}
        data = json.dumps({"value": value}).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_DELETE = answer

    def log_message(self, *args):
        pass


def check_webdriver_probe(reference):
    """Run the real probe against stubs with known support."""
    problems = []
    if set(reference["source"]["webdriver"]) != set(DRIVER_ROUTES) | {"POST /session"}:
        problems.append("webdriver probe: source.webdriver and DRIVER_ROUTES list different routes")
    works = {"GET /status", "POST /session", f"GET {ROUTE}/title", f"POST {ROUTE}/url", f"POST {ROUTE}/element",
             f"GET {NODE}/name"}  # Not text, whose value is wrong, nor any error reply.
    for mode, want in (("static", (works, "ok")),
                       ("accepts all", (set(), "inconclusive: a made-up route")),
                       ("ignores session", (set(), "inconclusive: a made-up session"))):
        with Server(("127.0.0.1", 0), DriverStub) as stub:
            stub.mode = mode
            threading.Thread(target=stub.serve_forever, args=(0.01,), daemon=True).start()
            found, note = webdriver_routes(stub.server_port, "http://127.0.0.1:1")
            stub.shutdown()
        if found != want[0] or not note.startswith(want[1]):
            problems.append(f"webdriver probe, {mode} stub: counted {sorted(found ^ want[0])} wrongly, note: {note}")
    return problems


# Behavior. Each case runs in its own process with an empty home.

def tidy(value, base):
    """Replace the port and elapsed times, the only fields that vary between runs."""
    text = json.dumps(value).replace(base, "{base}").replace(base[7:], "{host}")
    text = re.sub(r'((?:time|duration|elapsed)\w*\\?"?: ?)[\d.]+', r"\g<1>0", text)
    return json.loads(re.sub(r"\b\d+ms\b", "0ms", text))


def blob(data):
    """Record what an image or PDF is, not its bytes."""
    if data.startswith(b"\x89PNG"):
        return "png %dx%d" % struct.unpack("!II", data[16:24])
    return "pdf" if data.startswith(b"%PDF") else data.decode("utf-8", "replace")


def digest(tool, reply):
    """Reduce one tools/call result to what is compared."""
    if reply is None:
        return None
    content = []
    for part in reply.get("content", []):
        data = part.get("data") or part.get("resource", {}).get("blob")
        content.append(blob(base64.b64decode(data)) if data else part.get("text"))
    if tool == "browser_get_cookies":  # Obscura lists cookies in random order.
        content = [text and "\n".join(sorted(text.split("\n"))) for text in content]
    return {"error": bool(reply.get("isError")), "content": content}


class CdpStub(BaseHTTPRequestHandler):
    """Like Ichor, it refuses page commands without a page session."""
    protocol_version = "HTTP/1.1"
    works = {"Page.reload": {"code": -32602, "message": "ignoreCache is not supported"}, "DOM.enable": None}

    def do_GET(self):
        if "Upgrade" not in self.headers:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            return self.end_headers()
        self.send_response(101)
        self.end_headers()
        self.close_connection = True
        with contextlib.suppress(OSError):
            while True:
                kind, data = read_frame(self.rfile)
                if kind != 1:
                    continue
                call = json.loads(data)
                method, reply = call["method"], {"id": call["id"]}
                refusal = self.works.get(method) if call.get("sessionId") == "s1" and method in self.works else {
                    "code": -32601, "message": f"'{method}' is not supported"}
                if method == "Target.createTarget":
                    reply["result"] = {"targetId": "t1"}
                elif method == "Target.attachToTarget":
                    reply["result"] = {"sessionId": "s1"}
                elif refusal and self.server.mode != "accepts all":
                    reply["error"] = refusal
                else:
                    reply["result"] = {}
                self.wfile.write(text_frame(reply, False))

    def log_message(self, *args):
        pass


def check_cdp_probe():
    """Run the real probe against stubs. Page commands count only through a page session."""
    problems, source = [], {"cdp_http": ["/json"], "cdp": ["DOM.enable", "DOM.focus", "Page.reload"]}
    for mode, want in (("page session", ({"cdp:DOM.enable", "cdp:Page.reload"}, "ok")),
                       ("accepts all", (set(), "inconclusive"))):
        with Server(("127.0.0.1", 0), CdpStub) as stub:
            stub.mode = mode
            threading.Thread(target=stub.serve_forever, args=(0.01,), daemon=True).start()
            found, note = cdp_routes(stub.server_port, source)
            stub.shutdown()
        if found != want[0] or not note.startswith(want[1]):
            problems.append(f"CDP probe, {mode} stub: counted {sorted(found ^ want[0])} wrongly, note: {note}")
    return problems


def self_check(reference):
    """Return problems in the comparison itself. Runs every time and needs no binary."""
    problems = [f"verified lost {item}" for item in sorted(FLOOR - set(reference["verified"]))]
    problems += [f"verified_live lost {item}" for item in sorted(LIVE_FLOOR - set(reference["verified_live"]))]
    problems += check_webdriver_probe(reference) + check_cdp_probe() + check_trust()
    for name in COOKIE_CASES:
        case = reference["cases"].get(name, {})
        steps, expect = case.get("mcp") or [[None]], case.get("expect") or [None]
        lines = ((expect[-1] or {}).get("content") or [""])[0].split("\n")
        if steps[-1][0] != "browser_get_cookies" or len(lines) != 2:
            problems.append(f"{name}: must end by listing two cookies")
            continue
        def matches(cookies):
            reply = {"content": [{"type": "text", "text": "\n".join(cookies)}]}
            return tidy(digest(steps[-1][0], reply), "http://127.0.0.1:1") == expect[-1]
        changed = lines[0].replace('"value":"b"', '"value":"c"')
        for label, cookies, want in (("recorded order", lines, True), ("reversed order", lines[::-1], True),
                                     ("changed value", [changed, lines[1]], False),
                                     ("first cookie dropped", lines[1:], False),
                                     ("second cookie dropped", lines[:1], False),
                                     ("cookie duplicated", [*lines, lines[0]], False)):
            if matches(cookies) != want:
                problems.append(f"{name}: {label} must {'match' if want else 'differ'}")
    return problems


def mcp_http(binary, calls, *flags):
    """The same calls as mcp(), sent as the MCP specification asks of an HTTP client."""
    opening = {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "coverage", "version": "1"}}
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    messages = [{"id": 0, "method": "initialize", "params": opening}, {"method": "notifications/initialized"},
                *({"id": i, "method": m, "params": p} for i, (m, p) in enumerate(calls, 1))]
    replies = {}
    with listening(binary, "mcp", "--http", *flags) as port:
        for message in messages if port else ():
            link = http.client.HTTPConnection("127.0.0.1", port, timeout=LIMIT)
            try:
                link.request("POST", "/mcp", json.dumps({"jsonrpc": "2.0", **message}), headers)
                answer = link.getresponse()
                text = answer.read().decode("utf-8", "replace")
                if session := answer.getheader("Mcp-Session-Id"):
                    headers["Mcp-Session-Id"] = session
                if "event-stream" in (answer.getheader("Content-Type") or ""):
                    text = "".join(re.findall(r"^data: ?(.*)", text, re.M))
                if "id" in message:
                    replies[message["id"]] = json.loads(text).get("result")
            except (OSError, ValueError, AttributeError, http.client.HTTPException):
                pass  # The missing reply is the result.
            finally:
                link.close()
    return [replies.get(i) for i in range(1, len(calls) + 1)]


def worker(binary, commands, trust=()):
    """Send JSON lines to the worker, which Obscura ships as its own program."""
    own = binary.with_name("obscura-worker") if binary.name == "obscura" else None
    lines = "".join(json.dumps(command) + "\n" for command in commands)
    args = [own] if own else [binary, *trusted(["worker", "--allow-private-network"], trust)]
    out = run(*args, stdin=lines, env={"OBSCURA_ALLOW_PRIVATE_NETWORK": "1"} if own else {})[1]
    replies = []
    for line in out.splitlines():
        with contextlib.suppress(ValueError):
            reply = json.loads(line)
            # Error texts differ by design.
            replies.append(reply if reply.get("ok") else {"ok": False})
    return replies


def trusted(args, trust):
    """Add the trusted origin, only to a command that takes it and already asks for private access."""
    return [*args, *trust] if args[0] in TRUSTED and "--allow-private-network" in args else args


def access(trust):
    return ("--allow-private-network", *trust) if trust else ()


def check_trust():
    """Trusted runs must cover tool discovery, and must not touch the runs that prove access is refused."""
    trust, problems = ("--trusted-origin", "http://127.0.0.1:1"), []
    for args, added in ((["fetch", "--allow-private-network", "u"], True), (["fetch", "u"], False),
                        (["identity", "list", "--allow-private-network"], False)):
        if (trusted(args, trust) != args) != added:
            problems.append(f"trusted origin: wrong for {args}")
    with tempfile.TemporaryDirectory() as folder:
        fake = pathlib.Path(folder) / "fake"
        fake.write_text("#!/bin/sh\ncase \"$*\" in mcp*--allow-private-network*--trusted-origin*) cat >/dev/null; echo "
                        "'{\"id\":1,\"result\":{\"tools\":[{\"name\":\"live\",\"inputSchema\":{}}]}}';; "
                        "worker*--allow-private-network*--trusted-origin*) cat >/dev/null; "
                        "echo '{\"ok\":true}';; esac\n")
        fake.chmod(0o755)
        if [list(surface(fake, *access(given))["mcp"]) for given in (trust, ())] != [["live"], []]:
            problems.append("trusted origin: tools/list must use it exactly when it is given")
        if [worker(fake, [{"cmd": "title"}], given) for given in (trust, ())] != [[{"ok": True}], []]:
            problems.append("trusted origin: the worker must use it exactly when it is given")
    return problems


def observe(binary, case, base, trust=()):
    fill = lambda value: json.loads(json.dumps(value).replace("{base}", base))
    results = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:  # One case keeps its files between runs.
        for args in case.get("runs", []):
            code, out, err, saved = run(binary, *trusted(fill(args), trust), home=home,
                                        stdin=fill(case.get("stdin", "")))
            for place in (os.path.realpath(home), home):
                out = out.replace(place, "{home}")
            out = re.sub(r"(\{home\}/\.config/)(ichor|obscura)/", r"\1{app}/", out)  # Each keeps its own folder.
            # Message texts and exit codes differ by design, so only success and silence are compared.
            results.append({"ok": code == 0, "stdout": out if code == 0 else ""})
            if code == 0:
                results[-1]["silent"] = not err
            if saved is not None:
                results[-1]["file"] = blob(saved)
                (pathlib.Path(home) / "out").unlink()
    if "worker" in case:
        results += worker(binary, fill(case["worker"]), trust)
    calls = [("tools/call", {"name": name, "arguments": fill(args)}) for name, args in case.get("mcp", [])]
    talk = mcp_http if case.get("http") else mcp
    replies = talk(binary, calls, "--allow-private-network", *trust) if calls else []
    results += [digest(call["name"], reply) for (_, call), reply in zip(calls, replies)]
    if "cdp" in case:
        with listening(binary, "serve", "--allow-private-network", *trust) as port:
            results += converse(port, case["cdp"], base) if port else [{"stopped": "serve did not start"}]
    return tidy(results, base)


def observe_all(binary, cases, base, trust=()):
    return {name: observe(binary, case, base, trust) for name, case in cases.items()}


# Ichor prints one help text for all commands, so a listed flag may still be refused by a command.
SAMPLES = {"--dump": "html", "--output": "out", "-o": "out", "--screenshot": "out", "-s": "out", "--selector": "body",
           "--wait": "0",
           "--user-agent": "a/1", "--wait-until": "load", "--eval": "1", "-e": "1", "--format": "json",
           "--file": "list", "--identity": "nobody", "--platform": "linux", "--proxy": "{base}",
           "--host": "127.0.0.1", "--storage-dir": "store", "--font-dir": ".", "--ready-file": "ready",
           "--timezone": "UTC", "--geolocation": "1,2", "--profile": "0", "--fingerprint-seed": "1"}
NUMERIC = {"--timeout", "--concurrency", "--workers", "--max-connections",
           "--worker-max-connections", "--worker-max-rss", "--worker-max-age", "--worker-drain-timeout"}


def accepts(binary, command, flag, base, trust):
    """Whether the command takes the flag. Usage errors exit 2 before any work, and a server just keeps running."""
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    server = command in ("serve", "webdriver") or flag == "--http"
    args = [*command.split(), flag]
    if flag in ("--port", "-p"):
        args.append(str(port))
    elif flag in SAMPLES or flag in NUMERIC:
        args.append(SAMPLES.get(flag, "1").replace("{base}", base))
    if command in TRUSTED and flag != "--allow-private-network":
        args += ["--allow-private-network", *trust]
    if command in ("fetch", "scrape") and flag != "--file":
        args.append(base + "/two")
    elif command.startswith("identity ") and command != "identity list":
        args.append("name")
    if command == "mcp" and flag in ("--port", "-p"):
        args, server = [*args, "--http"], True
    elif server and flag not in ("--port", "-p"):
        args += ["--port", str(port)]
    with spawn(binary, *args) as (process, _):
        process.stdin.close()
        process.stdin = None  # So that the final communicate() does not touch it.
        deadline = time.monotonic() + 1
        while process.poll() is None and time.monotonic() < deadline:
            if server:
                with contextlib.suppress(OSError):
                    socket.create_connection(("127.0.0.1", port), 0.2).close()
                    return True
            time.sleep(0.01)
        return process.poll() != 2


def check_flags(binary, seen, known, shared, base, trust):
    """Drop flags a command refuses. Returns {shared flag: commands that refuse it}, whose IDs stay counted."""
    refused = {}
    for command in sorted(set(seen["flags"]) & set(known["flags"]) - {"root", "identity"}):
        for flag in sorted(set(seen["flags"][command]) & set(known["flags"][command]) - {"--help", "-h"}):
            if not accepts(binary, command, flag, base, trust):
                if flag in shared:
                    refused.setdefault(flag, []).append(command)
                else:
                    seen["flags"][command].remove(flag)
    return refused


# Report.

def save(reference):
    """Two levels of keys on their own lines, so a changed entry is a one-line diff."""
    parts = []
    for key, value in reference.items():
        if isinstance(value, dict):
            rows = [f"{json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}" for k, v in value.items()]
        elif isinstance(value, list):
            rows = [json.dumps(v, ensure_ascii=False) for v in value]
        else:
            parts.append(f" {json.dumps(key)}: {json.dumps(value)}")
            continue
        ends = "{}" if isinstance(value, dict) else "[]"
        parts.append(f" {json.dumps(key)}: {ends[0]}\n  " + ",\n  ".join(rows) + f"\n {ends[1]}")
    REFERENCE.write_text("{\n" + ",\n".join(parts) + "\n}\n", "utf-8")


def grouped(ids):
    """{"flag": {"fetch": ["--eval"]}} is shorter to read than a flat list of IDs."""
    out = {}
    for item in sorted(ids):
        area, _, name = item.partition(":")
        owner, _, leaf = {"flag": name.rpartition(" "), "mcp-arg": name.partition("."),
                          "cdp": name.partition(".")}.get(area, ("", "", name))
        if owner:
            out.setdefault(area, {}).setdefault(owner, []).append(leaf)
        else:
            out.setdefault(area, []).append(leaf)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--oracle", nargs="?", const=ORACLE, type=pathlib.Path, metavar="PATH")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--self-check", action="store_true")
    parser.add_argument("--trusted-live", action="store_true")
    options = parser.parse_args()
    reference = json.loads(REFERENCE.read_text("utf-8"))
    broken = self_check(reference)
    if options.self_check or broken and not options.refresh:
        print(json.dumps({"ok": not broken, "self_check": broken}, indent=1))
        return 1 if broken else 0
    binary = pathlib.Path(os.environ.get("CLI_BIN") or ROOT / "ichor").resolve()
    oracle = (options.oracle or (ORACLE if options.refresh else None))
    oracle = oracle and oracle.resolve()
    for path in (oracle,) if options.refresh else filter(None, (binary, oracle)):
        if not os.access(path, os.X_OK):
            parser.error(f"not an executable: {path}")

    source, cases = reference["source"], reference["cases"]
    server = Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"

    trust = ("--trusted-origin", base) if options.trusted_live else ()

    drift = []
    if oracle:
        actual, results = surface(oracle), observe_all(oracle, cases, base)
        routed, note = probe_cdp(oracle, source)
        if options.refresh:
            for _ in range(4):
                again = observe_all(oracle, cases, base)
                if unstable := [name for name in cases if again[name] != results[name]]:
                    print(f"nothing recorded, results vary between runs: {unstable}", file=sys.stderr)
                    return 1
            reference["surface"] = actual
            for name, case in cases.items():
                case["expect"] = results[name]
            if broken := self_check(reference):
                print(f"nothing recorded, self-check failed: {broken}", file=sys.stderr)
                return 1
            save(reference)
            print(f"recorded {actual['version']}: {len(cases)} cases, CDP probe {note}", file=sys.stderr)
            return 0
        drift += ["surface." + key for key in actual if actual[key] != reference["surface"].get(key)]
        drift += ["case:" + name for name, case in cases.items() if results[name] != case["expect"]]
        drift += sorted({"cdp:" + m for m in source["cdp"]} - routed)

    known = reference["surface"]
    shared = set.intersection(*(set(found) for found in known["flags"].values()))
    want = surface_ids(known, shared)
    want |= {"cdp-http:" + path for path in source["cdp_http"]} | {"cdp:" + m for m in source["cdp"]}
    want |= {"webdriver:" + route for route in source["webdriver"]} | {"cmd:webdriver"}

    if not flags(run(binary, "--help")[1]):
        parser.error(f"--help printed no options: {binary}")
    seen = surface(binary, *access(trust))
    refused = check_flags(binary, seen, known, shared, base, trust) if seen["flat_help"] else {}
    have = surface_ids(seen, shared)
    cdp, cdp_note = probe_cdp(binary, source, trust)
    webdriver, webdriver_note = probe_webdriver(binary, base, trust)
    have |= cdp | webdriver
    results = observe_all(binary, cases, base, trust)
    same = {name for name, case in cases.items() if results[name] == case["expect"]}
    covered = {item for name in same for item in cases[name]["covers"]}
    covered |= webdriver  # Its probe already checks each value.
    have_all = have | {"case:" + name for name in same}

    verified = set(reference["verified"]) | (set(reference["verified_live"]) if trust else set())
    regressions = sorted(verified - have_all)
    missing = grouped(want - have)
    areas = sorted({item.partition(":")[0] for item in want})
    count = lambda ids, area: sum(item.startswith(area + ":") for item in ids)
    testable = {item for item in want & have if item.partition(":")[0] in ("flag", "dump", "mcp", "cdp")}
    # Flat help repeats every flag under every command, so only flags Obscura has nowhere are extra.
    everywhere = {item.rpartition(" ")[2] for item in want if item.startswith("flag:")}
    extra = sorted({"flag:" + item.rpartition(" ")[2] for item in have if item.startswith("flag:")
                    and item.rpartition(" ")[2] not in everywhere}
                   | {item for item in have - want if item.startswith(("cmd:", "mcp:"))})
    report = {
        "ok": not regressions and not drift,
        "mode": "trusted-live" if trust else "static",
        "binary": str(binary), "version": seen["version"], "reference": known["version"],
        "regressions": regressions,
        "advertised": {area: f"{count(want & have, area)}/{count(want, area)}" for area in areas},
        "matched": {area: f"{count(want & have & covered, area)}/{count(want, area)}" for area in
                    ("cdp", "dump", "flag", "mcp")},
        "behavioral": f"{len(same)}/{len(cases)}",
        "missing": missing,
        "different": sorted(set(cases) - same),
        "advertised_without_matching_case": grouped(testable - covered),
        "shared_flags_refused_by": refused,
        "promotable": sorted(({"case:" + name for name in same} | (want & have & covered)) - verified),
        "extra": extra,
        "probes": {"cdp": cdp_note, "webdriver": webdriver_note,
                   "help": "flat: each flag was tried on each command" if seen["flat_help"] else "per command"},
        "not_measured": source["not_measured"],
    }
    if time.monotonic() > BUDGET:
        report["out_of_time"] = True  # Later results are failures to run, not differences.
    if oracle:
        report["oracle_drift"] = drift
    if options.full:
        report["results"] = {name: {"want": cases[name]["expect"], "got": results[name]}
                             for name in report["different"]}
    else:
        for area in ("cdp", "mcp-arg", "webdriver"):
            if area in missing:
                value = missing[area]
                missing[area] = {k: len(v) for k, v in value.items()} if isinstance(value, dict) else len(value)
        report["not_measured"] = sorted(source["not_measured"])
    print(json.dumps(report, indent=1, ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
