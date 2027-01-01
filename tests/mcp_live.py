#!/usr/bin/env python3
"""MCP tools that act on a page: clicks, forms, keys, scripts, scrolling, waits, console and requests.
Run: CLI_BIN=.tools/ichor-live python3 tests/mcp_live.py --live, or without --live for the normal build.

Scripts may run only on the exact --trusted-origin. A second loopback server stands for every other origin and records
each request. A failed method is added to tests/regressions.json, see scripts/gate.py.
"""
import json
import os
import re
import secrets
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cli
import mcp

# New for every run, so no expected answer can be built into the program.
SECRET = secrets.token_hex(8)
LOG = ("<script>globalThis.log = []; const get = id => document.getElementById(id);"
       "for (const type of ['click', 'input', 'change', 'keydown', 'keypress', 'keyup', 'submit', 'scroll'])"
       "document.addEventListener(type, e => log.push([type, e.target.id || e.target.nodeName, e.isTrusted, e.key ?? null]), true);</script>")
PAGES = {
    "/form": "<title>Form</title><form id=f action=/two><input id=n name=n><input id=old value=abc>"
             "<input id=c type=checkbox name=c><select id=s name=s><option value=a>Apple</option><option value=b>Bee</option></select>"
             "<textarea id=t>ab</textarea><input id=p type=password><button id=go>Go</button></form>"
             "<div id=ce contenteditable>ce</div><p id=r></p><button id=off disabled>Off</button>" + LOG +
             "<script>get('f').addEventListener('submit', e => { if (get('n').value !== 'go') { e.preventDefault(); get('r').textContent = 'sent ' + get('n').value; } });</script>",
    "/two": "<title>Two</title><p>second</p>",
    "/refs": "<title>Refs</title><button id=a>A</button><button id=b>B</button><p id=r></p>"
             "<script>const get = id => document.getElementById(id);"
             "get('a').onclick = () => { const x = document.createElement('button'); x.textContent = 'New'; document.body.prepend(x); get('a').remove(); };"
             "get('b').onclick = () => { get('r').textContent = 'B was clicked'; };</script>",
    "/later": "<title>Later</title><p id=r>first</p><script>setTimeout(() => { document.getElementById('r').textContent = 'WORD';"
              "document.body.insertAdjacentHTML('beforeend', '<b id=made></b>'); globalThis.ready = true; }, 300)</script>",
    "/links": "<title>Links</title><a id=near href=/two>near</a><a id=far href='FOREIGN/two'>far</a>",
    "/tall": "<title>Tall</title><style>body{margin:0}</style><div style='height:3000px'></div><div id=low style='height:100px'>low</div>" + LOG,
    "/console": "<title>Console</title><script>console.log('hello', 1, {a: 1}); console.warn('w'); console.error('bad');"
                "console.assert(false, 'as'); console.log(new Error('boom'));"
                "fetch('/data.json').then(r => r.json()).then(d => console.info(d.word)); fetch('/missing'); fetch('FOREIGN/data.json').catch(() => console.debug('blocked'));</script>",
    "/store": "<title>Store</title><script>globalThis.seen = JSON.stringify([localStorage.getItem('k'), sessionStorage.getItem('s')]);</script>",
    "/mark": "<title>Mark</title><p id=mark>static</p><button id=go>Go</button><script>document.getElementById('mark').textContent = 'ran'</script>",
}
FILES = {"/data.json": json.dumps({"word": SECRET})}


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append(self.path)
        path = self.path.split("?")[0]
        body = PAGES.get(path) or FILES.get(path)
        data = (body or "missing").replace("FOREIGN", self.server.foreign).encode()
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "application/json" if path in FILES else "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class ActCase(unittest.TestCase):
    maxDiff = None

    @classmethod
    def serve(cls, foreign):
        site = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        site.daemon_threads, site.seen, site.foreign = True, [], foreign
        site.base = f"http://127.0.0.1:{site.server_port}"
        threading.Thread(target=site.serve_forever, daemon=True).start()
        cls.addClassCleanup(site.server_close)
        cls.addClassCleanup(site.shutdown)
        return site

    @classmethod
    def setUpClass(cls):
        cls.other = cls.serve("")
        cls.site = cls.serve(cls.other.base)

    def start(self, *args):
        self.client = mcp.Client("--allow-private-network", *args)
        self.addCleanup(self.client.stop)

    def call(self, tool, **arguments):
        result = self.client.request("tools/call", name="browser_" + tool, arguments=arguments)["result"]
        return result["isError"], result["content"][0]["text"]

    def ok(self, want, tool, **arguments):
        self.assertEqual(self.call(tool, **arguments), (False, want))

    def fails(self, want, tool, **arguments):
        self.assertEqual(self.call(tool, **arguments), (True, "Error: " + want))

    def go(self, path, base=None):
        failed, text = self.call("navigate", url=(base or self.site.base) + path)
        self.assertFalse(failed, text)

    def js(self, expression, want):
        """Compares a value, which travels as JSON."""
        failed, text = self.call("evaluate", expression=f"JSON.stringify({expression})")
        self.assertFalse(failed, text)
        self.assertEqual(json.loads(text), want, expression)

    def events(self, *want):
        self.js("log.splice(0)", [list(event) for event in want])


class ActStaticTests(ActCase):
    live = False  # Without --trusted-origin, which the normal build refuses.

    def test_waits_and_requests_work_without_scripts(self):
        self.start()
        self.go("/later")
        self.ok("Found '#r'", "wait_for", selector="#r")
        self.ok('Found text "first"', "wait_for_text", text="first")
        self.ok(f"[200] GET {self.site.base}/later ({len(PAGES['/later'])}B)", "network_requests")
        began = time.monotonic()
        self.fails("Timeout waiting for '#made'. This page runs no scripts, so it cannot change", "wait_for", selector="#made")
        self.assertLess(time.monotonic() - began, 5)

    def test_script_tools_are_refused(self):
        self.start()
        self.go("/mark")
        for tool, arguments in (("click", {"selector": "#go"}), ("evaluate", {"expression": "1"}), ("scroll", {})):
            failed, text = self.call(tool, **arguments)
            self.assertTrue(failed and "scripts do not run on this page" in text, text)
        self.assertIn("static", self.call("snapshot")[1])


class ActLiveTests(ActCase):
    live = True

    def setUp(self):
        self.start("--trusted-origin", self.site.base)

    def test_click(self):
        self.go("/form")
        self.ok("Clicked '#c'", "click", selector="#c")
        self.js("get('c').checked", True)
        self.js("log.splice(0).map(e => e.slice(0, 2))", [["click", "c"], ["input", "c"], ["change", "c"]])
        self.ok("Clicked '#off'", "click", selector="#off")
        self.events()
        self.fails("Element not found: #nope", "click", selector="#nope")
        self.fails("Element not found: [", "click", selector="[")
        self.fails("Missing 'ref' or 'selector' parameter", "click")
        self.fails("unknown ref 'e9-9'; call browser_snapshot first to refresh the ref table", "click", ref="e9-9")

    def test_fill_and_type(self):
        self.go("/form")
        self.ok("Filled '#n' with value", "fill", selector="#n", value=SECRET)
        self.events(["input", "n", True, None], ["change", "n", True, None])
        self.ok("Typed into '#n'", "type", selector="#n", text="é<")
        self.events(["input", "n", True, None])
        self.js("get('n').value", SECRET + "é<")
        for selector, want in (("#t", "abx"), ("#ce", "cex")):
            self.ok(f"Typed into '{selector}'", "type", selector=selector, text="x")
            self.js(f"document.querySelector('{selector}').value ?? get('ce').textContent", want)
        self.ok("Filled '#s' with value", "fill", selector="#s", value="b")
        self.js("get('s').value", "b")
        self.fails("p is not a form field", "fill", selector="#r", value="x")
        self.fails("Missing value parameter", "fill", selector="#n")
        self.fails("Missing text parameter", "type", selector="#n")

    def test_other_tools_see_field_values_but_never_passwords(self):
        self.go("/form")
        self.call("fill", selector="#n", value="now & then")
        self.call("fill", selector="#t", value="a</textarea><b id=no>")
        self.call("fill", selector="#p", value=SECRET)
        self.js("get('n').getAttribute('value')", None)
        text = self.call("snapshot")[1]
        self.assertIn('value="now & then"', text)
        self.ok("0", "count", selector="#no")
        for tool in ("snapshot", "interactive_elements", "detect_forms", "markdown", "console_messages"):
            self.assertNotIn(SECRET, self.call(tool)[1], tool)
        self.js("get('p').value", SECRET)

    def test_press_key_only_reaches_handlers(self):
        self.go("/form")
        self.ok("Pressed key 'Enter'", "press_key", key="Enter", selector="#n")
        self.ok("Pressed key 'a'", "press_key", key="a")
        self.events(["keydown", "n", False, "Enter"], ["keyup", "n", False, "Enter"],
                    ["keydown", "#document", False, "a"], ["keyup", "#document", False, "a"])
        self.js("[get('n').value, get('r').textContent]", ["", ""])
        self.fails("Element not found for key press", "press_key", key="a", selector="#nope")
        self.fails("Missing key parameter", "press_key")

    def test_select_option(self):
        self.go("/form")
        for value, want in (("b", "b"), ("Apple", "a")):
            self.ok(f"Selected '{value}' in '#s'", "select_option", selector="#s", value=value)
            self.events(["change", "s", False, None])
            self.js("get('s').value", want)
        self.fails("Option not found: zzz", "select_option", selector="#s", value="zzz")
        self.fails("Missing selector parameter", "select_option", value="a")

    def test_fill_form(self):
        self.go("/form")
        fields = [{"selector": "#n", "value": "Ann"}, {"selector": "#c", "type": "check"}, {"selector": "#s", "type": "select", "value": "Bee"}]
        self.ok("Filled 3 fields.", "fill_form", fields=fields, submit_selector="#go")
        self.js("[get('c').checked, get('s').value, get('r').textContent]", [True, "b", "sent Ann"])
        self.fails("Filled 1 fields; not submitted. Errors: #nope: error:not found; #s: error:no matching option; Missing 'ref' or 'selector' parameter",
                   "fill_form", fields=[{"selector": "#n", "value": "Bo"}, {"selector": "#nope"}, {"selector": "#s", "type": "select", "value": "zz"}, {}], submit_selector="#go")
        self.js("get('r').textContent", "sent Ann")
        self.fails("Submit target not found: #zip", "fill_form", fields=[], submit_selector="#zip")
        self.fails("Missing fields array", "fill_form")

    def test_evaluate(self):
        self.go("/form")
        for expression, want in (("1 + 1", "2.0"), ("1.5", "1.5"), ("1e16", "1e+16"), ("NaN", "null"), ("undefined", "null"), ("'a\\nb'", "a\nb"),
                                 ("({a: [1, null]})", '{\n  "a": [\n    1,\n    null\n  ]\n}'), ("let q = 4; q", "4.0"), ("q", "4.0"), ("", "null"),
                                 ("new Promise(done => setTimeout(() => done('late'), 100))", "late"),
                                 ("fetch('/data.json').then(r => r.json()).then(d => d.word)", SECRET)):
            with self.subTest(expression):
                self.ok(want, "evaluate", expression=expression)
        self.fails("TypeError: Cannot read properties of null (reading 'x')", "evaluate", expression="null.x")
        self.fails("Error: no", "evaluate", expression="Promise.reject(new Error('no'))")
        self.fails("Missing expression parameter", "evaluate")
        self.fails("Runtime.evaluate promise did not settle within 200ms", "evaluate", expression="new Promise(() => {})", timeoutMs=200)
        self.fails("JavaScript evaluation exceeded 200ms", "evaluate", expression="get('r').textContent = 'loop'; for (;;);", timeoutMs=200)
        # What a stopped script changed is still seen, and the page goes on.
        self.ok("4.0", "evaluate", expression="q")
        self.ok('Found text "loop"', "wait_for_text", text="loop", timeout=1)

    def test_scroll(self):
        self.go("/tall")
        self.ok('Scrolled down. {"x":0,"y":720,"max_y":3100,"viewport_h":720}', "scroll")
        self.ok('Scrolled up. {"x":0,"y":620,"max_y":3100,"viewport_h":720}', "scroll", direction="up", amount=100)
        self.events(["scroll", "#document", True, None], ["scroll", "#document", True, None])
        self.js("[scrollY, document.documentElement.scrollTop, get('low').getBoundingClientRect().top]", [620, 620, 2380])
        self.ok('Scrolled bottom. {"x":0,"y":2380,"max_y":3100,"viewport_h":720}', "scroll", direction="bottom")
        self.ok('Scrolled top. {"x":0,"y":0,"max_y":3100,"viewport_h":720}', "scroll", direction="top")
        self.ok('Scrolled element into view. {"x":0,"y":2380}', "scroll", selector="#low")
        self.fails("Element not found: #nope", "scroll", selector="#nope")
        self.assertTrue(self.call("scroll", direction="zig")[0])

    def test_refs_follow_elements_until_they_are_gone(self):
        self.go("/refs")
        self.assertIn('ref=e1-2 button "B"', self.call("snapshot")[1])
        self.ok("Clicked 'e1-1'", "click", ref="e1-1")
        self.ok("Clicked 'e1-2'", "click", ref="e1-2")
        self.assertIn("B was clicked", self.call("markdown")[1])
        self.assertTrue(self.call("click", ref="e1-1")[0])

    def test_no_poll_after_deadline(self):
        self.go("/form")
        predicate = "(globalThis.polls = (globalThis.polls || 0) + 1) > 1"
        self.fails(f"condition not met within 100 ms after 1 poll(s): {predicate}",
                   "wait_for_function", function=predicate, timeout=100, pollIntervalMs=500)
        self.js("globalThis.polls", 1)

    def test_waits_follow_timers(self):
        self.go("/later")
        self.ok("Found '#made'", "wait_for", selector="#made", timeout=5)
        self.go("/later")
        self.ok('Found text "WORD"', "wait_for_text", text="WORD", timeout=5)
        self.go("/later")
        failed, text = self.call("wait_for_function", function="globalThis.ready", timeout=5000, pollIntervalMs=20)
        self.assertRegex(text, r"^condition met after \d+ poll\(s\)$")
        self.fails("Timeout waiting for '#nope'", "wait_for", selector="#nope", timeout=0.1)
        self.fails('Timeout waiting for text "nope"', "wait_for_text", text="nope", timeout=0.1)
        self.assertRegex(self.call("wait_for_function", function="nope.x", timeout=100)[1], r"^Error: condition not met within 100 ms after \d+ poll\(s\): nope\.x$")
        self.assertIn("SyntaxError", self.call("wait_for_function", function="return 1")[1])
        self.fails("Missing function parameter", "wait_for_function")

    def test_timers_run_before_the_page_is_read(self):
        self.go("/later")
        time.sleep(0.4)
        self.assertIn("WORD", self.call("snapshot")[1])

    def test_console_and_requests(self):
        self.other.seen.clear()
        self.go("/console")
        self.ok("true", "evaluate", expression="new Promise(done => setTimeout(() => done(true), 50))")
        text = self.call("console_messages")[1]
        for line in ('[log] hello 1 {"a":1}', "[warning] w", "[error] bad", "[error] Assertion failed: as", f"[info] {SECRET}", "[debug] blocked"):
            self.assertIn(line, text.splitlines())
        self.assertNotIn("<anonymous>", text)
        requests = self.call("network_requests")[1].splitlines()
        self.assertTrue(requests[0].startswith(f"[200] GET {self.site.base}/console ("), requests)
        self.assertIn(f"[200] GET {self.site.base}/data.json ({len(FILES['/data.json'])}B)", requests)
        self.assertTrue(any(line.startswith(f"[404] GET {self.site.base}/missing ") for line in requests), requests)
        self.assertEqual(self.other.seen, [])
        self.go("/two")
        self.assertEqual(self.call("console_messages")[1], text)
        self.ok(f"[200] GET {self.site.base}/two ({len(PAGES['/two'])}B)", "network_requests")

    def test_links_and_forms_navigate(self):
        self.go("/links")
        self.ok("Clicked '#near'", "click", selector="#near")
        self.js("location.pathname", "/two")
        self.go("/form")
        self.ok("Filled 1 fields.", "fill_form", fields=[{"selector": "#n", "value": "go"}], submit_selector="#go")
        self.js("location.pathname + location.search", "/two?n=go&s=a")
        self.assertFalse(self.call("back")[0])
        self.js("document.title", "Form")

    def test_other_origins_get_no_scripts_and_no_requests(self):
        self.go("/links")
        self.other.seen.clear()
        self.fails("the page tried to open another origin, which is blocked", "click", selector="#far")
        self.js("document.title", "Links")
        self.assertEqual(self.other.seen, [])
        # The user may open it, but its scripts stay off.
        for base in (self.other.base, self.site.base.replace("127.0.0.1", "localhost")):
            self.go("/mark", base)
            self.assertIn("static", self.call("snapshot")[1])
            for tool, arguments in (("click", {"selector": "#go"}), ("evaluate", {"expression": "1"}), ("wait_for_function", {"function": "1"})):
                failed, text = self.call(tool, **arguments)
                self.assertTrue(failed and "scripts do not run on this page" in text, text)
            self.ok("Found '#mark'", "wait_for", selector="#mark")

    def test_document_cookies_share_session_state(self):
        self.go("/store")
        self.assertFalse(self.call("set_cookie", name="first", value="one", domain="127.0.0.1")[0])
        self.js("document.cookie", "first=one")
        self.js("(document.cookie = 'next=two', document.cookie)", "first=one; next=two")
        self.assertEqual({row["name"] for row in json.loads(self.call("storage_state")[1])["cookies"]},
                         {"first", "next"})
        self.assertFalse(self.call("tab_new", url=self.site.base + "/store")[0])
        self.js("document.cookie", "first=one; next=two")
        self.assertFalse(self.call("clear_cookies")[0])
        self.call("tab_switch", tab_id="tab-1")
        self.js("document.cookie", "")

    def test_web_storage_outlives_a_page(self):
        self.go("/store")
        self.js("JSON.parse(seen)", [None, None])
        self.js(f"[localStorage.setItem('k', '{SECRET}'), localStorage.setItem('x', 1), sessionStorage.setItem('s', 2)].length", 3)
        self.assertIn(SECRET, self.call("storage_state")[1])
        self.go("/store")
        self.js("JSON.parse(seen)", [SECRET, "2"])
        self.js("[localStorage.removeItem('k'), sessionStorage.clear()].length", 2)
        self.go("/store")
        self.js("[JSON.parse(seen), Object.keys(localStorage)]", [[None, None], ["x"]])

    def test_an_old_tab_does_not_undo_newer_storage(self):
        self.go("/store")
        self.js("[localStorage.setItem('old', 1)].length", 1)
        self.assertFalse(self.call("tab_new", url=self.site.base + "/store")[0])
        self.js("[localStorage.setItem('k', 'new')].length", 1)
        self.call("tab_switch", tab_id="tab-1")
        self.js("[localStorage.setItem('mine', 1)].length", 1)
        self.go("/store")
        self.js("Object.keys(localStorage).sort()", ["k", "mine", "old"])

    def test_restored_storage_reaches_an_open_page(self):
        self.go("/store")
        self.js(f"[localStorage.setItem('k', '{SECRET}')].length", 1)
        state = json.loads(self.call("storage_state")[1])
        self.js("[localStorage.setItem('k', 'changed')].length", 1)
        failed, text = self.call("set_storage_state", state=state)
        self.assertFalse(failed, text)
        self.js("localStorage.getItem('k')", SECRET)

    def test_saving_storage_keeps_the_refs_of_the_shown_tab(self):
        self.go("/two")
        self.assertFalse(self.call("tab_new", url=self.site.base + "/form")[0])
        ref = re.search(r"ref=(\S+) button \"Go\"", self.call("snapshot")[1])[1]
        self.assertFalse(self.call("storage_state")[0])
        self.ok(f"Clicked '{ref}'", "click", ref=ref)
        self.js("get('r').textContent", "sent ")

    def test_a_page_out_of_memory_becomes_static(self):
        self.go("/mark")
        failed, _ = self.call("evaluate", expression="const all = []; for (;;) all.push(new Array(1e5).fill(all.length))", timeoutMs=60000)
        self.assertTrue(failed)
        self.assertIn("ran", self.call("snapshot")[1])
        self.assertIn("scripts do not run", self.call("evaluate", expression="1")[1])
        self.go("/mark")
        self.ok("1.0", "evaluate", expression="1")


def main():
    if not os.access(cli.BINARY, os.X_OK):
        sys.exit(f"not an executable: {cli.BINARY}")
    case = ActLiveTests if "--live" in sys.argv else ActStaticTests
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(case))
    tests = [getattr(test, "test_case", test) for test, _ in result.failures + result.errors]
    failed = {f"{type(test).__name__}.{test._testMethodName}" for test in tests if isinstance(test, unittest.TestCase)}
    if message := cli.gate.remember(cli.gate.REGRESSIONS, failed):
        print(message, file=sys.stderr)
    return not result.wasSuccessful()


if __name__ == "__main__":
    sys.exit(main())
