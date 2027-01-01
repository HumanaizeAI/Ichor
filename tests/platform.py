#!/usr/bin/env python3
"""Tests for live/platform.js in the opt-in live build. Run with CLI_BIN=.tools/ichor-live.

Each case pairs an expression with its expected JSON. With node on PATH, the ENCODING and PARAMS
cases also run on node's own implementations, so an expectation cannot just mirror our code.
A failed method is added to tests/regressions.json, see scripts/gate.py.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import cli

# Evaluates every case in one page. An error becomes "!" and its name.
RUN = """JSON.stringify([%s].map(f => { try { return f() ?? null; } catch (e) { return '!' + e.name; } }))"""
HEX = "const hex = b => Array.from(b, x => x.toString(16).padStart(2, '0')).join(' ');"
BYTES = "const D = (b, o, l) => new TextDecoder(l, o).decode(new Uint8Array(b));"
DUMP = "const P = i => new URLSearchParams(i); const S = i => P(i).toString();"

ENCODING = [
    ("hex(new TextEncoder().encode('aé€😀'))", "61 c3 a9 e2 82 ac f0 9f 98 80"),
    ("hex(new TextEncoder().encode('\\ud800x\\udc00'))", "ef bf bd 78 ef bf bd"),
    ("[new TextEncoder().encode().length, new TextEncoder().encode(undefined).length, new TextEncoder().encode(null).length]", [0, 0, 4]),
    ("{ const b = new Uint8Array(5); const r = new TextEncoder().encodeInto('é😀', b); return [r.read, r.written, hex(b)]; }", [1, 2, "c3 a9 00 00 00"]),
    ("{ const b = new Uint8Array(6); const r = new TextEncoder().encodeInto('é😀z', b); return [r.read, r.written]; }", [3, 6]),
    ("new TextEncoder().encodeInto('a', new Uint16Array(4))", "!TypeError"),
    ("[new TextEncoder().encoding, new TextDecoder(' UTF8\\n').encoding, new TextDecoder('unicode-1-1-utf-8').encoding]", ["utf-8"] * 3),
    ("new TextDecoder('nope')", "!RangeError"),
    ("D([0x61, 0xc3, 0xa9, 0xe2, 0x82, 0xac, 0xf0, 0x9f, 0x98, 0x80])", "aé€😀"),
    # One replacement for each maximal prefix of a valid character.
    ("D([0xf0, 0x9f, 0x98, 0x61])", "\ufffda"),
    ("D([0xc0, 0x80, 0xe0, 0x80, 0x80])", "\ufffd" * 5),
    ("D([0xed, 0xa0, 0x80, 0xf4, 0x90, 0x80, 0x80, 0xff])", "\ufffd" * 8),
    ("D([0xe2, 0x82])", "\ufffd"),
    ("D([0xe2, 0x82], { fatal: true })", "!TypeError"),
    ("D([0x80], { fatal: true })", "!TypeError"),
    ("[D([0xef, 0xbb, 0xbf, 0x61]).length, D([0xef, 0xbb, 0xbf, 0x61], { ignoreBOM: true }).length, D([0x61, 0xef, 0xbb, 0xbf]).length]", [1, 2, 2]),
    ("{ const d = new TextDecoder(); const s = b => d.decode(new Uint8Array(b), { stream: true }); return [s([0xef, 0xbb]), s([0xbf, 0xf0, 0x9f]), s([0x98]), s([0x80, 0xe2]), d.decode(), d.decode(new Uint8Array([0xef, 0xbb, 0xbf, 0x62]))]; }",
     ["", "", "", "😀", "\ufffd", "b"]),
    ("{ const b = new Uint8Array([120, 121, 122, 0]); const d = new TextDecoder(); return [d.decode(b.buffer), d.decode(new DataView(b.buffer, 1, 2)), d.decode()]; }", ["xyz\0", "yz", ""]),
    ("new TextDecoder().decode('text')", "!TypeError"),
    ("new TextDecoder().decode(null)", "!TypeError"),
    ("{ const s = 'é😀x'.repeat(20000); return new TextDecoder().decode(new TextEncoder().encode(s)) === s; }", True),
    ("['', 'a', 'ab', 'abc', '\\0\\xff\\xfe'].map(btoa)", ["", "YQ==", "YWI=", "YWJj", "AP/+"]),
    ("['', 'YQ==', 'YQ', ' Y W I = ', 'YWJj', 'YR=='].map(atob)", ["", "a", "a", "ab", "abc", "a"]),
    ("atob('AP/+') === '\\0\\xff\\xfe'", True),
    ("btoa('€')", "!InvalidCharacterError"),
    *[(f"atob({bad!r})", "!InvalidCharacterError") for bad in ("Y", "YQ=", "YQ===", "Y=Q=", "YWJj=", "Y-_x", "=")],
    ("btoa()", "!TypeError"),
    ("[btoa(null), atob(btoa(undefined))]", ["bnVsbA==", "undefined"]),
]
PARAMS = [
    ("[...P('?a=1&b=%C3%A9+x&&a&=z&c=1=2')]", [["a", "1"], ["b", "é x"], ["a", ""], ["", "z"], ["c", "1=2"]]),
    ("[...P('a=%zz%4&b=%ff%41&??c=%EF%BB%BF')]", [["a", "%zz%4"], ["b", "\ufffdA"], ["??c", "\ufeff"]]),
    ("S([['a b', \"!'()~*-._\"], ['é', '&=+%/']])", "a+b=%21%27%28%29%7E*-._&%C3%A9=%26%3D%2B%25%2F"),
    ("[S(), S(''), S('?'), S(5), S({ b: 1, a: null }), S(P('x=1&x=2')), S(new Map([['k', 'v']]))]",
     ["", "", "", "5=", "b=1&a=null", "x=1&x=2", "k=v"]),
    ("S([['a', '\\ud800']])", "a=%EF%BF%BD"),
    ("S([['a']])", "!TypeError"),
    ("S(['ab'])", "!TypeError"),
    ("S([5])", "!TypeError"),
    ("{ const p = P('a=1&b=2&a=3&a=4'); p.set('a', 9); p.append('c', 5); p.set('d', 6); return p + ''; }", "a=9&b=2&c=5&d=6"),
    ("{ const p = P('a=1&a=2&b=3'); return [p.get('a'), p.get('z'), p.getAll('a'), p.has('a', '2'), p.has('a', '9'), p.has('a', undefined), p.size]; }",
     ["1", None, ["1", "2"], True, False, True, 3]),
    ("{ const p = P('a=1&a=2&b=3'); p.delete('a', 2); const one = p + ''; p.delete('a'); return [one, p + '']; }", ["a=1&b=3", "b=3"]),
    ("{ const p = P('z=1&\\u{1f600}=2&\\uffff=3&a=4&z=0'); p.sort(); return [...p.values()]; }", ["4", "1", "0", "2", "3"]),
    ("{ const p = P('a=1&b=2&c=3'), seen = []; for (const [k] of p) { seen.push(k); if (k === 'a') p.delete('a'); } return seen; }", ["a", "c"]),
    ("{ const p = P('a=1'), seen = []; p.forEach(function (v, k, q) { seen.push(v, k, q === p, this.x); }, { x: 7 }); return seen; }", ["1", "a", True, 7]),
    ("P('a=1').get()", "!TypeError"),
    ("P('a=1').append('a')", "!TypeError"),
    ("URLSearchParams('a')", "!TypeError"),
    ("URLSearchParams.prototype.keys.call({})", "!TypeError"),
    ("[P()[Symbol.iterator] === P().entries, `${P()[Symbol.toStringTag]}`, `${P().keys()}`, [...P('a=1&b').keys()]]",
     [True, "URLSearchParams", "[object URLSearchParams Iterator]", ["a", "b"]]),
]
# Web IDL turns null into text, as Chromium does. Node treats it as a missing argument.
PARAMS_NOT_NODE = [("S(null)", "null=")]
# Key order is up to the browser. Ours is insertion order.
STORAGE = [
    ("[localStorage.length, localStorage.getItem('x'), localStorage.x, localStorage.key(0)]", [0, None, None, None]),
    ("{ localStorage.setItem('n', 5); localStorage.b = null; localStorage['é'] = 'z'; return [localStorage.n, localStorage.getItem('b'), localStorage.length, Object.keys(localStorage), JSON.stringify(localStorage)]; }",
     ["5", "null", 3, ["n", "b", "é"], '{"n":"5","b":"null","é":"z"}']),
    ("[localStorage.key(1), localStorage.key(9), 'n' in localStorage, 'q' in localStorage, sessionStorage.length]", ["b", None, True, False, 0]),
    ("{ sessionStorage.setItem('n', 'other'); delete localStorage.n; localStorage.removeItem('q'); return [localStorage.getItem('n'), localStorage.length, sessionStorage.n]; }", [None, 2, "other"]),
    ("{ localStorage.setItem('getItem', 'x'); const r = [typeof localStorage.getItem, localStorage.getItem('getItem'), Object.keys(localStorage)]; localStorage.removeItem('getItem'); return r; }",
     ["function", "x", ["b", "é"]]),
    ("{ localStorage.clear(); return [localStorage.length, sessionStorage.length]; }", [0, 1]),
    ("{ localStorage.setItem('a', 'x'.repeat(5 * 1024 * 1024 - 1)); return localStorage.length; }", 1),
    ("localStorage.setItem('b', '')", "!QuotaExceededError"),
    ("localStorage.a += 'x'", "!QuotaExceededError"),
    ("{ const n = localStorage.a.length; localStorage.a = 'y'; localStorage.b = 'ok'; sessionStorage.c = 'ok'; return [n, localStorage.a, localStorage.b]; }", [5 * 1024 * 1024 - 1, "y", "ok"]),
    ("localStorage.setItem('a')", "!TypeError"),
    ("new Storage()", "!TypeError"),
    ("Storage.prototype.getItem.call({}, 'a')", "!TypeError"),
    ("[localStorage instanceof Storage, `${localStorage}`, localStorage === window.localStorage, localStorage === sessionStorage]", [True, "[object Storage]", True, False]),
]


def script(cases):
    return HEX + BYTES + DUMP + RUN % ",".join(
        "() => " + (code if code.startswith(("{ ", "{\n")) else f"({code})") for code, _ in cases)


class PlatformTests(unittest.TestCase):
    maxDiff = None

    def evaluate(self, expression, page="<p>page</p>"):
        with tempfile.TemporaryDirectory() as home:
            run = subprocess.run([str(cli.BINARY), "fetch", "--trusted-scripts", "--eval", expression, "-"],
                                 input=page.encode(), capture_output=True, cwd=home, timeout=60,
                                 env={"HOME": home, "PATH": "/usr/bin:/bin", "TMPDIR": home})
        self.assertEqual((run.returncode, run.stderr.decode()), (0, ""))
        return json.loads(run.stdout)

    def check(self, cases, got):
        self.assertEqual(len(got), len(cases))
        for (code, want), value in zip(cases, got):
            with self.subTest(code=code):
                self.assertEqual(value, want)

    def test_encoding(self):
        self.check(ENCODING, self.evaluate(script(ENCODING)))

    def test_shift_jis_decoder(self):
        cases = [
            ("['csshiftjis','ms932','ms_kanji','shift-jis',' Shift_JIS\\t','sjis','windows-31j','x-sjis']"
             ".map(label => new TextDecoder(label).encoding)", ["shift_jis"] * 8),
            ("new TextDecoder('shift jis')", "!RangeError"),
            ("D([0x5c,0x7e,0x80,0xa1,0xdf,0x81,0x60,0x93,0xfa,0x96,0x7b,0xf0,0x40,0xf9,0xfc],{},'sjis')",
             "\\~\x80｡ﾟ～日本\ue000\ue757"),
            ("D([0x82,0x22,0x81,0x7f,0x81,0xad,0xa0,0xfd,0x82],{},'sjis')", '�"�\x7f����'),
            ("D([0x81,0xad],{fatal:true},'sjis')", "!TypeError"),
            ("{ const d = new TextDecoder('sjis'); const s = (...b) => d.decode(Uint8Array.from(b), {stream:true});"
             " return [s(0x82),s(),s(0xa0,0x82),s(0x20,0x82),d.decode(),s(65),d.decode()]; }",
             ["", "", "あ", "� ", "�", "A", ""]),
            ("{ const d = new TextDecoder('sjis', {fatal:true}); d.decode(Uint8Array.of(0x81), {stream:true});"
             " return d.decode(); }", "!TypeError"),
            ("{ const b = new Uint8Array(65538).fill(0x83); return new TextDecoder('sjis')"
             ".decode(new DataView(b.buffer,1,65536)) === 'ャ'.repeat(32768); }", True),
        ]
        self.check(cases, self.evaluate(script(cases)))

    def test_url_search_params(self):
        cases = PARAMS + PARAMS_NOT_NODE
        self.check(cases, self.evaluate(script(cases)))

    def test_url(self):
        cases = [
            ("""{
                const u = new URL(' HTTPS://a:b@EXAMPLE.test:0080/a b?q=é#☃ ');
                return [u.protocol, u.username === 'a' && u.password === 'b', u.hostname, u.port,
                        u.host, u.origin, u.pathname, u.search, u.hash];
            }""", ["https:", True, "example.test", "80", "example.test:80",
                   "https://example.test:80", "/a%20b", "?q=%C3%A9", "#%E2%98%83"]),
            ("new URL('../%2e/d//e?#', new URL('https://A:443/a/b/c?old#f')).href", "https://a/a/d//e?#"),
            ("new URL('//B:80', 'http://a/').href", "http://b/"),
            ("new URL('#x', 'data:text/plain,ok?a').href", "data:text/plain,ok?a#x"),
            ("new URL('/a', 'data:text/plain,ok')", "!TypeError"),
            ("new URL('https://é.例え。テスト/🍞\\ud800').href",
             "https://xn--9ca.xn--r8jz45g.xn--zckzah/%F0%9F%8D%9E%EF%BF%BD"),
            ("new URL('https://%65XAMPLE.test').hostname", "example.test"),
            ("new URL('http://0x7f.1').href", "http://127.0.0.1/"),
            ("new URL('http://[2001:0db8::0:1]:8080').host", "[2001:db8::1]:8080"),
            ("new URL('file://localhost/C|/a/../../b').href", "file:///C:/b"),
            ("new URL('D|/x', 'file://host/a/b').href", "file://host/D:/x"),
            ("new URL('https://xn--9ca.test').hostname", "xn--9ca.test"),
            ("['xn--', 'xn--a', 'xn--abc-'].some(x => URL.canParse('https://' + x))", False),
            ("typeof urlTools", "undefined"),
            ("new URL('blob:https://example.test/id').origin", "https://example.test"),
            ("new URL('urn:example:é').origin", "null"),
            ("new URL('http://h:65536')", "!TypeError"),
            ("new URL('https://ok', 'invalid')", "!TypeError"),
            ("new URL('/relative')", "!TypeError"),
            ("URL.canParse()", "!TypeError"),
            ("URL.parse(Symbol())", "!TypeError"),
            ("['https://', 'https://a b', 'http://[::1', 'http://a:12x', 'http://300.0.0.1', "
             "'https://%2f.test'].every(x => !URL.canParse(x) && URL.parse(x) === null)", True),
            ("""{
                const u = URL.parse('x', 'https://a:8080/');
                u.host = 'B:80';
                u.protocol = 'http';
                u.username = 'a@';
                u.password = 'b:';
                const escaped = u.username === 'a%40' && u.password === 'b%3A';
                u.username = u.password = '';
                u.hostname = 'bad host';
                u.port = '99999';
                u.pathname = 'a/../b?#';
                u.search = 'x=#';
                u.hash = 'a b';
                try { u.href = '/relative'; } catch (e) {
                    return [escaped, e instanceof TypeError, String(u), u.toJSON(), URL.canParse(u)];
                }
            }""", [True, True, "http://b/b%3F%23?x=%23#a%20b", "http://b/b%3F%23?x=%23#a%20b", True]),
        ]
        self.check(cases, self.evaluate(script(cases)))

    def test_url_live_params(self):
        cases = [
            ("""{
                const u = new URL('https://a/?z=a%20~&a=1&a=2#h');
                const p = u.searchParams, copy = new URLSearchParams(p), before = u.search;
                p.sort();
                const sorted = u.search;
                URLSearchParams.prototype.set.call(p, 'a', '+');
                p.append('z', '3');
                p.delete('z', '3');
                const after = u.href;
                const it = p.keys();
                it.next();
                u.search = '??a=b+c&new=2';
                const changed = [p.get('?a'), it.next().value];
                u.href = 'http://b/?#';
                const empty = [u.href, p.size, u.search, u.hash];
                p.delete('absent');
                return [p === u.searchParams, p instanceof URLSearchParams, copy.size, before,
                        sorted, after, changed, empty, u.href];
            }""", [True, True, 3, "?z=a%20~&a=1&a=2", "?a=1&a=2&z=a+%7E",
                   "https://a/?a=%2B&z=a+%7E#h", ["b c", "new"], ["http://b/?#", 0, "", ""], "http://b/#"]),
            ("""{
                const u = new URL('https://a/' + 'x/../'.repeat(4096));
                const p = u.searchParams;
                u.search = 'k=1&'.repeat(4096);
                p.set('k', '2');
                return [p.size, u.href];
            }""", [1, "https://a/?k=2"]),
        ]
        self.check(cases, self.evaluate(script(cases)))

    def test_storage(self):
        self.check(STORAGE, self.evaluate(script(STORAGE)))

    def test_expectations_match_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not on PATH")
        for cases in (ENCODING, PARAMS):
            run = subprocess.run([node, "-p", script(cases)], capture_output=True, text=True, timeout=60, check=True)
            self.check(cases, json.loads(run.stdout))

    def test_page_scripts_share_storage_with_the_expression_only(self):
        page = "<script>localStorage.seen = (localStorage.seen ?? '') + new URLSearchParams('q=%41').get('q');</script>"
        for _ in range(2):  # A second page starts empty.
            self.assertEqual(self.evaluate("JSON.stringify(localStorage)", page), {"seen": "A"})

    def test_globals_have_web_attributes(self):
        names = ["URLSearchParams", "TextEncoder", "TextDecoder", "Storage", "atob", "btoa", "localStorage", "sessionStorage"]
        got = self.evaluate("JSON.stringify(%s.map(n => { const d = Object.getOwnPropertyDescriptor(window, n);"
                            "return [d.enumerable, d.configurable, 'value' in d]; }))" % json.dumps(names))
        self.assertEqual(got, [[False, True, True]] * 4 + [[True, True, True]] * 2 + [[True, True, False]] * 2)


def main():
    if not os.access(cli.BINARY, os.X_OK):
        sys.exit(f"not an executable: {cli.BINARY}")
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(PlatformTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    failed = set()
    for test, _ in result.failures + result.errors:
        test = getattr(test, "test_case", test)  # A subTest failure belongs to its method.
        if isinstance(test, unittest.TestCase):
            failed.add(f"{type(test).__name__}.{test._testMethodName}")
    if message := cli.gate.remember(cli.gate.REGRESSIONS, failed):
        print(message, file=sys.stderr)
    return not result.wasSuccessful()


if __name__ == "__main__":
    sys.exit(main())
