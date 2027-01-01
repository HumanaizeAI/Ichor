#!/usr/bin/env python3
"""End-to-end tests for the opt-in V8 build. Run: CLI_BIN=.tools/ichor-live python3 tests/live.py

Set CLI_BIN to test another build. Pages arrive on stdin and nothing touches the network. A failed method is added to
tests/regressions.json, see scripts/gate.py.
"""
import hashlib
import json
import os
import pathlib
import re
import runpy
import subprocess
import sys
import tempfile
import time
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import gate

BINARY = pathlib.Path(os.environ.get("CLI_BIN") or ROOT / ".tools/ichor-live").resolve()


def run(page, *flags):
    return subprocess.run([BINARY, "fetch", "--trusted-scripts", *flags, "-"], input=page.encode(),
                          capture_output=True, timeout=45)


class LiveTests(unittest.TestCase):
    def html(self, page, *flags):
        result = run(page, *flags)
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""))
        return result.stdout.decode()

    def value(self, expression, page="<p>x</p>", *flags):
        return self.html(page, "--eval", expression, *flags).removesuffix("\n")

    def check(self, page, cases):
        """Evaluate every expression in one run, so each must be free of side effects."""
        source = "[" + ",".join(f"(() => {{ try {{ return ({e}) }} catch (e) {{ return e.name }} }})()" for e, _ in cases) + "]"
        for (expression, expected), actual in zip(cases, json.loads(self.value(source, page)), strict=True):
            with self.subTest(expression):
                self.assertEqual(actual, expected)

    def fails(self, page, message, *flags):
        result = run(page, *flags)
        self.assertEqual((result.returncode, result.stdout), (1, b""))
        self.assertIn(message, result.stderr.decode())

    def test_binary_names_the_v8_it_links(self):
        built = re.findall(rb"ichor-v8-build: (static|shared) (\d+)\.\d+\0", BINARY.read_bytes())
        self.assertEqual(len(built), 1, "expected one build label")
        tool = ["otool", "-L"] if sys.platform == "darwin" else ["ldd"]
        libraries = subprocess.run([*tool, BINARY], capture_output=True, text=True, check=True).stdout.splitlines()[1:]
        self.assertEqual(any("libnode" in line for line in libraries), built[0][0] == b"shared", libraries)
        if built[0][0] == b"static":
            # Every other library would add to the start of each command.
            self.assertEqual([x for x in libraries if not x.strip().startswith(("/usr/lib/", "/System/"))], [])

    def test_web_api_sources_match_binary(self):
        binary = BINARY.read_bytes()
        if b"ichor-v8-build: static " in binary:
            build = runpy.run_path(str(ROOT / "scripts/build-live"))
            index = (ROOT / "shift_jis.blood").read_text(encoding="utf-8")
            present = {p.name for p in (ROOT / "live").iterdir()}
            for script in build["web_sources"](index, True, present):
                digest = hashlib.sha256(script.encode()).hexdigest().encode()
                self.assertTrue(digest in binary, "static V8 snapshot does not match the bundled Web APIs")

    def test_temporal_is_complete(self):
        if b"ichor-v8-build: shared 12." in BINARY.read_bytes():
            self.skipTest("V8 12 has no Temporal")
        self.check("<p>x</p>", [
            ("Temporal.PlainDate.from('2024-01-31').add({ months: 1 }).toString()", "2024-02-29"),
            ("Temporal.ZonedDateTime.from('2024-03-10T01:30[America/New_York]').add({ hours: 1 }).toString()",
             "2024-03-10T03:30:00-04:00[America/New_York]"),
            ("Temporal.PlainDate.from('2024-02-10').withCalendar('chinese').monthCode", "M01"),
            ("new Date(0).toTemporalInstant().toString()", "1970-01-01T00:00:00Z"),
            ("Temporal.PlainDate.from('nope')", "RangeError"),
        ])

    def test_text_of_every_size_crosses_into_the_page(self):
        round_trip = """(() => {
          const p = document.querySelector('p');
          const wrong = [];
          for (const unit of ['a', '\\u00e9', '\\u2615', '\\u{1f600}', '\\0']) {
            for (const n of [0, 1, 31, 32, 33, 63, 64, 65, 85, 86, 127, 128, 129, 255, 256, 257, 5000]) {
              const text = unit.repeat(n);
              p.setAttribute('title', text);
              p.textContent = text;
              if (p.getAttribute('title') !== text || p.textContent !== text) wrong.push([unit, n]);
            }
          }
          p.setAttribute('title', 'a\\ud800b');
          return JSON.stringify([wrong, p.getAttribute('title') === 'a\\ufffdb']);
        })()"""
        self.assertEqual(json.loads(self.value(round_trip.replace("\\\\", "\\"))), [[], True])

    def test_build_rejects_a_changed_download(self):
        build = types.SimpleNamespace(**runpy.run_path(str(ROOT / "scripts/build-live")))
        with tempfile.TemporaryDirectory() as folder:
            source = pathlib.Path(folder) / "library"
            source.write_bytes(b"changed")
            with self.assertRaisesRegex(SystemExit, "does not match its pinned SHA-256"):
                build.download((source.as_uri(), "0" * 64), pathlib.Path(folder) / "copy")
            build.download((source.as_uri(), hashlib.sha256(b"changed").hexdigest()), pathlib.Path(folder) / "copy")

    def test_inline_scripts_change_the_html(self):
        page = """<!DOCTYPE html><html lang="en"><head><title>Old</title></head><body><ul id="list"><li>one</li></ul>
<script>
  const list = document.getElementById('list');
  for (const word of ['two', 'a < b & c']) {
    const item = document.createElement('li');
    item.textContent = word;
    item.setAttribute('data-word', '"q"');
    list.appendChild(item);
  }
  document.title = 'New';
  document.currentScript.remove();
</script></body></html>"""
        self.assertEqual(self.html(page), """<!DOCTYPE html>
<html lang="en"><head><title>New</title></head><body><ul id="list"><li>one</li>\
<li data-word="&quot;q&quot;">two</li><li data-word="&quot;q&quot;">a &lt; b &amp; c</li></ul>
</body></html>
""")

    def test_changed_page_reaches_every_dump_mode(self):
        page = "<main></main><script>document.querySelector('main').innerHTML = '<h1>Hi</h1><a href=\"/x\">Go</a>'</script>"
        self.assertEqual(self.html(page, "--dump", "text"), "Hi\nGo\n")
        self.assertEqual(self.html(page, "--dump", "links", "--base-url", "https://example.org/a/"), "https://example.org/x\tGo\n")
        self.assertIn("# Hi", self.html(page, "--dump", "markdown"))

    def test_page_without_scripts_is_unchanged(self):
        page = '<!DOCTYPE html>\n<html><head><style>a > b { c: "d" }</style></head><body><table><tbody><tr><td>1</td></tr></tbody></table><template><p>t</p></template><br>é&nbsp;☕</body></html>'
        self.assertEqual(self.html(page), page + "\n")

    def test_scripts_share_one_global_scope_in_order(self):
        page = "<script>const a = 1; var log = [typeof b]; function f() { return a }</script><script>let b = 2; log.push(f() + b)</script>"
        self.assertEqual(self.value("log.concat(a, b)", page), '["undefined",3,1,2]')

    def test_eval_result_text(self):
        for expression, expected in {
            "1 + 1": "2", "'a \"b\" é☕'": 'a "b" é☕', "({a: [1, null]})": '{"a":[1,null]}', "undefined": "null",
            "null": "null", "true": "true", "12n": "12", "const q = 3; q * 2": "6", "''": "",
            "'x'.repeat(200000).length": "200000", "Promise.resolve([1])": "[1]",
            "(async () => { await null; return 'late' })()": "late",
            "new Promise(done => setTimeout(done, 60000, 'timer'))": "timer",
        }.items():
            with self.subTest(expression):
                self.assertEqual(self.value(expression), expected)
        self.assertEqual(len(self.value("'é'.repeat(200000)")), 200000)

    def test_expression_failures(self):
        for expression, message in {
            "throw new TypeError('boom')": "TypeError: boom", "nope": "ReferenceError: nope is not defined",
            "let = ;": "SyntaxError", "Promise.reject(new Error('late'))": "Error: late",
            "new Promise(() => {})": "never settles", "const o = {}; o.o = o; o": "circular",
            "throw { toString() { throw 1 } }": "page script failed",
        }.items():
            with self.subTest(expression):
                self.fails("<p>x</p>", message, "--eval", expression)

    def test_uncaught_page_errors_fail_after_later_scripts(self):
        broken = "<script>throw new Error('first')</script><script>window.ran = 1</script>"
        self.fails(broken, "page script failed: Error: first")
        self.fails("<script>let = ;</script>", "SyntaxError")
        self.fails("<script>Promise.reject(new Error('lost'))</script>", "Error: lost")
        self.fails("<script>setTimeout(() => { throw new Error('timer') })</script>", "Error: timer")
        handled = "<script>onerror = (message) => { window.seen = message; return true }</script>" + broken
        self.assertEqual(self.value("[seen, ran]", handled), '["Error: first",1]')
        caught = "<script>const p = Promise.reject(1); p.catch(() => { window.caught = true })</script>"
        self.assertEqual(self.value("caught", caught), "true")

    def test_microtasks_run_between_scripts_and_before_timers(self):
        page = """<script>
          const log = [];
          setTimeout(() => log.push('timer 5'), 5);
          setTimeout(() => { log.push('timer 0'); Promise.resolve().then(() => log.push('after timer 0')) });
          queueMicrotask(() => { log.push('micro'); queueMicrotask(() => log.push('nested')) });
          log.push('sync');
        </script><script>log.push('second script')</script>"""
        self.assertEqual(json.loads(self.value("log", page)),
                         ["sync", "micro", "nested", "second script", "timer 0", "after timer 0", "timer 5"])

    def test_timers_use_a_bounded_virtual_clock(self):
        page = """<script>
          let ticks = 0, late = false, stopped = 0;
          setInterval(() => ticks++, 1000);
          setTimeout(() => { late = true }, 5001);
          const id = setInterval(() => { if (++stopped === 3) clearInterval(id) }, 1);
          clearTimeout(setTimeout(() => { ticks = -100 }, 1));
        </script>"""
        start = time.monotonic()
        self.assertEqual(self.value("[ticks, late, stopped]", page), "[5,false,3]")
        self.assertLess(time.monotonic() - start, 4)

    def test_load_events(self):
        page = """<body onload="log.push('onload ' + document.readyState)"><script>
          const log = [document.readyState];
          document.addEventListener('DOMContentLoaded', () => log.push('dom ' + document.readyState));
          window.addEventListener('load', e => log.push(e.type));
        </script></body>"""
        self.assertEqual(json.loads(self.value("log", page)), ["loading", "dom interactive", "onload complete", "load"])

    def test_event_dispatch(self):
        page = """<div id="outer"><button id="b" onclick="log.push('attribute ' + (this === event.target))">x</button></div><script>
          const log = [], outer = document.getElementById('outer'), b = document.getElementById('b');
          window.addEventListener('click', () => log.push('window'));
          outer.addEventListener('click', e => log.push('capture ' + e.eventPhase), true);
          outer.addEventListener('click', { handleEvent(e) { log.push('bubble ' + (e.currentTarget === outer)) } });
          b.addEventListener('click', () => log.push('once'), { once: true });
          b.click();
          b.addEventListener('click', e => { e.stopPropagation(); e.preventDefault() });
          b.click();
          const custom = new CustomEvent('ping', { detail: 7, cancelable: true });
          b.addEventListener('ping', e => { log.push(e.detail); e.preventDefault() });
          log.push(b.dispatchEvent(custom));
        </script>"""
        self.assertEqual(json.loads(self.value("log", page)), [
            "capture 1", "attribute true", "once", "bubble true", "window", "capture 1", "attribute true", 7, False])

    def test_selectors(self):
        page = """<section id="s" class="a b"><p class="x" title="One two">1</p><p lang="en-GB">2</p><span><p class="x y">3</p></span>
          <input type="checkbox" checked disabled><a href="/z.pdf">4</a><i></i></section><p id="1st">5</p>"""
        text = "[...document.querySelectorAll({!r})].map(e => e.textContent).join()"
        self.check(page, [(text.format(selector), expected) for selector, expected in [
            ("p", "1,2,3,5"), ("section p", "1,2,3,5"[:5]), ("section > p", "1,2"), (".x.y", "3"), ("p.x + p", "2"),
            ("p.x ~ span .y", "3"), ("p, a", "1,2,3,4,5"), ("[title~=two]", "1"), ("[lang|='en']", "2"),
            ("[href$='.PDF' i]", "4"), ("[href^=\"/z\"]", "4"), ("#\\31 st", "5"), ("section > :nth-child(2n)", "2,,"),
            ("section > :nth-child(odd)", "1,3,4"), ("p:not(.x, #\\31 st)", "2"), (":is(span, i):not(:empty) > p", "3"),
            ("section:has(> i) > a", "4"), ("span:has(+ a)", ""), ("body > p:last-child", "5"), ("p:first-of-type", "1,3,5"),
            ("section  >  p , i:empty", "1,2,"), ("*:root > body > p", "5"),
        ]] + [
            ("document.querySelector('p:nope')", "SyntaxError"), ("document.querySelector('p >')", "SyntaxError"),
            ("document.querySelector('')", "SyntaxError"), ("document.querySelector('p,')", "SyntaxError"),
            ("document.querySelector('p[')", "SyntaxError"), ("document.querySelector('.missing')", None),
            ("document.querySelector('input:checked:disabled').localName", "input"),
            ("document.querySelector('.y').closest('section').id", "s"),
            ("document.querySelector('.y').matches('span > p')", True),
            ("document.querySelector('span').querySelectorAll('section p').length", 1),
            ("document.getElementsByClassName('b a').length", 1), ("document.getElementsByTagName('P').length", 4),
        ])

    def test_queries_see_every_change(self):
        """Queries keep some answers between calls, so each step here changes what the last one read."""
        self.assertEqual(json.loads(self.value("""(() => {
            const box = document.getElementById('box'), out = [];
            const see = (...selectors) => out.push(selectors.map(s => [...box.querySelectorAll(s)].map(e => e.id).join('')).join(' '));
            const [a, b, c] = box.children;
            see('.x', 'p:nth-child(2)', 'p:last-child', 'i:first-of-type');
            b.className = 'x'; see('.x');
            a.setAttribute('class', 'y'); see('.x', '.y');
            a.removeAttribute('class'); see('.y', '.x');
            b.classList.replace('x', 'z'); see('.x', '.z');
            const copy = b.cloneNode(true); copy.id = 'd'; box.prepend(copy); see('.z', 'p:nth-child(2)', 'p:nth-last-child(1)');
            copy.className = 'x'; see('.x', '.z');
            c.remove(); see('p:last-child', ':nth-child(3)', 'i');
            b.id = 'e'; see('#b', '#e'); out.push(document.getElementById('b') === null && document.getElementById('e') === b);
            box.innerHTML = '<p id=f class=x></p>'; see('.x', 'p:only-child', 'p:nth-child(1)');
            return out;
        })()""", "<div id=box><p id=a class=x></p><p id=b></p><i id=c></i></div>")),
            ["a b  c", "ab", "b a", " b", " b", "db a ", "d b", "b b ", " e", True, "f f f"])

    def test_query_converts_selector_once(self):
        self.check("<p><b>first</b></p><b>second</b>", [("""(() => {
            let calls = 0;
            const selector = { toString() { return ++calls === 1 ? 'p > b' : 'missing'; } };
            return [document.querySelector(selector)?.textContent, calls];
        })()""", ["first", 1])])

    def test_query_duplicate_ancestors_and_tree_order(self):
        page = "<div id=x><i>A</i><i>B</i></div><div id=x><i>C</i><i>D</i></div><i>E</i>"
        self.check(page, [("""(() => {
            const [a, b] = document.querySelectorAll('#x'), snapshot = document.querySelectorAll('#x i');
            const text = nodes => Array.from(nodes, n => n.textContent).join('');
            const read = s => [document.querySelector(s)?.textContent, text(document.querySelectorAll(s))];
            const before = read('#x i');
            b.prepend(a.lastElementChild);
            b.after(a);
            const moved = read('#x i');
            b.removeAttribute('id');
            return [before, moved, read('#x > i'), read('#x i, i:first-child'), read('#missing i'), text(snapshot)];
        })()""", [["A", "ABCD"], ["B", "BCDA"], ["A", "A"], ["B", "BA"], [None, ""], "ABCD"])])

    def test_first_match_agrees_with_all_matches(self):
        page = ("<div id=a class='x y'><template><p class=x></p></template><p id=b class=y>1</p><input id=c class='x z' value=v></div>"
                "<svg class=x><linearGradient id=d class=w></linearGradient></svg><a,b id=e class=w></a,b><p id=c class=z>2</p>")
        selectors = ["*", "p", "P", ".x", ".y", ".z", "p.z", "input.x", ".w", "#c", "p#c", "lineargradient", "i", ".none", "p.none",
                     "#none", "p, .w", "div .x", ":not(div).w", ".x.z", "p:last-child"]
        self.assertEqual(json.loads(self.value("""((all) => ['document', 'a', 'b'].map(from => {
            const root = from === 'document' ? document : document.getElementById(from);
            return all.filter(s => root.querySelector(s) !== (root.querySelectorAll(s)[0] ?? null));
        }))(%s)""" % json.dumps(selectors), page)), [[], [], []])
        # Fresh runs, so that nothing has read these elements before.
        for expression, want in (("document.querySelector('.z').value", "v"), ("document.querySelectorAll('.z')[0].value", "v"),
                                 ("Array.from(document.querySelectorAll('.w'), e => e.localName).join(' ')", "lineargradient a,b"),
                                 ("Array.from(document.querySelectorAll('div *'), e => e.tagName).join(' ')", "TEMPLATE P INPUT"),
                                 ("document.querySelector('.w').localName", "lineargradient"),
                                 ("(() => { const b = document.createElement('b'); b.className = 'q'; document.getElementById('a').prepend(b); return document.querySelector('.q') === b; })()", "true")):
            with self.subTest(expression):
                self.assertEqual(self.value(expression, page), want)

    def test_first_match_does_not_read_the_whole_page(self):
        # Listing all 30,000 for each of the 30,000 queries would need 900 million steps.
        page = "<main id=m><p id=a class=x></p>" + "<p class=x></p>" * 30000 + "</main>"
        for selector in (".x", "#m > p.x"):
            with self.subTest(selector):
                self.assertEqual(self.value(f"""(() => {{
                    let n = 0;
                    for (let i = 0; i < 30000; i++) n += document.querySelector('{selector}').id === 'a';
                    return n;
                }})()""", page, "--timeout", "5"), "30000")

    def test_id_lookups_follow_tree_order(self):
        page = """<main><template><b id=x></b></template><div><i id=x></i></div><p id=x></p><u id=""></u></main>"""
        self.assertEqual(self.value("""(() => {
            const get = id => document.getElementById(id);
            const [template, box, p] = document.querySelector('main').children, i = box.firstChild;
            const seen = [];
            const check = () => { const a = get('x'); seen.push(get('x') === a && get('x') === a ? a?.localName ?? '-' : 'unstable'); };
            check();
            get('missing'); check();
            p.after(box); check();
            p.setAttribute('ID', 'X'); check();
            if (get('X') !== p) return 'case';
            i.removeAttribute('id'); check();
            i.id = 'x'; check();
            box.remove(); check();
            if (box.querySelector('#x') !== i || get('x') !== null) return 'detached';
            p.before(box); check();
            box.textContent = ''; check();
            box.innerHTML = '<em id=x></em>'; check();
            if (get('x') === i) return 'stale';
            const fragment = template.content;
            if (fragment.getElementById('x') !== fragment.firstChild) return 'template';
            box.prepend(fragment); check();
            if (fragment.getElementById('x') !== null) return 'moved';
            if (get('') !== null) return 'empty';
            return seen.join(' ');
        })()""", page), "i i p i - i - i - em b")

    def test_id_lookups_scale(self):
        page = ''.join(f'<i id=r{i}></i>' for i in range(50000))
        self.assertEqual(self.value("""(() => {
            let found = 0;
            for (let i = 49999; i >= 0; --i) {
                const key = 'r' + i;
                found += document.getElementById(key)?.id === key;
                if (document.getElementById('absent' + i) !== null) return 'unexpected match';
            }
            return found;
        })()""", page, "--timeout", "5"), "50000")

    def test_shadow_roots(self):
        page = "<div id=host title=t><b id=light>light</b></div><p id=shut></p><my-card id=card></my-card><input id=n><b id=after>out</b>"
        setup = """const get = id => document.getElementById(id), host = get('host'), root = host.attachShadow({mode: 'open'});
            root.innerHTML = '<b id=in class=x>in</b><p><i class=x>two</i></p><script>globalThis.ran = 1</script>';
            const shut = get('shut').attachShadow({mode: 'closed'}); shut.innerHTML = '<b>secret</b>';"""
        self.check(page + "<script>" + setup.replace("</script>", "<\\/script>") + "</script>", [
            ("[host.shadowRoot === root, root.host === host, root.mode, root.nodeType, root.nodeName, root.parentNode]", [True, True, "open", 11, "#document-fragment", None]),
            ("[root instanceof ShadowRoot, root instanceof DocumentFragment, host.shadowRoot === host.shadowRoot]", [True, True, True]),
            ("[root.querySelector('b').textContent, root.querySelector('.x').id, root.querySelector('#in').id, root.getElementById('in').id, root.querySelector('#light')]", ["in", "in", "in", "in", None]),
            ("Array.from(root.querySelectorAll('.x, p'), e => e.localName)", ["b", "p", "i"]),
            ("root.querySelectorAll('div b, body b').length", 0),
            ("[root.innerHTML, root.textContent.slice(0, 5), root.children.length]", ["<b id=\"in\" class=\"x\">in</b><p><i class=\"x\">two</i></p><script>globalThis.ran = 1</script>", "intwo", 3]),
            # Nothing outside sees in.
            ("[document.querySelector('.x'), get('in'), document.querySelectorAll('b').length, document.getElementsByClassName('x').length, host.querySelector('i')]", [None, None, 2, 0, None]),
            ("[host.outerHTML, host.textContent, host.children.length]", ["<div id=\"host\" title=\"t\"><b id=\"light\">light</b></div>", "light", 1]),
            ("[host.contains(root.firstChild), root.contains(root.firstChild), root.firstChild.closest('div'), root.firstChild.parentElement, root.firstChild.parentNode === root]", [False, True, None, None, True]),
            ("[root.firstChild.isConnected, root.isConnected, root.firstChild.getRootNode() === root, root.firstChild.getRootNode({composed: true}) === document]", [True, True, True, True]),
            # A closed root is only for whoever made it.
            ("[get('shut').shadowRoot, shut.mode, shut.host.id, shut.querySelector('b').textContent, get('shut').outerHTML]", [None, "closed", "shut", "secret", "<p id=\"shut\"></p>"]),
            ("[get('after').shadowRoot, typeof ran]", [None, "undefined"]),
            ("host.attachShadow({mode: 'open'})", "NotSupportedError"),
            ("get('shut').attachShadow({mode: 'open'})", "NotSupportedError"),
            ("get('n').attachShadow({mode: 'open'})", "NotSupportedError"),
            ("get('after').attachShadow()", "TypeError"),
            ("document.createElement('div').attachShadow({mode: 'other'})", "TypeError"),
            ("new ShadowRoot()", "TypeError"),
            ("root.cloneNode(true)", "NotSupportedError"),
            ("document.body.append(root)", "HierarchyRequestError"),
            ("document.createElement('p').append('a', root)", "HierarchyRequestError"),
            ("root.append(host)", "HierarchyRequestError"),
            ("root.querySelector('p').append('a', document.body)", "HierarchyRequestError")])

    def test_shadow_roots_follow_their_host(self):
        self.check("<div id=a></div>", [
            ("(() => { const h = document.createElement('x-card'), r = h.attachShadow({mode: 'open'}), b = document.createElement('b'); r.append(b);"
             "const before = b.isConnected; document.body.append(h); const during = b.isConnected; h.remove(); return [before, during, b.isConnected, b.getRootNode({composed: true}) === h]; })()",
             [False, True, False, True]),
            # Scripts run when they are connected, and are not document.currentScript.
            ("(() => { const h = document.createElement('div'), s = document.createElement('script'); s.textContent = 'globalThis.seen = [document.currentScript]';"
             "h.attachShadow({mode: 'closed'}).append(s); const before = typeof seen; document.body.append(h); return [before, seen]; })()", ["undefined", [None]]),
            ("(() => { const h = document.createElement('div'); h.attachShadow({mode: 'open'}).innerHTML = '<b>1</b>'; return h.cloneNode(true).shadowRoot; })()", None),
            ("(() => { const p = document.createElement('p'), h = document.createElement('div'); p.append(h); h.attachShadow({mode: 'open', clonable: true}).innerHTML = '<b>1</b>';"
             "const c = p.cloneNode(true).firstChild; c.shadowRoot.firstChild.textContent = '2'; return [h.shadowRoot.innerHTML, c.shadowRoot.innerHTML, c.shadowRoot.host === c]; })()",
             ["<b>1</b>", "<b>2</b>", True])])

    def test_events_and_shadow_roots(self):
        """The expected calls follow the DOM standard's path and retargeting rules."""
        run = """((type, init, mode = 'open', related = null) => {
            const host = document.createElement('div'), root = host.attachShadow({mode}), out = [];
            root.innerHTML = '<p><b></b><i></i></p>';
            document.body.append(host);
            const [b, i] = root.querySelectorAll('b, i'), names = new Map([[b, 'b'], [i, 'i'], [b.parentNode, 'p'], [root, 'root'], [host, 'host'],
                [document.body, 'body'], [document.documentElement, 'html'], [document, 'document'], [window, 'window'], [null, null]]);
            const on = (node, capture) => node.addEventListener(type, e => out.push([names.get(node), capture ? 'down' : 'up', names.get(e.target), e.eventPhase, e.composedPath().length,
                ...related ? [names.get(e.relatedTarget)] : []].join(' ')), capture);
            for (const node of [b, root, host, document.body]) { on(node, true); on(node, false); }
            const event = new Event(type, init);
            if (related) event.relatedTarget = related === 'i' ? i : document.body;
            b.dispatchEvent(event);
            host.remove();
            return [...out, names.get(event.target), event.composedPath().length];
        })"""
        self.check("<body></body>", [
            (run + "('a', {bubbles: true, composed: true})",
             ["body down host 1 8", "host down host 2 8", "root down b 1 8", "b down b 2 8", "b up b 2 8", "root up b 3 8", "host up host 2 8", "body up host 3 8", "host", 0]),
            (run + "('a', {bubbles: true})", ["root down b 1 3", "b down b 2 3", "b up b 2 3", "root up b 3 3", None, 0]),
            (run + "('a', {composed: true})",
             ["body down host 1 8", "host down host 2 8", "root down b 1 8", "b down b 2 8", "b up b 2 8", "host up host 2 8", "host", 0]),
            (run + "('a', {bubbles: true, composed: true}, 'closed')",
             ["body down host 1 5", "host down host 2 5", "root down b 1 8", "b down b 2 8", "b up b 2 8", "root up b 3 8", "host up host 2 5", "body up host 3 5", "host", 0]),
            (run + "('a', {bubbles: true, composed: true}, 'open', 'i')",
             ["root down b 1 3 i", "b down b 2 3 i", "b up b 2 3 i", "root up b 3 3 i", None, 0]),
            ("(() => { const h = document.createElement('div'); let seen = null; h.attachShadow({mode: 'open'}).innerHTML = '<b></b>'; h.onclick = e => { seen = e.target === h; }; h.shadowRoot.firstChild.click(); return seen; })()", True)])

    def test_control_types(self):
        page = ("<input id=a><input id=b type=CheckBox><input id=c type=nonsense><input id=d type=''><button id=e></button><button id=f type=RESET></button>"
                "<button id=g type=menu></button><textarea id=h></textarea><select id=i></select><select id=j multiple></select><a id=k type=Text/HTML></a>")
        self.check(page, [
            ("Array.from(document.body.children, e => e.type)",
             ["text", "checkbox", "text", "text", "submit", "reset", "submit", "textarea", "select-one", "select-multiple", "Text/HTML"]),
            ("['a', 'b', 'c', 'e'].map(id => document.getElementById(id).getAttribute('type'))", [None, "CheckBox", "nonsense", None]),
            ("(() => { const e = document.createElement('input'); e.type = 'RADIO'; return [e.type, e.value, e.outerHTML]; })()", ["radio", "on", '<input type="RADIO">']),
            ("(() => { const e = document.createElement('button'); e.type = 'button'; const set = e.type; e.removeAttribute('type'); return [set, e.type]; })()", ["button", "submit"])])

    def test_sibling_queries_recheck_parent_and_mutations(self):
        page = "<div id=a><b>1</b><b class=x>2</b><i><b>3</b></i><b>4</b></div><div><b>5</b><b>6</b></div>"
        self.check(page, [("""(() => {
            const read = s => Array.from(document.querySelectorAll(s), b => b.textContent).join('');
            const a = document.getElementById('a');
            const before = [read('#a b'), read('#a > b'), read('#a b.x'), read('#a b:first-child'),
                            read('b + b'), read('#a > b, i b'), read('#a > b:not(.x)')];
            a.nextElementSibling.appendChild(a.firstElementChild);
            a.removeAttribute('id');
            a.nextElementSibling.id = 'a';
            return [...before, read('#a b'), read('#a > b')];
        })()""", ['1234', '124', '2', '13', '26', '1234', '14', '561', '561'])])

    def test_class_names_in_queries(self):
        page = "<p id=a class='one\ttwo\nthree'></p><p id=b class='One'></p><p id=c class='a:b 1x é'></p><p id=d class></p><p id=e class='onetwo'></p>"
        ids = "[...document.querySelectorAll(%s)].map(e => e.id).join('')"
        self.check(page, [(ids % json.dumps(selector), want) for selector, want in (
            (".one", "a"), (".two", "a"), (".three.one", "a"), ("p.two", "a"), ("i.two", ""), (".One", "b"), (".a\\:b", "c"),
            (".\\31 x", "c"), (".é", "c"), (".on", ""), ("p:not(.one)", "bcde"), (".one, .One, #d", "abd"))] + [
            ("document.getElementsByClassName('two one').length", 1),
            ("document.getElementsByClassName(' ').length", 0)])

    def test_class_list_indices_and_iteration(self):
        page = "<p class=' a a  b '></p>"
        self.check(page, [
            ("""(() => {
              const c = document.querySelector('p').classList;
              return [c[0], c[1], c[2] === undefined, c.item(2), c.item('01'), c['01'] === undefined,
                      1 in c, 2 in c, Object.keys(c), Reflect.set(c, '0', 'x'),
                      Reflect.deleteProperty(c, '1'), c.value, c.length];
            })()""", ["a", "b", True, None, "b", True, True, False, ["0", "1"], False, False, " a a  b ", 2]),
            ("document.querySelector('p').classList.item()", "TypeError"),
            ("""(() => {
              const p = document.createElement('p'), c = p.classList;
              p.className = 'a b';
              const it = c.values(), first = it.next().value;
              p.setAttribute('class', 'x y z');
              const rest = [...it], seen = [];
              c.forEach(function (v, i, list) {
                seen.push([v, i, list === c, this === p]);
                if (!i) c.remove('y');
              }, p);
              const keys = [...c.keys()], entries = [...c.entries()];
              p.removeAttribute('class');
              return [first, rest, seen, keys, entries, 0 in c, [...c]];
            })()""", ["a", ["y", "z"], [["x", 0, True, True], ["z", 1, True, True]],
                      [0, 1], [[0, "x"], [1, "z"]], False, []]),
            ("""(() => {
              const p = document.createElement('p');
              p.className = Array.from({ length: 3000 }, (_, i) => 't' + i).join(' ');
              return [p.classList.length, p.classList[2999], p.classList.item(3000), 2999 in p.classList, 3000 in p.classList];
            })()""", [3000, "t2999", None, True, False]),
        ])

    def test_css_escape(self):
        page = r"""<p id="1:a) "></p><i id='a"b\c'></i><b id="�"></b><u id="a.b-c:1 é"></u>"""
        self.check(page, [
            ("CSS.escape()", "TypeError"),
            (r"Object.prototype.toString.call(CSS)", "[object CSS]"),
            (r"CSS.escape('\0\x01\x7f')", "\ufffd\\1 \\7f "),
            (r"CSS.escape('-')", r"\-"),
            (r"CSS.escape('-2é3')", r"-\32 é3"),
            (r"CSS.escape('\u0080_a')", "\u0080_a"),
            (r"CSS.escape('1:a) ')", "\\31 \\:a\\)\\ "),
            (r"document.querySelector('#' + CSS.escape('1:a) ')).localName", "p"),
            (r"document.querySelector('p').matches(':is(#' + CSS.escape('1:a) ') + ')')", True),
            (r"document.querySelector('#' + CSS.escape('a.b-c:1 é')).localName", "u"),
            (r"document.querySelector('#' + CSS.escape('a\"b\\c')).localName", "i"),
            (r"""document.querySelector('[id="a\\"b\\\\c"]').localName""", "i"),
            (r"""document.querySelectorAll("[id='\\31 :a) ']").length""", 1),
            (r"document.querySelector('#\\110000').localName", "b"),
            (r"document.querySelector('#\\0').localName", "b"),
            (r"document.querySelectorAll('p   ').length", 1),
            (r"document.querySelector('#a\\')", "SyntaxError"),
            (r"document.querySelector('#' + CSS.escape('1:a) ') + ':nope')", "SyntaxError"),
        ])

    def test_class_list_writes_only_real_changes(self):
        self.check("<p id=a class=' x  y '></p><p id=b></p>", [
            ("(() => { const a = document.getElementById('a'); return [a.classList.toggle('x', true), a.classList.toggle('q', false), a.className]; })()", [True, False, " x  y "]),
            ("(() => { const b = document.getElementById('b'); return [b.classList.toggle('x', false), b.hasAttribute('class'), b.classList.toggle('x'), b.className, b.classList.toggle('x'), b.className]; })()",
             [False, False, True, "x", False, ""])])

    def test_moving_one_node(self):
        self.assertEqual(json.loads(self.value("""(() => {
            const [a, b] = document.querySelectorAll('div'), [p, q] = a.children, out = [];
            const see = () => out.push(a.innerHTML + '|' + b.innerHTML);
            b.append(p); see();
            b.append(p); see();
            q.replaceWith(q); see();
            q.replaceWith(p); see();
            p.before(q); see();
            for (const bad of [() => p.append(a), () => p.append(p)]) try { bad(); } catch (e) { out.push(e.name); }
            see();
            p.textContent = 'x<y'; see();
            p.textContent = ''; out.push(p.childNodes.length);
            return out;
        })()""", "<div><p></p><q></q></div><div></div>")),
            ["<q></q>|<p></p>", "<q></q>|<p></p>", "<q></q>|<p></p>", "<p></p>|", "<q></q><p></p>|", "HierarchyRequestError",
             "HierarchyRequestError", "<q></q><p></p>|", "<q></q><p>x&lt;y</p>|", 0])

    def test_sibling_positions_do_not_cost_a_scan_each(self):
        # Counting the siblings of each of the 30,000 again would need 450 million steps.
        page = "<ul>" + "<li></li>" * 30000 + "</ul>"
        self.assertEqual(self.value("[document.querySelectorAll('li:nth-child(3n)').length, document.querySelectorAll('li:nth-last-of-type(2n+1)').length]", page, "--timeout", "5"),
                         "[10000,15000]")

    def test_tree_reading(self):
        self.check('<div id="d">a<b>b</b><!-- c -->d</div>', [
            ("document.getElementById('d') === document.querySelector('div')", True),
            ("document.getElementById('none')", None),
            ("d = document.getElementById('d'), [d.nodeName, d.nodeType, d.childNodes.length, d.children.length, d.textContent]",
             ["DIV", 1, 3, 1, "abd"]),
            ("d.firstChild.nextSibling.previousSibling === d.firstChild", True),
            ("[d.parentNode === document.body, document.documentElement.parentNode === document, document.parentNode]", [True, True, None]),
            ("[d.contains(d.lastChild), d.contains(document.body), d.isConnected, document.createElement('p').isConnected]", [True, False, True, False]),
            ("[d instanceof HTMLElement, d.firstChild instanceof Text, document instanceof Document]", [True, True, True]),
            ("Object.create(d).nodeName", "TypeError"), ("new Element()", "TypeError"),
            ("[typeof process, typeof require, typeof fetch, typeof dom]", ["undefined"] * 4),
        ])

    def test_tree_changes(self):
        page = """<div id="d"><i>1</i><b>2</b></div><script>
          const d = document.getElementById('d'), [i, b] = d.children, u = document.createElement('u');
          d.insertBefore(b, i);
          b.after('t', u);
          u.append('x', document.createComment('note'));
          i.replaceWith(i.cloneNode(true), i);
          d.prepend(document.createTextNode('<'));
          d.insertAdjacentHTML('beforeend', '<s>5</s>');
          const f = document.createDocumentFragment();
          f.append(document.createElement('em'), document.createElement('q'));
          d.append(f);
          d.removeChild(d.querySelector('q'));
          d.normalize();
          b.outerHTML = '<strong>b</strong>';
          const errors = [];
          const attempt = f => { try { f() } catch (e) { errors.push(e.name) } };
          attempt(() => u.append(d));
          attempt(() => d.insertBefore(u, document.body));
          attempt(() => document.body.removeChild(u));
          attempt(() => d.appendChild('text'));
          attempt(() => document.createElement('<p>'));
        </script>"""
        self.assertEqual(self.value("d.outerHTML", page),
                         '<div id="d">&lt;<strong>b</strong>t<u>x<!--note--></u><i>1</i><i>1</i><s>5</s><em></em></div>')
        self.assertEqual(json.loads(self.value("errors", page)),
                         ["HierarchyRequestError", "NotFoundError", "NotFoundError", "TypeError", "InvalidCharacterError"])

    def test_created_elements_keep_their_own_state(self):
        page = """<body><script>
          const nodes = Array.from({length: 10000}, () => document.createElement('X-Card'));
          const first = nodes[0], last = nodes.at(-1), events = [];
          first.addEventListener('click', e => events.push(e.target === first));
          Object.freeze(first);
          const {classList, dataset, style} = first;
          classList.add('active'); dataset.itemId = '7'; style.color = 'red';
          first.setAttributeNS('urn:custom', 'c:code', 'a');
          last.setAttribute('data-item-id', '8');
          document.body.append(first, last);
          last.click(); first.click();
        </script>"""
        self.check(page, [
            ("new Set(nodes).size", 10000),
            ("nodes.every(n => n.ownerDocument === document && n.localName === 'x-card')", True),
            ("document.querySelector('x-card') === first && first.nextSibling === last", True),
            ("first.classList === classList && first.dataset === dataset && first.style === style", True),
            ("[first.className, first.getAttribute('data-item-id'), first.style.color, first.getAttributeNS('urn:custom', 'code')]",
             ["active", "7", "red", "a"]),
            ("[last.className, last.dataset.itemId, last.style.color, last.getAttributeNS('urn:custom', 'code')]", ["", "8", "", None]),
            ("events", [True]),
            ("document.createElement('X Card')", "InvalidCharacterError"),
        ])

    def test_attributes_and_properties(self):
        page = """<a id="a" class="x y" href="../n?q=1" style="color: red; background: url(a;b)" data-user-id="7">t</a><input id="n" value="v"><script>
          const a = document.getElementById('a'), n = document.getElementById('n');
          a.classList.add('z', 'x'); a.classList.remove('y'); a.classList.toggle('w'); a.classList.replace('z', 'k');
          a.style.color = ''; a.style.fontSize = '2em'; a.style.setProperty('--v', '1');
          a.dataset.newKey = 'n'; delete a.dataset.userId;
          a.title = 'T'; a.hidden = true; a.toggleAttribute('hidden');
          n.value = 'typed'; n.disabled = true;
        </script>"""
        self.assertEqual(self.value("a.outerHTML + n.outerHTML", page), '<a id="a" class="x k w" href="../n?q=1" '
                         'style="background: url(a;b); font-size: 2em; --v: 1;" data-new-key="n" title="T">t</a>'
                         '<input id="n" value="v" disabled="">')
        result = self.value("[a.href, n.value, a.style.background, a.dataset.newKey, a.className, location.pathname, document.baseURI]",
                            page, "--base-url", "https://example.org/d/e/f?x#y")
        self.assertEqual(json.loads(result), ["https://example.org/d/n?q=1", "typed", "url(a;b)", "n", "x k w", "/d/e/f",
                                              "https://example.org/d/e/f?x#y"])

    def test_namespaces(self):
        page = """<body><svg id=s viewBox="0 0 1 1"><g id=g><circle/></g><foreignObject><p id=p></p></foreignObject></svg><math id=m><mi>x</mi></math><i id=i></i>
<script>
  var SVG = 'http://www.w3.org/2000/svg', HTML = 'http://www.w3.org/1999/xhtml', XLINK = 'http://www.w3.org/1999/xlink';
  var get = id => document.getElementById(id), make = (space, name) => document.createElementNS(space, name);
  var last = space => space?.split('/').at(-1) ?? null;
  var made = make(SVG, 'linearGradient'), use = make(SVG, 'use');
  use.setAttributeNS(XLINK, 'xlink:href', '#a');
</script></body>"""
        self.check(page, [
            ("['s', 'g', 'p', 'm', 'i'].map(id => last(get(id).namespaceURI))", ["svg", "svg", "xhtml", "MathML", "xhtml"]),
            ("[get('g').firstChild instanceof SVGElement, get('s') instanceof SVGSVGElement, get('p') instanceof HTMLElement, get('m') instanceof MathMLElement, get('i') instanceof SVGElement]",
             [True, True, True, True, False]),
            ("[made.localName, made.tagName, last(made.namespaceURI), made instanceof SVGElement, made instanceof HTMLElement]",
             ["linearGradient", "linearGradient", "svg", True, False]),
            ("[make(HTML, 'div').tagName, make(HTML, 'input') instanceof HTMLInputElement, make(null, 'a').namespaceURI, make('', 'a') instanceof HTMLElement]",
             ["DIV", True, None, False]),
            ("(e => [e.prefix, e.localName, e.tagName])(make('urn:x', 'x:Thing'))", ["x", "Thing", "x:Thing"]),
            # An element keeps its namespace wherever it goes, and copies share it.
            ("last(document.createElement('svg').namespaceURI)", "xhtml"),
            ("(c => { get('s').cloneNode(true); return [last(c.namespaceURI), c.localName, last(c.firstChild.namespaceURI)]; })((e => { e.append(make(SVG, 'path')); return e.cloneNode(true); })(make(SVG, 'clipPath')))",
             ["svg", "clipPath", "svg"]),
            ("(e => { e.innerHTML = '<path/><rect/>'; return [...e.children].map(c => c.localName + last(c.namespaceURI)); })(make(SVG, 'g'))", ["pathsvg", "rectsvg"]),
            ("(t => { t.innerHTML = '<svg><path/></svg>'; const p = t.content.firstChild.firstChild; t.content.append(p); return last(p.namespaceURI); })(document.createElement('template'))", "svg"),
            ("[document.getElementsByTagNameNS(SVG, '*').length, document.getElementsByTagNameNS(SVG, 'circle').length, document.getElementsByTagNameNS(HTML, 'circle').length]", [4, 1, 0]),
            ("(e => { e.classList.add('k'); return [e.className.baseVal, e.getAttribute('class'), e.classList.contains('k')]; })(make(SVG, 'g'))", ["k", "k", True]),
            ("[use.getAttributeNS(XLINK, 'href'), use.getAttribute('xlink:href'), use.getAttributeNS(null, 'href'), use.hasAttributeNS(XLINK, 'href')]", ["#a", "#a", None, True]),
            ("(e => { e.setAttributeNS(XLINK, 'xlink:href', '#b'); e.removeAttributeNS(XLINK, 'href'); return e.getAttributeNames(); })(make(SVG, 'use'))", []),
            ("[make(SVG, '')]", "InvalidCharacterError"), ("make(SVG, 'a b')", "InvalidCharacterError"), ("make(SVG, 'a:b:c')", "InvalidCharacterError"),
            ("make(null, 'a:b')", "NamespaceError"), ("make(SVG, 'xmlns:a')", "NamespaceError"), ("use.setAttributeNS(null, 'xlink:href', 1)", "NamespaceError"),
            ("new SVGElement()", "TypeError"),
        ])
        # The HTML of the page has the new elements where scripts put them.
        self.assertIn('<svg id="a"><path d="M0"></path></svg>', self.html(
            "<body><script>const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg'); s.id = 'a'; s.innerHTML = '<path d=\"M0\"/>'; document.body.append(s);</script></body>"))

    def test_scripts_inside_svg_run_once(self):
        self.assertEqual(self.value("document.title", "<body><svg><script>document.title += 'a'</script></svg><script>document.querySelector('svg').cloneNode(true)</script></body>"), "a")

    def test_frames_have_an_interface_and_no_page(self):
        self.check("<iframe id=f src=/x width=5 srcdoc='<p>'></iframe>", [
            ("(f => [f instanceof HTMLIFrameElement, f.contentWindow, f.contentDocument, f.width, f.srcdoc])(document.getElementById('f'))", [True, None, None, "5", "<p>"]),
            ("document.createElement('iframe') instanceof HTMLIFrameElement", True),
            ("document.body instanceof window.HTMLIFrameElement", False),
        ])

    def test_one_call_changes_keep_dom_rules(self):
        # Insertion, text, child lists and node types each cross into Blood once for many nodes.
        page = """<body><div id=d></div><script>
            const log = [], d = document.getElementById('d'), make = (tag, text) => {
              const e = document.createElement(tag); e.textContent = text; return e; };
            const f = document.createDocumentFragment(), box = document.createElement('p');
            box.append(make('script', 'log.push("nested", d.childNodes.length)'));
            f.append(make('script', 'log.push("first", d.childNodes.length)'), 'text', box);
            log.push('detached');
            d.append(f);
            d.append(box);
            const math = document.createElementNS('http://www.w3.org/1998/Math/MathML', 'script');
            math.append('log.push("math")');
            d.append(math);
            log.push([...d.childNodes].map(n => n.nodeType).join(''));
            const list = document.createElement('UL');
            for (let i = 0; i < 150; i++) list.append(make(i % 2 ? 'li' : 'LI', i), document.createComment(i));
            d.replaceChildren(list);
            log.push(list.childNodes.length, list.children.length, list.lastElementChild.localName);
            log.push(document.querySelectorAll('ul > li').length, document.querySelectorAll('p > li').length);
            const copy = list.cloneNode(true);
            log.push([...copy.childNodes].every((n, i) => n.nodeType === (i % 2 ? 8 : 1)));
            const old = list.firstChild;
            list.textContent = null;
            log.push(old.parentNode, list.hasChildNodes(), old.textContent);
            const t = document.createElement('template');
            t.innerHTML = '<b>kept</b>';
            t.textContent = 'x';
            log.push(t.content.childNodes.length, t.childNodes.length);
            try { d.setAttribute('a b', 1) } catch (e) { log.push(e.name) }
            d.setAttribute('DATA-X', 1); d.setAttribute('DATA-X', 2);
            log.push(d.getAttribute('data-x'));
        </script>"""
        self.assertEqual(json.loads(self.value("log", page)), [
            "detached", "first", 3, "nested", 3, "1311", 300, 150, "li", 150, 0, True, None, False, "0", 1, 1,
            "InvalidCharacterError", "2"])

    def test_event_handler_properties(self):
        page = """<body><button id=b onclick="log.push('attribute')"></button><script>
  var log = [], b = document.getElementById('b'), made = () => document.createElement('p');
</script></body>"""
        self.check(page, [
            ("['onclick' in b, 'oninput' in made(), 'onclick' in document.createElementNS('http://www.w3.org/2000/svg', 'g'), 'onfocusin' in b, 'onclick' in document]", [True, True, True, False, True]),
            ("[made().onclick, typeof b.onclick, b.onclick === b.onclick]", [None, "function", True]),
            ("(() => { b.click(); b.onclick = () => log.push('property'); b.click(); b.onclick = null; b.click(); b.setAttribute('onclick', 'log.push(2)'); b.click(); b.removeAttribute('onclick'); b.click(); return log; })()",
             ["attribute", "property", 2]),
            ("(e => { e.onclick = 'x'; return e.onclick; })(made())", None),
        ])

    def test_templates_stay_inert(self):
        page = """<template id="t"><li>row</li><script>window.bad = 1</script></template><ul></ul><script>
          const t = document.getElementById('t');
          for (let i = 0; i < 2; i++) document.querySelector('ul').append(t.content.firstChild.cloneNode(true));
        </script>"""
        self.assertEqual(json.loads(self.value(
            "[document.querySelectorAll('li').length, t.childNodes.length, t.content.children.length, typeof bad, t.innerHTML]", page)),
            [2, 0, 2, "undefined", "<li>row</li><script>window.bad = 1</script>"])

    def test_which_scripts_run(self):
        page = """<script type="application/json">{"a": 1}</script><script src="https://example.org/x.js" onerror="log.push('external')"></script>
          <script>var log = window.log || []</script><script type="module">log.push('module')</script><div></div><script>
          const s = document.createElement('script');
          s.textContent = "log.push('inserted ' + (document.currentScript === s))";
          document.body.append(s);
          document.body.append(s);
          document.querySelector('div').innerHTML = "<script>log.push('innerHTML')<\\/script>";
          const e = document.createElement('script');
          e.src = 'y.js'; e.onerror = () => log.push('external');
          document.body.append(e);
        </script>"""
        page = "<script>var log = []</script>" + page
        self.assertEqual(json.loads(self.value("log", page)), ["external", "inserted true", "external"])

    def test_platform_apis_are_ready_before_page_scripts(self):
        page = """<script>localStorage.setItem('k', new URLSearchParams('?a=1&a=b+c').getAll('a').join());</script>"""
        self.assertEqual(self.value("[localStorage.k, [...new TextEncoder().encode('é')], new TextDecoder().decode(new Uint8Array([226, 152, 149]))]", page),
                         '["1,b c",[195,169],"☕"]')

    def test_deadline_stops_every_kind_of_loop(self):
        for source in (
            "while (true) {}", "try { while (true) {} } catch {} finally { while (true) {} }",
            "const f = () => Promise.resolve().then(f); f()", "setTimeout(function f() { setTimeout(f) })",
            "while (true) document.body.textContent = document.title", "while (true) new Array(1000).fill(1)",
            "function f(n) { for (let i = 0; i < n; i++) [i].fill(1) } for (let i = 0; i < 2000; i++) f(5); f(1e15)",
        ):
            with self.subTest(source):
                start = time.monotonic()
                self.fails(f"<body><script>{source}</script></body>", "exceeded the 1000 ms limit", "--timeout", "1")
                self.assertLess(time.monotonic() - start, 3)
        self.fails("<p>x</p>", "exceeded the 1000 ms limit", "--timeout", "1", "--eval", "({ toJSON() { while (true) {} } })")

    def test_memory_limits_are_errors_not_crashes(self):
        self.fails("<script>const a = []; while (true) a.push(new Array(1000).fill({}))</script>", "ran out of memory")
        self.fails("<script>while (true) document.createElement('p')</script>", "the page is too large")
        self.fails("<script>let s = 'x'.repeat(1e6); while (true) document.createTextNode(s)</script>", "the page is too large")

    def test_deep_trees_do_not_overflow(self):
        page = """<script>
          let at = document.createElement('div');
          const root = at;
          for (let i = 0; i < 5000; i++) at = at.appendChild(document.createElement('div'));
          at.textContent = 'deep';
        </script>"""
        self.assertEqual(self.value("[root.textContent, root.outerHTML.length, root.cloneNode(true).textContent]", page),
                         '["deep",55015,"deep"]')

    def test_large_pages(self):
        page = "<ul>" + "<li class=row>x</li>" * 20000 + "</ul>"
        self.assertEqual(self.value(
            "document.querySelectorAll('.row').forEach((e, i) => { e.textContent = i }); document.querySelector('li:last-child').textContent",
            page), "19999")

    def test_scripts_stay_opt_in_and_local(self):
        page = b"<p>a</p><script>document.body.textContent = 'ran'</script>"
        plain = subprocess.run([BINARY, "fetch", "--dump", "text", "-"], input=page, capture_output=True, timeout=60)
        self.assertEqual(plain.stdout, b"a\n")
        for arguments in (["--trusted-scripts", "http://127.0.0.1:1/"], ["--eval", "1", "-"]):
            refused = subprocess.run([BINARY, "fetch", *arguments], input=page, capture_output=True, timeout=60)
            self.assertEqual((refused.returncode, refused.stdout), (2, b""))


def main():
    program = unittest.main(exit=False)
    result = program.result
    failed = set()
    for test, _ in result.failures + result.errors:
        test = getattr(test, "test_case", test)  # A subTest failure belongs to its method.
        if isinstance(test, unittest.TestCase):
            failed.add(f"{type(test).__name__}.{test._testMethodName}")
    if message := gate.remember(gate.REGRESSIONS, failed):
        print(message, file=sys.stderr)
    return not result.wasSuccessful()


if __name__ == "__main__":
    sys.exit(main())
