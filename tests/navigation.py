"""Same-document history in the live build. Run with scripts/gate.py run --live navigation."""
import json
import unittest

import live
import session


class NavigationTests(unittest.TestCase):
    def evaluate(self, script, page="<p>start</p>"):
        result = live.run(page, "--base-url", "https://example.org/dir/start?old#top",
                          "--eval", f"(async () => {{ {script} }})()")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        return json.loads(result.stdout)

    def test_router(self):
        self.assertEqual(self.evaluate("""
            const saved = location, view = document.querySelector('p');
            let events = 0;
            window.onpopstate = () => events++;
            history.pushState({id: 7}, '', '../items/7?x=1#info');
            view.textContent = saved.pathname + ':' + history.state.id;
            history.replaceState({id: 8}, '', '?x=2#more');
            await new Promise(done => setTimeout(done, 0));
            return [view.textContent, saved === document.location, document.URL === String(saved),
                    document.documentURI === saved.href, saved.search, saved.hash, history.state.id,
                    history.length, events, document.querySelector('a').href === saved.origin + '/items/next'];
        """, '<p></p><a href="next">next</a>'), ["/items/7:7", True, True, True, "?x=2", "#more", 8, 2, 0, True])

    def test_traversal(self):
        self.assertEqual(self.evaluate("""
            const seen = [], data = {nested: [42]};
            data.self = data;
            history.replaceState(data, '', '?page=1');
            data.nested[0] = -1;
            history.pushState('two', '', '?page=2');
            window.addEventListener('popstate', e => {
              seen.push([location.search, e.state === history.state, e instanceof PopStateEvent,
                         e.state.self === e.state ? e.state.nested[0] : e.state]);
            });
            const step = async f => { f(); await new Promise(done => setTimeout(done, 0)); };
            history.back();
            const immediate = location.search;
            await new Promise(done => setTimeout(done, 0));
            history.state.nested[0] = 0;
            await step(() => history.forward());
            await step(() => history.go(-1));
            history.pushState('branch', '', '#branch');
            await step(() => history.forward());
            return [immediate, seen, history.length, location.search, location.hash, history.state];
        """), ["?page=2", [["?page=1", True, True, 42], ["?page=2", True, True, "two"],
                           ["?page=1", True, True, 42]], 2, "?page=1", "#branch", "branch"])

    def test_reject_unsafe_changes(self):
        self.assertEqual(self.evaluate(r"""
            const start = location.href;
            const errors = ['http://example.org/', '//elsewhere.test/', 'https://example.org:444/',
                            'https://user@example.org/', 'javascript:void(0)', '/\\elsewhere.test/',
                            'data:text/plain,hi', 'https://example.org.evil.test/'].map(url => {
              try { history.pushState(1, '', url); } catch (e) { return e.name; }
            });
            document.querySelector('base').setAttribute('href', 'https://elsewhere.test/');
            try { history.replaceState(1, '', 'relative'); } catch (e) { errors.push(e.name); }
            try { history.replaceState({bad: () => {}}, ''); } catch (e) { errors.push(e.name); }
            return [errors, history.length, history.state, location.href === start,
                    Reflect.set(location, 'href', '//elsewhere.test/')];
        """, '<base href="/">'), [["SecurityError"] * 9 + ["DataCloneError"], 1, None, True, False])

    def test_same_origin_base_and_fragment(self):
        self.assertEqual(self.evaluate("""
            history.pushState(false, '', 'https://example.org/review');
            const path = location.pathname;
            history.replaceState(null, '', 'edit?mode=short');
            const edited = location.pathname;
            document.querySelector('base').remove();
            history.pushState(7, '', '#note');
            return [path, edited, location.pathname, location.search, location.hash, history.length];
        """, '<base href="/tasks/">'), ["/review", "/tasks/edit", "/tasks/edit", "?mode=short", "#note", 3])

    def test_many_entries(self):
        self.assertEqual(self.evaluate("""
            for (let i = 1; i <= 512; ++i) history.pushState(i, '', '?n=' + i);
            const seen = [];
            window.onpopstate = e => seen.push([e.state, location.search]);
            history.go(-513);
            history.go(-512);
            history.go(500);
            await new Promise(done => setTimeout(done, 0));
            history.replaceState('updated', '');
            return [history.length, seen, location.search, history.state];
        """), [513, [[None, "?old"], [500, "?n=500"]], "?n=500", "updated"])


class NavigationSessionTests(session.SessionCase):
    def test_route_keeps_request_origin(self):
        browser = session.server.Running("serve", "--allow-private-network", "--trusted-origin", self.site.base)
        self.addCleanup(browser.stop)
        tab = self.open(browser, self.site.base + "/links")
        self.site.seen.clear()
        self.assertEqual(tab.value("""
            history.pushState('local', '', '/app/view');
            const foreign = document.querySelector('#out').href;
            try { history.replaceState('foreign', '', foreign); } catch (e) { window.errorName = e.name; }
            [window.errorName, history.state, location.pathname]
        """), ["SecurityError", "local", "/app/view"])
        self.assertFalse(self.site.seen)
        tab.value("""
            Promise.all([fetch('data.json').then(r => r.json()).then(data => data.word),
                         fetch(foreign).then(() => true, () => false)]).then(x => window.result = x);
            0
        """)
        self.eventually(tab, "window.result", ["é✓", False])
        self.assertEqual(self.site.seen, [("GET", "/app/data.json")])
        self.assertFalse(self.other.seen)
