"""Offline live Web API regressions. The base URL selects a context, never a request."""
import hashlib
import json
import unittest

import cli
import session


class ModernTests(unittest.TestCase):
    def evaluate(self, body, base="http://127.0.0.1/"):
        run = cli.execute(cli.BINARY, "fetch", "--trusted-scripts", "--base-url", base,
                          "--eval", "(async () => {" + body + "})()", "-", stdin=b"<p>test</p>")
        self.assertEqual((run.returncode, run.stderr.decode()), (0, ""))
        return json.loads(run.stdout)

    def test_clone_graph(self):
        self.assertEqual(self.evaluate("""
          const item = {list: [1, 2]}, bytes = new Uint8Array([5, 6, 7]);
          const src = {item, map: new Map([[item, new Set([item])]]), bytes,
                       view: new DataView(bytes.buffer, 1), date: new Date(23), big: 12n};
          src.self = src;
          src.items = Array(10000).fill(item);
          const c = structuredClone(src);
          c.item.list.push(3);
          c.bytes[1]++;
          return [c.self === c && c.items.every(x => x === c.item), c.map.get(c.item).has(c.item), item.list.length, c.item.list.length,
                  c.view.getUint8(0), bytes[1], +c.date, c.big === 12n];
        """), [True, True, 2, 3, 7, 6, 23, True])

    def test_clone_transfer_and_errors(self):
        self.assertEqual(self.evaluate("""
          const bytes = new Uint8Array([11, 22]), b = bytes.buffer;
          const error = f => { try { f(); } catch (e) { return e.name; } };
          const errors = [error(() => structuredClone()), error(() => structuredClone({node: document.body})),
            error(() => structuredClone({f() {}}, {transfer: [b]})),
            error(() => structuredClone(b, {transfer: [b, b]})),
            error(() => structuredClone({get x() { throw RangeError(); }}))];
          const c = structuredClone({b, bytes}, {transfer: [b]});
          return [...errors, bytes.byteLength, c.bytes[1], c.bytes.buffer === c.b, error(() => structuredClone(b))];
        """), ["TypeError", "DataCloneError", "DataCloneError", "DataCloneError", "RangeError", 0, 22, True, "DataCloneError"])

    def test_abort_signal(self):
        self.assertEqual(self.evaluate("""
          const a = new AbortController(), s = a.signal, reason = {}, log = [];
          const target = new EventTarget();
          target.addEventListener('tick', () => log.push('tick'), {signal: s});
          target.dispatchEvent(new Event('tick'));
          s.addEventListener('abort', e => log.push('listener', e.target === s, s.reason === reason));
          s.onabort = () => log.push('handler', s.aborted);
          const combined = AbortSignal.any([s, new AbortController().signal]);
          log.push(s.aborted, s.reason === undefined);
          a.abort(reason);
          a.abort();
          target.dispatchEvent(new Event('tick'));
          try { combined.throwIfAborted(); } catch (e) { log.push(e === reason); }
          try { new AbortSignal(); } catch (e) { log.push(e.name); }
          const timeout = AbortSignal.timeout(0);
          await new Promise(resolve => timeout.onabort = resolve);
          return [...log, AbortSignal.abort().reason.name, AbortSignal.abort(null).reason, timeout.reason.name];
        """), ["tick", False, True, "listener", True, True, "handler", True, True, "TypeError", "AbortError", None, "TimeoutError"])

    def test_uuid(self):
        self.assertEqual(self.evaluate("""
          const ids = Array.from({length: 1024}, () => crypto.randomUUID());
          return [new Set(ids).size, ids.every(id => /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/.test(id))];
        """), [1024, True])

    def test_digest(self):
        self.assertEqual(self.evaluate("""
          const data = new Uint8Array([0, 97, 98, 99, 255]);
          const hex = b => Array.from(new Uint8Array(b), n => n.toString(16).padStart(2, '0')).join('');
          const hashes = ['SHA-1', 'sha-256', 'SHA-384', 'SHA-512'].map(name =>
            crypto.subtle.digest({name}, new DataView(data.buffer, 1, 3)));
          data.fill(0);
          hashes.push(crypto.subtle.digest('SHA-256', new ArrayBuffer(0)),
                      crypto.subtle.digest('SHA-256', new Uint8Array(1000000).fill(97)));
          return (await Promise.all(hashes)).map(hex);
        """), [hashlib.new(name, b'abc').hexdigest() for name in ('sha1', 'sha256', 'sha384', 'sha512')] +
             [hashlib.sha256(b'').hexdigest(), hashlib.sha256(b'a' * 1000000).hexdigest()])

    def test_digest_rejections(self):
        self.assertEqual(self.evaluate("""
          const bytes = new Uint8Array(3);
          const errors = [crypto.subtle.digest('SHA256', bytes), crypto.subtle.digest({}, bytes),
                          crypto.subtle.digest('SHA-256', 'abc')];
          return (await Promise.allSettled(errors)).map(r => r.reason.name);
        """), ["NotSupportedError", "TypeError", "TypeError"])

    def test_crypto_requires_secure_context(self):
        self.assertEqual(self.evaluate("return [typeof crypto.randomUUID, typeof crypto.subtle];",
                                       "http://insecure.invalid/"), ["undefined", "undefined"])


class ModernSessionTests(session.SessionCase):
    def test_fetch_signal(self):
        browser = session.server.Running("serve", "--allow-private-network", "--trusted-origin", self.site.base)
        self.addCleanup(browser.stop)
        tab = self.open(browser, self.site.base + "/count")
        result = tab.wait("""(async () => {
          const c = new AbortController(), reason = {};
          const pending = fetch('/app/data.json', {signal: c.signal}).catch(e => e === reason);
          c.abort(reason);
          const refused = fetch('/cancelled', {signal: c.signal}).catch(e => e === reason);
          return [await pending, await refused, (await fetch('/mark')).ok];
        })()""")
        self.assertEqual(result.get("result", {}).get("value"), [True, True, True], result)
        self.assertNotIn(("GET", "/cancelled"), self.site.seen)


if __name__ == "__main__":
    unittest.main()
