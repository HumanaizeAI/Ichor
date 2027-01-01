// Web APIs for trusted pages, written for Ichor. Blood owns the page: `dom` performs every
// read and change, and a node here is only an index into Blood's list.
// The static build snapshots the Web APIs before the returned function binds a page.
(function () {
'use strict';
let dom, runScript, microtasks, cloneValue, cryptoBytes, pageUrl, born;
const pageInitializers = [];
const NONE = 0xffffffff;
const VIRTUAL_MS = 5000; // Timers due later than this after load do not run.
const wrappers = []; // By index.
const started = new Set(); // Scripts that ran, or that innerHTML created and so never run.
const CHANGES = { __proto__: null, insert: true, remove: true, setText: true, setData: true, setAttr: true, removeAttr: true };
let version = 0; // Counts changes to the page.
let anyListeners = false, hasOnAttr = false, hasScript = true, hasAutofocus = true;
let record = null; // live/observers.js sets this while a page observes changes.
let onChange = null; // range.js moves live ranges: returns what to do once the change worked.
const call = (op, a = 0, b = 0, c = NONE, s = '', t = '') => {
  let done = null;
  if (op === 'setAttr' && /^on/i.test(s)) anyListeners = true;
  else if (op === 'parse') anyListeners = true;
  if (CHANGES[op]) {
    version++;
    done = onChange?.(op, a, b, c);
  }
  try {
    const result = record && CHANGES[op] ? record(op, a, b, c, s, t) : dom(op, a, b, c, s, t);
    done?.();
    return result;
  } catch (e) {
    const [, name, message] = /^(\w+Error): ([^]*)$/.exec(e?.message) ?? [];
    throw name ? new DOMException(message, name) : e;
  }
};
const withText = (op, a, s, t = '') => call(op, a, 0, NONE, `${s}`, `${t}`);
const lower = s => `${s}`.replace(/[A-Z]/g, c => c.toLowerCase());
const kebab = s => s.replace(/[A-Z]/g, c => '-' + c.toLowerCase());

class DOMException extends Error {
  #name;
  constructor(message = '', name = 'Error') { super(message); this.#name = `${name}`; }
  get name() { return this.#name; }
}

// Errors no page handler accepted. The first one fails the run.
const failures = [];
function report(error) {
  const event = new ErrorEvent('error', { error, message: describe(error), cancelable: true });
  let handled = false;
  try {
    if (typeof onerrorHandler === 'function') {
      handled = onerrorHandler.call(window, event.message, pageUrl, 0, 0, error) === true;
    }
    if (!window.dispatchEvent(event)) handled = true;
  } catch (e) { failures.push(e); }
  if (!handled) failures.push(error);
}
function describe(error) {
  try { return `${error}`; } catch { return 'an error with no text form'; }
}
let onerrorHandler = null;
let documentUrl = 'about:blank'; // live/navigation.js changes it.

const rejected = new Map();
const rejectedPromise = (promise, handled, reason) => {
  if (handled) rejected.delete(promise); else rejected.set(promise, reason);
};
function settle() {
  microtasks();
  while (rejected.size) {
    const pending = [...rejected];
    rejected.clear();
    for (const [promise, reason] of pending) {
      const event = new Event('unhandledrejection', { cancelable: true });
      event.promise = promise;
      event.reason = reason;
      if (window.dispatchEvent(event)) failures.push(reason);
    }
    microtasks();
  }
}

// Events now inside a passive listener, where preventDefault has no effect.
const passiveEvents = new WeakSet();
class Event {
  #type; #bubbles; #cancelable; #composed; #prevented = false;
  target = null; currentTarget = null; eventPhase = 0; isTrusted = false; timeStamp = clock;
  constructor(type, init = {}) {
    this.#type = `${type}`;
    this.#bubbles = !!init?.bubbles;
    this.#cancelable = !!init?.cancelable;
    this.#composed = !!init?.composed;
  }
  get type() { return this.#type; }
  get bubbles() { return this.#bubbles; }
  get cancelable() { return this.#cancelable; }
  /** Whether it leaves shadow trees, as the user's own input always does. */
  get composed() { return this.#composed || this.isTrusted && USER_INPUT.test(this.#type); }
  composedPath() {
    const near = shadowsAround(this.currentTarget);
    return (paths.get(this) ?? []).filter(n => shadowsAround(n).every(s => near.includes(s) || !closed.has(s)));
  }
  get defaultPrevented() { return this.#prevented; }
  preventDefault() { if (this.#cancelable && !passiveEvents.has(this)) this.#prevented = true; }
  stopPropagation() { this.cancelBubble = true; }
  stopImmediatePropagation() { this.cancelBubble = this.stopped = true; }
}
Object.defineProperty(Event.prototype, 'cancelBubble', { value: false, writable: true });
Object.defineProperty(Event.prototype, 'stopped', { value: false, writable: true });
class CustomEvent extends Event {
  constructor(type, init) { super(type, init); this.detail = init?.detail ?? null; }
}
class ErrorEvent extends Event {
  constructor(type, init) { super(type, init); this.message = init?.message ?? ''; this.error = init?.error ?? null; }
}

const USER_INPUT = /^(blur|focus(in|out)?|(dbl|aux)?click|contextmenu|(mouse|pointer)(down|up|move|over|out)|wheel|key(down|up|press)|(before)?input)$/;
const paths = new WeakMap(); // The path of each event being dispatched.
const listeners = new WeakMap();
const abortSignals = new WeakMap();
class EventTarget {
  addEventListener(type, callback, options) {
    if (!callback) return;
    const o = typeof options === 'object' && options ? options : { capture: options };
    const capture = !!o.capture, signal = o.signal;
    const data = abortSignals.get(signal);
    if (signal !== undefined && !data) throw new TypeError('expected an AbortSignal');
    if (data && data.reason !== undefined) return;
    if (!listeners.has(this)) listeners.set(this, []);
    const list = listeners.get(this);
    if (list.some(l => l.type === `${type}` && l.callback === callback && l.capture === capture)) return;
    anyListeners = true;
    // Wheel listeners on the window, document or body are passive unless a listener asks otherwise.
    const rootWheel = `${type}` === 'wheel' && (this === window || this === document || this === document.documentElement || this === document.body);
    const passive = o.passive === undefined ? rootWheel : !!o.passive;
    const listener = { type: `${type}`, callback, capture, once: !!o.once, passive };
    list.push(listener);
    if (data) {
      const remove = () => EventTarget.prototype.removeEventListener.call(this, listener.type, callback, capture);
      data.steps.add(remove);
      listener.cleanup = () => data.steps.delete(remove);
    }
  }
  removeEventListener(type, callback, options) {
    const capture = !!(typeof options === 'object' && options ? options.capture : options);
    const list = listeners.get(this) ?? [];
    const at = list.findIndex(l => l.type === `${type}` && l.callback === callback && l.capture === capture);
    if (at >= 0) {
      const [listener] = list.splice(at, 1);
      listener.removed = true;
      listener.cleanup?.();
    }
  }
  dispatchEvent(event) {
    if (!(event instanceof Event)) throw new TypeError('dispatchEvent needs an Event');
    if (!anyListeners && !hasOnAttr && (this instanceof Node || (this === window && typeof window['on' + event.type] !== 'function'))) {
      event.target = this;
      event.currentTarget = null;
      event.eventPhase = 0;
      event.cancelBubble = event.stopped = false;
      return !event.defaultPrevented;
    }
    const path = [this], related = event.relatedTarget;
    if (this instanceof Node) {
      const { composed } = event;
      const above = n => n.parentNode ?? (composed ? hostOf(n) : null);
      for (let n = above(this); n; n = above(n)) path.push(n);
      if (path.at(-1) === document && event.type !== 'load') path.push(window);
    }
    // Outside a shadow tree its host stands for everything in it.
    const retargets = hosts.size && (shadowsAround(this).length > 0 || shadowsAround(related).length > 0);
    let targets = null;
    if (retargets) {
      targets = path.map(n => retarget(this, n));
      // A move within one shadow tree is not seen from outside.
      const end = related === this ? -1 : targets.findIndex((t, i) => i > 0 && t === retarget(related, path[i]));
      if (end > 0) path.length = end;
    }
    event.target = this;
    paths.set(event, path);
    const visit = (i, capture) => {
      if (event.cancelBubble) return;
      const current = path[i];
      if (retargets) {
        event.target = targets[i];
        if (related) event.relatedTarget = retarget(related, current);
      }
      const atTarget = event.target === current;
      if (!capture && !atTarget && !event.bubbles) return;
      event.currentTarget = current;
      event.eventPhase = atTarget ? 2 : capture ? 1 : 3;
      notify(current, event, capture);
    };
    for (let i = path.length - 1; i >= 0; i--) visit(i, true);
    for (let i = 0; i < path.length; i++) visit(i, false);
    if (retargets) { // Nothing inside a shadow tree stays readable on the event.
      const last = targets[path.length - 1], hidden = shadowsAround(last).length > 0;
      event.target = hidden ? null : last;
      if (related) event.relatedTarget = hidden ? null : retarget(related, document);
    }
    paths.delete(event);
    event.currentTarget = null;
    event.eventPhase = 0;
    event.cancelBubble = event.stopped = false;
    return !event.defaultPrevented;
  }
}
function inlineHandler(target, type) {
  if (type === 'abort' && abortSignals.has(target)) return null; // Registered in listener order by onabort.
  // window.onerror takes other arguments, so report() calls it.
  if (target === window && type === 'error') return null;
  const own = target['on' + type];
  if (typeof own === 'function') return own;
  // The property getter has already checked for the corresponding attribute.
  if (own === null && target !== window) return null;
  const element = target === window && type === 'load' ? document.body : target;
  if (handlers.get(element)?.has('on' + type)) return null; // Set to null by the page.
  const code = element instanceof Element ? element.getAttribute('on' + type) : null;
  return code === null ? null : new Function('event', code);
}
// Event handler properties. Libraries look for them with `in` to learn which events an element has.
const HANDLED = `abort animationcancel animationend animationiteration animationstart auxclick beforeinput blur cancel canplay
  change click close contextmenu copy cut dblclick drag dragend dragenter dragleave dragover dragstart drop error focus input
  invalid keydown keypress keyup load mousedown mouseenter mouseleave mousemove mouseout mouseover mouseup paste pause play
  pointercancel pointerdown pointerenter pointerleave pointermove pointerout pointerover pointerup reset resize scroll select
  submit toggle transitioncancel transitionend transitionrun transitionstart wheel`.split(/\s+/);
const handlers = new WeakMap(); // The handlers that scripts set, by property name, for each target.
const compiled = new WeakMap(); // The last handler made from each attribute, so that reading it twice gives one function.
const defineHandlers = Type => {
  for (const type of HANDLED) {
    const name = 'on' + type;
    Object.defineProperty(Type.prototype, name, {
      configurable: true, enumerable: true,
      get() {
        const own = handlers.get(this);
        if (own?.has(name)) return own.get(name);
        if (!(this instanceof Element)) return null;
        let made = compiled.get(this);
        if (made?.has(name)) return made.get(name);
        const code = this.getAttribute(name);
        if (!made) compiled.set(this, made = new Map());
        if (code === null) { made.set(name, null); return null; }
        let handler = null;
        try { handler = new Function('event', code); } catch (e) { report(e); }
        made.set(name, handler);
        return handler;
      },
      set(value) {
        if (typeof value === 'function') anyListeners = true;
        if (!handlers.has(this)) handlers.set(this, new Map());
        handlers.get(this).set(name, typeof value === 'function' ? value : null);
      },
    });
  }
};
function notify(target, event, capture) {
  const attempt = f => { try { return f(); } catch (e) { report(e); } };
  if (!capture) {
    const handler = attempt(() => inlineHandler(target, event.type));
    if (handler && attempt(() => handler.call(target, event)) === false) event.preventDefault();
  }
  const list = listeners.get(target);
  if (!list?.length) return;
  for (const l of list.slice()) {
    if (event.stopped) return;
    if (l.removed || l.type !== event.type || l.capture !== capture) continue;
    if (l.once) target.removeEventListener(l.type, l.callback, l.capture);
    if (l.passive) passiveEvents.add(event);
    try {
      attempt(() => typeof l.callback === 'function' ? l.callback.call(target, event) : l.callback.handleEvent(event));
    } finally {
      if (l.passive) passiveEvents.delete(event);
    }
  }
}

// Lists are snapshots taken when they are read, not live collections.
class NodeList extends Array {
  static get [Symbol.species]() { return Array; }
  item(i) { return this[i] ?? null; }
}
const listOf = nodes => { const list = new NodeList(); for (const n of nodes) list.push(n); return list; };

const KEY = Symbol('node');
let idOf;
const wrapAs = (id, Type) => {
  const node = new Type(KEY, id);
  wrappers[id] = node;
  return node;
};
const wrap = id => {
  if (id === null) return null;
  const node = wrappers[id];
  if (node) return node;
  const tag = tagOf(id);
  if (tag && foreign) return makeElement(id, spaceOf(id), tag);
  return wrapAs(id, tag ? ELEMENTS[tag] ?? HTMLElement : { 3: Text, 8: Comment, 9: Document, 11: DocumentFragment }[typeOf(id)]);
};

// Blood keeps lowercase names and no namespaces. An element's wrapper lives as long as the page, so it
// remembers both from the moment it is made, wherever the element moves later.
const HTML = 'http://www.w3.org/1999/xhtml', SVG = 'http://www.w3.org/2000/svg', MATHML = 'http://www.w3.org/1998/Math/MathML';
const XLINK = 'http://www.w3.org/1999/xlink', XML = 'http://www.w3.org/XML/1998/namespace', XMLNS = 'http://www.w3.org/2000/xmlns/';
const MARKUP_WITH_FOREIGN = /<(svg|math)[\s/>]/i;
let foreign = false; // Whether the page may have elements outside the HTML namespace. Most have none.
/** The namespace of an element without a wrapper, by the rules of the HTML parser. */
const spaceOf = id => {
  for (let at = id; at !== null; at = call('parent', at)) {
    const tag = tagOf(at);
    if (at !== id) {
      if (/^(foreignobject|desc|title|annotation-xml|m[inos]|mtext)$/.test(tag)) return HTML;
      const known = wrappers[at];
      if (known instanceof Element) return known.namespaceURI === SVG || known.namespaceURI === MATHML ? known.namespaceURI : HTML;
    }
    if (tag === 'svg') return SVG;
    if (tag === 'math') return MATHML;
  }
  return HTML;
};
/** Makes the wrapper of an element. `name` is its qualified name in the case it was given. */
const makeElement = (id, space, name) => {
  const Type = space === HTML ? ELEMENTS[name] ?? HTMLElement : space === SVG ? SVG_ELEMENTS[name] ?? SVGElement
    : space === MATHML ? MathMLElement : Element;
  const element = wrapAs(id, Type);
  if (space !== HTML || name !== lower(name) || name.includes(':')) nameElement(element, space, name);
  return element;
};
/** Checks a namespace and a qualified name as createElementNS and setAttributeNS do. */
const NAME_START = String.raw`[A-Za-z_\u0080-\uffff]`, NAME_PART = `${NAME_START}[-.\\w\\u00b7\\u0080-\\uffff]*`;
const QUALIFIED = new RegExp(`^(?:(${NAME_PART}):)?${NAME_PART}$`);
const checkName = (space, name) => {
  space = space === null || space === undefined || space === '' ? null : `${space}`;
  name = `${name}`;
  const match = QUALIFIED.exec(name);
  if (!match) throw new DOMException('invalid qualified name', 'InvalidCharacterError');
  const [, prefix] = match, xmlns = name === 'xmlns' || prefix === 'xmlns';
  if (prefix !== undefined && space === null || prefix === 'xml' && space !== XML || xmlns !== (space === XMLNS)) {
    throw new DOMException('the prefix does not fit the namespace', 'NamespaceError');
  }
  return [space, name];
};

// Queries work on indexes and only wrap what they return, because each `dom` call is costly.
// An index keeps its type for good, so types are remembered: an element's tag or another node's number.
const types = [];
const typeOf = id => types[id] ?? learnTypes(id);
// Nodes that were parsed together are mostly read together, so one call brings the types of several.
const learnTypes = id => {
  call('types', id).split(' ').forEach((type, i) => { types[id + i] ??= /^\d/.test(type) ? +type : type; });
  return types[id];
};
const tagOf = id => { const type = typeOf(id); return typeof type === 'string' ? type : ''; };
// Blood replaces lone surrogates, so only a plain tag is sure to be stored as given.
const PLAIN_TAG = /^[a-z][\w-]*$/;
const learnTag = (id, tag) => { if (PLAIN_TAG.test(tag)) types[id] = tag; return id; };
// The class of each element read since its last change. setAttribute and removeAttribute are the
// only ways to change an attribute, and both forget it here.
const classes = [];
const attrOf = (id, name) => {
  if (name !== 'class') return call('attr', id, 0, NONE, name);
  const known = classes[id];
  return known !== undefined ? known : classes[id] = call('attr', id, 0, NONE, name);
};
const makeNode = (id, type, Type) => { types[id] = type; return wrapAs(id, Type); };
const parentElementOf = id => { const p = call('parent', id); return p !== null && tagOf(p) ? p : null; };
const elementFrom = (id, step) => { while (id !== null && !tagOf(id)) id = call(step, id); return id; };
const besideOf = (id, step) => elementFrom(call(step, id), step);
/** Indexes of all children, in order. */
const childrenOf = id => { const found = call('children', id); return found === '' ? [] : found.split(' ').map(Number); };
const childElementsOf = id => childrenOf(id).filter(tagOf);
const need = node => { if (!(node instanceof Node)) throw new TypeError('argument is not a Node'); return idOf(node); };
/** Visit the matching elements in tree order until visit returns true. With placement,
    Blood prefixes each run of siblings with their parent's index. */
const visitElements = (id, tag, name, placed, visit) => {
  const found = withText(placed ? 'placed' : 'elements', id, tag, name);
  if (found === '') return;
  const parts = found.split(' ');
  const plain = tag !== '*' && PLAIN_TAG.test(tag);
  for (let i = 0; i < parts.length;) {
    const newParent = placed && parts[i][0] === ':';
    if (newParent) i++;
    const n = +parts[i++];
    if (tag === '*') {
      const name = parts[i++];
      types[n] ??= name;
    } else if (plain) types[n] = tag;
    if (visit(n, newParent)) break;
  }
};
const idsIn = (id, tag = '*', name = '') => {
  const ids = [];
  visitElements(id, tag, name, false, n => { ids.push(n); });
  return ids;
};
/** The first of idsIn(id, tag, name), or null. */
const firstIn = (id, tag, name) => {
  const found = withText('find', id, tag, name);
  if (found === '') return null;
  const at = found.indexOf(' ');
  if (at < 0) return learnTag(+found, tag);
  const first = +found.slice(0, at);
  types[first] ??= found.slice(at + 1);
  return first;
};
const elementsIn = (id, tag) => idsIn(id, tag).map(wrap);

// A shadow root is a Fragment that Blood does not connect to its host, so queries, text and HTML
// cannot cross between them. Only these link the two.
const hosts = new Map(); // The host's index for each shadow root's index.
const shadows = new Map(); // The ShadowRoot for each host's index.
const closed = new Set(); // Indexes of closed shadow roots.
let custom = null; // Installed by live/elements.js when the page defines its first custom element.
const templateContents = new Set();
const hostOf = root => root instanceof Node && hosts.has(idOf(root)) ? wrap(hosts.get(idOf(root))) : null;
/** Indexes of the shadow roots around a node, from the inside out. */
const shadowsAround = node => {
  const found = [];
  if (!hosts.size || !(node instanceof Node)) return found;
  for (let root = call('root', idOf(node)); hosts.has(root); root = call('root', hosts.get(root))) found.push(root);
  return found;
};
/** `node` as code at `from` may see it: itself, or the host of a shadow tree that `from` is not in. */
const retarget = (node, from) => {
  const near = shadowsAround(from);
  for (const root of shadowsAround(node)) {
    if (near.includes(root)) break;
    node = wrap(hosts.get(root));
  }
  return node;
};
/** The index of the root reached by going on from each shadow root to its host. */
const topOf = id => {
  let root = call('root', id);
  while (hosts.has(root)) root = call('root', hosts.get(root));
  return root;
};
/** The index of a node that is about to be inserted. */
const movable = node => {
  const id = need(node);
  if (hosts.has(id)) throw new DOMException('a shadow root cannot be inserted', 'HierarchyRequestError');
  return id;
};

class Node extends EventTarget {
  #id;
  static { idOf = node => node.#id; }
  constructor(key, id) {
    if (key !== KEY) throw new TypeError('Illegal constructor');
    super();
    this.#id = id;
  }
  get nodeType() { return tagOf(this.#id) ? 1 : typeOf(this.#id); }
  get nodeName() { return { 3: '#text', 8: '#comment', 9: '#document', 11: '#document-fragment' }[this.nodeType]; }
  get nodeValue() { return null; }
  set nodeValue(_) {}
  get ownerDocument() { return this === document ? null : document; }
  get baseURI() { return document.baseURI; }
  get parentNode() { return wrap(call('parent', this.#id)); }
  get parentElement() { const p = this.parentNode; return p instanceof Element ? p : null; }
  get firstChild() { return wrap(call('first', this.#id)); }
  get lastChild() { return wrap(call('last', this.#id)); }
  get previousSibling() { return wrap(call('prev', this.#id)); }
  get nextSibling() { return wrap(call('next', this.#id)); }
  get childNodes() { return listOf(childrenOf(this.#id).map(wrap)); }
  get isConnected() { return topOf(this.#id) === 0; }
  get textContent() { return this === document ? null : call('textContent', this.#id); }
  set textContent(value) {
    if (this === document) return;
    const text = `${value ?? ''}`;
    const removed = custom?.move(this.#id, null, true);
    withText('setText', this.#id, text);
    removed?.();
  }
  getRootNode(options) { return wrap(options?.composed ? topOf(this.#id) : call('root', this.#id)); }
  hasChildNodes() { return this.firstChild !== null; }
  contains(other) { for (let n = other; n; n = n.parentNode) if (n === this) return true; return false; }
  insertBefore(node, before) {
    const id = movable(node);
    // Blood does not see through shadow roots, so only a page with some needs a walk from here.
    const inserted = !hosts.size ? null : node instanceof DocumentFragment ? node.childNodes : [node];
    if (inserted) for (const root of shadowsAround(this)) {
      const host = wrap(hosts.get(root));
      if (inserted.some(n => n.contains(host))) throw new DOMException('a node cannot contain itself', 'HierarchyRequestError');
    }
    const moved = custom?.move(id, this.#id);
    const scripts = call('insert', this.#id, id, before == null ? NONE : need(before));
    moved?.();
    if (inserted) inserted.forEach(runInserted);
    else if (tagOf(id) === 'script') runInserted(node);
    else if (scripts !== null) scripts.split(' ').map(n => wrap(+n)).forEach(startScript);
    return node;
  }
  appendChild(node) { return this.insertBefore(node, null); }
  removeChild(node) {
    if (need(node) === null || node.parentNode !== this) throw new DOMException('not a child of this node', 'NotFoundError');
    const removed = custom?.move(idOf(node), null);
    call('remove', idOf(node));
    removed?.();
    return node;
  }
  replaceChild(node, old) {
    if (need(old) === null || old.parentNode !== this) throw new DOMException('not a child of this node', 'NotFoundError');
    if (node === old) return old;
    this.insertBefore(node, old);
    return this.removeChild(old);
  }
  cloneNode(deep = false) {
    const made = call('clone', this.#id, deep ? 1 : 0);
    if (foreign) { // A copy has the names of its original, even outside the tree that explains them.
      const from = [this.#id, ...idsIn(this.#id)];
      [made, ...idsIn(made)].forEach((id, i) => {
        const original = wrap(from[i]);
        if (original instanceof Element) makeElement(id, original.namespaceURI, givenName(original));
      });
    }
    const copy = wrap(made);
    const scripts = n => [n, ...elementsIn(idOf(n), 'script')];
    const from = scripts(this);
    scripts(copy).forEach((n, i) => { if (started.has(idOf(from[i]))) started.add(idOf(n)); });
    if (shadows.size) {
      const all = n => [idOf(n), ...idsIn(idOf(n))];
      const originals = all(this);
      all(copy).forEach((id, i) => {
        const root = shadows.get(originals[i]);
        if (root?.clonable) attach(id, root).append(...root.childNodes.map(n => n.cloneNode(true)));
      });
    }
    if (custom && !templateContents.has(topOf(this.#id))) custom.upgradeTree(made);
    return copy;
  }
  append(...nodes) { this.insertBefore(gather(nodes), null); }
  prepend(...nodes) { this.insertBefore(gather(nodes), this.firstChild); }
  replaceChildren(...nodes) {
    const added = gather(nodes);
    const removed = custom?.move(this.#id, null, true);
    call('setText', this.#id); // Removes every child.
    removed?.();
    this.insertBefore(added, null);
  }
  get children() { return listOf(childElementsOf(this.#id).map(wrap)); }
  get childElementCount() { return childElementsOf(this.#id).length; }
  get firstElementChild() { return wrap(elementFrom(call('first', this.#id), 'next')); }
  get lastElementChild() { return wrap(elementFrom(call('last', this.#id), 'prev')); }
  querySelector(selector) {
    if (typeof selector === 'string' && /^#[A-Za-z_][A-Za-z0-9_-]*$/.test(selector)) {
      return wrap(withText('byId', this.#id, selector.slice(1)));
    }
    const list = parseSelector(selector);
    if (list.length === 1) {
      const steps = list[0], { tag, name, tests, id } = steps.at(-1);
      if (steps.length === 1 && id !== null) return wrap(withText('byId', this.#id, id));
      // Check the first candidate before asking Blood for the whole subtree.
      const first = firstIn(this.#id, tag ?? '*', name);
      if (first === null || (steps.length === 1 && !tests.length)) return wrap(first);
      siblings.clear();
      if (matchesFrom(first, steps, steps.length - 1, null, true)) return wrap(first);
    }
    return select(this, list, true)[0] ?? null;
  }
  querySelectorAll(selector) { return select(this, parseSelector(selector), false); }
  getElementsByTagName(tag) { return listOf(elementsIn(this.#id, lower(tag))); }
  getElementsByTagNameNS(space, name) {
    space = space === '' ? null : space;
    return listOf(elementsIn(this.#id, '*').filter(e => (space === '*' || e.namespaceURI === space) && (name === '*' || e.localName === `${name}`)));
  }
  getElementsByClassName(names) {
    const wanted = words(names);
    if (!wanted.length) return listOf([]);
    const matches = id => wanted.every(c => hasWord(attrOf(id, 'class') ?? '', c));
    const [name] = wanted;
    const found = CAN_ASK.test(name) ? idsIn(this.#id, '*', name) : idsIn(this.#id);
    return listOf((wanted.length === 1 && CAN_ASK.test(name) ? found : found.filter(matches)).map(wrap));
  }
  // Shared by elements, text and comments.
  remove() { this.parentNode?.removeChild(this); }
  before(...nodes) { this.parentNode?.insertBefore(gather(nodes), this); }
  after(...nodes) { this.parentNode?.insertBefore(gather(nodes), this.nextSibling); }
  replaceWith(...nodes) {
    const parent = this.parentNode;
    if (!parent) return;
    if (!custom && !nodes.includes(this)) { parent.replaceChild(gather(nodes), this); return; }
    const mark = wrap(withText('comment', 0, ''));
    parent.replaceChild(mark, this);
    parent.replaceChild(gather(nodes), mark);
  }
  get previousElementSibling() { return wrap(besideOf(this.#id, 'prev')); }
  get nextElementSibling() { return wrap(besideOf(this.#id, 'next')); }
}
[['ELEMENT', 1], ['TEXT', 3], ['COMMENT', 8], ['DOCUMENT', 9], ['DOCUMENT_FRAGMENT', 11]].forEach(([name, value]) => {
  Node[name + '_NODE'] = Node.prototype[name + '_NODE'] = value;
});
const gather = nodes => {
  if (nodes.length === 1) return nodes[0] instanceof Node ? nodes[0] : document.createTextNode(nodes[0]);
  const fragment = document.createDocumentFragment();
  for (const n of nodes) {
    const node = n instanceof Node ? n : document.createTextNode(n);
    if (custom) fragment.appendChild(node);
    else call('insert', idOf(fragment), movable(node));
  }
  return fragment;
};
const words = s => `${s}`.split(/[\t\n\f\r ]+/).filter(Boolean);
// Class names Blood can compare. It would see a lone surrogate as U+FFFD.
const CAN_ASK = /^[^\s\ud800-\udfff]+$/;
const isSpace = c => c === 32 || c === 9 || c === 10 || c === 12 || c === 13;
/** Whether `word` is one of the space separated words in `list`. */
const hasWord = (list, word) => {
  if (word === '') return false;
  for (let at = list.indexOf(word); at >= 0; at = list.indexOf(word, at + 1)) {
    const end = at + word.length;
    if ((at === 0 || isSpace(list.charCodeAt(at - 1))) && (end === list.length || isSpace(list.charCodeAt(end)))) {
      return !/[\t\n\f\r ]/.test(word);
    }
  }
  return false;
};

class CharacterData extends Node {
  get data() { return call('data', idOf(this)); }
  set data(value) { withText('setData', idOf(this), value ?? ''); }
  get nodeValue() { return this.data; }
  set nodeValue(value) { this.data = value; }
  get textContent() { return this.data; }
  set textContent(value) { this.data = value; }
  get length() { return this.data.length; }
}
class Text extends CharacterData {}
class Comment extends CharacterData {}
class DocumentFragment extends Node {
  constructor(key, id) { super(KEY, key === KEY ? id : call('fragment')); }
  getElementById(id) { return wrap(withText('byId', idOf(this), id)); }
}
class ShadowRoot extends DocumentFragment {
  #init;
  constructor(key, id, init) {
    if (key !== KEY) throw new TypeError('Illegal constructor');
    super(key, id);
    this.#init = init;
  }
  get host() { return hostOf(this); }
  get mode() { return this.#init.mode; }
  get delegatesFocus() { return this.#init.delegatesFocus; }
  get slotAssignment() { return this.#init.slotAssignment; }
  get clonable() { return this.#init.clonable; }
  get serializable() { return this.#init.serializable; }
  get innerHTML() { return call('inner', idOf(this)); }
  set innerHTML(html) { this.replaceChildren(parseInto(this, `${html ?? ''}`)); }
  cloneNode() { throw new DOMException('a shadow root cannot be cloned', 'NotSupportedError'); }
}
// The elements that may have a shadow root: these, and any with a valid custom element name.
const HOST = /^(article|aside|blockquote|body|div|footer|h[1-6]|header|main|nav|p|section|span)$/;
const NOT_CUSTOM = /^(annotation-xml|color-profile|font-face(-src|-uri|-format|-name)?|missing-glyph)$/;
const CUSTOM_NAME = /^[a-z][-.0-9_a-z\u00b7\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u037d\u037f-\u1fff\u200c-\u200d\u203f-\u2040\u2070-\u218f\u2c00-\u2fef\u3001-\ud7ff\uf900-\ufdcf\ufdf0-\ufffd\u{10000}-\u{effff}]*$/u;
const customName = name => name.includes('-') && CUSTOM_NAME.test(name) && !NOT_CUSTOM.test(name);
/** Gives the element `host` a shadow root. `init` may be another ShadowRoot. */
function attach(host, init) {
  const { clonable, delegatesFocus, mode, serializable, slotAssignment = 'named' } = init ?? {};
  const settings = { clonable: !!clonable, delegatesFocus: !!delegatesFocus, mode: `${mode}`, serializable: !!serializable, slotAssignment: `${slotAssignment}` };
  if (!/^(open|closed)$/.test(settings.mode)) throw new TypeError("mode must be 'open' or 'closed'");
  if (!/^(named|manual)$/.test(settings.slotAssignment)) throw new TypeError("slotAssignment must be 'named' or 'manual'");
  if (!HOST.test(tagOf(host)) && !customName(tagOf(host))) throw new DOMException('this element cannot have a shadow root', 'NotSupportedError');
  if (shadows.has(host)) throw new DOMException('this element already has a shadow root', 'NotSupportedError');
  const id = call('fragment');
  const root = new ShadowRoot(KEY, id, settings);
  wrappers[id] = root;
  hosts.set(id, host);
  shadows.set(host, root);
  if (settings.mode === 'closed') closed.add(id);
  return root;
}

// Index access for DOMTokenList. The base constructor returns the proxy, so the subclass's private
// fields live on the object that receives method calls.
class IndexedTokens {
  constructor(read) {
    const index = k => typeof k === 'string' && k.length <= 10 && String(k >>> 0) === k && +k < NONE;
    const present = k => index(k) && +k < read().length;
    return new Proxy(this, {
      get(target, k, receiver) {
        if (index(k)) {
          const tokens = read();
          if (+k < tokens.length) return tokens[k];
        }
        return Reflect.get(target, k, receiver);
      },
      has: (target, k) => present(k) || Reflect.has(target, k),
      ownKeys: target => Object.keys(read()).concat(Reflect.ownKeys(target)),
      getOwnPropertyDescriptor(target, k) {
        if (!present(k)) return Reflect.getOwnPropertyDescriptor(target, k);
        return { value: read()[k], enumerable: true, configurable: true, writable: false };
      },
      set: (target, k, v, receiver) => !index(k) && Reflect.set(target, k, v, receiver),
      defineProperty: (target, k, d) => !index(k) && Reflect.defineProperty(target, k, d),
      deleteProperty: (target, k) => !present(k) && Reflect.deleteProperty(target, k),
      preventExtensions: () => false
    });
  }
}

class DOMTokenList extends IndexedTokens {
  #element; #raw; #items;
  constructor(element) {
    super(() => this.#tokens);
    this.#element = element;
  }
  // The ordered set of tokens, rebuilt only when the class attribute text changes.
  get #tokens() {
    const text = this.#text;
    if (text !== this.#raw) {
      this.#items = [...new Set(words(text))];
      this.#raw = text;
    }
    return this.#items;
  }
  // Not through className, which is an object on SVG elements.
  get #text() { return attrOf(idOf(this.#element), 'class') ?? ''; }
  set #text(value) { this.#element.setAttribute('class', value); }
  #edit(change) {
    const list = new Set(words(this.#text));
    const result = change(list);
    this.#text = [...list].join(' ');
    return result;
  }
  #check(names) {
    for (const n of names) if (!/^[^\t\n\f\r ]+$/.test(n)) throw new DOMException('invalid token', 'InvalidCharacterError');
  }
  get length() { return this.#tokens.length; }
  get value() { return this.#text; }
  set value(v) { this.#text = v; }
  item(i) {
    if (!arguments.length) throw new TypeError('item requires an index');
    const n = i >>> 0, tokens = this.#tokens;
    return n < tokens.length ? tokens[n] : null;
  }
  contains(name) { return hasWord(attrOf(idOf(this.#element), 'class') ?? '', `${name}`); }
  add(...names) { this.#check(names); this.#edit(l => names.forEach(n => l.add(`${n}`))); }
  remove(...names) { this.#check(names); if (this.#element.hasAttribute('class')) this.#edit(l => names.forEach(n => l.delete(`${n}`))); }
  toggle(name, force) {
    this.#check([name]);
    const has = this.contains(name);
    const want = force === undefined ? !has : !!force;
    if (want !== has) { if (want) this.add(name); else this.remove(name); }
    return want;
  }
  replace(old, name) {
    this.#check([old, name]);
    if (!this.contains(old)) return false;
    this.#text = [...new Set(words(this.#text).map(n => n === `${old}` ? `${name}` : n))].join(' ');
    return true;
  }
  toString() { return this.value; }
}
// Array iteration reads the live length and indexed properties at each step, so a callback that
// edits the class attribute is seen by the rest of the walk, as in a browser.
for (const key of ['keys', 'values', 'entries', 'forEach', Symbol.iterator]) {
  Object.defineProperty(DOMTokenList.prototype, key, { value: Array.prototype[key], configurable: true, writable: true });
}

// Inline styles only. Declarations are kept as written, there is no cascade or validation.
const styleOf = element => {
  const read = () => {
    const found = new Map();
    for (const part of (element.getAttribute('style') ?? '').match(/(?:[^;"'(]|"[^"]*"|'[^']*'|\([^)]*\)|["'(])+/g) ?? []) {
      const at = part.indexOf(':');
      if (at > 0) found.set(part.slice(0, at).trim(), part.slice(at + 1).trim());
    }
    return found;
  };
  const write = map => element.setAttribute('style', [...map].map(([k, v]) => `${k}: ${v};`).join(' '));
  const name = key => key === 'cssFloat' ? 'float' : key.startsWith('--') ? key : kebab(key);
  const get = key => (read().get(key) ?? '').replace(/\s*!important$/, '');
  const set = (key, value, priority) => {
    const map = read();
    if (value == null || `${value}` === '') map.delete(key);
    else map.set(key, `${value}`.trim() + (priority ? ' !important' : ''));
    write(map);
  };
  const methods = {
    getPropertyValue: key => get(`${key}`),
    setProperty: (key, value, priority) => set(`${key}`, value, priority),
    removeProperty: key => { const old = get(`${key}`); set(`${key}`, ''); return old; },
  };
  return new Proxy({}, {
    get: (_, key) => typeof key === 'symbol' ? undefined : key === 'cssText' ? element.getAttribute('style') ?? ''
      : key === 'length' ? read().size : Object.hasOwn(methods, key) ? methods[key] : get(name(key)),
    set: (_, key, value) => {
      if (key === 'cssText') element.setAttribute('style', value); else set(name(`${String(key)}`), value);
      return true;
    },
    has: () => true,
  });
};
const datasetOf = element => {
  const name = key => 'data-' + kebab(String(key));
  const keys = () => element.getAttributeNames().filter(n => n.startsWith('data-'))
    .map(n => n.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase()));
  const get = key => typeof key === 'symbol' ? undefined : element.getAttribute(name(key)) ?? undefined;
  return new Proxy({}, {
    get: (_, key) => get(key),
    set: (_, key, value) => { element.setAttribute(name(key), value); return true; },
    has: (_, key) => get(key) !== undefined,
    deleteProperty: (_, key) => { element.removeAttribute(name(key)); return true; },
    ownKeys: keys,
    getOwnPropertyDescriptor: (_, key) => {
      const value = get(key);
      return value === undefined ? undefined : { value, writable: true, enumerable: true, configurable: true };
    },
  });
};

const parseInto = (element, html) => {
  // Script and style hold raw text, title and textarea hold text without tags.
  const around = element instanceof SVGElement && lower(element.localName) !== 'foreignobject' ? 'svg' : element instanceof MathMLElement ? 'math' : '';
  if (around || MARKUP_WITH_FOREIGN.test(html)) foreign = true;
  let fragment;
  if (/^(script|style)$/.test(element.localName)) fragment = gather(html === '' ? [] : [html]);
  else if (around) { // Only inside such an element does the parser read its children as SVG or MathML.
    fragment = wrap(withText('parse', 0, `<${around}>${html}</${around}>`));
    const outer = fragment.firstChild;
    outer.replaceWith(...outer.childNodes);
  } else fragment = wrap(withText('parse', 0, html));
  elementsIn(idOf(fragment), 'script').forEach(s => started.add(idOf(s)));
  if (custom && !(element instanceof HTMLTemplateElement) && !element.isConnected) custom.upgradeTree(idOf(fragment));
  return fragment;
};
// Pages use few different names, so each is checked and changed to lowercase once.
const attributeNames = new Map();
const attributeName = given => {
  const known = attributeNames.get(given);
  if (known !== undefined) return known;
  if (!/^[^\s"'<>/=\0]+$/.test(given)) throw new DOMException('invalid attribute name', 'InvalidCharacterError');
  const name = lower(given);
  if (attributeNames.size < 1000) attributeNames.set(given, name);
  return name;
};
const plainTags = new Map(); // The lowercase form of each plain tag given to createElement.
const elementDetails = (space, name) => ({ space, name, spaces: null, classList: null, style: null, dataset: null });
const plainHTML = Object.freeze(elementDetails(HTML, null));
let nameElement, givenName, attributeSpace;
class Element extends Node {
  // Most HTML elements need only their node index. Allocate the rest on first use.
  #details = plainHTML;
  get #own() {
    if (this.#details === plainHTML) this.#details = elementDetails(HTML, null);
    return this.#details;
  }
  static {
    nameElement = (element, space, name) => { element.#details = elementDetails(space, name); };
    givenName = element => element.#details.name ?? tagOf(idOf(element));
    attributeSpace = (element, name) => {
      const known = element.#details.spaces?.get(name);
      if (known !== undefined || element.#details.space === HTML) return known ?? null;
      // The parser gives these prefixes a namespace on SVG and MathML elements.
      return name === 'xmlns' || name.startsWith('xmlns:') ? XMLNS : /^xlink:/.test(name) ? XLINK : /^xml:/.test(name) ? XML : null;
    };
  }
  get tagName() { const name = givenName(this); return this.#details.space === HTML ? name.toUpperCase() : name; }
  get nodeName() { return this.tagName; }
  get localName() { const { name } = this.#details; return name === null ? tagOf(idOf(this)) : name.slice(name.indexOf(':') + 1); }
  get prefix() { const { name } = this.#details; return name?.includes(':') ? name.slice(0, name.indexOf(':')) : null; }
  get namespaceURI() { return this.#details.space; }
  getAttribute(name) { return attrOf(idOf(this), lower(name)); }
  setAttribute(name, value) {
    this.#setAttribute(name, value);
  }
  #setAttribute(name, value, space) {
    name = attributeName(`${name}`);
    value = `${value}`; // This can run page code, so it comes before the cached class is dropped.
    if (name === 'class') classes[idOf(this)] = undefined;
    if (name.startsWith('on')) { handlers.get(this)?.delete(name); compiled.get(this)?.delete(name); }
    const changed = custom?.attribute(this, name, space ?? attributeSpace(this, name));
    if (space != null) (this.#own.spaces ??= new Map()).set(name, space);
    call('setAttr', idOf(this), 0, NONE, name, value);
    changed?.(value);
  }
  removeAttribute(name) {
    name = lower(name);
    if (name === 'class') classes[idOf(this)] = undefined;
    if (name.startsWith('on')) { handlers.get(this)?.delete(name); compiled.get(this)?.delete(name); }
    const changed = custom?.attribute(this, name, attributeSpace(this, name));
    call('removeAttr', idOf(this), 0, NONE, name);
    this.#details.spaces?.delete(name);
    changed?.(null);
  }
  setAttributeNS(space, name, value) {
    [space, name] = checkName(space, name);
    const local = name.slice(name.indexOf(':') + 1);
    // One attribute per namespace and local name. The first prefix stays.
    name = this.#named(space, local) ?? lower(name);
    this.#setAttribute(name, value, space);
  }
  /** The stored name of the attribute with this namespace and local name, or undefined. */
  #named(space, local) {
    space = space === '' ? null : space ?? null;
    local = lower(local);
    return this.getAttributeNames().find(name => {
      const known = attributeSpace(this, name);
      return known === space && (known === null ? name : name.slice(name.indexOf(':') + 1)) === local;
    });
  }
  getAttributeNS(space, local) { const name = this.#named(space, local); return name === undefined ? null : this.getAttribute(name); }
  hasAttributeNS(space, local) { return this.#named(space, local) !== undefined; }
  removeAttributeNS(space, local) { const name = this.#named(space, local); if (name !== undefined) this.removeAttribute(name); }
  hasAttribute(name) { return this.getAttribute(name) !== null; }
  toggleAttribute(name, force = !this.hasAttribute(name)) {
    if (!force) this.removeAttribute(name); else if (!this.hasAttribute(name)) this.setAttribute(name, '');
    return !!force;
  }
  getAttributeNames() { return call('attrNames', idOf(this)).split('\n').filter(Boolean); }
  get attributes() { return listOf(this.getAttributeNames().map(name => {
    const namespaceURI = attributeSpace(this, name), at = namespaceURI === null ? -1 : name.indexOf(':');
    return { name, value: this.getAttribute(name), namespaceURI, prefix: at < 0 ? null : name.slice(0, at), localName: name.slice(at + 1) };
  })); }
  get classList() { return this.#own.classList ??= new DOMTokenList(this); }
  set classList(value) { this.className = value; }
  get style() { return this.#own.style ??= styleOf(this); }
  set style(value) { this.setAttribute('style', value); }
  get dataset() { return this.#own.dataset ??= datasetOf(this); }
  attachShadow(init) { return attach(idOf(this), init); }
  get shadowRoot() { const root = shadows.get(idOf(this)); return root && !closed.has(idOf(root)) ? root : null; }
  get innerHTML() { return call('inner', idOf(this)); }
  set innerHTML(html) {
    const fragment = parseInto(this, `${html ?? ''}`);
    (this instanceof HTMLTemplateElement ? this.content : this).replaceChildren(fragment);
  }
  get outerHTML() { return call('outer', idOf(this)); }
  set outerHTML(html) { if (this.parentNode) this.replaceWith(parseInto(this.parentNode, `${html ?? ''}`)); }
  insertAdjacentHTML(place, html) {
    this.#adjacent(place, parseInto(/^(before|after)begin$|end$/i.test(place) ? this : this.parentNode ?? this, `${html}`));
  }
  insertAdjacentElement(place, element) { need(element); this.#adjacent(place, element); return element; }
  insertAdjacentText(place, text) { this.#adjacent(place, document.createTextNode(text)); }
  #adjacent(place, node) {
    const move = { beforebegin: 'before', afterbegin: 'prepend', beforeend: 'append', afterend: 'after' }[lower(place)];
    if (!move) throw new DOMException('unknown position', 'SyntaxError');
    this[move](node);
  }
  matches(selector) {
    const list = parseSelector(selector);
    siblings.clear();
    return matchesAny(idOf(this), list);
  }
  closest(selector) {
    const list = parseSelector(selector);
    siblings.clear();
    let id = idOf(this);
    while (id !== null && !matchesAny(id, list)) id = parentElementOf(id);
    return wrap(id);
  }
  click() { this.dispatchEvent(new Event('click', { bubbles: true, cancelable: true, composed: true })); }
}
class HTMLElement extends Element {
  constructor(key, id) {
    if (key === KEY) super(key, id);
    else if (custom) return custom.construct(new.target);
    else throw new TypeError('Illegal constructor');
  }
  get innerText() { return this.textContent; }
  set innerText(value) { this.textContent = value; }
}
class SVGElement extends Element {
  // Read-only here. Pages set the attribute.
  get className() { const baseVal = asText(this, 'class'); return Object.freeze({ baseVal, animVal: baseVal }); }
  get ownerSVGElement() {
    for (let e = this.parentElement; e instanceof SVGElement; e = e.parentElement) if (e.localName === 'svg') return e;
    return null;
  }
}
class SVGSVGElement extends SVGElement {}
class SVGScriptElement extends SVGElement {
  get text() { return this.textContent; }
}
class MathMLElement extends Element {}
const SVG_ELEMENTS = { __proto__: null, svg: SVGSVGElement, script: SVGScriptElement };
defineHandlers(HTMLElement);
defineHandlers(SVGElement);
defineHandlers(MathMLElement);

const reflect = (Type, names, get, set) => {
  for (const [property, attribute = lower(property)] of names.map(n => [n].flat())) {
    Object.defineProperty(Type.prototype, property, {
      configurable: true, enumerable: true,
      get() { return get(this, attribute); },
      set(value) { set(this, attribute, value); },
    });
  }
};
const setText = (e, name, value) => e.setAttribute(name, value);
const asText = (e, name) => e.getAttribute(name) ?? '';
const asUrl = (e, name) => { const v = e.getAttribute(name); return v === null ? '' : withText('resolve', 0, e.baseURI, v.trim()); };
reflect(Element, ['id', ['className', 'class'], 'slot'], asText, setText);
reflect(HTMLElement, ['title', 'lang', 'dir', 'name', 'type', 'alt', 'rel', 'target', 'placeholder', 'content', 'media',
  ['htmlFor', 'for'], 'role'], asText, setText);
reflect(HTMLElement, ['href', 'src', 'action'], asUrl, setText);
reflect(HTMLElement, ['hidden', 'disabled', 'required', 'readOnly', 'multiple', 'async', 'defer', 'open'],
  (e, name) => e.hasAttribute(name), (e, name, value) => e.toggleAttribute(name, !!value));

// A missing or unknown type reads as the default. The attribute keeps what the page wrote.
const reflectType = (Type, names, fallback) => reflect(Type, ['type'], e => {
  const type = lower(asText(e, 'type'));
  return names.includes(type) ? type : fallback;
}, setText);

// As in browsers, a value or checked state set by a script does not change the HTML.
const userEdited = new WeakSet();
let inputChecked, optionSelected; // For :checked, whatever a page does to the properties.
class HTMLInputElement extends HTMLElement {
  #value = null; #checked = null;
  static { inputChecked = e => e.#checked ?? e.hasAttribute('checked'); }
  get value() { return this.#value ?? this.getAttribute('value') ?? (/^(checkbox|radio)$/i.test(this.type) ? 'on' : ''); }
  set value(v) { this.#value = `${v ?? ''}`; userEdited.delete(this); }
  get defaultValue() { return asText(this, 'value'); }
  set defaultValue(v) { this.setAttribute('value', v); }
  get checked() { return inputChecked(this); }
  set checked(v) { this.#checked = !!v; }
}
reflectType(HTMLInputElement, ['hidden', 'text', 'search', 'tel', 'url', 'email', 'password', 'date', 'month', 'week', 'time',
  'datetime-local', 'number', 'range', 'color', 'checkbox', 'radio', 'file', 'submit', 'image', 'reset', 'button'], 'text');
class HTMLTextAreaElement extends HTMLElement {
  #value = null;
  get type() { return 'textarea'; }
  get value() { return this.#value ?? this.textContent; }
  set value(v) { this.#value = `${v ?? ''}`; userEdited.delete(this); }
}
class HTMLOptionElement extends HTMLElement {
  #selected = null;
  static { optionSelected = e => e.#selected ?? e.hasAttribute('selected'); }
  get text() { return words(this.textContent).join(' '); }
  get value() { return this.getAttribute('value') ?? this.text; }
  set value(v) { this.setAttribute('value', v); }
  get selected() { return optionSelected(this); }
  set selected(v) { this.#selected = !!v; }
}
class HTMLSelectElement extends HTMLElement {
  get type() { return this.multiple ? 'select-multiple' : 'select-one'; }
  get options() { return this.getElementsByTagName('option'); }
  get selectedIndex() {
    const at = this.options.findLastIndex(o => o.selected);
    return at < 0 && !this.multiple && this.options.length ? 0 : at;
  }
  set selectedIndex(i) { this.options.forEach((o, at) => { o.selected = at === i; }); }
  get value() { return this.options[this.selectedIndex]?.value ?? ''; }
  set value(v) { this.selectedIndex = this.options.findIndex(o => o.value === `${v}`); }
}
class HTMLButtonElement extends HTMLElement {
  get value() { return asText(this, 'value'); }
  set value(v) { this.setAttribute('value', v); }
}
reflectType(HTMLButtonElement, ['submit', 'reset', 'button'], 'submit');
class HTMLTemplateElement extends HTMLElement {
  get content() {
    const id = call('content', idOf(this));
    templateContents.add(id);
    return wrap(id);
  }
}
class HTMLScriptElement extends HTMLElement {
  get text() { return this.textContent; }
  set text(value) { this.textContent = value; }
}
/** Frames are never loaded, so there is no window or document inside. */
class HTMLIFrameElement extends HTMLElement {
  get contentWindow() { return null; }
  get contentDocument() { return null; }
  getSVGDocument() { return null; }
}
reflect(HTMLIFrameElement, ['srcdoc', 'width', 'height', 'allow', 'loading', 'referrerPolicy'], asText, setText);
reflect(HTMLIFrameElement, ['allowFullscreen'], (e, name) => e.hasAttribute(name), (e, name, value) => e.toggleAttribute(name, !!value));
const ELEMENTS = {
  __proto__: null, input: HTMLInputElement, textarea: HTMLTextAreaElement, option: HTMLOptionElement,
  select: HTMLSelectElement, button: HTMLButtonElement, template: HTMLTemplateElement, script: HTMLScriptElement,
  iframe: HTMLIFrameElement,
};

let currentScript = null;
let readyState = 'loading';
class Document extends Node {
  get documentElement() { return this.children[0] ?? null; }
  get head() { return this.documentElement?.children.find(e => e.localName === 'head') ?? null; }
  get body() { return this.documentElement?.children.find(e => e.localName === 'body') ?? null; }
  get title() { return words(this.querySelector('title')?.textContent ?? '').join(' '); }
  set title(value) {
    let title = this.querySelector('title');
    if (!title) this.head?.append(title = this.createElement('title'));
    if (title) title.textContent = value;
  }
  get URL() { return documentUrl; }
  get documentURI() { return this.URL; }
  get baseURI() {
    const href = elementsIn(0, 'base').map(e => e.getAttribute('href')).find(h => h !== null);
    return href === undefined ? this.URL : withText('resolve', 0, this.URL, href.trim());
  }
  get location() { return location; }
  get defaultView() { return window; }
  get readyState() { return readyState; }
  get currentScript() { return currentScript; }
  get activeElement() { return this.body; }
  get compatMode() { return 'CSS1Compat'; }
  get characterSet() { return 'UTF-8'; }
  get contentType() { return 'text/html'; }
  get forms() { return this.getElementsByTagName('form'); }
  get images() { return this.getElementsByTagName('img'); }
  get scripts() { return this.getElementsByTagName('script'); }
  get links() { return this.querySelectorAll('a[href], area[href]'); }
  getElementById(id) { return wrap(withText('byId', 0, id)); }
  getElementsByName(name) { return listOf(elementsIn(0).filter(e => e.getAttribute('name') === `${name}`)); }
  createElement(tag) {
    tag = `${tag}`;
    const known = plainTags.get(tag);
    if (known !== undefined) {
      const id = call('element', 0, 0, NONE, known.name);
      types[id] = known.name;
      return wrapAs(id, known.Type);
    }
    const given = tag;
    if (!/^[A-Za-z][^\s/>\0]*$/.test(tag)) throw new DOMException('invalid tag name', 'InvalidCharacterError');
    tag = lower(tag);
    if (tag.includes('-')) {
      const node = custom?.create(tag);
      if (node) return node;
    } else if (PLAIN_TAG.test(tag) && plainTags.size < 1000) plainTags.set(given, { name: tag, Type: ELEMENTS[tag] ?? HTMLElement });
    return makeElement(learnTag(withText('element', 0, tag), tag), HTML, tag);
  }
  createElementNS(space, name) {
    [space, name] = checkName(space, name);
    if (space !== HTML) foreign = true;
    else if (custom) {
      const node = custom.create(name);
      if (node) return node;
    }
    const tag = lower(name);
    return makeElement(learnTag(withText('element', 0, tag), tag), space, name);
  }
  createTextNode(text) { return makeNode(withText('text', 0, text), 3, Text); }
  createComment(text) { return makeNode(withText('comment', 0, text), 8, Comment); }
  createDocumentFragment() { return makeNode(call('fragment'), 11, DocumentFragment); }
  importNode(node, deep) {
    const copy = node.cloneNode(deep);
    if (custom && templateContents.has(topOf(idOf(node)))) custom.upgradeTree(idOf(copy));
    return copy;
  }
  createEvent() { throw new DOMException('use the Event constructor', 'NotSupportedError'); }
}

// Selectors: type, *, id, class, attribute, the pseudo-classes below and all four combinators.
const NAME = String.raw`(?:[-\w\u0080-\uffff]|\\[0-9a-fA-F]{1,6}\s?|\\[^])+`;
const TOKEN = new RegExp(String.raw`([#.]?)(${NAME})|(\*)|\[\s*(${NAME})\s*(?:([~|^$*]?=)\s*(?:"((?:[^"\\]|\\[^])*)"|'((?:[^'\\]|\\[^])*)'|(${NAME}))\s*([iIsS])?\s*)?\]|:(${NAME})(\()?`, 'y');
// Decodes CSS escapes. Hex past U+10FFFF, NUL and surrogates become U+FFFD, as CSS specifies.
const plain = s => s.replace(/\\(?:([0-9a-fA-F]{1,6})\s?|([^]))/g, (_, hex, c) => {
  if (!hex) return c;
  const n = parseInt(hex, 16);
  return String.fromCodePoint(!n || n > 0x10ffff || (n >= 0xd800 && n <= 0xdfff) ? 0xfffd : n);
});
// CSS.escape: the CSSOM algorithm. Its output parses back to the same text through plain().
const CSS = {
  [Symbol.toStringTag]: 'CSS',
  escape(value) {
    if (!arguments.length) throw new TypeError('CSS.escape requires a string');
    const s = `${value}`;
    if (s === '-') return '\\-';
    return s.replace(/^[0-9]|(?<=^-)[0-9]|[^\w\u0080-\uffff-]/g, c => {
      const n = c.charCodeAt(0);
      if (!n) return '\ufffd';
      if (n < 32 || n === 127 || (n >= 48 && n <= 57)) return `\\${n.toString(16)} `;
      return `\\${c}`;
    });
  },
};
// Removes surrounding white space, except a trailing space that an odd run of backslashes escapes.
const trimSelector = s => {
  let end = s.length;
  while (end > 0 && /\s/.test(s[end - 1])) {
    let slashes = 0;
    for (let i = end - 2; i >= 0 && s[i] === '\\'; i--) slashes++;
    if (slashes % 2) break;
    end--;
  }
  return s.slice(0, end).trimStart();
};
const nth = formula => {
  const m = /^\s*(?:(even)|(odd)|([+-]?\d*)n\s*(?:([+-])\s*(\d+))?|([+-]?\d+))\s*$/i.exec(formula);
  if (!m) return null;
  const a = m[1] || m[2] ? 2 : m[6] ? 0 : /\d/.test(m[3]) ? +m[3] : m[3] === '-' ? -1 : 1;
  const b = m[2] ? 1 : m[6] ? +m[6] : m[5] ? +(m[4] + m[5]) : 0;
  return i => a === 0 ? i === b : (i - b) % a === 0 && (i - b) / a >= 0;
};
// Places among siblings by parent, for the query that is running. Queries run no page code, so
// nothing can move while one uses this. Each public query starts by clearing it.
const siblings = new Map();
const placeOf = id => {
  const parent = call('parent', id);
  if (parent === null) return { first: 1, last: 1, firstOfType: 1, lastOfType: 1 };
  let places = siblings.get(parent);
  if (!places) {
    siblings.set(parent, places = new Map());
    const ids = childElementsOf(parent);
    const seen = new Map(), after = new Map();
    const count = (counts, tag) => { const n = (counts.get(tag) ?? 0) + 1; counts.set(tag, n); return n; };
    ids.forEach((n, i) => places.set(n, { first: i + 1, last: ids.length - i, firstOfType: count(seen, tagOf(n)), lastOfType: 0 }));
    for (let i = ids.length - 1; i >= 0; i--) places.get(ids[i]).lastOfType = count(after, tagOf(ids[i]));
  }
  return places.get(id);
};
const PSEUDO = {
  __proto__: null,
  'first-child': id => besideOf(id, 'prev') === null,
  'last-child': id => besideOf(id, 'next') === null,
  'only-child': id => besideOf(id, 'prev') === null && besideOf(id, 'next') === null,
  'first-of-type': id => placeOf(id).firstOfType === 1,
  'last-of-type': id => placeOf(id).lastOfType === 1,
  empty: id => { for (let n = call('first', id); n !== null; n = call('next', n)) if (typeOf(n) !== 8) return false; return true; },
  root: id => call('parent', id) === 0 && besideOf(id, 'prev') === null,
  checked: id => tagOf(id) === 'input' ? inputChecked(wrap(id)) : tagOf(id) === 'option' && optionSelected(wrap(id)),
  disabled: id => attrOf(id, 'disabled') !== null,
  enabled: id => /^(button|input|select|textarea|option)$/.test(tagOf(id)) && attrOf(id, 'disabled') === null,
};
const nthTest = (formula, place) => { const f = nth(formula); return f && (id => f(placeOf(id)[place])); };
const PSEUDO_CALL = {
  __proto__: null,
  not: s => { const list = parseSelector(s); return id => !matchesAny(id, list); },
  is: s => { const list = parseSelector(s); return id => matchesAny(id, list); },
  has: s => {
    const list = parseSelector(s, true);
    return id => idsIn(/^\s*[+~]/.test(s) ? call('parent', id) ?? id : id).some(d => matchesAny(d, list, id));
  },
  'nth-child': s => nthTest(s, 'first'),
  'nth-last-child': s => nthTest(s, 'last'),
  'nth-of-type': s => nthTest(s, 'firstOfType'),
  'nth-last-of-type': s => nthTest(s, 'lastOfType'),
};
PSEUDO_CALL.where = PSEUDO_CALL.is;
const attributeTest = (name, op, value, flag) => {
  const fold = s => flag && lower(flag) === 'i' ? lower(s) : s;
  const want = fold(value ?? '');
  const test = {
    '=': v => v === want, '~=': v => hasWord(v, want), '|=': v => v === want || v.startsWith(want + '-'),
    '^=': v => want !== '' && v.startsWith(want), '$=': v => want !== '' && v.endsWith(want), '*=': v => want !== '' && v.includes(want),
  }[op] ?? (() => true);
  return id => { const v = attrOf(id, name); return v !== null && test(fold(v)); };
};
const selectors = new Map();
// Returns a list of selectors. Each is a list of { tag, name, tests, link, id }. `name` is a class
// Blood can look for, `link` the combinator before that step, and `id` is set when it is only `#id`. `relative` allows a leading combinator, as :has() does.
function parseSelector(source, relative = false) {
  source = `${source}`;
  const cacheKey = relative + source;
  if (selectors.has(cacheKey)) return selectors.get(cacheKey);
  const bad = () => { throw new DOMException(`'${source}' is not a valid selector`, 'SyntaxError'); };
  const text = trimSelector(source);
  const list = [];
  let steps = [], at = 0, link = relative ? ' ' : null;
  const lead = /[>+~]\s*/y;
  const leading = () => {
    if (!relative) return;
    lead.lastIndex = at;
    const m = lead.exec(text);
    if (m) { link = m[0][0]; at = lead.lastIndex; }
  };
  leading();
  for (;;) {
    const step = { tag: null, name: '', tests: [], link, id: null };
    const from = at;
    for (;;) {
      TOKEN.lastIndex = at;
      const m = TOKEN.exec(text);
      if (!m) break;
      const [all, mark, name, star, attr, op, dq, sq, bare, flag, pseudo, open] = m;
      if ((star || mark === '') && at !== from) bad();
      at += all.length;
      if (star) step.tag = '*';
      else if (mark === '') step.tag = lower(plain(name));
      else if (mark === '#') { const id = plain(name); step.tests.push(e => attrOf(e, 'id') === id); if (all.length === at - from) step.id = id; }
      else if (mark === '.') {
        const c = plain(name);
        if (!step.name && CAN_ASK.test(c)) step.name = c;
        else step.tests.push(e => hasWord(attrOf(e, 'class') ?? '', c));
      }
      else if (attr) step.tests.push(attributeTest(lower(plain(attr)), op, plain(dq ?? sq ?? bare ?? ''), flag));
      else if (open) {
        const start = at;
        let depth = 1, quote = '';
        for (; at < text.length && depth; at++) {
          const c = text[at];
          if (c === '\\') { at++; continue; }
          if (quote) { if (c === quote) quote = ''; }
          else if (c === '"' || c === "'") quote = c;
          else if (c === '(') depth++;
          else if (c === ')') depth--;
        }
        const test = depth ? null : PSEUDO_CALL[lower(pseudo)]?.(text.slice(start, at - 1));
        step.tests.push(test || bad());
      } else step.tests.push(PSEUDO[lower(pseudo)] ?? bad());
    }
    if (at === from) bad();
    if (step.tests.length !== 1 || step.name) step.id = null;
    steps.push(step);
    const gap = /\s*([>+~,])\s*|\s+/y;
    gap.lastIndex = at;
    const m = gap.exec(text);
    if (!m) { if (at !== text.length) bad(); list.push(steps); break; }
    at = gap.lastIndex;
    link = m[1] ?? ' ';
    if (link === ',') { list.push(steps); steps = []; link = relative ? ' ' : null; leading(); }
  }
  if (selectors.size > 1000) selectors.clear();
  selectors.set(cacheKey, list);
  return list;
}
// Matches steps right to left. `scope` is the element a relative selector starts from, or null.
// `named` says that Blood has already found the last step's class.
function matchesFrom(id, steps, i, scope, named = false) {
  const { tag, name, tests, link } = steps[i];
  if (tag && tag !== '*' && tagOf(id) !== tag) return false;
  if (name && !named && !hasWord(attrOf(id, 'class') ?? '', name)) return false;
  for (const test of tests) if (!test(id)) return false;
  if (i === 0 && scope === null) return true;
  const up = link === ' ' || link === '>';
  const once = link === '>' || link === '+';
  for (let n = id; (n = up ? parentElementOf(n) : besideOf(n, 'prev')) !== null;) {
    if (i === 0 ? n === scope : matchesFrom(n, steps, i - 1, scope)) return true;
    if (once) return false;
  }
  return false;
}
function matchesAny(id, list, scope = null) {
  for (const steps of list) if (matchesFrom(id, steps, steps.length - 1, scope)) return true;
  return false;
}
function select(root, list, first) {
  siblings.clear();
  const found = new NodeList();
  // Only elements with the last step's tag and class can match, so ask Blood for just those.
  const one = list.length === 1 ? list[0] : null;
  const last = one?.at(-1);
  const simple = one?.length === 1 && !last.tests.length;
  // Blood already checked the last tag and class. For child and descendant
  // selectors the remaining answer is identical for siblings in this query.
  const byParent = one && !last.tests.length && (last.link === ' ' || last.link === '>');
  let matches;
  visitElements(idOf(root), last?.tag ?? '*', last?.name ?? '', byParent, (id, newParent) => {
    if (byParent) {
      if (newParent) matches = matchesFrom(id, one, one.length - 1, null, true);
    } else if (!one) matches = matchesAny(id, list);
    else matches = simple || matchesFrom(id, one, one.length - 1, null, true);
    if (!matches) return false;
    found[found.length] = wrappers[id] ?? wrap(id);
    return first;
  });
  return found;
}

// Only persistent sessions have a resource loader and module bindings.
const isModule = element => element instanceof HTMLScriptElement && lower(element.type.trim()) === 'module';
let loadModule = null;
const CLASSIC = /^\s*(|(?:text|application)\/(?:x-)?(?:java|ecma)script)\s*$/i;
let scriptNumber = 0;
let loadScript = null; // How live/session.js loads an external script. Without it none are loaded.
function startScript(element) {
  const id = idOf(element);
  // Other namespaces can have elements with this name that hold no script.
  if (!(element instanceof HTMLScriptElement || element instanceof SVGScriptElement)) return;
  if (started.has(id) || !element.isConnected) return;
  const type = element.getAttribute('type') ?? '';
  if (loadModule && isModule(element)) {
    started.add(id);
    loadModule(element);
    return;
  }
  if (loadScript && element instanceof HTMLScriptElement && element.hasAttribute('src') && CLASSIC.test(type)) {
    started.add(id);
    loadScript(element);
    return;
  }
  const external = element.hasAttribute('src') || lower(type.trim()) === 'module';
  if (!external && (!CLASSIC.test(type) || element.text === '')) return;
  started.add(id);
  if (external) {
    element.dispatchEvent(new Event('error'));
    return;
  }
  runElement(element, element.text, `inline-script-${++scriptNumber}`);
}
function runElement(element, source, name) {
  const outer = currentScript;
  currentScript = shadowsAround(element).length ? null : element;
  try {
    runScript(source, name);
  } catch (e) {
    report(e);
  } finally {
    currentScript = outer;
  }
}
function runInserted(node) {
  if (!(node instanceof Element)) return;
  if (node.localName === 'script') startScript(node);
  else if (call('first', idOf(node)) !== null) elementsIn(idOf(node), 'script').forEach(startScript);
  if (shadows.size) for (const id of [idOf(node), ...idsIn(idOf(node))]) shadows.get(id)?.childNodes.forEach(runInserted);
}

// Timers run in due order on a virtual clock, so a page never waits for real time.
let clock = 0, timerId = 0;
const timers = new Map();
const addTimer = (callback, delay, args, repeat) => {
  const wait = Math.max(+delay || 0, repeat ? 1 : 0);
  timers.set(++timerId, { callback, args, due: clock + wait, every: repeat ? wait : 0 });
  return timerId;
};
function nextTimer(limit) {
  let id = 0, timer = null;
  for (const [key, t] of timers) if (!timer || t.due < timer.due) [id, timer] = [key, t];
  if (!timer || timer.due > limit) return false;
  clock = Math.max(clock, timer.due);
  timers.delete(id);
  if (timer.every) timers.set(id, { ...timer, due: clock + timer.every });
  try {
    if (typeof timer.callback === 'function') timer.callback.apply(window, timer.args);
    else runScript(`${timer.callback}`, 'timer');
  } catch (e) { report(e); }
  settle();
  return true;
}

defineHandlers(Document);
const window = globalThis;
const document = makeNode(0, 9, Document);
const urlParts = () => {
  const [, protocol = '', authority = '', pathname = '', search = '', hash = ''] =
    /^([^:/?#]+:)(?:\/\/([^/?#]*))?([^?#]*)(\?[^#]*)?(#[^]*)?$/.exec(documentUrl) ?? [];
  const host = authority.replace(/^.*@/, '');
  const [, hostname = '', port = ''] = /^(.*?)(?::(\d*))?$/.exec(host) ?? [];
  return { href: documentUrl, protocol, host, hostname, port, pathname, search, hash,
    origin: host ? `${protocol}//${host}` : 'null' };
};
const location = { toString() { return this.href; } };
for (const name of Object.keys(urlParts())) {
  Object.defineProperty(location, name, { get: () => urlParts()[name], enumerable: true });
}
Object.freeze(location);
const silent = () => {};
const globals = {
  window, self: window, top: window, parent: window, frames: window, document, location, CSS,
  navigator: Object.freeze({ userAgent: 'ichor/0.1.0', language: 'en-US', languages: Object.freeze(['en-US']), onLine: false }),
  console: Object.fromEntries(['log', 'info', 'warn', 'error', 'debug', 'trace', 'table', 'dir', 'assert', 'group',
    'groupCollapsed', 'groupEnd', 'time', 'timeEnd', 'count'].map(n => [n, silent])),
  performance: { now: () => clock, timeOrigin: 0, mark: silent, measure: silent },
  setTimeout: (f, delay, ...args) => addTimer(f, delay, args, false),
  setInterval: (f, delay, ...args) => addTimer(f, delay, args, true),
  clearTimeout: id => { timers.delete(id); },
  clearInterval: id => { timers.delete(id); },
  requestAnimationFrame: f => addTimer(() => f(clock), 8, [], false),
  cancelAnimationFrame: id => { timers.delete(id); },
  queueMicrotask: f => {
    if (typeof f !== 'function') throw new TypeError('queueMicrotask needs a function');
    Promise.resolve().then(() => { try { f(); } catch (e) { report(e); } });
  },
  reportError: report,
  DOMException, Event, CustomEvent, ErrorEvent, EventTarget, Node, NodeList, CharacterData, Text, Comment,
  DocumentFragment, ShadowRoot, Document, HTMLDocument: Document, Element, HTMLElement, DOMTokenList, HTMLInputElement,
  HTMLTextAreaElement, HTMLOptionElement, HTMLSelectElement, HTMLButtonElement, HTMLTemplateElement, HTMLScriptElement,
  HTMLIFrameElement, SVGElement, SVGSVGElement, SVGScriptElement, MathMLElement,
};
for (const [name, value] of Object.entries(globals)) {
  Object.defineProperty(window, name, { value, writable: !['window', 'document', 'location'].includes(name),
    configurable: false, enumerable: true });
}
for (const name of ['addEventListener', 'removeEventListener', 'dispatchEvent']) {
  const method = EventTarget.prototype[name];
  Object.defineProperty(window, name, { value: (...args) => method.apply(window, args), writable: true, configurable: true });
}
Object.defineProperty(window, 'onerror', { get: () => onerrorHandler, set: f => { onerrorHandler = f; }, configurable: true });

// scripts/build-live puts live/platform.js here, before any page script runs.
//! live/platform.js

const failFast = () => { if (failures.length) throw failures[0]; };
const asResult = value => {
  if (typeof value === 'string') return value;
  if (typeof value === 'bigint') return `${value}`;
  return JSON.stringify(value) ?? 'null';
};

let savedInstallModules;
const bindPage = url => {
  pageUrl = url;
  documentUrl = url || 'about:blank';
  born = globals.performance.timeOrigin = Date.now();
  const flags = call('flags');
  foreign = !!(flags & 1);
  hasOnAttr = !!(flags & 2);
  hasScript = !!(flags & 4);
  hasAutofocus = !!(flags & 8);
  for (const init of pageInitializers) init(savedInstallModules);
};

// The session build supplies the command handler here.
let dispatch;
//! live/session.js

return (nativeDom, run, drain, onReject, clone, bytes, url, expression, installModules) => {
  dom = nativeDom;
  runScript = run;
  microtasks = drain;
  cloneValue = clone;
  cryptoBytes = bytes;
  savedInstallModules = installModules;
  onReject(rejectedPromise);
  if (url !== '' || !dispatch) bindPage(url);
  return dispatch ?? evaluate(expression);
};

function evaluate(expression) {
for (const script of elementsIn(0, 'script')) {
  startScript(script);
  settle();
}
readyState = 'interactive';
document.dispatchEvent(new Event('DOMContentLoaded', { bubbles: true }));
settle();
readyState = 'complete';
window.dispatchEvent(new Event('load'));
settle();
const horizon = clock + VIRTUAL_MS;
while (nextTimer(horizon));
failFast();
if (expression === '') return '';
const value = runScript(expression, 'expression');
let state = 'pending', result = value;
Promise.resolve(value).then(v => { state = 'done'; result = v; }, e => { state = 'failed'; result = e; });
settle();
while (state === 'pending' && nextTimer(Infinity));
if (state === 'pending') throw new Error('the expression returned a promise that never settles');
if (state === 'failed') throw result;
failFast();
return asResult(result);
}
})()
