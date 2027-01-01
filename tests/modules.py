"""ES modules in trusted CDP sessions. Run with scripts/gate.py run modules."""
from unittest.mock import patch

from session import FILES, PAGES, SECRET, SessionCase, server


class ModuleTests(SessionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        pages = {
            "/app/modules": """
                <script>globalThis.order = []; document.addEventListener('DOMContentLoaded', () => order.push('ready'))</script>
                <script type=module>
                  import { next } from './lib/counter.js';
                  order.push(document.readyState, document.currentScript, next());
                  window.done = import('./lazy.js').then(chunk => chunk.run());
                </script>
                <script type=module src='./lib/main.js'></script>
                <script>order.push('classic')</script>""",
            "/app/await": """
                <script>window.order = []; window.resume = new Promise(r => { window.release = r });
                document.addEventListener('DOMContentLoaded', () => order.push('ready'))</script>
                <script type=module>order.push('before'); await resume; order.push('after')</script>
                <script type=module>order.push('next'); release()</script>
                <script>order.push('classic')</script>""",
            "/app/empty": "<body></body>",
            "/app/blocked": """<p id=mark>static</p>
                <script type=module src='FOREIGN/evil.js'></script>
                <script type=module>import 'FOREIGN/evil.js'; window.bad = true</script>
                <script type=module src='/lib/untrusted.js'></script>""",
        }
        sources = {
            "/app/lib/counter.js": "let n = 0; export const next = () => ++n;",
            "/app/lib/main.js": "import { next } from './counter.js'; order.push(next());",
            "/app/lazy.js": "import { next } from './lib/counter.js'; export const run = () => [next(), import.meta.url];",
            "/app/a.js": "import { b } from './b.js'; export const a = 41; export const value = b;",
            "/app/b.js": "import { a } from './a.js'; export function b() { return a + 1; }",
            "/app/slow.js": f"await new Promise(r => setTimeout(r, 10)); export const value = '{SECRET}';",
            "/app/broken.js": "export const = ;",
            "/app/fails.js": "window.attempts++; throw Error('failed')",
            "/lib/untrusted.js": "document.getElementById('mark').textContent = 'ran'",
            "/app/many.js": "".join(f"import './part.js?{i}';" for i in range(32)) + "export const total = count;",
            "/app/wide.js": "".join(f"import './part.js?{i}';" for i in range(257)) + "window.bad = true;",
            **{f"/app/part.js?{i}": "window.count++;" for i in range(32)},
        }
        files = {path: ("text/javascript", code) for path, code in sources.items()}
        files["/app/plain.js"] = ("text/plain", "window.bad = true;")
        for mapping, updates in ((PAGES, pages), (FILES, files)):
            change = patch.dict(mapping, updates)
            change.start()
            cls.addClassCleanup(change.stop)
        cls.browser = server.Running("serve", "--allow-private-network", "--trusted-origin", cls.site.base)
        cls.addClassCleanup(cls.browser.stop)

    def test_deferred_graph_and_context_cache(self):
        tab = self.open(self.browser, self.site.base + "/app/modules")
        for visit in range(2):
            if visit:
                tab.goto(self.site.base + "/app/modules")
            self.assertEqual(tab.value("order"), ["classic", "interactive", None, 1, 2, "ready"])
            self.assertEqual(tab.wait("done")["result"].get("value"), [3, self.site.base + "/app/lazy.js"])
            self.assertEqual(self.site.seen.count(("GET", "/app/lib/counter.js")), visit + 1)

    def test_await_does_not_block_the_next_module(self):
        tab = self.open(self.browser, self.site.base + "/app/await")
        self.assertEqual(tab.value("order"), ["classic", "before", "next", "after", "ready"])

    def test_cycles_and_concurrent_await(self):
        tab = self.open(self.browser, self.site.base + "/app/empty")
        done = tab.wait("""Promise.all([import('./a.js'), import('./slow.js'), import('./lib/../slow.js')])
            .then(([cycle, left, right]) => [cycle.value(), left === right, right.value])""")
        self.assertEqual(done["result"].get("value"), [42, True, SECRET])
        self.assertEqual(self.site.seen.count(("GET", "/app/slow.js")), 1)

    def test_rejections_and_origin_boundary(self):
        self.other.seen.clear()
        tab = self.open(self.browser, self.site.base + "/app/blocked")
        self.assertEqual(self.other.seen, [])
        self.assertEqual(tab.value("typeof bad"), "undefined")
        rejected = tab.wait("""window.attempts = 0;
            Promise.all(['FOREIGN/evil.js', '/to-foreign.js', 'data:text/javascript,1', 'bare',
                         './missing.js', './plain.js', './broken.js', './fails.js', './fails.js']
              .map(path => import(path).then(() => false, () => true))).then(all => all.every(Boolean))"""
                            .replace("FOREIGN", self.other.base))
        self.assertTrue(rejected["result"].get("value"))
        self.assertEqual(tab.value("[attempts, typeof bad]"), [1, "undefined"])
        self.assertEqual(self.other.seen, [])
        tab.goto(self.other.base + "/app/blocked")
        self.refuses_scripts(tab)
        self.assertEqual(self.other.seen, [("GET", "/app/blocked")])

    def test_inserted_module_and_shared_dependencies(self):
        tab = self.open(self.browser, self.site.base + "/app/empty")
        result = tab.wait("""new Promise(resolve => {
            window.count = 0;
            const script = document.createElement('script');
            script.type = 'module';
            script.src = './many.js';
            script.onload = async () => resolve([(await import('./many.js')).total, count]);
            script.onerror = () => resolve('error');
            document.body.append(script);
        })""")
        self.assertEqual(result["result"].get("value"), [32, 32])

    def test_graph_budget(self):
        tab = self.open(self.browser, self.site.base + "/app/empty")
        self.site.seen.clear()
        result = tab.wait("""window.count = 0;
            import('./wide.js').then(() => 'accepted', error => error.name)""")
        self.assertEqual(result["result"].get("value"), "RangeError")
        self.assertEqual(tab.value("[count, typeof bad]"), [0, "undefined"])
        self.assertEqual(len(self.site.seen), 1)
