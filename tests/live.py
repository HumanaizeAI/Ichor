#!/usr/bin/env python3
"""End-to-end tests for the opt-in V8 build. Run: CLI_BIN=.tools/ichor-live python3 tests/live.py

Set CLI_BIN to test another build. Pages arrive on stdin and nothing touches the network. A failed method is added to
tests/regressions.json, see scripts/gate.py.
"""
import json
import os
import pathlib
import subprocess
import sys
import time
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
