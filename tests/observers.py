"""Run with CLI_BIN=.tools/ichor-live python3 scripts/gate.py run observers."""
import json
import unittest

import live
import session


class ObserverTests(unittest.TestCase):
    def observe(self, script, expected):
        result = live.run(f"<body><main></main><script>const log = [], box = document.querySelector('main');{script}</script>",
                          "--eval", "log")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(json.loads(result.stdout), expected)

    def test_mutation_batches(self):
        self.observe("""
          const mo = new MutationObserver(function(records, observer) {
            log.push([this === mo && observer === mo, records.length, records.every((r, i) =>
              r instanceof MutationRecord && r.type === 'childList' && r.target === box &&
              r.addedNodes.item(0) === nodes[i] && r.previousSibling === (nodes[i-1] ?? null) &&
              !r.nextSibling && !r.removedNodes.length)]);
            mo.disconnect();
            box.append('done');
          });
          mo.observe(box, {childList:true});
          const nodes = Array.from({length:512}, () => document.createElement('i'));
          for (const n of nodes) box.appendChild(n);
          log.push('sync');
          queueMicrotask(() => log.push('after'));
        """, ["sync", [True, 512, True], "after"])

    def test_mutation_records(self):
        self.observe("""
          box.innerHTML = '<b></b><i></i><u></u>';
          const [a,b,c] = box.children, f = document.createDocumentFragment();
          f.append('x','y');
          const mo = new MutationObserver(() => log.push('unexpected'));
          mo.observe(box, {childList:true});
          mo.observe(f, {childList:true});
          box.replaceChild(f,b);
          c.before(a);
          c.remove();
          box.textContent = 'end';
          for (const r of mo.takeRecords()) {
            const name = n => n?.localName ?? n?.data ?? null;
            log.push([r.target === f, r.addedNodes.map(name), r.removedNodes.map(name),
                      name(r.previousSibling), name(r.nextSibling)]);
          }
          box.append('ignored');
          mo.disconnect();
        """, [[True, [], ["x", "y"], None, None], [False, ["x", "y"], ["i"], "b", "u"],
              [False, [], ["b"], None, "x"], [False, ["b"], [], "y", "u"],
              [False, [], ["u"], "b", None], [False, ["end"], ["x", "y", "b"], None, None]])

    def test_mutation_subtree(self):
        self.observe("""
          box.innerHTML = '<b>old</b>';
          const el = box.firstChild, text = el.firstChild;
          const mo = new MutationObserver(rs => {
            log.push(rs.map(r => [r.type, r.attributeName, r.oldValue]));
            el.id = 'detached';
          });
          for (const options of [{}, {attributes:false, attributeFilter:[]}, {characterData:false, characterDataOldValue:true}]) {
            try { mo.observe(box,options); } catch (e) { log.push(e.name); }
          }
          mo.observe(box, {subtree:true, attributeFilter:['id'], attributeOldValue:true, characterDataOldValue:true});
          el.className = 'ignored';
          el.id = 'a';
          el.id = 'b';
          el.remove();
          text.data = 'new';
        """, ["TypeError"] * 3 + [[["attributes", "id", None], ["attributes", "id", "a"], ["characterData", None, "old"]]])

    def test_intersection_replacements(self):
        self.observe("""
          let current = document.createElement('div');
          current.style.height = '10px';
          box.append(current);
          const io = new IntersectionObserver(function(es, observer) {
            const [e] = es;
            log.push([es.length, observer === io && this === io, e instanceof IntersectionObserverEntry,
                      e.target === current, e.isIntersecting, e.intersectionRatio]);
            if (log.length === 5) { io.disconnect(); current.remove(); return; }
            const next = current.cloneNode();
            io.unobserve(current);
            box.replaceChild(next, current);
            io.observe(current = next);
          });
          io.observe(current);
          io.observe(current);
          queueMicrotask(() => log.push('microtask'));
        """, ["microtask"] + [[1, True, True, True, True, 1]] * 4)

    def test_rejections_and_whole_replacements(self):
        self.observe("""
          for (const run of [() => new MutationObserver(), () => new IntersectionObserver(1),
              () => new IntersectionObserver(() => {}, {rootMargin:'1em'}),
              () => new IntersectionObserver(() => {}, {threshold:2}),
              () => new IntersectionObserver(() => {}).observe(document.createTextNode('x')),
              () => new MutationObserver(() => {}).observe(box, {attributeOldValue:true, attributes:false})]) {
            try { run(); log.push('accepted'); } catch (e) { log.push(e.name); }
          }
          box.innerHTML = '<b></b>';
          const mo = new MutationObserver(() => {});
          mo.observe(box, {childList:true});
          mo.observe(box, {childList:true});
          box.innerHTML = '<i></i><u></u>';
          box.replaceChildren();
          box.replaceChildren();
          log.push(mo.takeRecords().map(r => [r.addedNodes.length, r.removedNodes.length]));
          const svg = new MutationObserver(() => {});
          svg.observe(box, {attributes:true});
          box.setAttributeNS('http://www.w3.org/1999/xlink', 'xlink:href', 'a');
          box.removeAttributeNS('http://www.w3.org/1999/xlink', 'href');
          box.removeAttribute('absent');
          log.push(svg.takeRecords().map(r => [r.attributeName, r.attributeNamespace.slice(-5)]));
        """, ["TypeError", "TypeError", "SyntaxError", "RangeError", "TypeError", "TypeError",
              [[2, 1], [0, 2]], [["href", "xlink"]] * 2])

    def test_intersection_root(self):
        self.observe("""
          box.style.cssText = 'height:40px;width:100px';
          box.innerHTML = '<div style="height:80px"></div><div hidden></div>';
          const [a,b] = box.children;
          const io = new IntersectionObserver(es => {
            log.push(es.map(e => [e.target === a, e.isIntersecting, e.intersectionRatio, e.intersectionRect.height]));
            if (log.length === 2) a.style.height = '40px';
            else if (log.length === 3) a.style.height = '30px';
          }, {root:box, rootMargin:'0px 0px 8px', threshold:[.8,.1]});
          log.push([io.rootMargin, io.thresholds]);
          io.observe(a);
          io.observe(b);
          const stopped = new IntersectionObserver(() => log.push('unexpected'));
          stopped.observe(a);
          stopped.disconnect();
        """, [["0px 0px 8px 0px", [0.1, 0.8]], [[True, True, 0.6, 48], [False, False, 0, 0]], [[True, True, 1, 40]]])


class ObserverSessionTests(session.SessionCase):
    def test_intersection_scroll(self):
        browser = session.server.Running("serve", "--allow-private-network", "--trusted-origin", self.site.base)
        self.addCleanup(browser.stop)
        tab = self.open(browser, self.site.base + "/count")
        tab.value("""
          document.body.innerHTML = '<div style="height:2000px"></div><div style="height:20px"></div>';
          window.seen = [];
          const io = new IntersectionObserver(es => seen.push(es.map(e => e.isIntersecting)));
          io.observe(document.body.lastChild);
          0
        """)
        self.eventually(tab, "seen", [[False]])
        tab.value("scrollTo(0, 2000)")
        self.eventually(tab, "seen", [[False], [True]])
        tab.value("io.disconnect(); scrollTo(0, 0)")
        self.assertEqual(tab.value("seen"), [[False], [True]])
