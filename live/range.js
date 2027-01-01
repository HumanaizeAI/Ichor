// Live DOM Range and Selection for trusted pages, written for Ichor.
//
// scripts/build-live inserts this after platform.js, inside web.js's function, so it uses web.js's
// nodes directly and sets `onChange`, which `call` runs around every change to the tree.
{
const fail = (message, name) => { throw new DOMException(message, name); };
const isData = node => node instanceof CharacterData;
const lengthOf = node => isData(node) ? node.data.length : childrenOf(idOf(node)).length;
const indexOf = node => childrenOf(call('parent', idOf(node))).indexOf(idOf(node));
const rootOf = node => node.getRootNode();

// Boundary points. A point is [node, offset].

/** The child indexes from the root down to a point. A shorter path that is a prefix comes first. */
const path = ([node, offset]) => {
  const steps = [offset];
  for (let n = node; n.parentNode; n = n.parentNode) steps.push(indexOf(n));
  return steps.reverse();
};
const compare = (a, b) => {
  if (a[0] === b[0]) return Math.sign(a[1] - b[1]);
  const x = path(a), y = path(b);
  for (let i = 0; i < x.length && i < y.length; i++) if (x[i] !== y[i]) return x[i] < y[i] ? -1 : 1;
  return Math.sign(x.length - y.length);
};
const pointOf = (node, offset) => {
  need(node);
  offset >>>= 0;
  if (offset > lengthOf(node)) fail('the offset is past the end of the node', 'IndexSizeError');
  return [node, offset];
};
const beside = (node, after) => {
  need(node);
  const parent = node.parentNode;
  if (!parent) fail('the node has no parent', 'InvalidNodeTypeError');
  return [parent, indexOf(node) + after];
};

// Live updates. Only ranges the page still holds are moved.

const ranges = new Set(); // WeakRefs.
let boundaries; // (range) => its two points, writable in place.
const eachPoint = change => {
  for (const ref of ranges) {
    const range = ref.deref();
    if (range) boundaries(range).forEach(change);
    else ranges.delete(ref);
  }
};
const within = (id, ancestors) => {
  for (; id !== null; id = call('parent', id)) if (ancestors.has(id)) return true;
  return false;
};
const move = (point, node, offset) => { point[0] = node; point[1] = offset; };
/** After `id` left `parent`, where it was child number `at`. */
const removed = (id, parent, at) => {
  const gone = new Set([id]), node = wrap(parent);
  eachPoint(point => {
    if (point[0] === node) { if (point[1] > at) point[1]--; }
    else if (within(idOf(point[0]), gone)) move(point, node, at);
  });
};
let edit = null; // [offset, count, added length] of the replaceData in progress.

onChange = (op, a, b, c) => {
  if (!ranges.size) return null;
  if (op === 'remove') {
    const parent = call('parent', a);
    if (parent === null) return null;
    const at = childrenOf(parent).indexOf(a);
    return () => removed(a, parent, at);
  }
  if (op === 'setData') {
    const node = wrap(a), length = node.data.length, change = edit;
    return () => {
      const [offset, count, added] = change ?? [0, length, node.data.length];
      eachPoint(point => {
        if (point[0] !== node || point[1] <= offset) return;
        point[1] = point[1] <= offset + count ? offset : point[1] + added - count;
      });
    };
  }
  if (op === 'setText') {
    const node = wrap(a), gone = new Set(childrenOf(a));
    return () => eachPoint(point => {
      if (point[0] === node) point[1] = 0;
      else if (within(idOf(point[0]), gone)) move(point, node, 0);
    });
  }
  if (op === 'insert') {
    const fragment = typeOf(b) === 11 ? wrap(b) : null;
    const moved = fragment ? childrenOf(b) : [b];
    const old = fragment ? null : call('parent', b);
    const at = old === null ? 0 : childrenOf(old).indexOf(b);
    return () => {
      if (fragment) {
        const gone = new Set(moved);
        eachPoint(point => {
          if (point[0] === fragment) point[1] = 0;
          else if (within(idOf(point[0]), gone)) move(point, fragment, 0);
        });
      } else if (old !== null) removed(b, old, at);
      if (c === NONE || !moved.length) return;
      const parent = wrap(a), first = childrenOf(a).indexOf(moved[0]);
      eachPoint(point => { if (point[0] === parent && point[1] > first) point[1] += moved.length; });
    };
  }
  return null;
};

// Text edits, which ranges follow.

const inside = (node, offset) => {
  offset >>>= 0;
  if (offset > node.data.length) fail('the offset is past the end of the text', 'IndexSizeError');
  return offset;
};
const replaceData = (node, offset, count, added) => {
  const data = node.data;
  offset = inside(node, offset);
  count = Math.min(count >>> 0, data.length - offset);
  added = `${added}`;
  edit = [offset, count, added.length];
  try {
    node.data = data.slice(0, offset) + added + data.slice(offset + count);
  } finally {
    edit = null;
  }
};
Object.assign(CharacterData.prototype, {
  substringData(offset, count) {
    offset = inside(this, offset);
    return this.data.slice(offset, offset + (count >>> 0));
  },
  appendData(data) { replaceData(this, this.data.length, 0, data); },
  insertData(offset, data) { replaceData(this, offset, 0, data); },
  deleteData(offset, count) { replaceData(this, offset, count, ''); },
  replaceData(offset, count, data) { replaceData(this, offset, count, data); },
});
Text.prototype.splitText = function (offset) {
  offset = inside(this, offset);
  const count = this.data.length - offset, rest = document.createTextNode(this.data.slice(offset));
  const parent = this.parentNode;
  if (parent) {
    parent.insertBefore(rest, this.nextSibling);
    const after = indexOf(this) + 1;
    eachPoint(point => {
      if (point[0] === this && point[1] > offset) move(point, rest, point[1] - offset);
      else if (point[0] === parent && point[1] === after) point[1]++;
    });
  }
  replaceData(this, offset, count, '');
  return rest;
};
Node.prototype.normalize = function () {
  for (let n = this.firstChild, next; n; n = next) {
    next = n.nextSibling;
    if (!(n instanceof Text)) { n.normalize(); continue; }
    if (!n.data) { n.remove(); continue; }
    const rest = [];
    for (; next instanceof Text; next = next.nextSibling) rest.push(next);
    if (!rest.length) continue;
    let length = n.data.length;
    n.appendData(rest.map(t => t.data).join(''));
    for (const text of rest) {
      const at = indexOf(text), added = text.data.length;
      eachPoint(point => {
        if (point[0] === text) move(point, n, length + point[1]);
        else if (point[0] === this && point[1] === at) move(point, n, length);
      });
      length += added;
      text.remove();
    }
  }
};

// Range

/** The node that follows `node` and everything in it. */
const past = node => {
  for (; node; node = node.parentNode) if (node.nextSibling) return node.nextSibling;
  return null;
};
/** The first node at or in the range, and the first one after it. */
const limits = (start, startOffset, end, endOffset) => [
  isData(start) ? start : start.childNodes[startOffset] ?? past(start),
  isData(end) ? past(end) : end.childNodes[endOffset] ?? past(end),
];
const childToward = (ancestor, node) => {
  while (node.parentNode !== ancestor) node = node.parentNode;
  return node;
};
const slice = (node, from, to, extract) => {
  const copy = node.cloneNode();
  copy.data = node.data.slice(from, to);
  if (extract) replaceData(node, from, to - from, '');
  return copy;
};
/** The contents between two points as a fragment, taken out of the tree if `extract`. */
const contents = (start, startOffset, end, endOffset, extract) => {
  const fragment = document.createDocumentFragment();
  if (start === end && startOffset === endOffset) return fragment;
  if (start === end && isData(start)) {
    fragment.append(slice(start, startOffset, endOffset, extract));
    return fragment;
  }
  let common = start;
  while (!common.contains(end)) common = common.parentNode;
  const first = start === common ? null : childToward(common, start);
  const last = end === common ? null : childToward(common, end);
  const children = common.childNodes;
  const whole = [...children].slice(first ? indexOf(first) + 1 : startOffset, last ? indexOf(last) : endOffset);
  const partial = (child, node, from, to) => {
    const copy = child.cloneNode();
    copy.append(contents(node === 0 ? start : child, node === 0 ? startOffset : 0, node === 0 ? child : end, to, extract));
    return copy;
  };
  if (first) {
    fragment.append(isData(first) ? slice(first, startOffset, first.data.length, extract)
      : partial(first, 0, startOffset, lengthOf(first)));
  }
  for (const child of whole) fragment.append(extract ? child : child.cloneNode(true));
  if (last) fragment.append(isData(last) ? slice(last, 0, endOffset, extract) : partial(last, 1, 0, endOffset));
  return fragment;
};

class Range {
  #start = [document, 0];
  #end = [document, 0];
  static { boundaries = range => [range.#start, range.#end]; }
  constructor() { ranges.add(new WeakRef(this)); }
  get startContainer() { return this.#start[0]; }
  get startOffset() { return this.#start[1]; }
  get endContainer() { return this.#end[0]; }
  get endOffset() { return this.#end[1]; }
  get collapsed() { return this.#start[0] === this.#end[0] && this.#start[1] === this.#end[1]; }
  get commonAncestorContainer() {
    let node = this.#start[0];
    while (!node.contains(this.#end[0])) node = node.parentNode;
    return node;
  }
  #setStart(point) {
    this.#start = point;
    if (rootOf(point[0]) !== rootOf(this.#end[0]) || compare(point, this.#end) > 0) this.#end = [...point];
  }
  #setEnd(point) {
    this.#end = point;
    if (rootOf(point[0]) !== rootOf(this.#start[0]) || compare(point, this.#start) < 0) this.#start = [...point];
  }
  setStart(node, offset) { this.#setStart(pointOf(node, offset)); }
  setEnd(node, offset) { this.#setEnd(pointOf(node, offset)); }
  setStartBefore(node) { this.#setStart(beside(node, 0)); }
  setStartAfter(node) { this.#setStart(beside(node, 1)); }
  setEndBefore(node) { this.#setEnd(beside(node, 0)); }
  setEndAfter(node) { this.#setEnd(beside(node, 1)); }
  collapse(toStart = false) {
    if (toStart) this.#end = [...this.#start];
    else this.#start = [...this.#end];
  }
  selectNode(node) {
    const [parent, at] = beside(node, 0);
    this.#start = [parent, at];
    this.#end = [parent, at + 1];
  }
  selectNodeContents(node) {
    need(node);
    this.#start = [node, 0];
    this.#end = [node, lengthOf(node)];
  }
  cloneRange() {
    const copy = new Range();
    copy.#start = [...this.#start];
    copy.#end = [...this.#end];
    return copy;
  }
  detach() {}
  compareBoundaryPoints(how, source) {
    how >>>= 0;
    if (how > 3) fail('unknown comparison', 'NotSupportedError');
    if (!(source instanceof Range)) throw new TypeError('argument is not a Range');
    if (rootOf(this.#start[0]) !== rootOf(source.#start[0])) fail('the ranges are in different trees', 'WrongDocumentError');
    return compare(how === 1 || how === 2 ? this.#end : this.#start, how < 2 ? source.#start : source.#end);
  }
  comparePoint(node, offset) {
    need(node);
    if (rootOf(node) !== rootOf(this.#start[0])) fail('the node is in another tree', 'WrongDocumentError');
    const point = pointOf(node, offset);
    return compare(point, this.#start) < 0 ? -1 : compare(point, this.#end) > 0 ? 1 : 0;
  }
  isPointInRange(node, offset) {
    need(node);
    return rootOf(node) === rootOf(this.#start[0]) && this.comparePoint(node, offset) === 0;
  }
  intersectsNode(node) {
    need(node);
    if (rootOf(node) !== rootOf(this.#start[0])) return false;
    const parent = node.parentNode;
    if (!parent) return true;
    const at = indexOf(node);
    return compare([parent, at], this.#end) < 0 && compare([parent, at + 1], this.#start) > 0;
  }
  cloneContents() { return contents(...this.#start, ...this.#end, false); }
  extractContents() {
    const [start, offset] = this.#start, [end] = this.#end;
    let point = [start, offset];
    if (!start.contains(end)) {
      let node = start;
      while (!node.parentNode.contains(end)) node = node.parentNode;
      point = [node.parentNode, indexOf(node) + 1];
    }
    const fragment = contents(...this.#start, ...this.#end, true);
    this.#start = point;
    this.#end = [...point];
    return fragment;
  }
  deleteContents() { this.extractContents(); }
  insertNode(node) {
    need(node);
    const [start, offset] = this.#start;
    if (start instanceof Comment || start === node || start instanceof Text && !start.parentNode) {
      fail('a node cannot be inserted here', 'HierarchyRequestError');
    }
    let next = start instanceof Text ? start : start.childNodes[offset] ?? null;
    const parent = next ? next.parentNode : start;
    if (start instanceof Text) next = start.splitText(offset);
    if (node === next) next = next.nextSibling;
    node.parentNode?.removeChild(node);
    const end = (next ? indexOf(next) : lengthOf(parent)) + (node instanceof DocumentFragment ? lengthOf(node) : 1);
    const collapsed = this.collapsed;
    parent.insertBefore(node, next);
    if (collapsed) this.#setEnd([parent, end]);
  }
  surroundContents(parent) {
    need(parent);
    const common = this.commonAncestorContainer;
    for (let node of [this.#start[0], this.#end[0]]) {
      for (; node !== common; node = node.parentNode) {
        if (!(node instanceof Text)) fail('the range splits an element', 'InvalidStateError');
      }
    }
    if (parent instanceof Document || parent instanceof DocumentFragment) fail('the node cannot surround', 'InvalidNodeTypeError');
    const fragment = this.extractContents();
    parent.replaceChildren();
    this.insertNode(parent);
    parent.append(fragment);
    this.selectNode(parent);
  }
  toString() {
    const [start, offset] = this.#start, [end, endOffset] = this.#end;
    const [first, stop] = limits(start, offset, end, endOffset);
    let text = '';
    for (let n = first; n && n !== stop; n = n.firstChild ?? past(n)) {
      if (n instanceof Text) text += n.data.slice(n === start ? offset : 0, n === end ? endOffset : undefined);
    }
    return text;
  }
}
['START_TO_START', 'START_TO_END', 'END_TO_END', 'END_TO_START'].forEach((name, value) => {
  Range[name] = Range.prototype[name] = value;
});

// What a selection reads as: the rendered text, with line breaks between blocks. Without computed
// styles this knows the default display of each tag, `hidden` and inline styles, not style sheets.

const UNSEEN = /^(script|style|template|noscript|head|title|input|textarea|select|iframe)$/;
const BLOCK = /^(address|article|aside|blockquote|body|caption|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|h[1-6]|header|hgroup|hr|html|legend|li|main|menu|nav|ol|p|pre|section|summary|table|tbody|tfoot|thead|tr|ul|center)$/;
const styled = (element, property) => element.style[property] || '';
const shown = element => !UNSEEN.test(element.localName) && !element.hasAttribute('hidden') &&
  styled(element, 'display') !== 'none';
const blockLike = element => {
  const display = styled(element, 'display');
  return display ? /^(block|flex|grid|table|table-row|list-item)$/.test(display) : BLOCK.test(element.localName);
};
/** Whether anything in this node would be rendered. */
const renders = node => {
  if (node instanceof Text) return /[^\t\n\f\r ]/.test(node.data);
  if (!(node instanceof Element) || !shown(node)) return false;
  return node.localName === 'br' || [...node.childNodes].some(renders);
};
const followed = node => {
  for (; node; node = node.nextSibling) if (renders(node)) return true;
  return false;
};
/** Whether anything in the block of `node` is rendered after it, or before it. */
const inBlock = (node, side) => {
  for (let n = node; n && !(n instanceof Element && blockLike(n)); n = n.parentNode) {
    for (let other = n[side]; other; other = other[side]) if (renders(other)) return true;
  }
  return false;
};

const rendered = range => {
  const { startContainer: start, startOffset, endContainer: end, endOffset } = range;
  let out = '', breaks = 0, space = false, tab = false, words = 0;
  const flush = () => {
    if (breaks && out) {
      let have = 0;
      while (out[out.length - 1 - have] === '\n') have++;
      out += '\n'.repeat(Math.max(0, breaks - have));
    } else if (tab && out) out += '\t';
    else if (space && out && !/[\n\t]$/.test(out)) out += ' ';
    breaks = 0;
    space = tab = false;
  };
  const write = (text, pre) => {
    if (!pre) {
      text = text.replace(/[\t\n\f\r ]+/g, ' ');
      const lead = text.startsWith(' '), trail = text.endsWith(' ');
      text = text.slice(lead ? 1 : 0, trail && text.length > (lead ? 1 : 0) ? -1 : undefined);
      space ||= lead;
      if (!text) return;
      flush();
      space = trail;
    } else if (text) flush();
    else return;
    out += text;
    words++;
  };
  const block = count => {
    breaks = Math.max(breaks, count);
    space = false;
  };
  // The child of each ancestor of a boundary that leads to it, so the walk skips what is outside.
  const toward = node => {
    const children = new Map();
    for (; node.parentNode; node = node.parentNode) children.set(node.parentNode, node);
    return children;
  };
  const toStart = toward(start), toEnd = toward(end);
  const firstChild = node => node === start ? node.childNodes[startOffset] ?? null : toStart.get(node) ?? node.firstChild;
  const stopChild = node => node === end ? node.childNodes[endOffset] ?? null : toEnd.get(node)?.nextSibling ?? null;
  /** Visits a node and what it holds inside the range. */
  const visit = (node, pre, visible) => {
    if (node instanceof Text) {
      if (visible) write(node.data.slice(node === start ? startOffset : 0, node === end ? endOffset : undefined), pre);
      return;
    }
    if (node instanceof Element) {
      if (!shown(node)) return;
      if (node.localName === 'br') {
        // The break that ends a block with other content is not drawn.
        if (inBlock(node, 'nextSibling') || !inBlock(node, 'previousSibling')) { space = false; flush(); out += '\n'; }
        return;
      }
      const white = styled(node, 'whiteSpace');
      pre = white ? white.startsWith('pre') : pre || node.localName === 'pre';
      const visibility = styled(node, 'visibility');
      if (visibility) visible = visibility === 'visible';
      if (/^t[dh]$/.test(node.localName) && /^t[dh]$/.test(node.previousElementSibling?.localName)) tab = true;
    }
    const isBlock = node instanceof Element && blockLike(node), before = words;
    if (isBlock) block(1);
    for (let child = firstChild(node), stop = stopChild(node); child && child !== stop; child = child.nextSibling) {
      visit(child, pre, visible);
    }
    // The closing break of a block counts only when the range reaches past it.
    if (isBlock && !(end === node || node.contains(end))) block(node.localName === 'p' && words > before ? 2 : 1);
  };
  let common = range.commonAncestorContainer;
  if (common instanceof Text) common = common.parentNode;
  let pre = false;
  for (let e = common; e instanceof Element; e = e.parentNode) {
    if (!shown(e)) return '';
    pre ||= e.localName === 'pre';
  }
  visit(common, pre, true);
  // A pending break or space shows only when more of the end container is rendered.
  if (isData(end) ? /[^\t\n\f\r ]/.test(end.data.slice(endOffset)) : followed(end.childNodes[endOffset])) flush();
  return out;
};

// Selection. One range at most, shared with the page.

class Selection {
  #range = null;
  #backward = false;
  constructor(key) { if (key !== KEY) throw new TypeError('Illegal constructor'); }
  /** The range, unless the page has moved it out of the document. */
  get #live() { return this.#range && rootOf(this.#range.startContainer) === document ? this.#range : null; }
  #point(anchor) {
    const range = this.#live;
    if (!range) return [null, 0];
    return anchor !== this.#backward ? [range.startContainer, range.startOffset] : [range.endContainer, range.endOffset];
  }
  get anchorNode() { return this.#point(true)[0]; }
  get anchorOffset() { return this.#point(true)[1]; }
  get focusNode() { return this.#point(false)[0]; }
  get focusOffset() { return this.#point(false)[1]; }
  get isCollapsed() { return this.#live?.collapsed ?? true; }
  get rangeCount() { return this.#live ? 1 : 0; }
  get type() { return !this.#live ? 'None' : this.#live.collapsed ? 'Caret' : 'Range'; }
  get direction() { return !this.#live || this.#live.collapsed ? 'none' : this.#backward ? 'backward' : 'forward'; }
  getRangeAt(index) {
    if (index >>> 0 !== 0 || !this.#live) fail('there is no such range', 'IndexSizeError');
    return this.#range;
  }
  addRange(range) {
    if (!(range instanceof Range)) throw new TypeError('argument is not a Range');
    if (this.#live || rootOf(range.startContainer) !== document) return;
    this.#range = range;
    this.#backward = false;
  }
  removeRange(range) {
    if (range !== this.#live) fail('the range is not selected', 'NotFoundError');
    this.removeAllRanges();
  }
  removeAllRanges() { this.#range = null; }
  empty() { this.removeAllRanges(); }
  /** Selects from the anchor to the focus, which may come first. */
  #select(anchor, focus) {
    const range = new Range(), backward = compare(anchor, focus) > 0;
    const [from, to] = backward ? [focus, anchor] : [anchor, focus];
    range.setStart(...from);
    range.setEnd(...to);
    this.#range = range;
    this.#backward = backward;
  }
  setBaseAndExtent(anchorNode, anchorOffset, focusNode, focusOffset) {
    const anchor = pointOf(anchorNode, anchorOffset), focus = pointOf(focusNode, focusOffset);
    if (rootOf(anchorNode) === document && rootOf(focusNode) === document) this.#select(anchor, focus);
  }
  collapse(node, offset = 0) {
    if (node === null) return this.removeAllRanges();
    const point = pointOf(node, offset);
    if (rootOf(node) === document) this.#select(point, point);
  }
  setPosition(node, offset = 0) { this.collapse(node, offset); }
  #end(toStart) {
    const range = this.#live;
    if (!range) fail('there is no selection', 'InvalidStateError');
    const point = toStart ? [range.startContainer, range.startOffset] : [range.endContainer, range.endOffset];
    this.#select(point, point);
  }
  collapseToStart() { this.#end(true); }
  collapseToEnd() { this.#end(false); }
  extend(node, offset = 0) {
    need(node);
    if (rootOf(node) !== document) return;
    if (!this.#live) fail('there is no selection', 'InvalidStateError');
    this.#select(this.#point(true), pointOf(node, offset));
  }
  selectAllChildren(node) {
    need(node);
    if (rootOf(node) === document) this.#select([node, 0], [node, childrenOf(idOf(node)).length]);
  }
  containsNode(node, partly = false) {
    need(node);
    const range = this.#live;
    if (!range || rootOf(node) !== document) return false;
    if (partly) return range.intersectsNode(node);
    return range.comparePoint(node, 0) >= 0 && range.comparePoint(node, lengthOf(node)) <= 0;
  }
  deleteFromDocument() { this.#live?.deleteContents(); }
  toString() { return this.#live ? rendered(this.#live) : ''; }
}

const selection = new Selection(KEY);
for (const [Type, name] of [[Range, 'Range'], [Selection, 'Selection']]) {
  Object.defineProperty(Type.prototype, Symbol.toStringTag, { value: name, configurable: true });
  Object.defineProperty(window, name, { value: Type, writable: true, configurable: true });
}
const getSelection = () => selection;
Object.defineProperty(window, 'getSelection', { value: getSelection, writable: true, enumerable: true, configurable: true });
Object.assign(Document.prototype, { createRange: () => new Range(), getSelection });
}
