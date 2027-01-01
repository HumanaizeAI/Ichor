#!/usr/bin/env python3
"""Persistent page scripts over CDP, for the opt-in V8 build. Run: CLI_BIN=.tools/ichor-live python3 tests/session.py

Scripts may run only on the exact --trusted-origin. A second loopback server stands for every other origin and records
each request, so a test can prove that it was never contacted. A failed method is added to tests/regressions.json, see
scripts/gate.py.
"""
import base64
import json
import os
import pathlib
import secrets
import socket
import subprocess
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
os.environ.setdefault("CLI_BIN", str(ROOT / ".tools/ichor-live"))
import server

# New for every run, so no expected answer can be built into the program.
SECRET = secrets.token_hex(8)
MARK = "<p id=mark>static</p><script>document.getElementById('mark').textContent = 'ran'</script>"
PAGES = {
    "/count": "<title>Count</title><p id=n>0</p><script>let hidden = 0; globalThis.count = 0;"
              "globalThis.bump = () => { hidden += 2; document.getElementById('n').textContent = String(hidden); return hidden; };</script>",
    "/mark": MARK,
    "/app/order": "<script>globalThis.order = []; document.addEventListener('DOMContentLoaded', () => order.push('ready'));"
                  "window.addEventListener('load', () => order.push('load'));</script><script defer src='late.js'></script>"
                  "<script src='now.js'></script><script>order.push('inline')</script>",
    "/foreign-script": "<p id=mark>static</p><script src='FOREIGN/evil.js'></script><script src='/to-foreign.js'></script>"
                       "<script>globalThis.after = true</script>",
    "/form": "<form id=form><input id=name><input id=other><button id=go>Go</button></form><button id=second type=button>Two</button><p id=result></p>"
             "<script>globalThis.log = []; const get = (id) => document.getElementById(id);"
             "for (const type of ['mousedown', 'mouseup', 'click']) for (const id of ['go', 'second']) get(id).addEventListener(type, () => log.push(id + ' ' + type));"
             "get('name').addEventListener('input', () => log.push('input'));"
             "get('form').addEventListener('submit', (event) => { event.preventDefault(); get('result').textContent = 'Hello ' + get('name').value; });</script>",
    "/placed": "<style>body{margin:0}#panel{position:absolute;left:300px;top:200px;width:200px;height:100px}"
               "#go{position:absolute;left:40px;top:30px;width:90px;height:36px;border:0;border-radius:0;background:#ff0000}</style>"
               "<div id=bar style='height:50px'></div><p id=flow style='margin:0;height:20px'></p>"
               "<div id=panel><button id=go></button></div><p id=gone style='display:none'>x</p>"
               "<script>globalThis.hits = []; document.addEventListener('click', (event) => hits.push(event.target.id));"
               "globalThis.rect = (id) => { const r = document.getElementById(id).getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; };</script>",
    "/keys": "<form id=form><input id=name><input id=other><button id=go>Go</button></form><div id=pad style='width:200px;height:100px'></div>"
             "<script>globalThis.log = []; const get = (id) => document.getElementById(id);"
             "for (const type of ['keydown', 'keypress', 'keyup']) document.addEventListener(type, (e) => log.push([type, e.target.id, e.key, e.code, e.shiftKey, e.repeat]));"
             "get('form').addEventListener('submit', (e) => { e.preventDefault(); log.push('submit ' + get('name').value); });"
             "get('pad').addEventListener('wheel', (e) => log.push(['wheel', e.deltaX, e.deltaY, e.clientX, e.ctrlKey]));</script>",
    "/wheel": "<body style='margin:0'><div id=field style='width:4000px;height:6000px'></div>"
              "<script>globalThis.log = []; const field = document.getElementById('field');"
              "field.addEventListener('wheel', e => log.push([e.clientX, e.clientY, e.pageX, e.pageY, scrollX, scrollY]));</script>",
    "/resize": "<style>body{margin:0}#box{width:40px;height:20px;padding:3px;border:2px solid}</style><div id=box></div>",
    "/paint": "<body style='margin:0;background:#0000ff'><div id=box style='width:50px;height:40px;background:#ff0000'></div>"
              "<script>const made = document.createElement('div'); made.setAttribute('style', 'width:50px;height:40px;background:#ffff00'); document.body.append(made);</script></body>",
}
FILES = {
    "/app/now.js": ("text/javascript", "order.push('now')"),
    "/app/late.js": ("text/javascript", "order.push('late')"),
    "/evil.js": ("text/javascript", "document.getElementById('mark').textContent = 'evil'"),
    "/app/data.json": ("application/json", json.dumps({"secret": SECRET, "word": "é✓"}, ensure_ascii=False)),
    "/app/other.txt": ("text/plain", "other " + SECRET),
}
REDIRECTS = {"/to-mark": "/mark", "/to-foreign.js": "/evil.js", "/to-foreign.json": "/app/data.json"}


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        site = self.server
        site.seen.append((self.command, self.path))
        kind, body, status = "text/html", PAGES.get(self.path), 200
        if self.path in FILES:
            kind, body = FILES[self.path]
        if self.path in REDIRECTS:
            status, body = 302, ""
        elif body is None:
            status, body = 404, "missing"
        data = body.replace("FOREIGN", site.foreign).encode()
        self.send_response(status)
        if status == 302:
            self.send_header("Location", site.foreign + REDIRECTS[self.path])
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_POST = do_GET

    def log_message(self, *args):
        pass


class SessionCase(unittest.TestCase):
    """Two fixture servers. `site` is the trusted origin and `other` differs from it only by port."""

    @classmethod
    def setUpClass(cls):
        cls.other, cls.site = cls.serve(""), cls.serve("")
        cls.site.foreign = cls.other.base

    @classmethod
    def serve(cls, foreign):
        site = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        site.daemon_threads, site.seen, site.foreign = True, [], foreign
        site.base = f"http://127.0.0.1:{site.server_port}"
        threading.Thread(target=site.serve_forever, daemon=True).start()
        cls.addClassCleanup(site.server_close)
        cls.addClassCleanup(site.shutdown)
        return site

    def open(self, browser, url):
        """A tab on `url` with its own connection."""
        client = server.Socket(browser.port, "/devtools/browser")
        self.addCleanup(client.close)
        self.assertIn(" 101 ", client.head.splitlines()[0])
        target = client.ok("Target.createTarget", {"url": "about:blank"})["targetId"]
        self.addCleanup(browser.request, "GET", f"/json/close/{target}")
        tab = Tab(client, target, client.ok("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"])
        tab.goto(url)
        return tab

    def eventually(self, tab, expression, want):
        """Fetches and timers may finish after the command that started them."""
        end = time.monotonic() + 5
        while (got := tab.value(expression)) != want and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(got, want, expression)

    def refuses_scripts(self, tab):
        """The page was loaded, but its script did not run and commands cannot run one either."""
        self.assertEqual(tab.markup("#mark"), '<p id="mark">static</p>')
        for wait in (False, True):
            self.assertTrue(tab.fails("Runtime.evaluate", {"expression": "document.getElementById('mark').textContent = 'eval'", "returnByValue": True, "awaitPromise": wait}))
        for method, params in (("Input.dispatchKeyEvent", {"type": "keyDown", "key": "a", "text": "a"}),
                               ("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": 1, "y": 1, "deltaX": 0, "deltaY": 1})):
            self.assertEqual(tab.client.call(method, params, tab.session)["error"]["code"], -32601)
        self.assertEqual(tab.markup("#mark"), '<p id="mark">static</p>')


class Tab:
    def __init__(self, client, target, session):
        self.client, self.target, self.session = client, target, session

    def ok(self, method, params=None):
        return self.client.ok(method, params, self.session)

    def fails(self, method, params=None):
        reply = self.client.call(method, params, self.session)
        return "error" in reply or "exceptionDetails" in reply["result"]

    def goto(self, url):
        done = self.ok("Page.navigate", {"url": url})
        if done.get("errorText"):
            raise AssertionError(f"navigation failed: {done['errorText']}")

    def value(self, expression):
        done = self.ok("Runtime.evaluate", {"expression": expression, "returnByValue": True})
        if "exceptionDetails" in done:
            raise AssertionError(f"{expression} threw: {done['exceptionDetails']}")
        return done["result"].get("value")

    def wait(self, expression):
        """Evaluate and await the result."""
        return self.ok("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True})

    def key(self, key, code, text="", modifiers=0):
        for kind in ("keyDown" if text else "rawKeyDown", "keyUp"):
            self.ok("Input.dispatchKeyEvent", {"type": kind, "key": key, "code": code, "modifiers": modifiers, **({"text": text} if text and kind == "keyDown" else {})})

    def markup(self, selector):
        """Read through the DOM domain, which must agree with the page's scripts."""
        root = self.ok("DOM.getDocument")["root"]["nodeId"]
        node = self.ok("DOM.querySelector", {"nodeId": root, "selector": selector})["nodeId"]
        return self.ok("DOM.getOuterHTML", {"nodeId": node})["outerHTML"] if node else None

    def click(self, selector):
        x, y, width, height = self.value(f"(() => {{ const r = document.querySelector('{selector}').getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; }})()")
        if width <= 0 or height <= 0:
            raise AssertionError(f"{selector} has no size")
        self.mouse(x + width / 2, y + height / 2)

    def mouse(self, x, y):
        for kind, button, buttons in (("mouseMoved", "none", 0), ("mousePressed", "left", 1), ("mouseReleased", "left", 0)):
            self.ok("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": button, "buttons": buttons, "clickCount": int(kind != "mouseMoved")})

    def pixels(self):
        data = self.ok("Page.captureScreenshot", {"format": "png"})["data"]
        return server.decode_png(base64.b64decode(data, validate=True))[2]


class SessionTests(SessionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.browser = server.Running("serve", "--allow-private-network", "--trusted-origin", cls.site.base)
        cls.addClassCleanup(cls.browser.stop)

    def tab(self, path):
        return self.open(self.browser, self.site.base + path)

    def test_values(self):
        tab = self.tab("/count")
        for expression, want in (("1 + 1", 2), ("'a\"é✓'", 'a"é✓'), ("null", None), ("!1", False), ("[1, 'x', null]", [1, "x", None]),
                                 ("({a: {b: 1.5}})", {"a": {"b": 1.5}}), (f"'{SECRET}'.split('').reverse().join('')", SECRET[::-1])):
            with self.subTest(expression=expression):
                self.assertEqual(tab.value(expression), want)

    def test_dom_snapshot_survives_errors_and_parent_changes(self):
        tab = self.tab("/count")
        tab.value("""document.body.innerHTML =
            '<section><b>a</b><b>b</b></section><aside><b>c</b></aside><section><b>d</b></section>'; 1""")
        self.assertEqual(tab.value("Array.from(document.querySelectorAll('section > b'), n => n.textContent)"), ["a", "b", "d"])
        self.assertEqual(tab.value("Array.from(document.querySelectorAll('section *'), n => n.textContent)"), ["a", "b", "d"])
        reply = tab.ok("Runtime.evaluate", {"expression": "document.querySelector('aside').textContent = 'é & <'; throw Error('changed')"})
        self.assertIn("exceptionDetails", reply)
        self.assertEqual(tab.markup("aside"), "<aside>é &amp; &lt;</aside>")
        self.assertEqual(tab.value("document.querySelector('aside').textContent"), "é & <")
        self.assertEqual(tab.markup("aside"), "<aside>é &amp; &lt;</aside>")

    def test_state_persists_between_commands(self):
        tab = self.tab("/count")
        self.assertEqual([tab.value("count += 1") for _ in range(3)], [1, 2, 3])
        self.assertEqual([tab.value("bump()"), tab.value("bump()")], [2, 4])  # A closure of the page's own script.
        self.assertEqual(tab.markup("#n"), '<p id="n">4</p>')
        tab.value("globalThis.kept = document.getElementById('n'); 1")
        self.assertTrue(tab.value("kept === document.getElementById('n') && kept.isConnected"))
        tab.value("document.title = 'Changed'; kept.remove(); 1")
        self.assertEqual(tab.value("document.title"), "Changed")
        self.assertIsNone(tab.markup("#n"))

    def test_an_exception_does_not_end_the_session(self):
        tab = self.tab("/count")
        tab.value("count = 7")
        for expression in ("throw new Error('x')", "missing.name", "1 +"):
            with self.subTest(expression=expression):
                self.assertTrue(tab.fails("Runtime.evaluate", {"expression": expression, "returnByValue": True}))
        self.assertEqual(tab.value("count"), 7)

    def test_a_runaway_script_is_stopped(self):
        tab, bystander = self.tab("/count"), self.tab("/count")
        tab.client.raw.settimeout(45)
        self.assertTrue(tab.fails("Runtime.evaluate", {"expression": "while (true) {}", "returnByValue": True}))
        self.assertEqual(bystander.value("bump()"), 2)
        tab.goto(self.site.base + "/count")
        self.assertEqual(tab.value("bump()"), 2)

    def test_the_time_limit_covers_every_command_and_only_that_command(self):
        """One watchdog serves all commands of a page, so a limit must not leak into the next command or get lost."""
        tab = self.tab("/count")
        tab.client.raw.settimeout(45)
        calls = 0
        for _ in range(2):  # The second round has a limit that was already hit once.
            for _ in range(300):
                calls += 1
                self.assertEqual(tab.value("count += 1"), calls)
            began = time.monotonic()
            reply = tab.client.call("Runtime.evaluate", {"expression": "while (true) {}", "returnByValue": True}, tab.session)
            took = time.monotonic() - began
            self.assertIn("exceeded the", json.dumps(reply))
            self.assertGreater(took, 5)  # The limit is 10 s from this command, not from an earlier one.
            self.assertLess(took, 20)
        self.assertEqual(tab.value("count"), calls)

    def test_navigation_and_reload_start_over(self):
        tab = self.tab("/count")
        tab.value("count = 5; globalThis.extra = 1")
        self.assertTrue(tab.ok("Page.navigate", {"url": self.site.base + "/missing"})["errorText"])
        self.assertEqual(tab.value("[count, extra]"), [5, 1])  # A failed navigation keeps the page.
        tab.ok("Page.reload")
        self.assertEqual(tab.value("[count, typeof extra, bump()]"), [0, "undefined", 2])
        tab.goto(self.site.base + "/mark")
        self.assertEqual(tab.value("[typeof count, document.getElementById('mark').textContent]"), ["undefined", "ran"])
        first = tab.ok("Page.getNavigationHistory")["entries"]
        first = next(entry["id"] for entry in first if entry["url"].endswith("/count"))
        tab.ok("Page.navigateToHistoryEntry", {"entryId": first})
        self.assertEqual(tab.value("[count, bump()]"), [0, 2])

    def test_navigation_binds_a_fresh_runtime(self):
        tab = self.tab("/count")
        seen = set()
        for path in ("/mark", "/count") * 4:
            tab.value(f"globalThis.privateData = Document.prototype.token = '{SECRET}'; "
                      "performance.timeOrigin = -1; document.body.textContent = privateData; 0")
            start = time.time_ns() // 1_000_000
            tab.goto(self.site.base + path)
            self.assertTrue(tab.value("typeof privateData === 'undefined' && !('token' in document) && "
                                      "document.URL === location.href && document.location === location && "
                                      "Object.isFrozen(location) && window === globalThis && document.defaultView === window"))
            self.assertEqual(tab.value("[location.pathname, document.body.firstElementChild.textContent]"),
                             [path, "ran" if path == "/mark" else "0"])
            origin, now, seed = tab.value("[performance.timeOrigin, Date.now(), [Math.random(), Math.random()]]")
            self.assertLessEqual(start, origin)
            self.assertLessEqual(origin, now)
            self.assertNotIn(tuple(seed), seen)
            seen.add(tuple(seed))

    def test_tabs_are_separate_and_close_alone(self):
        one, two = self.tab("/count"), self.tab("/count")
        one.value("count = 1")
        two.value("count = 2")
        self.assertEqual([one.value("count"), two.value("count")], [1, 2])
        self.assertTrue(one.client.ok("Target.closeTarget", {"targetId": one.target})["success"])
        self.assertTrue(one.fails("Runtime.evaluate", {"expression": "count", "returnByValue": True}))
        self.assertEqual([two.value("count"), two.value("bump()")], [2, 2])

    def test_closed_tabs_give_their_scripts_back(self):
        client = self.tab("/count").client
        for number in range(70):  # More than the 64 tabs that may be open at once.
            target = client.ok("Target.createTarget", {"url": "about:blank"})["targetId"]
            tab = Tab(client, target, client.ok("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"])
            tab.goto(self.site.base + "/count")
            self.assertEqual(tab.value("bump()"), 2, number)
            client.ok("Target.closeTarget", {"targetId": target})

    def test_external_scripts_run_in_order(self):
        tab = self.tab("/app/order")
        self.eventually(tab, "order", ["now", "inline", "late", "ready", "load"])

    def test_fetch(self):
        tab = self.tab("/app/order")
        tab.value("globalThis.got = null; Promise.all([fetch('data.json').then((r) => r.json()), fetch('/app/other.txt').then((r) => r.text())])"
                  ".then((all) => { got = all; document.body.setAttribute('data-got', all[0].word); }); 1")
        self.eventually(tab, "got", [{"secret": SECRET, "word": "é✓"}, "other " + SECRET])
        self.assertIn('data-got="é✓"', tab.markup("body"))
        tab.value("globalThis.lost = null; fetch('/missing').then((r) => { lost = r.ok; }, () => { lost = false; }); 1")
        self.eventually(tab, "lost", False)

    def test_other_origins_are_never_contacted(self):
        self.other.seen.clear()
        tab = self.tab("/foreign-script")
        self.eventually(tab, "globalThis.after", True)
        self.assertEqual(tab.value("document.getElementById('mark').textContent"), "static")
        # The second address is on the trusted origin and redirects away from it.
        for url in (self.other.base + "/app/data.json", self.site.base + "/to-foreign.json"):
            with self.subTest(url=url):
                tab.value(f"globalThis.state = null; fetch('{url}').then((r) => {{ state = r.ok ? 'read' : 'failed'; }}, () => {{ state = 'failed'; }}); 1")
                self.eventually(tab, "state", "failed")
        self.assertEqual(self.other.seen, [])

    def test_a_post_is_not_sent_as_a_get(self):
        tab = self.tab("/app/order")
        self.site.seen.clear()
        tab.value("globalThis.state = null; Promise.resolve().then(() => fetch('/app/data.json', {method: 'POST', body: 'x'}))"
                  ".then(() => { state = 'done'; }, () => { state = 'refused'; }); 1")
        self.eventually(tab, "state !== null", True)
        self.assertNotIn(("GET", "/app/data.json"), self.site.seen)

    def test_untrusted_pages_stay_static(self):
        for url in (self.other.base + "/mark", self.site.base + "/to-mark"):  # The second is redirected to the other origin.
            with self.subTest(url=url):
                tab = self.tab("/count")
                tab.goto(url)
                self.refuses_scripts(tab)
                tab.goto(self.site.base + "/mark")
                self.assertEqual(tab.markup("#mark"), '<p id="mark">ran</p>')

    def test_constraint_submission(self):
        tab = self.tab("/form")
        self.assertEqual(tab.value("""(() => {
            const form = get('form'), a = get('name'), b = get('other');
            a.type = 'email'; a.value = 'invalid';
            b.setAttribute('pattern', '[0-9]{2}'); b.value = 'prefix12';
            form.addEventListener('invalid', e => { log.push([e.target.id, e.cancelable, e.bubbles]); e.preventDefault() }, true);
            form.addEventListener('submit', e => log.push(e.submitter?.id || 'form'));
            form.requestSubmit();
            return log;
        })()"""), [["name", True, False], ["other", True, False]])
        self.assertEqual(tab.value("""(() => {
            log.length = 0;
            const form = get('form'), a = get('name'), b = get('other'), go = get('go');
            a.value = 'x@example.org'; b.value = '12';
            b.setCustomValidity('taken');
            go.click();
            go.formNoValidate = true;
            form.requestSubmit(go);
            form.noValidate = true;
            form.requestSubmit();
            const ok = form.reportValidity();
            b.setCustomValidity('');
            form.noValidate = false;
            form.requestSubmit();
            return [ok, log];
        })()"""), [False, ["go click", ["other", True, False], "go", "form", ["other", True, False], "form"]])

    def test_constraint_edits(self):
        tab = self.tab("/form")
        tab.value("get('name').setAttribute('minlength', '3'); get('name').focus(); 1")
        tab.ok("Input.insertText", {"text": "xy"})
        self.assertEqual(tab.value("get('form').checkValidity()"), False)
        self.assertTrue(tab.value("get('name').validity.tooShort"))
        tab.ok("Input.insertText", {"text": "z"})
        self.assertTrue(tab.value("get('form').checkValidity()"))
        self.assertTrue(tab.value("get('name').value = 'x'; get('name').checkValidity()"))

    def check_page(self, tab, markup, setup, cases):
        """Replace the body, run `setup` as globals, then check each expression in order."""
        tab.value(f"document.body.innerHTML = {json.dumps(markup)}; {setup}; 1")
        for expression, want in cases:
            with self.subTest(expression=expression):
                self.assertEqual(tab.value(expression), want)

    def test_control_validity(self):
        tab = self.tab("/form")
        self.check_page(tab, """<form><input type=email multiple required><input type=number min=0.1 max=1 step=0.2>
            <input type=url><textarea required></textarea><button>send</button></form>""",
            "var [mail, n, link, note, button] = document.querySelectorAll('input,textarea,button'); var state = mail.validity",
            [
            ("[typeof state, typeof mail.setCustomValidity, typeof document.forms[0].checkValidity]",
             ["object", "function", "function"]),
            ("[state === mail.validity, state instanceof ValidityState, state.valueMissing, state.valid]", [True, True, True, False]),
            ("(mail.value = 'ok@example.org, bad', [state.valueMissing, state.typeMismatch, !!mail.validationMessage])", [False, True, True]),
            ("(mail.value = 'a@b, c@d', [state.valid, mail.validationMessage])", [True, ""]),
            ("(mail.pattern = '.+@b', state.patternMismatch)", True),
            ("(mail.pattern = '[', state.valid)", True),
            ("(n.value = '0.3', n.validity.valid)", True),
            ("(n.value = '0.4', n.validity.stepMismatch)", True),
            ("(n.step = 'any', n.validity.valid)", True),
            ("(n.value = '-1', n.validity.rangeUnderflow)", True),
            ("(n.value = '2', n.validity.rangeOverflow)", True),
            ("(link.value = '/relative', link.validity.typeMismatch)", True),
            ("(link.value = 'https://example.org/', link.checkValidity())", True),
            ("(note.setCustomValidity('review'), [note.validationMessage, note.validity.customError, note.validity.valueMissing])",
             ["review", True, True]),
            ("(note.disabled = true, [note.willValidate, note.validationMessage, note.checkValidity(), note.validity.customError])",
             [False, "", True, True]),
            ("(note.disabled = false, note.setCustomValidity(''), note.value = 'ok', note.reportValidity())", True),
            ("(button.setCustomValidity('wait'), [button.checkValidity(), button.validity.customError])", [False, True]),
            ("(button.type = 'button', [button.willValidate, button.checkValidity(), button.validity.valid])", [False, True, False]),
            ])

    def test_form_constraints(self):
        tab = self.tab("/form")
        self.check_page(tab, """<form id=f><fieldset disabled><input required></fieldset>
            <input required type=hidden><input required readonly><input type=checkbox required id=box>
            <input type=radio required name=g id=a><input type=radio name=g id=b>
            <select required id=s><option value="">choose</option><option value="">empty</option></select>
            <select required multiple><option selected value="">empty</option></select></form>
            <input form=f required id=outside><form><input type=radio name=g checked></form>""",
            "var controls = [...document.querySelectorAll('input,select,textarea,button')], byId = id => document.getElementById(id); "
            "var invalid = () => controls.filter(e => !e.checkValidity()).map(e => e.id)",
            [
            ("invalid()", ["box", "a", "b", "s", "outside"]),
            ("(byId('box').checked = true, byId('b').checked = true, byId('s').selectedIndex = 1, invalid())",
             ["outside"]),
            ("(byId('outside').value = 'yes', [invalid().length, byId('f').checkValidity()])", [0, True]),
            ("(byId('s').selectedIndex = -1, byId('s').validity.valueMissing)", True),
            ])
        self.check_page(tab, '<form>' + '<input required pattern="[a-z]+" value="ok">' * 100 + '</form>', "1", [
            ("""(() => {
                const form = document.forms[0], controls = form.elements, seen = [];
                form.addEventListener('invalid', e => seen.push([...controls].indexOf(e.target)), true);
                const before = form.checkValidity();
                controls[0].value = '1';
                controls[99].value = '2';
                return [controls.length, before, form.checkValidity(), seen];
            })()""", [100, True, False, [0, 99]]),
        ])

    def test_typing(self):
        tab = self.tab("/form")
        tab.value("document.getElementById('name').focus(); 1")
        self.assertEqual(tab.value("document.activeElement.id"), "name")
        tab.ok("Input.insertText", {"text": "a\"<é"})
        tab.ok("Input.insertText", {"text": SECRET})
        self.assertEqual(tab.value("[document.getElementById('name').value, document.getElementById('other').value, log]"),
                         ["a\"<é" + SECRET, "", ["input", "input"]])

    def test_clicks_reach_the_element_at_the_point(self):
        tab = self.tab("/form")
        tab.value("document.getElementById('name').focus(); 1")
        tab.ok("Input.insertText", {"text": SECRET})
        tab.value("log.length = 0; 1")
        tab.click("#second")
        self.assertEqual(tab.value("[log, document.getElementById('result').textContent]"), [["second mousedown", "second mouseup", "second click"], ""])
        tab.value("log.length = 0; 1")
        tab.mouse(1200, 700)  # Nothing is there.
        self.assertEqual(tab.value("log"), [])
        tab.click("#go")
        self.assertEqual(tab.value("log"), ["go mousedown", "go mouseup", "go click"])
        self.assertEqual(tab.markup("#result"), f'<p id="result">Hello {SECRET}</p>')

    def test_focus_and_pointer_events_ignore_page_closest(self):
        tab = self.tab("/form")
        tab.value("""document.body.innerHTML = '<input id=a><fieldset disabled><button type=button id=b>Go</button></fieldset>';
            Element.prototype.closest = () => null;
            for (const type of ['pointerdown','mousedown','blur','focusout','focus','focusin','pointerup','mouseup','click'])
                document.addEventListener(type, e => log.push(type + ' ' + e.target.id), true);
            get('a').focus(); log.length = 0; get('b').focus(); 1""")
        self.assertEqual(tab.value("[document.activeElement.id, log]"), ["a", []])
        tab.value("get('a').blur(); log.length = 0")
        tab.click("#b")
        self.assertEqual(tab.value("log"), ["pointerdown b", "pointerup b"])
        tab.value("get('b').parentElement.removeAttribute('disabled'); get('a').focus(); log.length = 0")
        tab.click("#b")
        self.assertEqual(tab.value("[document.activeElement.id, log]"), ["b", [
            "pointerdown b", "mousedown b", "blur a", "focusout a", "focus b", "focusin b",
            "pointerup b", "mouseup b", "click b"]])
        tab.value("get('b').onblur = () => get('a').disabled = true; get('a').focus(); 1")
        self.assertTrue(tab.value("document.activeElement === document.body"))

    def test_hit_order_after_move_scroll_and_replacement(self):
        tab = self.tab("/placed")
        tab.value("""const panel = document.getElementById('panel'), go = document.getElementById('go');
            const style = document.querySelector('style'); style.textContent = style.textContent.replace('#go', '#go,#copy');
            const copy = go.cloneNode(true); copy.id = 'copy'; panel.append(copy);
            const filler = document.createElement('div'); filler.style.height = '2000px';
            filler.innerHTML = '<i hidden></i>'.repeat(1000); panel.before(filler);
            globalThis.at = () => document.elementFromPoint(360, 240)?.id; 1""")
        self.assertEqual(tab.value("at()"), "copy")
        self.assertEqual(tab.value("panel.append(go); at()"), "go")
        self.assertTrue(tab.value("scrollTo(0, 150); scrollY === 150 && at() !== 'go' && document.elementFromPoint(360, 90) === go"))
        tab.value("""go.addEventListener('mousedown', () => go.remove());
            copy.addEventListener('pointerup', () => hits.push('up')); 1""")
        tab.mouse(360, 90)
        self.assertEqual(tab.value("hits"), ["up"])
        tab.mouse(360, 90)
        self.assertEqual(tab.value("hits"), ["up", "up", "copy"])
        self.assertIsNone(tab.value("document.elementFromPoint(-1, 90)"))

    def test_keys_edit_the_focused_field(self):
        tab = self.tab("/keys")
        tab.value("get('name').focus(); 1")
        tab.key("A", "KeyA", "A", modifiers=8)
        self.assertEqual(tab.value("log"), [["keydown", "name", "A", "KeyA", True, False], ["keypress", "name", "A", "KeyA", True, False],
                                            ["keyup", "name", "A", "KeyA", True, False]])
        for letter in "bc\"é":
            tab.key(letter, "", letter)
        tab.key("Backspace", "Backspace")
        self.assertEqual(tab.value("get('name').value"), 'Abc"')
        tab.ok("Input.dispatchKeyEvent", {"type": "char", "text": "z"})
        tab.value("log.length = 0; 1")
        tab.ok("Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": "q", "text": "q", "autoRepeat": True})  # Types nothing by itself.
        self.assertEqual(tab.value("[get('name').value, log]"), ['Abc"z', [["keydown", "name", "q", "", False, True]]])
        tab.value("log.length = 0; 1")
        tab.key("Enter", "Enter", "\r")
        self.assertIn('submit Abc"z', tab.value("log"))
        tab.key("Tab", "Tab")
        self.assertEqual(tab.value("document.activeElement.id"), "other")
        tab.key("Tab", "Tab", modifiers=8)
        self.assertEqual(tab.value("document.activeElement.id"), "name")
        tab.value("document.addEventListener('keydown', (e) => e.preventDefault()); 1")
        tab.key("x", "KeyX", "x")
        self.assertEqual(tab.value("get('name').value"), 'Abc"z')

    def test_the_wheel_reaches_listeners_without_scrolling(self):
        tab = self.tab("/keys")
        x, y = tab.value("(() => { const r = get('pad').getBoundingClientRect(); return [r.x + 5, r.y + 5]; })()")
        wheel = {"type": "mouseWheel", "x": x, "y": y, "deltaX": 1.5, "deltaY": -120, "modifiers": 2}
        tab.ok("Input.dispatchMouseEvent", wheel)
        self.assertEqual(tab.value("log"), [["wheel", 1.5, -120, x, True]])
        self.assertEqual(tab.value("[scrollX, scrollY, get('pad').getBoundingClientRect().x + 5]"), [0, 0, x])
        tab.ok("Input.dispatchMouseEvent", {**wheel, "x": 1200, "y": 700})  # Nothing listens there.
        self.assertEqual(tab.value("log.length"), 1)

    def test_wheel_scrolls_the_viewport_unless_canceled(self):
        tab = self.tab("/wheel")

        def wheel(dx, dy):
            tab.ok("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": 30, "y": 40, "deltaX": dx, "deltaY": dy})

        wheel(12, 125)
        self.assertEqual(tab.value("[scrollX, scrollY, pageXOffset, pageYOffset, document.scrollingElement.scrollLeft,"
                                   " document.scrollingElement.scrollTop, field.getBoundingClientRect().x, field.getBoundingClientRect().y]"),
                         [12, 125, 12, 125, 12, 125, -12, -125])
        tab.value("document.addEventListener('wheel', e => e.preventDefault(), {passive: false, once: true})")
        wheel(4, 42)
        self.assertEqual(tab.value("[scrollX, scrollY, log]"),
                         [12, 125, [[30, 40, 30, 40, 0, 0], [30, 40, 42, 165, 12, 125]]])
        tab.value("field.addEventListener('wheel', e => e.preventDefault(), {passive: true, once: true})")
        wheel(-8, 20)
        self.assertEqual(tab.value("[scrollX, scrollY]"), [4, 145])
        for _ in range(40):
            wheel(1, 2)
        self.assertEqual(tab.value("[scrollX, scrollY, log.length]"), [44, 225, 43])
        wheel(10000, 10000)
        self.assertEqual(tab.value("[scrollX + innerWidth, scrollY + innerHeight]"), [4000, 6000])
        wheel(-10000, -10000)
        self.assertEqual(tab.value("[scrollX, scrollY]"), [0, 0])

    def test_invalid_input_events_do_not_reach_the_page(self):
        tab = self.tab("/keys")
        for method, params in (("Input.dispatchKeyEvent", {"type": "keyPress"}), ("Input.dispatchKeyEvent", {"type": "keyDown", "text": 1}),
                               ("Input.dispatchKeyEvent", {"type": "keyDown", "key": "a", "commands": ["selectAll"]}),
                               ("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": 20, "y": 60})):
            with self.subTest(method=method, params=params):
                self.assertEqual(tab.client.call(method, params, tab.session)["error"]["code"], -32602)
        self.assertEqual(tab.value("log"), [])

    def test_awaited_promises(self):
        tab = self.tab("/app/order")
        for expression, want in ((f"Promise.resolve('{SECRET}')", SECRET), ("7", 7), ("Promise.resolve(null)", None),
                                 ("(async () => [1, {a: await 2}])()", [1, {"a": 2}]), ("new Promise((done) => setTimeout(done, 120, 'late'))", "late"),
                                 ("(async () => { for (let i = 0; i < 3; i++) await new Promise((next) => setTimeout(next, 10)); return 'steps'; })()", "steps"),
                                 ("fetch('data.json').then((r) => r.json()).then((d) => new Promise((done) => setTimeout(() => done(d.secret), 20)))", SECRET),
                                 ("({then(done) { done('thenable'); }})", "thenable")):
            with self.subTest(expression=expression):
                done = tab.wait(expression)
                self.assertNotIn("exceptionDetails", done)
                self.assertEqual(done["result"]["value"], want)
        self.assertEqual(tab.wait("Promise.resolve()")["result"], {"type": "undefined"})
        tab.wait("new Promise((done) => setTimeout(() => { document.title = 'Waited'; done(); }, 20))")
        self.assertEqual(tab.markup("title"), "<title>Waited</title>")

    def test_rejected_promises_are_exceptions(self):
        tab = self.tab("/count")
        for expression, why in (("Promise.reject(new TypeError('early'))", "early"), ("new Promise((_, no) => setTimeout(no, 30, 'late'))", "late"),
                                ("Promise.reject('')", ""), ("Promise.reject()", ""), ("(() => { throw new Error('direct'); })()", "direct")):
            with self.subTest(expression=expression):
                self.assertIn(why, tab.wait(expression)["exceptionDetails"]["exception"]["description"])
        self.assertEqual(tab.wait("Promise.resolve(bump())")["result"]["value"], 2)  # Nothing stale is left.

    def test_await_reads_the_state_of_a_promise_and_not_its_then(self):
        tab = self.tab("/count")
        done = tab.wait("Object.assign(Promise.resolve(13), { then: (done) => done(43) })")
        self.assertEqual(done["result"]["value"], 13)
        reply = tab.wait("(() => { const p = Promise.reject(bump()); p.then = (done) => done(99); return p; })()")
        self.assertEqual(reply["exceptionDetails"]["exception"]["value"], 2)
        reply = tab.wait("({ then(done, fail) { fail(bump()); done(99); } })")
        self.assertEqual(reply["exceptionDetails"]["exception"]["value"], 4)
        self.assertEqual(tab.value("bump()"), 6)  # Each thenable ran once.

    def test_the_text_says_whether_a_thrown_value_was_in_a_promise(self):
        tab = self.tab("/count")
        for expression, text in (("Promise.reject(new TypeError('x'))", "Uncaught (in promise) TypeError: x"),
                                 ("Promise.reject(42)", "Uncaught (in promise)"), ("({ get then() { throw 'no'; } })", "Uncaught (in promise)"),
                                 ("throw new Error('direct')", "Uncaught")):
            with self.subTest(expression=expression):
                self.assertEqual(tab.wait(expression)["exceptionDetails"]["text"], text)
        page = tab.ok("Runtime.evaluate", {"expression": "globalThis"})["result"]["objectId"]
        called = tab.ok("Runtime.callFunctionOn", {"functionDeclaration": "async () => { throw 7; }", "objectId": page,
                        "awaitPromise": True, "returnByValue": True})
        self.assertEqual((called["exceptionDetails"]["text"], called["exceptionDetails"]["exception"]["value"]), ("Uncaught (in promise)", 7))

    def test_a_thrown_proxy_that_refuses_inspection_is_still_an_exception(self):
        tab = self.tab("/count")
        hostile = "new Proxy({}, { getPrototypeOf() { throw 42; } })"
        revoked = "(() => { const r = Proxy.revocable({}, {}); r.revoke(); return r.proxy; })()"
        for value in (hostile, revoked):
            for expression in (f"throw {value}", f"Promise.reject({value})"):
                with self.subTest(expression=expression):
                    reply = tab.wait(expression)
                    self.assertEqual(reply["exceptionDetails"]["exception"]["type"], "object")
                    self.assertTrue(reply["exceptionDetails"]["exception"]["objectId"])
        self.assertEqual(tab.wait("Promise.resolve(bump())")["result"]["value"], 2)  # The page still works.

    def test_many_awaited_rejections_keep_their_own_reasons(self):
        tab = self.tab("/count")
        for number in range(200):
            reply = tab.wait(f"new Promise((_, fail) => queueMicrotask(() => fail({number})))")
            self.assertEqual(reply["exceptionDetails"]["exception"]["value"], number)
        long = tab.wait("Promise.reject('r'.repeat(1 << 20))")["exceptionDetails"]["exception"]["value"]
        self.assertEqual(long, "r" * (1 << 20))

    def test_a_bigint_is_a_result_and_not_an_exception(self):
        tab = self.tab("/count")
        for expression in ("Promise.resolve(1n)", "1n"):
            reply = tab.wait(expression)
            self.assertNotIn("exceptionDetails", reply)
            self.assertEqual((reply["result"]["type"], reply["result"]["unserializableValue"]), ("bigint", "1n"))

    def test_a_promise_that_never_settles_is_given_up(self):
        tab = self.tab("/count")
        tab.client.raw.settimeout(30)
        began = time.monotonic()
        reply = tab.client.call("Runtime.evaluate", {"expression": "new Promise((done) => { globalThis.finish = done; })", "awaitPromise": True}, tab.session)
        self.assertIn("did not settle", reply["error"]["message"])
        self.assertLess(time.monotonic() - began, 20)
        tab.value("finish('stale'); 1")
        self.assertEqual(tab.wait("Promise.resolve('fresh')")["result"]["value"], "fresh")

    def test_other_clients_can_use_a_page_that_awaits(self):
        tab = self.tab("/count")
        other = server.Socket(self.browser.port, "/devtools/browser")
        self.addCleanup(other.close)
        second = Tab(other, tab.target, other.ok("Target.attachToTarget", {"targetId": tab.target, "flatten": True})["sessionId"])
        for finish, want in (("finish(bump())", 2), (None, None)):
            with self.subTest(finish=finish):
                tab.value("globalThis.finish = null; 1")
                params = {"expression": "new Promise((done) => { globalThis.finish = done; })", "returnByValue": True, "awaitPromise": True}
                tab.client.raw.sendall(server.encode(1, json.dumps({"id": 5000, "method": "Runtime.evaluate", "params": params, "sessionId": tab.session}).encode()))
                self.eventually(second, "finish !== null", True)
                self.assertEqual(second.wait("Promise.resolve('mine')")["result"]["value"], "mine")
                if finish:
                    second.value(finish + "; 1")
                else:
                    second.goto(self.site.base + "/count")  # The promise goes away with its page.
                while (reply := tab.client.receive()).get("id") != 5000:
                    pass
                if finish:
                    self.assertEqual(reply["result"]["result"]["value"], want)
                else:
                    self.assertIn("page changed", reply["result"]["exceptionDetails"]["exception"]["description"])

    def test_markup_and_scripts_agree_on_svg(self):
        tab = self.tab("/count")
        tab.value("""(() => {
          const make = name => document.createElementNS('http://www.w3.org/2000/svg', name), svg = make('svg'), paint = make('linearGradient');
          paint.id = 'paint'; svg.append(paint); document.body.append(svg);
        })()""")
        root = tab.ok("DOM.getDocument")["root"]["nodeId"]
        node = tab.ok("DOM.querySelector", {"nodeId": root, "selector": "#paint"})["nodeId"]
        held = tab.ok("DOM.resolveNode", {"nodeId": node})["object"]["objectId"]
        name = tab.ok("Runtime.callFunctionOn", {"objectId": held, "functionDeclaration": "function () { return [this.localName, this instanceof SVGElement]; }", "returnByValue": True})
        self.assertEqual(name["result"]["value"], ["linearGradient", True])

    def test_screenshots_show_script_changes(self):
        tab = self.tab("/paint")
        red, yellow, green, blue = (255, 0, 0), (255, 255, 0), (0, 255, 0), (0, 0, 255)
        pixel = tab.pixels()
        self.assertEqual([pixel(10, 10), pixel(10, 50), pixel(10, 90), pixel(60, 10)], [red, yellow, blue, blue])
        tab.value("document.getElementById('box').setAttribute('style', 'width:80px;height:40px;background:#00ff00'); 1")
        pixel = tab.pixels()
        self.assertEqual([pixel(10, 10), pixel(70, 10), pixel(10, 50), pixel(90, 10)], [green, green, yellow, blue])

    def test_resize_observer_tracks_layout_and_target_lifetime(self):
        tab = self.tab("/placed")
        done = tab.wait("""new Promise(resolve => {
            const panel = document.getElementById('panel'), flow = document.getElementById('flow');
            const seen = [], observer = new ResizeObserver(entries => {
                seen.push(entries.map(e => [e.target.id, e.contentRect.width, e.contentRect.height]));
                resolve(seen[0]);
            });
            observer.observe(flow);
            observer.observe(panel);
            observer.unobserve(flow);
            Object.assign(window, {panel, seen, observer});
        })""")
        self.assertNotIn("exceptionDetails", done)
        self.assertEqual(done["result"]["value"], [["panel", 200, 100]])
        frame = "new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done(seen))))"
        for change, expected in [
            ("panel.style.left = '100px'; panel.setAttribute('title', 'x')", []),
            ("document.querySelector('style').textContent += '#panel{width:250px}'", [250]),
            ("panel.remove()", [250, 0]),
            ("document.body.append(panel)", [250, 0, 250]),
            ("observer.disconnect(); panel.style.width = '300px'", [250, 0, 250]),
            ("observer.observe(panel)", [250, 0, 250, 300]),
        ]:
            answer = tab.wait(change + "; " + frame)
            self.assertEqual(answer["result"]["value"], [[["panel", w, 100 if w else 0]] for w in [200, *expected]], change)

    def test_resize_observer_reports_content_box_inside_padding_and_border(self):
        tab = self.tab("/resize")
        done = tab.wait("""new Promise(resolve => {
            const box = document.getElementById('box'), seen = [];
            const observer = new ResizeObserver(entries => {
                for (const e of entries) seen.push([e.contentRect.x, e.contentRect.y, e.contentRect.width, e.contentRect.height,
                    e.borderBoxSize[0].inlineSize, e.borderBoxSize[0].blockSize]);
                if (seen.length === 2) { observer.disconnect(); resolve(seen); }
            });
            observer.observe(box);
            setTimeout(() => { box.style.width = '70px'; }, 40);
        })""")
        self.assertNotIn("exceptionDetails", done)
        self.assertEqual(done["result"]["value"], [[3, 3, 40, 20, 50, 30], [3, 3, 70, 20, 80, 30]])

    def test_resize_observer_validates_arguments_and_cancels_pending_frames(self):
        tab = self.tab("/resize")
        names = tab.value("""(() => {
            const names = [], attempt = f => { try { f(); names.push('ok'); } catch (e) { names.push(e.name); } };
            attempt(() => new ResizeObserver(null));
            attempt(() => new ResizeObserver(() => {}).observe(document));
            attempt(() => new ResizeObserver(() => {}).unobserve(null));
            attempt(() => new ResizeObserver(() => {}).observe(document.body, { box: 'margin-box' }));
            attempt(() => ResizeObserver.prototype.disconnect.call({}));
            return names;
        })()""")
        self.assertEqual(names, ["TypeError"] * 5)
        done = tab.wait("""new Promise(resolve => {
            let count = 0;
            const target = document.getElementById('box'), observer = new ResizeObserver(() => count++);
            observer.observe(target);
            observer.unobserve(target);
            observer.observe(document.createElement('div'));
            observer.disconnect();
            observer.observe(target);
            queueMicrotask(() => observer.disconnect());
            setTimeout(() => resolve(count), 100);
        })""")
        self.assertEqual(done["result"]["value"], 0)

    def test_resize_observer_delivers_only_changed_boxes_once_per_frame(self):
        tab = self.tab("/resize")
        done = tab.wait("""new Promise(resolve => {
            const log = [], targets = Array.from({ length: 128 }, (_, i) => {
                const t = document.createElement('div');
                t.style.cssText = 'width:' + (20 + i) + 'px;height:12px';
                document.body.append(t);
                return t;
            });
            const observer = new ResizeObserver(entries => {
                log.push([entries.length, entries.reduce((sum, e) => sum + e.contentRect.width, 0)]);
            });
            for (const t of targets) observer.observe(t);
            setTimeout(() => { for (const t of targets.slice(0, 64)) t.style.width = '100px'; }, 40);
            setTimeout(() => { for (const t of targets) t.style.padding = '1px'; }, 80);
            setTimeout(() => { observer.disconnect(); for (const t of targets) t.remove(); resolve(log); }, 120);
        })""")
        self.assertNotIn("exceptionDetails", done)
        self.assertEqual(done["result"]["value"], [[128, 10688], [64, 6400]])

    def test_boxes_clicks_and_screenshots_agree_as_the_page_changes(self):
        tab, red, white = self.tab("/placed"), (255, 0, 0), (255, 255, 255)
        self.assertEqual(tab.value("['go', 'panel', 'flow', 'gone'].map(rect)"),
                         [[340, 230, 90, 36], [300, 200, 200, 100], [0, 50, tab.value("innerWidth"), 20], [0, 0, 0, 0]])
        pixel = tab.pixels()
        self.assertEqual([pixel(340, 230), pixel(429, 265), pixel(339, 230), pixel(430, 265)], [red, red, white, white])
        tab.click("#go")
        tab.mouse(335, 240)  # Beside the button, on its panel.
        self.assertEqual(tab.value("hits"), ["go", "panel"])
        # A style sheet, an attribute and a new element each move something.
        tab.value("document.querySelector('style').textContent += '#panel{left:500px}';"
                  "document.getElementById('bar').setAttribute('style', 'height:80px');"
                  "const added = document.createElement('div'); added.id = 'added'; added.setAttribute('style', 'height:15px');"
                  "document.getElementById('flow').before(added); hits.length = 0; 1")
        self.assertEqual(tab.value("['go', 'added', 'flow'].map((id) => rect(id).slice(0, 2))"), [[540, 230], [0, 80], [0, 95]])
        pixel = tab.pixels()
        self.assertEqual([pixel(540, 230), pixel(385, 248)], [red, white])
        tab.mouse(385, 248)  # Where the button was.
        self.assertNotIn("go", tab.value("hits"))
        tab.click("#go")
        self.assertEqual(tab.value("hits.at(-1)"), "go")
        tab.value("document.getElementById('go').remove(); 1")
        self.assertEqual(tab.value("document.elementFromPoint(585, 248).id"), "panel")


PAGES["/links"] = "<a id=in href='/mark'>in</a><br><a id=out href='FOREIGN/mark'>out</a><form action='/count'><input name=q value=1><button id=go>go</button></form>"
PAGES["/count?q=1"] = PAGES["/count"]


class SessionRuntimeTests(SessionCase):
    """Navigation from inside a page, failed downloads, memory limits, and what pages must not share."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.browser = server.Running("serve", "--allow-private-network", "--trusted-origin", cls.site.base)
        cls.addClassCleanup(cls.browser.stop)

    def click(self, tab, selector):
        """Returns the reply to the mouse release, which is when a click acts."""
        x, y = tab.value(f"(() => {{ const r = document.querySelector('{selector}').getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }})()")
        for kind in ("mousePressed", "mouseReleased"):
            reply = tab.client.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1}, tab.session)
        return reply

    def test_a_clicked_link_navigates(self):
        tab = self.open(self.browser, self.site.base + "/links")
        self.click(tab, "#in")
        self.eventually(tab, "document.getElementById('mark')?.textContent", "ran")

    def test_a_get_form_navigates(self):
        tab = self.open(self.browser, self.site.base + "/links")
        self.click(tab, "#go")
        self.eventually(tab, "location.search", "?q=1")

    def test_a_link_to_another_origin_is_blocked(self):
        tab = self.open(self.browser, self.site.base + "/links")
        seen = len(self.other.seen)
        self.assertIn("error", self.click(tab, "#out"))
        self.assertEqual(len(self.other.seen), seen)
        self.assertEqual(tab.value("location.pathname"), "/links")

    def test_fetch_resolves_for_a_missing_file(self):
        tab = self.open(self.browser, self.site.base + "/count")
        tab.value("fetch('/nothing').then(r => { globalThis.got = [r.status, r.ok]; }); 0")
        self.eventually(tab, "globalThis.got", [404, False])

    def test_running_out_of_memory_ends_only_that_page(self):
        tab, other = (self.open(self.browser, self.site.base + "/count") for _ in range(2))
        self.assertTrue(tab.fails("Runtime.evaluate", {"expression": "const a = []; while (true) a.push(new Array(1e5).fill(1.5))", "returnByValue": True}))
        self.assertEqual(other.value("bump()"), 2)
        tab.goto(self.site.base + "/count")
        self.assertEqual(tab.value("bump()"), 2)

    def test_pages_share_no_script_state(self):
        """Pages share the compiled library, so nothing that one page does to it may reach another."""
        dirty = ("Array.prototype.leak = Object.prototype.leak = Element.prototype.leak = document.leak = globalThis.leak = 'leaked';"
                 "Element.prototype.getAttribute = document.querySelector = globalThis.fetch = () => 'leaked';"
                 "localStorage.setItem('leak', 'leaked'); 0")
        clean = ("[typeof leak, typeof ({}).leak, typeof [].leak, typeof document.leak, [1].map(x => x + 1)[0], localStorage.getItem('leak'),"
                 " document.getElementById('n').getAttribute('id'), document.querySelector('#n').textContent, JSON.stringify([1]), typeof fetch('/mark').then]")
        want = ["undefined", "undefined", "undefined", "undefined", 2, None, "n", "0", "[1]", "function"]
        # Its own browser, because the library is compiled once per process.
        browser = server.Running("serve", "--allow-private-network", "--trusted-origin", self.site.base)
        self.addCleanup(browser.stop)
        url = self.site.base + "/count"
        beside = self.open(browser, url)
        tab = self.open(browser, url)
        # The first page to go leaves the library behind for the pages after it.
        for _ in range(3):
            self.assertEqual(tab.value(clean), want)
            tab.client.call("Runtime.evaluate", {"expression": dirty, "returnByValue": True}, tab.session)
            self.assertEqual(tab.value("[leak, ({}).leak, document.leak, document.querySelector('#n')].join()"), "leaked,leaked,leaked,leaked")
            tab.goto(url)
        self.assertEqual(tab.value(clean), want)
        self.assertEqual(beside.value(clean), want)
        self.assertEqual(self.open(browser, url).value(clean), want)


class TrustedOriginTests(SessionCase):
    """How a browser is started decides what may run, so each case starts its own, one at a time."""

    def test_only_the_exact_origin_is_trusted(self):
        # Both sites are on 127.0.0.1, so only the port tells them apart.
        for trusted in (None, self.other):
            with self.subTest(trusted=trusted and trusted.base):
                browser = server.Running("serve", "--allow-private-network", *(["--trusted-origin", trusted.base] if trusted else []))
                try:
                    tab = self.open(browser, self.site.base + "/mark")
                    self.refuses_scripts(tab)
                    if trusted:  # The flag did work, for its own origin.
                        tab.goto(trusted.base + "/mark")
                        self.assertEqual(tab.markup("#mark"), '<p id="mark">ran</p>')
                finally:
                    self.doCleanups()  # Closes the tab while the browser still answers.
                    browser.stop()

    def test_values_that_are_not_one_origin_are_usage_errors(self):
        site = self.site.server_port
        with socket.create_server(("127.0.0.1", 0)) as probe:
            port = probe.getsockname()[1]
        for value in (f"http://localhost:{site}", f"https://127.0.0.1:{site}", "http://127.0.0.1", f"http://[::1]:{site}", f"http://127.0.0.1:{site}/",
                      f"http://127.0.0.1:{site}/mark", f"http://user:pw@127.0.0.1:{site}", "http://127.0.0.1:0", "http://127.0.0.1:65536",
                      "http://*:80", "file:///", "null", "nonsense", "*", ""):
            with self.subTest(value=value):
                done = subprocess.run([server.BINARY, "serve", "--port", str(port), "--allow-private-network", "--trusted-origin", value],
                                      capture_output=True, text=True, timeout=15)
                self.assertEqual((done.returncode, done.stdout, done.stderr), (2, "", "ichor: --trusted-origin must be http://127.0.0.1:PORT. See --help.\n"))
                with self.assertRaises(ConnectionRefusedError):
                    socket.create_connection(("127.0.0.1", port), timeout=2).close()


def main():
    if not os.access(server.BINARY, os.X_OK):
        sys.exit(f"not an executable: {server.BINARY}")
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    failed = set()
    for test, _ in result.failures + result.errors:
        test = getattr(test, "test_case", test)  # A subTest failure belongs to its method.
        if isinstance(test, unittest.TestCase):
            failed.add(f"{type(test).__name__}.{test._testMethodName}")
    if message := server.gate.remember(server.gate.REGRESSIONS, failed):
        print(message, file=sys.stderr)
    return not result.wasSuccessful()


if __name__ == "__main__":
    sys.exit(main())
