// MutationObserver and IntersectionObserver for trusted pages, written for Ichor.
// scripts/build-live inserts this into web.js. live/session.js replaces `observedView` with its
// scrolled viewport and calls `lookAgain` when that changes. Nothing runs until a page observes.
let lookAgain = () => {};
let observedView = () => ({ x: 0, y: 0, width: 1280, height: 720, boxes: () => new Map(Object.entries(
  JSON.parse(call('layout', 0, 1280, 720))).map(([id, [x, y, width, height]]) => [+id, { x, y, width, height }])) });
{
const registered = new Map(); // Node index -> its MutationObserver registrations.
const watching = new Set(); // IntersectionObservers that have targets.
const notified = new Set(); // MutationObservers with records to deliver.
let scheduled = false, merging = null;
const observing = () => { record = registered.size || watching.size ? changed : null; };

class MutationRecord {}
const queue = (type, target, fields) => {
  if (merging && type === 'childList' && target === merging.target) { merging.parts.push(fields); return; }
  const { added = [], removed = [], previous = null, next = null, name = null, space = null, old = null } = fields;
  const wanted = new Map(); // Observer -> the old value it asked for, or null.
  for (let id = target; id !== null; id = call('parent', id)) {
    for (const { mo, options: o } of registered.get(id) ?? []) {
      if (id !== target && !o.subtree) continue;
      if (type === 'childList' ? !o.childList : type === 'characterData' ? !o.characterData
        : !o.attributes || o.attributeFilter && (space !== null || !o.attributeFilter.includes(name))) continue;
      const asked = type === 'attributes' ? o.attributeOldValue : type === 'characterData' && o.characterDataOldValue;
      if (asked || !wanted.has(mo)) wanted.set(mo, asked ? old : null);
    }
  }
  for (const [mo, oldValue] of wanted) {
    mo.records.push(Object.assign(new MutationRecord(), {
      type, target: wrap(target), addedNodes: listOf(added.map(wrap)), removedNodes: listOf(removed.map(wrap)),
      previousSibling: wrap(previous), nextSibling: wrap(next), attributeName: name, attributeNamespace: space, oldValue,
    }));
    notified.add(mo);
    if (!scheduled) { scheduled = true; Promise.resolve().then(notify); }
  }
};
const register = (id, entry) => {
  const list = registered.get(id);
  if (list) list.push(entry); else registered.set(id, [entry]);
  entry.mo.nodes.add(id);
};
/** Removes the registrations of `mo` that `drop` accepts. */
const unregister = (mo, drop) => {
  for (const id of mo.nodes) {
    const list = registered.get(id) ?? [], kept = list.filter(r => r.mo !== mo || !drop(r));
    if (kept.length) registered.set(id, kept); else registered.delete(id);
    if (!kept.some(r => r.mo === mo)) mo.nodes.delete(id);
  }
  observing();
};
function notify() {
  scheduled = false;
  for (const mo of [...notified]) {
    notified.delete(mo);
    const records = mo.takeRecords();
    unregister(mo, r => r.source);
    if (records.length) try { mo.callback.call(mo, records, mo); } catch (e) { report(e); }
  }
}
/** A removed node stays observed by its old ancestors' subtree observers until they are notified. */
const keepWatching = (parent, removed) => {
  for (let id = parent; id !== null; id = call('parent', id)) {
    for (const r of registered.get(id) ?? []) {
      if (r.options.subtree) for (const node of removed) register(node, { mo: r.mo, options: r.options, source: r.source ?? r });
    }
  }
};
/** Performs one change to the page for web.js and records what it did. */
function changed(op, a, b, c, s, t) {
  const apply = () => dom(op, a, b, c, s, t);
  let result;
  if (!registered.size) result = apply();
  else if (op === 'insert') {
    const moved = typeOf(b) === 11 ? childrenOf(b) : null;
    const from = moved ? null : call('parent', b);
    const previous = from === null ? null : call('prev', b), next = from === null ? null : call('next', b);
    result = apply();
    const added = moved ?? [b];
    if (from !== null) { keepWatching(from, added); queue('childList', from, { removed: added, previous, next }); }
    if (added.length) {
      if (moved) { keepWatching(b, moved); queue('childList', b, { removed: moved }); }
      queue('childList', a, { added, previous: call('prev', added[0]), next: call('next', added.at(-1)) });
    }
  } else if (op === 'remove') {
    const from = call('parent', a);
    const previous = call('prev', a), next = call('next', a);
    result = apply();
    if (from !== null) { keepWatching(from, [a]); queue('childList', from, { removed: [a], previous, next }); }
  } else if (op === 'setText') {
    const removed = childrenOf(a);
    result = apply();
    const added = childrenOf(a);
    keepWatching(a, removed);
    if (added.length || removed.length) queue('childList', a, { added, removed });
  } else if (op === 'setData') {
    const old = call('data', a);
    result = apply();
    queue('characterData', a, { old });
  } else { // setAttr and removeAttr
    const old = call('attr', a, 0, NONE, s);
    result = apply();
    if (op === 'setAttr' || old !== null) {
      const space = attributeSpace(wrap(a), s);
      queue('attributes', a, { name: space === null ? s : s.slice(s.indexOf(':') + 1), space, old });
    }
  }
  lookAgain();
  return result;
}
// replaceChild and replaceChildren are one record each, though they take two changes.
for (const method of ['replaceChild', 'replaceChildren']) {
  const plain = Node.prototype[method];
  Node.prototype[method] = { [method](...args) {
    if (!registered.size || merging) return plain.apply(this, args);
    const target = idOf(this), parts = [];
    merging = { target, parts };
    try { return plain.apply(this, args); } finally {
      merging = null;
      const old = method === 'replaceChild' && args[1] instanceof Node ? idOf(args[1]) : null;
      // Moving a node that was already here still has its own removal record.
      const apart = p => old !== null && p.removed && p.removed[0] !== old;
      for (const part of parts.filter(apart)) queue('childList', target, part);
      const joined = parts.filter(p => !apart(p));
      if (joined.length) queue('childList', target, {
        added: joined.flatMap(p => p.added ?? []), removed: joined.flatMap(p => p.removed ?? []),
        previous: old === null ? null : joined[0].previous, next: old === null ? null : joined.at(-1).next,
      });
    }
  } }[method];
}

class MutationObserver {
  constructor(callback) {
    if (typeof callback !== 'function') throw new TypeError('MutationObserver needs a function');
    Object.defineProperties(this, { callback: { value: callback }, nodes: { value: new Set() },
      records: { value: [], writable: true } });
  }
  observe(target, options = {}) {
    const id = need(target);
    const o = { childList: !!options.childList, subtree: !!options.subtree,
      attributeOldValue: !!options.attributeOldValue, characterDataOldValue: !!options.characterDataOldValue,
      attributeFilter: options.attributeFilter === undefined ? null : Array.from(options.attributeFilter, String) };
    o.attributes = !!(options.attributes ?? (options.attributeOldValue !== undefined || o.attributeFilter !== null));
    o.characterData = !!(options.characterData ?? options.characterDataOldValue !== undefined);
    if (!o.childList && !o.attributes && !o.characterData) throw new TypeError('observe needs childList, attributes or characterData');
    if (!o.attributes && (o.attributeOldValue || o.attributeFilter)) throw new TypeError('attribute options need attributes');
    if (!o.characterData && o.characterDataOldValue) throw new TypeError('characterDataOldValue needs characterData');
    const known = registered.get(id)?.find(r => r.mo === this && !r.source);
    if (known) {
      unregister(this, r => r.source === known);
      known.options = o;
    } else register(id, { mo: this, options: o, source: null });
    observing();
  }
  disconnect() {
    unregister(this, () => true);
    this.records = [];
  }
  takeRecords() {
    const records = this.records;
    this.records = [];
    return records;
  }
}

const rect = (x = 0, y = 0, width = 0, height = 0) => ({ x, y, width, height, top: y, left: x, right: x + width, bottom: y + height });
class IntersectionObserverEntry {}
let pending = false, checked = '';
const stateOf = view => `${version} ${view.x} ${view.y} ${view.width} ${view.height}`;
lookAgain = () => {
  if (pending || !watching.size || stateOf(observedView()) === checked) return;
  pending = true;
  addTimer(frame, 4, [], false);
};
function intersection(observer, target, view, boxes) {
  const { root } = observer;
  const shifted = b => b && rect(b.x - view.x, b.y - view.y, b.width, b.height);
  const own = shifted(boxes.get(idOf(target)));
  let bounds = root instanceof Element ? shifted(boxes.get(idOf(root))) : rect(0, 0, view.width, view.height);
  if (bounds) {
    const [top, right, bottom, left] = observer.margin.map((m, i) =>
      parseFloat(m) * (m.endsWith('%') ? (i % 2 ? bounds.width : bounds.height) / 100 : 1));
    bounds = rect(bounds.x - left, bounds.y - top, bounds.width + left + right, bounds.height + top + bottom);
  }
  let overlap = rect(), hit = false;
  if (own && bounds && (!(root instanceof Element) || root !== target && root.contains(target))) {
    const x = Math.max(own.left, bounds.left), y = Math.max(own.top, bounds.top);
    const width = Math.min(own.right, bounds.right) - x, height = Math.min(own.bottom, bounds.bottom) - y;
    hit = width >= 0 && height >= 0; // Touching edges count.
    if (hit) overlap = rect(x, y, width, height);
  }
  const area = own ? own.width * own.height : 0;
  const ratio = !hit ? 0 : area ? overlap.width * overlap.height / area : 1;
  return Object.assign(new IntersectionObserverEntry(), { time: clock, target, isIntersecting: hit,
    intersectionRatio: ratio, intersectionRect: overlap, boundingClientRect: own ?? rect(), rootBounds: bounds ?? null });
}
function frame() {
  pending = false;
  const view = observedView();
  checked = stateOf(view);
  const boxes = view.boxes();
  for (const observer of watching) {
    for (const [target, last] of observer.targets) {
      const entry = intersection(observer, target, view, boxes);
      const index = entry.isIntersecting ? observer.thresholds.filter(t => t <= entry.intersectionRatio).length : -1;
      if (index === last) continue;
      observer.targets.set(target, index);
      observer.entries.push(entry);
    }
  }
  for (const observer of [...watching]) {
    const entries = observer.takeRecords();
    if (entries.length) try { observer.callback.call(observer, entries, observer); } catch (e) { report(e); }
  }
}
class IntersectionObserver {
  constructor(callback, options = {}) {
    if (typeof callback !== 'function') throw new TypeError('IntersectionObserver needs a function');
    const root = options?.root ?? null;
    if (root !== null && !(root instanceof Element) && root !== document) throw new TypeError('root must be an Element or Document');
    const parts = words(options?.rootMargin ?? '');
    if (parts.length > 4 || !parts.every(p => /^-?(\d*\.)?\d+(px|%)$/.test(p))) {
      throw new DOMException('rootMargin must be in pixels or percent', 'SyntaxError');
    }
    const [top = '0px', right = top, bottom = top, left = right] = parts;
    const thresholds = [options?.threshold ?? 0].flat().map(Number).sort((a, b) => a - b);
    if (!thresholds.every(t => t >= 0 && t <= 1)) throw new RangeError('threshold must be between 0 and 1');
    Object.defineProperties(this, { callback: { value: callback }, root: { value: root }, margin: { value: [top, right, bottom, left] },
      rootMargin: { value: `${top} ${right} ${bottom} ${left}` },
      thresholds: { value: Object.freeze(thresholds.length ? thresholds : [0]) },
      targets: { value: new Map() }, entries: { value: [], writable: true } });
  }
  observe(target) {
    if (!(target instanceof Element)) throw new TypeError('observe needs an Element');
    if (this.targets.has(target)) return;
    this.targets.set(target, null);
    watching.add(this);
    observing();
    checked = '';
    lookAgain();
  }
  unobserve(target) {
    this.targets.delete(target);
    if (!this.targets.size) watching.delete(this);
    observing();
  }
  disconnect() {
    this.targets.clear();
    this.entries = [];
    watching.delete(this);
    observing();
  }
  takeRecords() {
    const entries = this.entries;
    this.entries = [];
    return entries;
  }
}

for (const value of [MutationObserver, MutationRecord, IntersectionObserver, IntersectionObserverEntry]) {
  Object.defineProperty(window, value.name, { value, writable: true, configurable: true });
}
}
