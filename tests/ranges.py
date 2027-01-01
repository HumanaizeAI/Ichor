"""Live DOM range and selection regressions. Scripts create the comments, because the parser hides a
page's own comments from them. Run via scripts/gate.py run --live ranges."""
import json
import sys
import unittest

import live


class RangeTests(unittest.TestCase):
    def check(self, markup, script, expected):
        code = """const host = document.querySelector('main');
            function error(f) { try { f(); } catch (e) { return e.name; } }
        """ + script
        result = live.run("<main>" + markup + "</main>", "--eval", code)
        self.assertEqual((result.returncode, result.stderr.decode()), (0, ""))
        self.assertEqual(json.loads(result.stdout), expected)

    def test_mixed_boundaries(self):
        self.check("a😀b<b>cd<i>ef</i></b>gh", """
            host.insertBefore(document.createComment('x'), host.querySelector('b'));
            const r = document.createRange();
            const initial = [r instanceof Range, r.startContainer === document, r.collapsed];
            r.selectNodeContents(host);
            const all = [r.startOffset, r.endOffset, String(r)];
            r.setStart(host.firstChild, 3);
            r.setEnd(host.lastChild, 1);
            const copy = r.cloneRange();
            r.selectNode(host.querySelector('b'));
            const mid = [r.startOffset, r.endOffset, String(r)];
            r.setEndBefore(host.firstChild);
            [initial, all, mid, String(copy), copy.commonAncestorContainer === host, r.collapsed, r.startOffset]
        """, [[True, True, True], [0, 4, "a😀bcdefgh"], [2, 3, "cdef"], "bcdefg", True, True, 0])

    def test_live_edits(self):
        self.check("<em>left</em>ab<b>cd</b>ef", """
            const r = new Range(), text = host.childNodes[1], bold = host.querySelector('b');
            r.setStart(text, 1);
            r.setEnd(bold.firstChild, 1);
            const around = new Range();
            around.selectNode(bold);
            host.prepend('x', 'y');
            host.append('z');
            const added = [String(r), String(around), around.startOffset, around.endOffset];
            text.insertData(0, '12');
            const changed = [r.startOffset, String(r)];
            bold.remove();
            const removed = [r.endContainer === host, r.endOffset, String(r), around.collapsed];
            text.data = 'new';
            const replaced = [r.startOffset, String(r)];
            host.innerHTML = '<span>fresh</span>';
            [added, changed, removed, replaced, r.startContainer === host, r.startOffset, r.collapsed]
        """, [["bc", "cd", 4, 5], [3, "bc"], [True, 4, "b", True], [0, "new"], True, 0, True])

    def test_invalid_boundaries(self):
        self.check("ok", """
            const r = new Range(), s = getSelection(), t = host.firstChild;
            r.selectNodeContents(t);
            [error(() => r.setStart(t, 3)), error(() => r.setEnd(host, -1)),
             error(() => r.selectNode(document)), error(() => r.setEnd({}, 1)),
             error(() => s.getRangeAt(0)), error(() => s.collapse(t, 4)),
             error(() => s.collapseToStart()), String(r), s.rangeCount]
        """, ["IndexSizeError", "IndexSizeError", "InvalidNodeTypeError", "TypeError",
              "IndexSizeError", "IndexSizeError", "InvalidStateError", "ok", 0])

    def test_boundary_order_and_fragments(self):
        self.check("<span>one</span>two", """
            const r = document.createRange(), span = host.firstChild, t = span.firstChild;
            r.selectNode(span);
            const points = [r.comparePoint(host, 1), r.comparePoint(host, 2),
                            r.isPointInRange(t, 0), r.intersectsNode(host.lastChild)];
            const fragment = document.createDocumentFragment();
            fragment.append('first', 'second');
            r.setStart(fragment, 1);
            const reset = [r.collapsed, r.commonAncestorContainer === fragment, r.isPointInRange(t, 2)];
            r.setEndAfter(fragment.lastChild);
            const contents = String(r);
            host.prepend(fragment);
            [points, reset, contents, r.startContainer === fragment, r.startOffset, r.collapsed]
        """, [[0, 1, True, False], [True, True, False], "second", True, 0, True])

    def test_edit_text_and_delete_across_elements(self):
        self.check("abc<i>middle</i><b>def</b>", """
            const r = new Range(), t = host.firstChild;
            r.setStart(t, 1);
            r.setEnd(t, 3);
            const split = t.splitText(2);
            const before = [String(r), r.endContainer === split, r.endOffset];
            host.normalize();
            const after = [String(r), r.endContainer === t, r.endOffset];
            r.setEnd(host.lastChild.firstChild, 2);
            r.deleteContents();
            [before, after, host.innerHTML, r.collapsed, r.startContainer === host, r.startOffset]
        """, [["bc", True, 1], ["bc", True, 3], "a<b>f</b>", True, True, 1])

    def test_selection_text(self):
        self.check("<p>first</p><p>next <b>part</b></p><div>last<br>end</div>", """
            const s = window.getSelection();
            s.selectAllChildren(host);
            const r = s.getRangeAt(0);
            const all = [s === document.getSelection(), s instanceof Selection, s.rangeCount, String(s), String(r)];
            r.setEndAfter(host.firstChild);
            const first = [s.focusOffset, String(s)];
            s.removeAllRanges();
            [all, first, s.type, s.anchorNode, s.rangeCount, s.isCollapsed, String(s)]
        """, [[True, True, 1, "first\n\nnext part\n\nlast\nend", "firstnext partlastend"],
              [1, "first\n\n"], "None", None, 0, True, ""])

    def test_selection_direction(self):
        self.check("left<span> and </span>right", """
            const s = getSelection(), left = host.firstChild, right = host.lastChild;
            s.collapse(right, 2);
            s.extend(left, 2);
            const r = s.getRangeAt(0);
            const reverse = [s.anchorNode === right, s.focusNode === left, r.startContainer === left, String(s)];
            s.collapseToEnd();
            const caret = [s.type, s.anchorNode === right, s.anchorOffset];
            s.empty();
            s.addRange(r);
            s.addRange(r.cloneRange());
            const restored = [s.rangeCount, s.getRangeAt(0) === r, String(s)];
            s.removeRange(r);
            [reverse, caret, restored, s.rangeCount]
        """, [[True, True, True, "ft and ri"], ["Caret", True, 2], [1, True, "ft and ri"], 0])

    def test_contents_operations(self):
        self.check("<p>one<b>two</b></p><p><i>three</i>four</p>", """
            const r = new Range(), a = host.firstChild, b = host.lastChild;
            r.setStart(a.firstChild, 1);
            r.setEnd(b.firstChild.firstChild, 2);
            const html = f => { const d = document.createElement('div'); d.append(f); return d.innerHTML; };
            const copy = html(r.cloneContents()), unchanged = host.innerHTML.length;
            const taken = html(r.extractContents());
            const left = [host.innerHTML, r.collapsed, r.startContainer === host, r.startOffset];
            r.insertNode(document.createElement('hr'));
            const inserted = [host.innerHTML, r.startOffset, r.endOffset];
            r.selectNodeContents(b.firstChild);
            r.surroundContents(document.createElement('u'));
            [copy, unchanged, taken, left, inserted, b.innerHTML,
             r.compareBoundaryPoints(Range.START_TO_END, r), r.compareBoundaryPoints(Range.END_TO_START, r)]
        """, ["<p>ne<b>two</b></p><p><i>th</i></p>", 43, "<p>ne<b>two</b></p><p><i>th</i></p>",
              ["<p>o</p><p><i>ree</i>four</p>", True, True, 1],
              ["<p>o</p><hr><p><i>ree</i>four</p>", 1, 2],
              "<i><u>ree</u></i>four", 1, -1])

    def test_selection_rendering(self):
        cases = ["a <div> b </div> c", "<ul><li>a</li><li>b</li></ul>x",
                 "<table><tr><td>a</td><td>b</td></tr><tr><td>c</td></tr></table>",
                 "  hello\n   <span> world </span>  ", "<pre>a\n  b</pre>x",
                 'a<script>x</script><div style="display:none">z</div><span hidden>h</span>b',
                 "a<br><br>b<br>", "a <br> b", "x<p></p>y", "<p><br></p>z", "<p>a</p><div>b</div><p>c</p>",
                 "<span>a </span> <span> b</span>", '<span style="visibility:hidden">v</span>w', "&nbsp;a&nbsp; b",
                 "<textarea>ta</textarea><select><option>o</option></select>z"]
        self.check("", """
            const s = getSelection();
            %s.map(markup => { host.innerHTML = markup; s.selectAllChildren(host); return String(s); })
        """ % json.dumps(cases), ["a\nb\nc", "a\nb\nx", "a\tb\nc", "hello world", "a\n  b\nx", "ab", "a\n\nb",
                                  "a\nb", "x\ny", "\nz", "a\n\nb\nc", "a b", "w", "\u00a0a\u00a0 b", "z"])

    def test_detached_and_removed(self):
        self.check("<p>a</p>", """
            const s = getSelection(), d = document.createElement('div'), r = new Range();
            d.textContent = 'gone';
            r.selectNodeContents(d);
            s.addRange(r);
            const ignored = s.rangeCount;
            s.selectAllChildren(host);
            host.remove();
            [ignored, s.rangeCount, s.type, s.anchorNode === document.body, s.anchorOffset, String(s)]
        """, [0, 1, "Caret", True, 0, ""])

    def test_many_siblings(self):
        self.check("<i>ab</i>" * 1000, """
            for (const i of [...host.children]) i.after(document.createComment(' '));
            const r = new Range();
            r.selectNodeContents(host);
            const all = [r.endOffset, String(r).length];
            r.setStartAfter(host.firstChild);
            r.setEndBefore(host.lastChild);
            host.firstChild.remove();
            [all, r.startOffset, r.endOffset, String(r) === 'ab'.repeat(999)]
        """, [[2000, 2000], 0, 1998, True])


if __name__ == "__main__":
    sys.exit(live.main())
