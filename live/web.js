// Web APIs for trusted pages, written for Ichor. Blood owns the page: `dom` performs every
// read and change, and a node here is only an index into Blood's list.
// The last function runs the page and returns the result as a string.
(function (dom, runScript, microtasks, onReject, pageUrl, expression) {
'use strict';
const NONE = 0xffffffff;
const VIRTUAL_MS = 5000; // Timers due later than this after load do not run.
const wrappers = new Map();
const started = new Set(); // Scripts that ran, or that innerHTML created and so never run.
const CHANGES = { __proto__: null, insert: true, remove: true, setData: true, setAttr: true, removeAttr: true };
let version = 0; // Counts changes to the page.
const call = (op, a = 0, b = 0, c = NONE, s = '', t = '') => {
  if (CHANGES[op]) version++;
  try {
    return dom(op, a, b, c, s, t);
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

const rejected = new Map();
onReject((promise, handled, reason) => {
  if (handled) rejected.delete(promise); else rejected.set(promise, reason);
});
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

class Event {
  #type; #bubbles; #cancelable; #prevented = false;
  target = null; currentTarget = null; eventPhase = 0; isTrusted = false; timeStamp = clock;
  constructor(type, init = {}) {
    this.#type = `${type}`;
    this.#bubbles = !!init?.bubbles;
    this.#cancelable = !!init?.cancelable;
  }
  get type() { return this.#type; }
  get bubbles() { return this.#bubbles; }
  get cancelable() { return this.#cancelable; }
  get defaultPrevented() { return this.#prevented; }
  preventDefault() { if (this.#cancelable) this.#prevented = true; }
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

const listeners = new WeakMap();
class EventTarget {
  addEventListener(type, callback, options) {
    if (!callback) return;
    const o = typeof options === 'object' && options ? options : { capture: options };
    const capture = !!o.capture;
    if (!listeners.has(this)) listeners.set(this, []);
    const list = listeners.get(this);
    if (list.some(l => l.type === `${type}` && l.callback === callback && l.capture === capture)) return;
    list.push({ type: `${type}`, callback, capture, once: !!o.once });
  }
  removeEventListener(type, callback, options) {
    const capture = !!(typeof options === 'object' && options ? options.capture : options);
    const list = listeners.get(this) ?? [];
    const at = list.findIndex(l => l.type === `${type}` && l.callback === callback && l.capture === capture);
    if (at >= 0) list.splice(at, 1)[0].removed = true;
  }
  dispatchEvent(event) {
    if (!(event instanceof Event)) throw new TypeError('dispatchEvent needs an Event');
    const path = [this];
    if (this instanceof Node) {
      for (let n = this.parentNode; n; n = n.parentNode) path.push(n);
      if (path.at(-1) === document && event.type !== 'load') path.push(window);
    }
    event.target = this;
    const visit = (target, phase, capture) => {
      if (event.cancelBubble) return;
      event.currentTarget = target;
      event.eventPhase = phase;
      notify(target, event, capture);
    };
    for (let i = path.length - 1; i > 0; i--) visit(path[i], 1, true);
    visit(this, 2, true);
    visit(this, 2, false);
    if (event.bubbles) for (let i = 1; i < path.length; i++) visit(path[i], 3, false);
    event.currentTarget = null;
    event.eventPhase = 0;
    event.cancelBubble = event.stopped = false;
    return !event.defaultPrevented;
  }
}
function inlineHandler(target, type) {
  // window.onerror takes other arguments, so report() calls it.
  if (target === window && type === 'error') return null;
  const own = target['on' + type];
  if (typeof own === 'function') return own;
  const element = target === window && type === 'load' ? document.body : target;
  const code = element instanceof Element ? element.getAttribute('on' + type) : null;
  return code === null ? null : new Function('event', code);
}
function notify(target, event, capture) {
  const attempt = f => { try { return f(); } catch (e) { report(e); } };
  if (!capture) {
    const handler = attempt(() => inlineHandler(target, event.type));
    if (handler && attempt(() => handler.call(target, event)) === false) event.preventDefault();
  }
  for (const l of [...listeners.get(target) ?? []]) {
    if (event.stopped) return;
    if (l.removed || l.type !== event.type || l.capture !== capture) continue;
    if (l.once) target.removeEventListener(l.type, l.callback, l.capture);
    attempt(() => typeof l.callback === 'function' ? l.callback.call(target, event) : l.callback.handleEvent(event));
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
  wrappers.set(id, node);
  return node;
};
const wrap = id => {
  if (id === null) return null;
  const node = wrappers.get(id);
  if (node) return node;
  const tag = tagOf(id);
  return wrapAs(id, tag ? ELEMENTS[tag] ?? HTMLElement : { 3: Text, 8: Comment, 9: Document, 11: DocumentFragment }[typeOf(id)]);
};

// Queries work on indexes and only wrap what they return, because each `dom` call is costly.
// An index keeps its type for good, so types are remembered: an element's tag or another node's number.
const types = [];
const typeOf = id => types[id] ??= call('type', id);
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
const parentElementOf = id => { const p = call('parent', id); return p !== null && tagOf(p) ? p : null; };
const elementFrom = (id, step) => { while (id !== null && !tagOf(id)) id = call(step, id); return id; };
const besideOf = (id, step) => elementFrom(call(step, id), step);
const childElementsOf = id => {
  const found = [];
  for (let n = elementFrom(call('first', id), 'next'); n !== null; n = besideOf(n, 'next')) found.push(n);
  return found;
};
const need = node => { if (!(node instanceof Node)) throw new TypeError('argument is not a Node'); return idOf(node); };
/** Indexes of the elements under `id` with this tag, and with this class unless it is ''. */
const idsIn = (id, tag = '*', name = '') => {
  const found = withText('elements', id, tag, name);
  if (found === '') return [];
  const parts = found.split(' ');
  if (tag !== '*') return parts.map(PLAIN_TAG.test(tag) ? n => { types[n = +n] = tag; return n; } : Number);
  const ids = []; // Each index is followed by its tag, which saves asking for it later.
  for (let i = 0; i < parts.length; i += 2) types[ids[i / 2] = +parts[i]] ??= parts[i + 1];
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
  get childNodes() {
    const list = new NodeList();
    for (let n = this.firstChild; n; n = n.nextSibling) list.push(n);
    return list;
  }
  get isConnected() { return call('root', this.#id) === 0; }
  get textContent() { return this === document ? null : call('textContent', this.#id); }
  set textContent(value) {
    if (this === document) return;
    value = value === null ? '' : `${value}`;
    const text = value === '' ? null : withText('text', 0, value);
    this.#clear();
    if (text !== null) call('insert', this.#id, text);
  }
  #clear() { for (let n; (n = call('first', this.#id)) !== null;) call('remove', n); }
  getRootNode() { return wrap(call('root', this.#id)); }
  hasChildNodes() { return this.firstChild !== null; }
  contains(other) { for (let n = other; n; n = n.parentNode) if (n === this) return true; return false; }
  insertBefore(node, before) {
    const inserted = need(node) !== null && node instanceof DocumentFragment ? node.childNodes : [node];
    call('insert', this.#id, need(node), before == null ? NONE : need(before));
    inserted.forEach(runInserted);
    return node;
  }
  appendChild(node) { return this.insertBefore(node, null); }
  removeChild(node) {
    if (need(node) === null || node.parentNode !== this) throw new DOMException('not a child of this node', 'NotFoundError');
    call('remove', idOf(node));
    return node;
  }
  replaceChild(node, old) {
    if (need(old) === null || old.parentNode !== this) throw new DOMException('not a child of this node', 'NotFoundError');
    if (node === old) return old;
    this.insertBefore(node, old);
    return this.removeChild(old);
  }
  cloneNode(deep = false) {
    const copy = wrap(call('clone', this.#id, deep ? 1 : 0));
    const scripts = n => [n, ...elementsIn(idOf(n), 'script')];
    const from = scripts(this);
    scripts(copy).forEach((n, i) => { if (started.has(idOf(from[i]))) started.add(idOf(n)); });
    return copy;
  }
  normalize() {
    for (let n = this.firstChild, next; n; n = next) {
      next = n.nextSibling;
      if (!(n instanceof Text)) n.normalize();
      else if (n.data === '') n.remove();
      else while (next instanceof Text) { n.data += next.data; next.remove(); next = n.nextSibling; }
    }
  }
  append(...nodes) { this.insertBefore(gather(nodes), null); }
  prepend(...nodes) { this.insertBefore(gather(nodes), this.firstChild); }
  replaceChildren(...nodes) {
    const added = gather(nodes);
    this.#clear();
    this.insertBefore(added, null);
  }
  get children() { return listOf(childElementsOf(this.#id).map(wrap)); }
  get childElementCount() { return childElementsOf(this.#id).length; }
  get firstElementChild() { return wrap(elementFrom(call('first', this.#id), 'next')); }
  get lastElementChild() { return wrap(elementFrom(call('last', this.#id), 'prev')); }
  querySelector(selector) {
    const list = parseSelector(selector);
    const { tag, name, tests, id } = list[0][0];
    if (list.length === 1 && list[0].length === 1) { // Blood can answer these alone.
      if (id !== null) return wrap(withText('byId', this.#id, id));
      if (tests.length === 0) return wrap(firstIn(this.#id, tag ?? '*', name));
    }
    return select(this, selector, true)[0] ?? null;
  }
  querySelectorAll(selector) { return select(this, selector, false); }
  getElementsByTagName(tag) { return listOf(elementsIn(this.#id, lower(tag))); }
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
  for (const n of nodes) call('insert', idOf(fragment), need(n instanceof Node ? n : document.createTextNode(n)));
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

class DOMTokenList {
  #element;
  constructor(element) { this.#element = element; }
  #edit(change) {
    const list = new Set(words(this.#element.className));
    const result = change(list);
    this.#element.className = [...list].join(' ');
    return result;
  }
  #check(names) {
    for (const n of names) if (!/^[^\t\n\f\r ]+$/.test(n)) throw new DOMException('invalid token', 'InvalidCharacterError');
  }
  get length() { return new Set(words(this.#element.className)).size; }
  get value() { return this.#element.className; }
  set value(v) { this.#element.className = v; }
  item(i) { return [...this][i] ?? null; }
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
    this.#element.className = [...new Set(words(this.#element.className).map(n => n === `${old}` ? `${name}` : n))].join(' ');
    return true;
  }
  forEach(f) { [...this].forEach(f); }
  toString() { return this.value; }
  [Symbol.iterator]() { return new Set(words(this.#element.className)).values(); }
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
  const fragment = /^(script|style)$/.test(element.localName) ? gather(html === '' ? [] : [html])
    : wrap(withText('parse', 0, html));
  elementsIn(idOf(fragment), 'script').forEach(s => started.add(idOf(s)));
  return fragment;
};
class Element extends Node {
  #classList; #style; #dataset;
  get tagName() { return this.localName.toUpperCase(); }
  get nodeName() { return this.tagName; }
  get localName() { return tagOf(idOf(this)); }
  get namespaceURI() { return 'http://www.w3.org/1999/xhtml'; }
  getAttribute(name) { return attrOf(idOf(this), lower(name)); }
  setAttribute(name, value) {
    if (!/^[^\s"'<>/=\0]+$/.test(name)) throw new DOMException('invalid attribute name', 'InvalidCharacterError');
    name = lower(name);
    value = `${value}`; // This can run page code, so it comes before the cached class is dropped.
    if (name === 'class') classes[idOf(this)] = undefined;
    call('setAttr', idOf(this), 0, NONE, name, value);
  }
  removeAttribute(name) {
    name = lower(name);
    if (name === 'class') classes[idOf(this)] = undefined;
    call('removeAttr', idOf(this), 0, NONE, name);
  }
  hasAttribute(name) { return this.getAttribute(name) !== null; }
  toggleAttribute(name, force = !this.hasAttribute(name)) {
    if (!force) this.removeAttribute(name); else if (!this.hasAttribute(name)) this.setAttribute(name, '');
    return !!force;
  }
  getAttributeNames() { return call('attrNames', idOf(this)).split('\n').filter(Boolean); }
  get attributes() { return listOf(this.getAttributeNames().map(name => ({ name, value: this.getAttribute(name) }))); }
  get classList() { return this.#classList ??= new DOMTokenList(this); }
  set classList(value) { this.className = value; }
  get style() { return this.#style ??= styleOf(this); }
  set style(value) { this.setAttribute('style', value); }
  get dataset() { return this.#dataset ??= datasetOf(this); }
  get innerHTML() { return call('inner', idOf(this)); }
  set innerHTML(html) {
    const fragment = parseInto(this, `${html ?? ''}`);
    (this.localName === 'template' ? this.content : this).replaceChildren(fragment);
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
  click() { this.dispatchEvent(new Event('click', { bubbles: true, cancelable: true })); }
}
class HTMLElement extends Element {
  get innerText() { return this.textContent; }
  set innerText(value) { this.textContent = value; }
}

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

// As in browsers, a value or checked state set by a script does not change the HTML.
let inputChecked, optionSelected; // For :checked, whatever a page does to the properties.
class HTMLInputElement extends HTMLElement {
  #value = null; #checked = null;
  static { inputChecked = e => e.#checked ?? e.hasAttribute('checked'); }
  get value() { return this.#value ?? this.getAttribute('value') ?? (/^(checkbox|radio)$/i.test(this.type) ? 'on' : ''); }
  set value(v) { this.#value = `${v ?? ''}`; }
  get defaultValue() { return asText(this, 'value'); }
  set defaultValue(v) { this.setAttribute('value', v); }
  get checked() { return inputChecked(this); }
  set checked(v) { this.#checked = !!v; }
}
class HTMLTextAreaElement extends HTMLElement {
  #value = null;
  get value() { return this.#value ?? this.textContent; }
  set value(v) { this.#value = `${v ?? ''}`; }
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
class HTMLTemplateElement extends HTMLElement {
  get content() { return wrap(call('content', idOf(this))); }
}
class HTMLScriptElement extends HTMLElement {
  get text() { return this.textContent; }
  set text(value) { this.textContent = value; }
}
const ELEMENTS = {
  __proto__: null, input: HTMLInputElement, textarea: HTMLTextAreaElement, option: HTMLOptionElement,
  select: HTMLSelectElement, button: HTMLButtonElement, template: HTMLTemplateElement, script: HTMLScriptElement,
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
  get URL() { return pageUrl || 'about:blank'; }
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
    if (!/^[A-Za-z][^\s/>\0]*$/.test(tag)) throw new DOMException('invalid tag name', 'InvalidCharacterError');
    tag = lower(tag);
    return wrap(learnTag(withText('element', 0, tag), tag));
  }
  createTextNode(text) { return wrapAs(withText('text', 0, text), Text); }
  createComment(text) { return wrapAs(withText('comment', 0, text), Comment); }
  createDocumentFragment() { return wrapAs(call('fragment'), DocumentFragment); }
  importNode(node, deep) { return node.cloneNode(deep); }
  createEvent() { throw new DOMException('use the Event constructor', 'NotSupportedError'); }
}

// Selectors: type, *, id, class, attribute, the pseudo-classes below and all four combinators.
const NAME = String.raw`(?:[-\w\u0080-\uffff]|\\[0-9a-fA-F]{1,6}\s?|\\[^])+`;
const TOKEN = new RegExp(String.raw`([#.]?)(${NAME})|(\*)|\[\s*(${NAME})\s*(?:([~|^$*]?=)\s*(?:"([^"]*)"|'([^']*)'|(${NAME}))\s*([iIsS])?\s*)?\]|:(${NAME})(\()?`, 'y');
const plain = s => s.replace(/\\(?:([0-9a-fA-F]{1,6})\s?|([^]))/g, (_, hex, c) => hex ? String.fromCodePoint(parseInt(hex, 16) || 0xfffd) : c);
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
  const text = source.trim();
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
      else if (attr) step.tests.push(attributeTest(lower(plain(attr)), op, dq ?? sq ?? (bare && plain(bare)), flag));
      else if (open) {
        const start = at;
        let depth = 1, quote = '';
        for (; at < text.length && depth; at++) {
          const c = text[at];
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
function select(root, selector, first) {
  const list = parseSelector(selector);
  siblings.clear();
  const found = new NodeList();
  const last = list[0].at(-1);
  // Only elements with the last step's tag and class can match, so ask Blood for just those.
  const one = list.length === 1 ? list[0] : null;
  const ids = one ? idsIn(idOf(root), last.tag ?? '*', last.name) : idsIn(idOf(root));
  for (const id of ids) {
    if (!(one ? matchesFrom(id, one, one.length - 1, null, true) : matchesAny(id, list))) continue;
    found.push(wrap(id));
    if (first) break;
  }
  return found;
}

// Inline classic scripts run. External and module scripts get an error event instead,
// because a trusted page loads nothing over the network.
const CLASSIC = /^\s*(|(?:text|application)\/(?:x-)?(?:java|ecma)script)\s*$/i;
let scriptNumber = 0;
let loadScript = null; // How live/session.js loads an external script. Without it none are loaded.
function startScript(element) {
  const id = idOf(element);
  if (started.has(id) || !element.isConnected) return;
  const type = element.getAttribute('type') ?? '';
  if (loadScript && element.hasAttribute('src') && CLASSIC.test(type)) {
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
  currentScript = element;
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

const window = globalThis;
const document = wrap(0);
const [, protocol = '', authority = '', pathname = '', search = '', hash = ''] =
  /^([^:/?#]+:)(?:\/\/([^/?#]*))?([^?#]*)(\?[^#]*)?(#[^]*)?$/.exec(document.URL) ?? [];
const host = authority.replace(/^.*@/, '');
const [, hostname = '', port = ''] = /^(.*?)(?::(\d*))?$/.exec(host) ?? [];
const location = Object.freeze({
  href: document.URL, protocol, host, hostname, port, pathname, search, hash,
  origin: host ? `${protocol}//${host}` : 'null', toString() { return this.href; },
});
const silent = () => {};
const globals = {
  window, self: window, top: window, parent: window, frames: window, document, location,
  navigator: Object.freeze({ userAgent: 'ichor/0.1.0', language: 'en-US', languages: Object.freeze(['en-US']), onLine: false }),
  console: Object.fromEntries(['log', 'info', 'warn', 'error', 'debug', 'trace', 'table', 'dir', 'assert', 'group',
    'groupCollapsed', 'groupEnd', 'time', 'timeEnd', 'count'].map(n => [n, silent])),
  performance: { now: () => clock, timeOrigin: Date.now(), mark: silent, measure: silent },
  setTimeout: (f, delay, ...args) => addTimer(f, delay, args, false),
  setInterval: (f, delay, ...args) => addTimer(f, delay, args, true),
  clearTimeout: id => { timers.delete(id); },
  clearInterval: id => { timers.delete(id); },
  requestAnimationFrame: f => addTimer(() => f(clock), 16, [], false),
  cancelAnimationFrame: id => { timers.delete(id); },
  queueMicrotask: f => {
    if (typeof f !== 'function') throw new TypeError('queueMicrotask needs a function');
    Promise.resolve().then(() => { try { f(); } catch (e) { report(e); } });
  },
  reportError: report,
  DOMException, Event, CustomEvent, ErrorEvent, EventTarget, Node, NodeList, CharacterData, Text, Comment,
  DocumentFragment, Document, HTMLDocument: Document, Element, HTMLElement, DOMTokenList, HTMLInputElement,
  HTMLTextAreaElement, HTMLOptionElement, HTMLSelectElement, HTMLButtonElement, HTMLTemplateElement, HTMLScriptElement,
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

// scripts/build-live puts live/session.js here. When there is no expression it returns the function
// that performs commands, and the code below never runs.
//! live/session.js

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
})
