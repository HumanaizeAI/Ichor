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
--self-check  only test the comparison and the verified floor, without any binary. Every run does this first
"""
import argparse
import base64
import concurrent.futures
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
BUDGET = time.monotonic() + 60  # After this every remaining process is stopped at once.
UNKNOWN = re.compile(r"unknown (\w+ )?(method|domain|command)|unsupported|not (supported|implemented)"
                     r"|method.*not found|wasn't found", re.I)

# Verified IDs, kept here too so that editing tests/obscura.json alone cannot drop one.
FLOOR = {
    "case:fetch blocks private network",
    "case:fetch dump assets",
    "case:fetch dump cookies",
    "case:fetch dump html",
    "case:fetch dump links",
    "case:fetch dump markdown",
    "case:fetch dump original",
    "case:fetch dump text",
    "case:fetch output",
    "case:fetch output short",
    "case:fetch quiet",
    "case:fetch robots",
    "case:fetch screenshot",
    "case:fetch timeout",
    "case:fetch user agent",
    "case:fetch wait until",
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
    "flag:root --version",
    "flag:root -V",
    "flag:scrape --concurrency",
    "flag:scrape --quiet",
    "flag:scrape --timeout",
    "flag:scrape -q",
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
        self.send_response(404 if body is None else 200)
        self.send_header("Content-Type", "text/plain" if path in ("/ua", "/robots.txt") else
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
def spawn(binary, *args, stderr=subprocess.DEVNULL):
    # An empty home and environment keep profiles, cookies, proxies and credentials out.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        env = {"HOME": home, "PATH": "/usr/bin:/bin", "TMPDIR": home}
        process = subprocess.Popen([str(binary), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=stderr, cwd=home, env=env, start_new_session=True)
        try:
            yield process, pathlib.Path(home)
        finally:
            stop(process)
            process.communicate()


def run(binary, *args, stdin=""):
    """Return (exit code, stdout, stderr, bytes written to ./out). The exit code is None after a timeout."""
    with spawn(binary, *args, stderr=subprocess.PIPE) as (process, home):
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


def surface(binary):
    root = run(binary, "--help")[1]
    pages = {"root": root}
    for command in commands(root):
        code, text, _, _ = run(binary, *command.split(), "--help")
        pages[command] = text if code == 0 else ""
        if text != root and "Commands:" in text:
            for child in commands(text):
                pages[f"{command} {child}"] = run(binary, command, child, "--help")[1]
    dump = re.search(r"^ +--dump .*\n(?:(?! +(?:-\w, )?--\w).*\n)*", pages.get("fetch", ""), re.M)
    tools, slim = (mcp(binary, [("tools/list", {})], *extra)[0] or {} for extra in ([], ["--slim"]))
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


# Protocol probes. CDP shows that a method is routed, not that it works. WebDriver checks one simple call.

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


def exactly(stream, count):
    data = stream.read(count)
    if len(data) != count:
        raise ConnectionError("WebSocket closed")
    return data


def cdp_replies(port, path, methods):
    """Call each method with no parameters. Return {method: error text, "" on success}."""
    replies, deadline = {}, time.monotonic() + LIMIT
    with socket.create_connection(("127.0.0.1", port), 2) as link, link.makefile("rb") as stream:
        key = base64.b64encode(os.urandom(16)).decode()
        link.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                     f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        if b" 101 " not in stream.readline():
            return replies
        while stream.readline().strip():
            pass
        for number, method in enumerate(methods, 1):
            data = json.dumps({"id": number, "method": method, "params": {}}).encode()
            # A zero mask is valid and leaves the payload as is.
            link.sendall(struct.pack("!BB4x", 0x81, 0x80 | len(data)) + data)
            while time.monotonic() < deadline:
                first, size = exactly(stream, 2)
                size &= 127
                if size > 125:
                    size = int.from_bytes(exactly(stream, 2 if size == 126 else 8), "big")
                data = exactly(stream, size)
                if first & 15 == 8:
                    return replies
                message = json.loads(data) if first & 15 == 1 else {}
                if message.get("id") == number:
                    replies[method] = message["error"].get("message", "error") if "error" in message else ""
                    break
    return replies


def probe_cdp(binary, source):
    """Return (IDs, note). A server that accepts a made-up method proves nothing, so its methods do not count."""
    ids = set()
    with listening(binary, "serve") as port:
        if not port:
            return ids, "serve did not start"
        for name in source["cdp_http"]:
            if request(port, "GET", name)[0] == 200:
                ids.add("cdp-http:" + name)
        version = request(port, "GET", "/json/version")[1] or {}
        path = re.sub(r"^ws://[^/]+", "", str(version.get("webSocketDebuggerUrl") or "/devtools/browser"))
        fake = "Page.noSuchMethodForCoverage"
        # These end the session, so they go last.
        last = ["Page.close", "Target.closeTarget", "Target.disposeBrowserContext"]
        methods = [m for m in source["cdp"] if m not in last]
        replies = {}
        try:
            replies = cdp_replies(port, path, [fake, *methods, *(m for m in last if m in source["cdp"])])
        except (OSError, ValueError) as error:
            return ids, f"WebSocket probe failed: {type(error).__name__}"
        if not UNKNOWN.search(replies.pop(fake, "")):
            return ids, "inconclusive: a made-up method was not rejected as unknown"
        ids |= {"cdp:" + method for method, error in replies.items() if not UNKNOWN.search(error)}
        silent = len(methods) + len(last) - len(replies)
        return ids, f"{silent} methods got no reply" if silent else "ok"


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
    f"POST {ROUTE}/shadow/{{shadow}}/elements": ({"using": CSS, "value": "b"}, lambda v: len(v) == 1 and ELEMENT in v[0]),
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


def probe_webdriver(binary, base):
    with listening(binary, "webdriver", "--allow-private-network") as port:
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


def self_check(reference):
    """Return problems in the comparison itself. Runs every time and needs no binary."""
    problems = [f"verified lost {item}" for item in sorted(FLOOR - set(reference["verified"]))]
    problems += check_webdriver_probe(reference)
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


def observe(binary, case, base):
    fill = lambda value: json.loads(json.dumps(value).replace("{base}", base))
    results = []
    for args in case.get("runs", []):
        code, out, err, saved = run(binary, *fill(args), stdin=fill(case.get("stdin", "")))
        # Message texts and exit codes differ by design, so only success and silence are compared.
        results.append({"ok": code == 0, "stdout": out if code == 0 else ""})
        if code == 0:
            results[-1]["silent"] = not err
        if saved is not None:
            results[-1]["file"] = blob(saved)
    calls = [("tools/call", {"name": name, "arguments": fill(args)}) for name, args in case.get("mcp", [])]
    replies = mcp(binary, calls, "--allow-private-network") if calls else []
    return tidy(results + [digest(call["name"], reply) for (_, call), reply in zip(calls, replies)], base)


def observe_all(binary, cases, base):
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        return dict(zip(cases, pool.map(lambda case: observe(binary, case, base), cases.values())))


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
    seen = surface(binary)
    have = surface_ids(seen, shared)
    cdp, cdp_note = probe_cdp(binary, source)
    webdriver, webdriver_note = probe_webdriver(binary, base)
    have |= cdp | webdriver
    results = observe_all(binary, cases, base)
    same = {name for name, case in cases.items() if results[name] == case["expect"]}
    covered = {item for name in same for item in cases[name]["covers"]}
    have_all = have | {"case:" + name for name in same}

    verified = set(reference["verified"])
    regressions = sorted(verified - have_all)
    missing = grouped(want - have)
    areas = sorted({item.partition(":")[0] for item in want})
    count = lambda ids, area: sum(item.startswith(area + ":") for item in ids)
    testable = {item for item in want & have if item.partition(":")[0] in ("flag", "dump", "mcp")}
    # Flat help repeats every flag under every command, so only flags Obscura has nowhere are extra.
    everywhere = {item.rpartition(" ")[2] for item in want if item.startswith("flag:")}
    extra = sorted({"flag:" + item.rpartition(" ")[2] for item in have if item.startswith("flag:")
                    and item.rpartition(" ")[2] not in everywhere}
                   | {item for item in have - want if item.startswith(("cmd:", "mcp:"))})
    report = {
        "ok": not regressions and not drift,
        "binary": str(binary), "version": seen["version"], "reference": known["version"],
        "regressions": regressions,
        "advertised": {area: f"{count(want & have, area)}/{count(want, area)}" for area in areas},
        "behavioral": f"{len(same)}/{len(cases)}",
        "missing": missing,
        "different": sorted(set(cases) - same),
        "advertised_without_matching_case": sorted(testable - covered),
        "promotable": sorted(({"case:" + name for name in same} | (want & have & covered)) - verified),
        "extra": extra,
        "probes": {"cdp": cdp_note, "webdriver": webdriver_note,
                   "help": "flat: flags are not tied to a command" if seen["flat_help"] else "per command"},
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
