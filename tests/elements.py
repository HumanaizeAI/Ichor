"""Run with CLI_BIN=.tools/ichor-live python3 scripts/gate.py run elements."""
import json
import unittest

import live


class CustomElementTests(unittest.TestCase):
    def check(self, script, expected, markup="<main></main>"):
        result = live.run(markup + "<script>" + script + "</script>", "--eval", "answer")
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""))
        self.assertEqual(json.loads(result.stdout), expected)

    def test_upgrade_in_place(self):
        self.check("""
            const item = document.querySelector('count-item'), log = [];
            class Item extends HTMLElement {
                #label = this.getAttribute('label');
                constructor() { super(); log.push(this === item); }
                static observedAttributes = ['label'];
                attributeChangedCallback(...args) { log.push(args); }
                connectedCallback() { this.textContent = this.#label; log.push(this.textContent); }
            }
            customElements.define('count-item', Item);
            item.setAttribute('other', 'ignored');
            item.setAttribute('LABEL', 'two');
            item.removeAttribute('label');
            item.removeAttribute('label');
            window.answer = [item instanceof Item, item === document.querySelector('count-item'), log];
        """, [True, True, [True, ["label", None, "one", None], "one",
                           ["label", "one", "two", None], ["label", "two", None, None]]],
                   '<count-item label="one"></count-item>')

    def test_template_and_shadow_lifecycle(self):
        self.check("""
            const log = [], template = document.querySelector('template');
            customElements.define('card-title', class extends HTMLElement {
                constructor() { super(); log.push('made'); }
                connectedCallback() { log.push('in'); }
                disconnectedCallback() { log.push('out'); }
            });
            customElements.define('note-card', class extends HTMLElement {
                constructor() {
                    super();
                    const root = this.attachShadow({mode:'open'});
                    root.append(template.content.cloneNode(true));
                    root.querySelector('card-title').textContent = this.title;
                }
            });
            const card = document.querySelector('note-card');
            card.remove();
            document.body.append(card);
            const root = card.shadowRoot;
            window.answer = [root.querySelector('card-title').textContent, document.querySelector('card-title'), log];
        """, ["notes", None, ["made", "in", "out", "in"]],
                   '<template><card-title></card-title></template><note-card title="notes"></note-card>')

    def test_creation_and_moves(self):
        self.check("""
            const log = [], main = document.querySelector('main'), early = document.createElement('x-mark');
            class Mark extends HTMLElement {
                constructor() { super(); log.push(this.localName); }
                connectedCallback() { log.push('+' + this.id); }
                disconnectedCallback() { log.push('-' + this.id); }
            }
            customElements.define('x-mark', Mark);
            const before = early instanceof Mark;
            customElements.upgrade(early);
            customElements.upgrade(early);
            const a = document.createElement('x-mark'), b = new Mark();
            a.id = 'a'; b.id = 'b'; early.id = 'c';
            main.append(a, b);
            document.body.append(a);
            main.replaceChildren(early);
            main.textContent = '';
            a.remove();
            window.answer = [before, early instanceof Mark, a instanceof Mark, log];
        """, [False, True, True, ["x-mark"] * 3 + ["+a", "+b", "-a", "+a", "-b", "+c", "-c", "-a"]])

    def test_definition_and_promises(self):
        self.check("""
            const r = customElements, answer = window.answer = [];
            const wait = r.whenDefined('x-flag');
            class Flag extends HTMLElement {}
            answer.push(wait === r.whenDefined('x-flag'), r.get('x-flag') === undefined);
            r.define('x-flag', Flag);
            answer.push(r.get('x-flag') === Flag, r.getName(Flag), new Flag().localName);
            for (const [name, ctor] of [['bad', class {}], ['font-face', class {}], ['X-a', class {}],
                    ['x-flag', class {}], ['x-other', Flag], ['x-fn', () => {}],
                    ['x-bad', class { get connectedCallback() { return 1; } }]]) {
                try { r.define(name, ctor); } catch (e) { answer.push(e.name); }
            }
            wait.then(type => answer.push(type === Flag));
            r.whenDefined('bad').catch(e => answer.push(e.name));
        """, [True, True, True, "x-flag", "x-flag"] + ["SyntaxError"] * 3 +
                   ["NotSupportedError"] * 2 + ["TypeError", "TypeError", True, "SyntaxError"])

    def test_subtree_and_failed_upgrade(self):
        self.check("""
            const main = document.querySelector('main');
            const root = main.attachShadow({mode:'closed'});
            root.innerHTML = '<x-part></x-part>'.repeat(256);
            let made = 0, connected = 0, disconnected = 0, errors = 0;
            window.onerror = () => { errors++; return true; };
            customElements.define('x-part', class extends HTMLElement {
                constructor() { super(); if (++made === 1) throw Error('failed'); }
                connectedCallback() { connected++; }
                disconnectedCallback() { disconnected++; }
            });
            main.remove();
            document.body.append(main);
            root.innerHTML = '<x-part></x-part>';
            window.answer = [made, connected, disconnected, errors, main.shadowRoot];
        """, [257, 511, 510, 1, None])

    def test_detached_and_namespaced_elements(self):
        self.check("""
            const host = document.createElement('section');
            const root = host.attachShadow({mode:'open'});
            root.innerHTML = '<x-leaf></x-leaf>';
            const leaf = root.firstChild;
            let made = 0;
            class Leaf extends HTMLElement { constructor() { super(); ++made; } }
            const defined = () => leaf.matches(':defined');
            const stages = [defined()];
            customElements.define('x-leaf', Leaf);
            stages.push(made, defined());
            customElements.upgrade(host);
            stages.push(made, defined());
            const html = document.createElementNS(document.body.namespaceURI, 'x-leaf');
            const svg = document.createElementNS('http://www.w3.org/2000/svg', 'x-leaf');
            document.body.append(host, html, svg);
            window.answer = [...stages, html instanceof Leaf, svg instanceof Leaf, made];
        """, [False, 0, False, 1, True, True, False, 2])

    def test_inert_template_and_import(self):
        self.check("""
            const log = [], template = document.createElement('template');
            customElements.define('x-chip', class extends HTMLElement {
                constructor() { super(); log.push('new'); }
                connectedCallback() { log.push('added'); }
                disconnectedCallback() { log.push('removed'); }
            });
            template.innerHTML = '<x-chip></x-chip>';
            document.body.append(template);
            log.push('import');
            const fragment = document.importNode(template.content, true);
            log.push('insert');
            document.body.append(fragment);
            template.remove();
            document.querySelector('x-chip').outerHTML = '<x-chip></x-chip>';
            window.answer = log;
        """, ['import', 'new', 'insert', 'added', 'removed', 'new', 'added'])
