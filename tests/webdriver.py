#!/usr/bin/env python3
"""WebDriver element commands. Run: python3 tests/webdriver.py, with CLI_BIN set to test another build.

PageTests read a page that has no trusted scripts. WebDriverLiveTests use one from the --trusted-origin, which needs the V8 build.
A second loopback server stands for every other origin and records each request, so a test can prove that it was never
contacted. A failed method is added to tests/regressions.json, see scripts/gate.py.
"""
import base64
import os
import secrets
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import server

ELEMENT, SHADOW = (kind + "-6066-11e4-a52e-4f735466cecf" for kind in ("element", "shadow"))
CSS = "css selector"
SECRET = secrets.token_hex(8)  # New for every run, so no expected answer can be built into the program.
LOOK = """<!DOCTYPE html><html><head><title>Look</title><style>
body { margin: 0 } #box { width: 120px; height: 40px; margin: 10px 0 0 30px; padding: 5px; border: 2px solid rgb(1, 2, 3); color: #102030; cursor: pointer }
.gone { display: none } .faint { visibility: hidden }</style></head><body>
<div id=box title=Hint>Hello <b id=bold>bold</b> <i class=gone>secret</i></div><p id=gone class=gone>gone</p><p id=faint class=faint>faint</p>
<form><input id=text name=field value=start><input id=check type=checkbox checked><input id=off disabled>
<fieldset disabled><legend><input id=spared></legend><input id=locked></fieldset>
<select id=list><option id=one>One</option><option id=two value=2 selected>Two</option></select></form><a id=link href=/next>Next page</a></body></html>"""
APP = """<!DOCTYPE html><html><head><title>App</title><style>body { margin: 0 }</style></head><body>
<form id=form action=/next><input id=name name=name value=old><input id=other name=other><input id=fixed readonly value=r><input id=off disabled>
<input id=check type=checkbox><input id=file type=file><textarea id=area></textarea><button id=go>Go</button></form>
<select id=list><option id=one>One</option><option id=two>Two</option></select>
<div id=note contenteditable>note</div><p id=result></p><p id=gone style="display:none">gone</p>
<div style="position:relative;height:40px"><button id=under type=button style="position:absolute;left:0;top:0;width:80px;height:30px">Under</button>
<div id=cover style="position:absolute;left:0;top:0;width:200px;height:40px"></div></div>
<a id=next href=/next>Next</a> <a id=away href=FOREIGN/away>Away</a>
<div style="height:2000px"></div><button id=far type=button>Far</button>
<script>
globalThis.log = [];
for (const type of ['mousedown', 'mouseup', 'click', 'keydown', 'keyup', 'input', 'change'])
  document.addEventListener(type, (e) => log.push(e.type + ' ' + (e.key ?? e.target.id)));
document.getElementById('form').addEventListener('submit', (e) => {
  if (globalThis.stay) { e.preventDefault(); document.getElementById('result').textContent = 'Hello ' + document.getElementById('name').value; } });
</script></body></html>"""
PAGES = {
    "/look": LOOK, "/app": APP, "/next": "<title>Next</title><p id=p>next</p>",
    "/shadow": "<title>Shadow</title><div id=host><p>light</p></div><div id=plain></div><script>"
               "document.getElementById('host').attachShadow({mode: 'open'}).innerHTML = '<b id=in style=\"color:rgb(9, 8, 7)\">inside</b><button>Press</button>';"
               "document.getElementById('host').shadowRoot.querySelector('button').addEventListener('click', () => { globalThis.pressed = true; });</script>",
    "/mark": "<p id=mark>static</p><script>document.getElementById('mark').textContent = 'ran'</script>",
}


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append(self.path)
        page = PAGES.get(urlsplit(self.path).path)
        body = (page or "missing").replace("FOREIGN", self.server.foreign).encode()
        self.send_response(200 if page else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class DriverCase(unittest.TestCase):
    """`site` holds the pages and `other` differs from it only by port."""
    trusted = False

    @classmethod
    def setUpClass(cls):
        cls.other = cls.serve("")
        cls.site = cls.serve(cls.other.base)
        trust = ("--trusted-origin", cls.site.base) if cls.trusted else ()
        cls.server = server.Running("webdriver", "--allow-private-network", *trust)
        cls.addClassCleanup(cls.server.stop)

    @classmethod
    def serve(cls, foreign):
        site = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        site.daemon_threads, site.seen, site.foreign = True, [], foreign
        site.base = f"http://127.0.0.1:{site.server_port}"
        threading.Thread(target=site.serve_forever, daemon=True).start()
        cls.addClassCleanup(site.server_close)
        cls.addClassCleanup(site.shutdown)
        return site

    def setUp(self):
        status, reply = self.server.json("POST", "/session", {"capabilities": {}})
        self.assertEqual(status, 200, reply)
        self.path = "/session/" + reply["value"]["sessionId"]
        self.addCleanup(self.server.request, "DELETE", self.path)

    def value(self, method, path, body=None):
        status, reply = self.server.json(method, self.path + path, body)
        self.assertEqual(status, 200, (path, reply))
        return reply["value"]

    def error(self, method, path, body=None):
        status, reply = self.server.json(method, self.path + path, body)
        self.assertNotEqual(status, 200, (path, reply))
        return status, reply["value"]["error"]

    def go(self, page, site=None):
        self.value("POST", "/url", {"url": (site or self.site).base + page})

    def find(self, selector, using=CSS):
        return self.value("POST", "/element", {"using": using, "value": selector})[ELEMENT]

    def read(self, selector, what):
        return self.value("GET", f"/element/{self.find(selector)}/{what}")

    def act(self, selector, what, text=None):
        return self.value("POST", f"/element/{self.find(selector)}/{what}", {} if text is None else {"text": text})

    def refuses(self, selector, what, text=None):
        return self.error("POST", f"/element/{self.find(selector)}/{what}", {} if text is None else {"text": text})

    def run_script(self, script, *args):
        return self.value("POST", "/execute/sync", {"script": script, "args": args})

    def looks(self):
        """What /look must answer with and without scripts."""
        self.go("/look")
        self.assertEqual(self.read("#box", "rect"), {"x": 30, "y": 10, "width": 134, "height": 54})
        self.assertEqual(self.read("#gone", "rect"), {"x": 0, "y": 0, "width": 0, "height": 0})
        styles = {"width": "120px", "height": "40px", "margin-left": "30px", "padding-top": "5px", "border-top-width": "2px", "border-top-color": "rgb(1, 2, 3)",
                  "color": "rgb(16, 32, 48)", "cursor": "pointer", "display": "block", "background-color": "rgba(0, 0, 0, 0)", "no-such-property": ""}
        self.assertEqual({name: self.read("#box", "css/" + name) for name in styles}, styles)
        self.assertEqual([self.read("#bold", "css/" + name) for name in ("display", "font-weight", "cursor", "width")], ["inline", "700", "pointer", "auto"])
        self.assertEqual(self.read("#gone", "css/display"), "none")
        shown = {"#box": True, "#gone": False, "#faint": False, ".gone": False, "#one": True}
        self.assertEqual({name: self.read(name, "displayed") for name in shown}, shown)
        self.assertEqual([self.read(name, "text") for name in ("#box", "#gone", "#faint")], ["Hello bold", "", ""])
        enabled = {"#text": True, "#off": False, "#spared": True, "#locked": False, "#box": True, "#one": True}
        self.assertEqual({name: self.read(name, "enabled") for name in enabled}, enabled)
        selected = {"#check": True, "#text": False, "#one": False, "#two": True, "#box": False}
        self.assertEqual({name: self.read(name, "selected") for name in selected}, selected)
        properties = {("#text", "value"): "start", ("#text", "type"): "text", ("#check", "checked"): True, ("#off", "disabled"): True, ("#list", "value"): "2",
                      ("#one", "value"): "One", ("#box", "id"): "box", ("#box", "title"): "Hint", ("#box", "tagName"): "DIV", ("#link", "href"): self.site.base + "/next",
                      ("#bold", "textContent"): "bold"}
        self.assertEqual({key: self.read(key[0], "property/" + key[1]) for key in properties}, properties)
        self.assertEqual(self.read("#link", "attribute/href"), "/next")
        active = self.value("GET", "/element/active")[ELEMENT]
        self.assertEqual(self.value("GET", f"/element/{active}/name"), "body")
        for what in ("rect", "displayed", "property/id", "css/color"):
            self.assertEqual(self.error("GET", f"/element/nonsense/{what}"), (404, "no such element"))


class PageTests(DriverCase):
    def test_page_without_scripts_can_be_read(self):
        self.looks()

    def test_page_without_scripts_cannot_be_used(self):
        self.go("/mark")
        self.assertEqual(self.read("#mark", "text"), "static")
        for what in ("click", "clear", "value"):
            self.assertEqual(self.refuses("#mark", what, "x"), (500, "unsupported operation"))
        self.assertEqual(self.error("POST", "/execute/sync", {"script": "document.getElementById('mark').textContent = 'ran'", "args": []}), (500, "unsupported operation"))
        self.assertEqual(self.read("#mark", "text"), "static")

    def test_wrong_methods_and_stale_elements(self):
        self.go("/look")
        box = self.find("#box")
        for method, path in (("POST", "rect"), ("GET", "click"), ("POST", "css/color"), ("GET", "value")):
            self.assertEqual(self.error(method, f"/element/{box}/{path}", {} if method == "POST" else None), (405, "unknown method"))
        self.assertEqual(self.error("POST", "/element/active", {}), (405, "unknown method"))
        self.value("POST", "/refresh", {})
        for what in ("rect", "css/color", "displayed", "enabled", "selected", "property/id"):
            self.assertEqual(self.error("GET", f"/element/{box}/{what}"), (404, "stale element reference"))


class WindowTests(DriverCase):
    def handles(self):
        return self.value("GET", "/window/handles")

    def open(self):
        new = self.value("POST", "/window/new", {"type": "tab"})
        self.assertEqual(new["type"], "tab")
        return new["handle"]

    def switch(self, handle):
        self.assertIsNone(self.value("POST", "/window", {"handle": handle}))
        self.assertEqual(self.value("GET", "/window"), handle)

    def test_new_windows_keep_their_own_pages(self):
        first = self.value("GET", "/window")
        self.go("/look")
        box = self.find("#box")
        second = self.open()
        self.assertNotEqual(first, second)
        self.assertEqual([self.value("GET", "/window"), self.handles()], [first, [first, second]])
        self.switch(second)
        self.assertEqual(self.value("GET", "/url"), "about:blank")
        self.assertEqual(self.error("GET", f"/element/{box}/text")[0], 404)
        self.go("/next")
        self.switch(first)
        self.assertEqual(self.value("GET", "/title"), "Look")
        self.assertEqual(self.value("GET", f"/element/{box}/name"), "div")
        self.switch(second)
        self.assertEqual(self.value("GET", "/title"), "Next")

    def test_closing_windows(self):
        first = self.value("GET", "/window")
        second = self.open()
        self.assertEqual(self.value("DELETE", "/window"), [second])
        for method, path, body in (("GET", "/window", None), ("DELETE", "/window", None), ("GET", "/title", None), ("GET", "/url", None),
                                   ("POST", "/url", {"url": self.site.base + "/next"}), ("POST", "/refresh", {}), ("POST", "/back", {}),
                                   ("POST", "/window/new", {}), ("GET", "/screenshot", None)):
            self.assertEqual(self.error(method, path, body), (404, "no such window"), path)
        self.assertEqual(self.handles(), [second])
        self.assertIn("pageLoad", self.value("GET", "/timeouts"))
        self.assertEqual(self.error("POST", "/window", {"handle": first}), (404, "no such window"))
        self.switch(second)
        self.assertEqual(self.value("DELETE", "/window"), [])
        self.assertEqual(self.error("GET", "/window/handles"), (404, "invalid session id"))

    def test_bad_window_requests(self):
        first = self.value("GET", "/window")
        for body in ({}, {"handle": 7}, {"handle": None}):
            self.assertEqual(self.error("POST", "/window", body), (400, "invalid argument"), body)
        for handle in ("", "nonsense"):
            self.assertEqual(self.error("POST", "/window", {"handle": handle}), (404, "no such window"), handle)
        self.assertEqual(self.error("POST", "/window/new", {"type": 7}), (400, "invalid argument"))
        for method, path in (("GET", "/window/new"), ("POST", "/window/handles")):
            self.assertEqual(self.error(method, path, {} if method == "POST" else None), (405, "unknown method"), path)
        for body in ({}, {"type": None}, {"type": "window"}):
            self.assertEqual(self.value("POST", "/window/new", body)["type"], "tab")
        self.assertEqual(self.value("GET", "/window"), first)
        self.assertEqual(len(self.handles()), 4)

    def test_windows_belong_to_one_session_and_are_bounded(self):
        first = self.value("GET", "/window")
        status, reply = self.server.json("POST", "/session", {"capabilities": {}})
        self.assertEqual(status, 200, reply)
        other = "/session/" + reply["value"]["sessionId"]
        self.addCleanup(self.server.request, "DELETE", other)
        status, reply = self.server.json("POST", other + "/window", {"handle": first})
        self.assertEqual((status, reply["value"]["error"]), (404, "no such window"))
        made = [self.open() for _ in range(62)]
        self.assertEqual(self.handles(), [first] + made)
        self.assertEqual(len(set(made)), 62)
        self.assertEqual(self.error("POST", "/window/new", {}), (500, "unknown error"))
        self.assertFalse(self.server.json("GET", "/status")[1]["value"]["ready"])
        self.assertEqual(self.server.json("DELETE", self.path)[0], 200)
        self.assertTrue(self.server.json("GET", "/status")[1]["value"]["ready"])
        status, reply = self.server.json("GET", other + "/window/handles")
        self.assertEqual((status, len(reply["value"])), (200, 1))


class WebDriverLiveTests(DriverCase):
    live = True
    trusted = True

    def log(self):
        return self.run_script("return log.splice(0)")

    def test_live_page_reads_the_same(self):
        self.looks()

    def test_scripts_run_only_on_the_trusted_origin(self):
        self.go("/mark")
        self.assertEqual(self.read("#mark", "text"), "ran")
        self.go("/mark", self.other)
        self.assertEqual(self.read("#mark", "text"), "static")
        self.assertEqual(self.error("POST", "/execute/sync", {"script": "return 1", "args": []}), (500, "unsupported operation"))
        self.assertEqual(self.refuses("#mark", "click"), (500, "unsupported operation"))

    def test_execute_values_and_elements(self):
        self.go("/app")
        for value in (None, True, 1.5, SECRET, "é\"\\\n", [1, [SECRET]], {"a": {"b": [None]}}):
            self.assertEqual(self.run_script("return arguments[0]", value), value)
        self.assertIsNone(self.run_script("globalThis.kept = arguments[0]", SECRET))
        self.assertEqual(self.run_script("return kept"), SECRET)
        name = {ELEMENT: self.find("#name")}
        self.assertEqual(self.run_script("return arguments[0].id + arguments[1].list[0].value", name, {"list": [name]}), "nameold")
        self.assertEqual(self.run_script("return { all: document.querySelectorAll('#name') }"), {"all": [name]})
        self.assertEqual(self.run_script("return Promise.resolve(arguments[0])", SECRET), SECRET)
        self.assertEqual(self.run_script("return new Promise(done => setTimeout(() => done(7), 120))"), 7)

    def test_execute_errors(self):
        self.go("/app")

        def fails(script, *args):
            return self.error("POST", "/execute/sync", {"script": script, "args": args})
        for script in ("throw new Error('no')", "return (", "const a = []; a.push(a); return a", "return Promise.reject(1)", "return 1n", "return window"):
            self.assertEqual(fails(script), (500, "javascript error"), script)
        self.assertEqual(fails("return 1", {ELEMENT: "nonsense"}), (404, "no such element"))
        self.assertEqual(fails("return document.createElement('p')"), (404, "stale element reference"))
        self.assertEqual(self.error("POST", "/execute/sync", {"script": "return 1"}), (400, "invalid argument"))
        self.assertEqual(self.error("POST", "/execute/sync", {"script": 1, "args": []}), (400, "invalid argument"))
        self.value("POST", "/timeouts", {"script": 300})
        for script in ("return new Promise(() => {})", "for (;;);"):
            start = time.monotonic()
            self.assertEqual(fails(script), (500, "script timeout"), script)
            self.assertLess(time.monotonic() - start, 5)
        self.assertEqual(self.run_script("return 2"), 2)

    def test_click_sends_mouse_events_and_acts(self):
        self.go("/app")
        self.run_script("globalThis.stay = true")
        self.act("#check", "click")
        self.assertEqual(self.log(), ["mousedown check", "mouseup check", "click check", "input check", "change check"])
        self.assertTrue(self.read("#check", "selected"))
        self.act("#go", "click")
        self.assertEqual(self.read("#result", "text"), "Hello old")
        self.act("#two", "click")
        self.assertEqual([self.read("#two", "selected"), self.read("#list", "property/value")], [True, "Two"])
        self.log()
        self.act("#far", "click")
        self.assertEqual(self.log(), ["mousedown far", "mouseup far", "click far"])

    def test_click_refuses_what_a_user_cannot_click(self):
        self.go("/app")
        self.assertEqual(self.refuses("#gone", "click"), (400, "element not interactable"))
        self.assertEqual(self.refuses("#under", "click"), (400, "element click intercepted"))
        self.assertEqual(self.refuses("#file", "click"), (400, "invalid argument"))
        self.assertEqual(self.log(), [])

    def test_click_follows_links_only_within_the_origin(self):
        self.go("/app")
        self.assertEqual(self.refuses("#away", "click"), (500, "unknown error"))
        self.assertEqual(self.other.seen.count("/away"), 0)
        self.assertEqual(self.value("GET", "/title"), "App")
        old = self.find("#next")
        self.act("#next", "click")
        self.assertEqual([self.value("GET", "/title"), self.value("GET", "/url")], ["Next", self.site.base + "/next"])
        self.assertEqual(self.error("POST", f"/element/{old}/click", {}), (404, "stale element reference"))
        self.value("POST", "/back", {})
        self.assertEqual(self.value("GET", "/title"), "App")

    def test_typing(self):
        self.go("/app")
        self.act("#name", "value", " " + SECRET + "A!é")
        self.assertEqual(self.read("#name", "property/value"), "old " + SECRET + "A!é")
        self.assertEqual(self.read("#name", "attribute/value"), "old")
        self.assertEqual(self.value("GET", "/element/active")[ELEMENT], self.find("#name"))
        self.act("#name", "value", "\ue003\ue003z")
        self.assertEqual(self.read("#name", "property/value"), "old " + SECRET + "Az")
        self.act("#name", "value", "\ue009a\ue000\ue017new")
        self.assertEqual(self.read("#name", "property/value"), "new")
        self.log()
        self.act("#area", "value", "a\nB")
        self.assertEqual(self.read("#area", "property/value"), "a\nB")
        self.assertEqual([entry for entry in self.log() if entry.startswith("keydown")], ["keydown a", "keydown Enter", "keydown Shift", "keydown B"])
        self.act("#name", "value", "\ue004")
        self.assertEqual(self.value("GET", "/element/active")[ELEMENT], self.find("#other"))
        self.act("#note", "value", "s")
        self.assertEqual(self.read("#note", "text"), "notes")
        self.assertEqual(self.refuses("#off", "value", "x"), (400, "element not interactable"))
        self.assertEqual(self.refuses("#gone", "value", "x"), (400, "element not interactable"))
        self.assertEqual(self.refuses("#file", "value", "x"), (500, "unsupported operation"))
        self.assertEqual(self.refuses("#name", "value"), (400, "invalid argument"))

    def test_enter_submits_the_form(self):
        self.go("/app")
        self.act("#name", "value", " " + SECRET + "\ue007ignored")
        url = urlsplit(self.value("GET", "/url"))
        self.assertEqual((url.path, parse_qs(url.query)["name"]), ("/next", ["old " + SECRET]))
        self.assertEqual(self.value("GET", "/title"), "Next")

    def test_clear(self):
        self.go("/app")
        self.act("#name", "clear")
        self.assertEqual(self.read("#name", "property/value"), "")
        self.assertEqual(self.log(), ["input name", "change name"])
        self.act("#note", "clear")
        self.assertEqual(self.read("#note", "text"), "")
        for name in ("#fixed", "#off", "#check", "#result"):
            self.assertEqual(self.refuses(name, "clear"), (400, "invalid element state"), name)
        self.assertEqual(self.read("#fixed", "property/value"), "r")
        self.assertEqual(self.refuses("#file", "clear"), (500, "unsupported operation"))

    def test_elements_follow_the_live_page(self):
        self.go("/app")
        result = self.find("#result")
        self.run_script("document.body.prepend(document.createElement('hr')); arguments[0].textContent = arguments[1]; arguments[0].style.color = 'rgb(3, 2, 1)'", {ELEMENT: result}, SECRET)
        self.assertEqual(self.value("GET", f"/element/{result}/text"), SECRET)
        self.assertEqual(self.value("GET", f"/element/{result}/css/color"), "rgb(3, 2, 1)")
        self.assertEqual(self.find("#result"), result)
        self.assertIn(SECRET, self.value("GET", "/source"))
        self.assertNotIn("ichor-driver", self.value("GET", "/source"))
        self.run_script("arguments[0].remove()", {ELEMENT: result})
        self.assertEqual(self.error("GET", f"/element/{result}/text"), (404, "stale element reference"))
        self.assertEqual(self.error("POST", "/element", {"using": CSS, "value": "a["}), (400, "invalid selector"))
        self.assertEqual(self.find("Next", "link text"), self.find("ex", "partial link text"))
        form = self.find("#form")
        inside = self.value("POST", f"/element/{form}/elements", {"using": "tag name", "value": "button"})
        self.assertEqual(inside, [{ELEMENT: self.find("#go")}])

    def test_implicit_wait(self):
        self.go("/app")
        late = "setTimeout(() => { const p = document.createElement('p'); p.id = arguments[0]; document.body.append(p); document.title = 'Late'; }, 200)"
        self.run_script(late, "first")
        self.assertEqual(self.error("POST", "/element", {"using": CSS, "value": "#first"}), (404, "no such element"))
        self.value("POST", "/timeouts", {"implicit": 5000})
        self.assertTrue(self.find("#first"))
        self.assertEqual(self.value("GET", "/title"), "Late")
        self.value("POST", "/timeouts", {"implicit": 100})
        self.assertEqual(self.value("POST", "/elements", {"using": CSS, "value": "#never"}), [])

    def test_shadow_roots(self):
        self.go("/shadow")
        host = self.find("#host")
        root = self.value("GET", f"/element/{host}/shadow")[SHADOW]
        inner = self.value("POST", f"/shadow/{root}/element", {"using": CSS, "value": "b"})[ELEMENT]
        self.assertEqual(self.value("GET", f"/element/{inner}/text"), "inside")
        self.assertEqual(self.value("GET", f"/element/{inner}/css/color"), "rgb(9, 8, 7)")
        self.assertGreater(self.value("GET", f"/element/{inner}/rect")["width"], 0)
        self.assertEqual(len(self.value("POST", f"/shadow/{root}/elements", {"using": CSS, "value": "*"})), 2)
        self.assertEqual(self.value("POST", "/elements", {"using": CSS, "value": "#in"}), [])
        button = self.value("POST", f"/shadow/{root}/element", {"using": "tag name", "value": "button"})[ELEMENT]
        self.value("POST", f"/element/{button}/click", {})
        self.assertTrue(self.run_script("return pressed"))
        self.assertEqual(self.error("GET", f"/element/{self.find('#plain')}/shadow"), (404, "no such shadow root"))
        self.assertEqual(self.error("POST", f"/shadow/{host}/element", {"using": CSS, "value": "b"}), (404, "no such shadow root"))
        self.run_script("document.getElementById('host').remove()")
        self.assertEqual(self.error("POST", f"/shadow/{root}/element", {"using": CSS, "value": "b"}), (404, "detached shadow root"))

    def test_windows_keep_their_own_scripts(self):
        self.go("/app")
        first = self.value("GET", "/window")
        self.run_script("globalThis.kept = arguments[0]", SECRET)
        second = self.value("POST", "/window/new", {})["handle"]
        self.value("POST", "/window", {"handle": second})
        self.assertEqual(self.error("POST", "/execute/sync", {"script": "return 1", "args": []}), (500, "unsupported operation"))
        self.go("/app")
        self.assertEqual(self.run_script("return typeof kept"), "undefined")
        self.assertEqual(self.value("DELETE", "/window"), [first])
        self.value("POST", "/window", {"handle": first})
        self.assertEqual(self.run_script("return kept"), SECRET)

    def test_screenshot_shows_script_changes(self):
        self.go("/next")
        self.run_script("document.body.setAttribute('style', 'margin:0;background:#00ff00')")
        _, _, pixel = server.decode_png(base64.b64decode(self.value("GET", "/screenshot"), validate=True))
        self.assertEqual(pixel(1200, 700), (0, 255, 0))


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
