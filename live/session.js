// A page that stays alive between commands, for trusted pages opened over CDP. web.js includes
// this file before it runs any script. The host sends one JSON command at a time and gets one
// JSON reply. It performs the `requests` in a reply and returns each as a `response` command.
{
const TIMER_BUDGET_MS = 50; // Real time one command may spend on timers that keep coming due.
const view = { width: 1280, height: 720 };
const scrolled = { x: 0, y: 0 }; // How far the page is scrolled. Boxes are kept in page coordinates.
observedView = () => ({ ...view, x: scrolled.x, y: scrolled.y, boxes: layOut });
let answer = {}, target = null;
// Awaited promises by the host's key: null while pending, then the result. `awaited` is the current command's key.
const promises = new Map();
let awaited = null;

// Requests

let requestId = 0;
const waiting = new Map(); // Request id -> function that takes the response command.
const outgoing = [];
const LOG_MAX = 1000;
/** What scripts logged and requested. Only the newest entries are kept, and `count` never goes down. */
const consoleLog = { count: 0, list: [] }, network = { count: 0, list: [] };
const keep = (log, entry) => { log.count++; if (log.list.push(entry) > LOG_MAX) log.list.shift(); };
const request = (url, done, kind = 'Script', module = false) => {
  waiting.set(++requestId, response => {
    const { ok, status = ok ? 200 : 0, body = '' } = response;
    keep(network, { method: 'GET', url, status, bytes: new TextEncoder().encode(body).length });
    done(response);
  });
  leave({ id: requestId, url, kind, module });
};
const absolute = url => withText('resolve', 0, document.baseURI, `${url}`.trim());

class Headers {
  #map = new Map();
  constructor(init = {}) {
    const entries = init instanceof Headers || Array.isArray(init) ? init : Object.entries(init ?? {});
    for (const [name, value] of entries) this.append(name, value);
  }
  append(name, value) { const old = this.get(name); this.set(name, old === null ? value : `${old}, ${value}`); }
  set(name, value) { this.#map.set(lower(name), `${value}`.trim()); }
  get(name) { return this.#map.get(lower(name)) ?? null; }
  has(name) { return this.#map.has(lower(name)); }
  delete(name) { this.#map.delete(lower(name)); }
  forEach(f, self) { for (const [name, value] of this) f.call(self, value, name, this); }
  entries() { return [...this.#map].sort(([a], [b]) => a < b ? -1 : 1).values(); }
  *keys() { for (const [name] of this) yield name; }
  *values() { for (const [, value] of this) yield value; }
  [Symbol.iterator]() { return this.entries(); }
}
class Response {
  #body; #used = false;
  constructor(body = null, init = {}) {
    this.#body = body === null ? '' : `${body}`;
    this.status = init.status ?? 200;
    this.statusText = `${init.statusText ?? ''}`;
    this.headers = new Headers(init.headers);
    this.url = '';
    this.type = 'default';
    this.redirected = false;
  }
  get ok() { return this.status >= 200 && this.status < 300; }
  get bodyUsed() { return this.#used; }
  async text() {
    if (this.#used) throw new TypeError('the body was already read');
    this.#used = true;
    return this.#body;
  }
  async json() { return JSON.parse(await this.text()); }
  async arrayBuffer() { return new TextEncoder().encode(await this.text()).buffer; }
  clone() {
    if (this.#used) throw new TypeError('the body was already read');
    return Object.assign(new Response(this.#body, this), { url: this.url, type: this.type });
  }
}
// Only GET, because the host offers nothing else. Bodies are text.
const fetch = async (input, init = {}) => {
  const url = absolute(input?.url ?? input);
  const method = `${init?.method ?? input?.method ?? 'GET'}`.toUpperCase();
  if (method !== 'GET') throw new TypeError(`fetch supports only GET, not ${method}`);
  const signal = init?.signal;
  const data = abortSignals.get(signal);
  if (signal != null && !data) throw new TypeError('expected an AbortSignal');
  if (data && data.reason !== undefined) throw data.reason;
  const { ok, status, body } = await new Promise((resolve, reject) => {
    data?.steps.add(reject);
    request(url, response => {
      data?.steps.delete(reject);
      resolve(response);
    }, 'Fetch');
  });
  if (!ok && status === undefined) throw new TypeError('Failed to fetch');
  return Object.assign(new Response(body ?? '', { status: status ?? 200 }), { url, type: 'basic' });
};

// Scripts. The page is parsed already, so the parser's order is replayed: scripts without async
// or defer block the ones after them, deferred ones follow, then DOMContentLoaded and load.

const blocking = [], deferred = [];
let loading = 0; // Scripts that the load event waits for besides those two lists.
let stage = 'scripts';
const runLoaded = (element, { ok, body }, url) => {
  if (ok) runElement(element, body ?? '', url);
  element.dispatchEvent(new Event(ok ? 'load' : 'error'));
  settle();
};
const download = (element, done) => {
  const url = absolute(element.getAttribute('src'));
  request(url, response => done(response, url));
};
loadScript = element => {
  loading++;
  download(element, (response, url) => {
    loading--;
    runLoaded(element, response, url);
  });
};
let prepareModule;
pageInitializers.push(install => { prepareModule = moduleLoader(request, install); });
loadModule = (element, queue) => {
  const entry = { run: null };
  if (queue) queue.push(entry); else loading++;
  const ready = execute => {
    const run = () => {
      const event = type => element.dispatchEvent(new Event(type));
      if (!execute) { event('error'); return; }
      try {
        execute().then(() => { if (element.hasAttribute('src')) event('load'); }, report);
      } catch (error) { report(error); }
    };
    if (queue) entry.run = () => { run(); settle(); };
    else { loading--; run(); }
  };
  prepareModule(element).then(ready, () => ready(null));
};
function prepare() {
  if (!hasScript) return;
  for (const element of elementsIn(0, 'script')) {
    if (isModule(element)) {
      if (!started.has(idOf(element))) {
        started.add(idOf(element));
        loadModule(element, element.async ? null : deferred);
      }
      continue;
    }
    const external = element.hasAttribute('src') && CLASSIC.test(element.getAttribute('type') ?? '');
    if (!external) { blocking.push({ element, run: () => { startScript(element); settle(); } }); continue; }
    if (started.has(idOf(element))) continue;
    started.add(idOf(element));
    if (element.hasAttribute('async')) { loadScript(element); continue; }
    const entry = { element, run: null };
    (element.hasAttribute('defer') ? deferred : blocking).push(entry);
    download(element, (response, url) => { entry.run = () => runLoaded(element, response, url); });
  }
}
function advance() {
  const drain = list => { while (list[0]?.run) list.shift().run(); return list.length === 0; };
  if (stage === 'scripts' && drain(blocking)) {
    readyState = 'interactive';
    stage = 'deferred';
  }
  if (stage === 'deferred' && drain(deferred)) {
    stage = 'content';
    document.dispatchEvent(new Event('DOMContentLoaded', { bubbles: true }));
    settle();
  }
  if (stage === 'content' && loading === 0) {
    stage = 'loaded';
    readyState = 'complete';
    window.dispatchEvent(new Event('load'));
    settle();
    if (active === null && hasAutofocus) document.querySelector('[autofocus]')?.focus();
  }
}

// Events

const fields = (event, init, defaults) => { for (const key in defaults) event[key] = init?.[key] ?? defaults[key]; };
class UIEvent extends Event {
  constructor(type, init) { super(type, init); fields(this, init, { view: null, detail: 0 }); }
}
const KEYS = { ctrlKey: false, shiftKey: false, altKey: false, metaKey: false };
class MouseEvent extends UIEvent {
  constructor(type, init) {
    super(type, init);
    fields(this, init, { clientX: 0, clientY: 0, button: 0, buttons: 0, relatedTarget: null, ...KEYS });
    this.x = this.screenX = this.clientX;
    this.y = this.screenY = this.clientY;
    this.pageX = this.clientX + scrolled.x;
    this.pageY = this.clientY + scrolled.y;
  }
}
class PointerEvent extends MouseEvent {
  constructor(type, init) { super(type, init); fields(this, init, { pointerId: 0, pointerType: '', isPrimary: false }); }
}
class WheelEvent extends MouseEvent {
  constructor(type, init) { super(type, init); fields(this, init, { deltaX: 0, deltaY: 0, deltaMode: 0 }); }
}
class KeyboardEvent extends UIEvent {
  constructor(type, init) { super(type, init); fields(this, init, { key: '', code: '', location: 0, repeat: false, ...KEYS }); }
}
class InputEvent extends UIEvent {
  constructor(type, init) { super(type, init); fields(this, init, { data: null, inputType: '', isComposing: false }); }
}
class FocusEvent extends UIEvent {
  constructor(type, init) { super(type, init); fields(this, init, { relatedTarget: null }); }
}
class SubmitEvent extends Event {
  constructor(type, init) { super(type, init); fields(this, init, { submitter: null }); }
}
const plainDispatch = EventTarget.prototype.dispatchEvent;
/** Sends an event that a user caused. */
const fire = (element, event) => { event.isTrusted = true; return plainDispatch.call(element, event); };
const bubbling = { bubbles: true, cancelable: true };

// Console

const LINE_MAX = 10_000;
function logged(value) {
  try {
    // Without the calls inside ichor's own script, which has no name.
    if (value instanceof Error) return `${value.stack || value}`.split('\n').filter(line => !/^ +at .*<anonymous>:\d+:\d+\)?$/.test(line)).join('\n');
    return typeof value === 'object' && value !== null ? JSON.stringify(value) ?? `${value}` : String(value);
  } catch { try { return String(value); } catch { return '[object]'; } }
}
const log = (type, args) => { keep(consoleLog, { type, text: args.map(logged).join(' ').slice(0, LINE_MAX) }); };
for (const [name, type = name] of [['log'], ['info'], ['warn', 'warning'], ['error'], ['debug'], ['trace'], ['table'], ['dir']]) {
  globals.console[name] = (...args) => log(type, args);
}
globals.console.assert = (ok, ...args) => { if (!ok) log('error', args.length ? ['Assertion failed:', ...args] : ['Assertion failed']); };

// Focus and text entry

let active = null, valueAtFocus = '';
const isText = e => e instanceof HTMLTextAreaElement ||
  e instanceof HTMLInputElement && !/^(checkbox|radio|button|submit|reset|image|file|hidden|range|color)$/i.test(e.type);
const isEditable = e => e.hasAttribute('contenteditable') && lower(e.getAttribute('contenteditable')) !== 'false';
function isDisabled(e) {
  if (!/^(button|input|select|textarea|option)$/.test(e.localName)) return false;
  if (e.hasAttribute('disabled')) return true;
  for (let id = parentElementOf(idOf(e)); id !== null; id = parentElementOf(id)) {
    if (tagOf(id) === 'fieldset' && attrOf(id, 'disabled') !== null) return true;
  }
  return false;
}
const canFocus = e => e.isConnected && !isDisabled(e) && (/^(button|select|textarea)$/.test(e.localName) ||
  e.localName === 'input' && lower(e.type) !== 'hidden' || /^(a|area)$/.test(e.localName) && e.hasAttribute('href') ||
  e.hasAttribute('tabindex') || isEditable(e));
const focused = () => active?.isConnected ? active : null;
function commit(element = focused()) {
  if (!element || !isText(element) || element.value === valueAtFocus) return;
  valueAtFocus = element.value;
  fire(element, new Event('change', { bubbles: true }));
}
function moveFocus(next) {
  const old = focused();
  if (old === next) return;
  commit(old);
  active = null;
  if (old) {
    fire(old, new FocusEvent('blur', { relatedTarget: next }));
    fire(old, new FocusEvent('focusout', { bubbles: true, relatedTarget: next }));
  }
  // A blur handler may already have moved the focus elsewhere.
  if (!next || active !== null || !canFocus(next)) return;
  active = next;
  valueAtFocus = isText(next) ? next.value : '';
  fire(next, new FocusEvent('focus', { relatedTarget: old }));
  if (active === next) fire(next, new FocusEvent('focusin', { bubbles: true, relatedTarget: old }));
}

// The selection belongs to one value. When a script sets another value, the caret goes to its end.
const selections = new WeakMap();
const selectionOf = e => {
  const kept = selections.get(e), value = e.value;
  return kept?.value === value ? kept : { value, start: value.length, end: value.length };
};
const setSelection = (e, start, end) => {
  const value = e.value, clamp = n => Math.min(Math.max(Math.trunc(+n) || 0, 0), value.length);
  selections.set(e, { value, start: Math.min(clamp(start), clamp(end)), end: clamp(end) });
};
/** Replaces the selection, or `before` and `after` characters around an empty one. */
function edit(text, inputType, before = 0, after = 0) {
  const element = focused();
  if (!element || element.hasAttribute('readonly') || isDisabled(element)) return false;
  const event = type => new InputEvent(type, { bubbles: true, cancelable: type === 'beforeinput', data: text || null, inputType });
  if (isText(element)) {
    if (!fire(element, event('beforeinput'))) return false;
    let { value, start, end } = selectionOf(element);
    if (start === end) { start = Math.max(0, start - before); end = Math.min(value.length, end + after); }
    if (element instanceof HTMLInputElement) text = text.replace(/[\r\n]+/g, '');
    const limit = element.getAttribute('maxlength');
    if (limit !== null && /^\d+$/.test(limit)) text = text.slice(0, Math.max(0, +limit - (value.length - (end - start))));
    if (text === '' && start === end) return false;
    element.value = value.slice(0, start) + text + value.slice(end);
    userEdited.add(element);
    setSelection(element, start + text.length, start + text.length);
  } else if (isEditable(element) && text !== '') {
    if (!fire(element, event('beforeinput'))) return false;
    const last = element.lastChild;
    if (last instanceof Text) last.data += text; else element.append(text);
  } else return false;
  fire(element, event('input'));
  return true;
}

// Forms

const ownerOf = e => e.hasAttribute('form') ? document.getElementById(e.getAttribute('form')) : e.closest('form');
const isSubmit = e => e.localName === 'button' ? !/^(button|reset)$/i.test(e.type) : e.localName === 'input' && /^(submit|image)$/i.test(e.type);
const FORM_TAGS = { __proto__: null, button: true, fieldset: true, input: true, select: true, textarea: true };
function formControls(form) {
  const out = [];
  for (const id of idsIn(0)) {
    if (!FORM_TAGS[tagOf(id)]) continue;
    const e = wrap(id);
    if (ownerOf(e) === form) out.push(e);
  }
  return out;
}
class HTMLFormElement extends HTMLElement {
  get elements() {
    const list = listOf(formControls(this));
    for (const e of list) for (const key of [e.id, e.name]) if (key && !(key in list)) Object.defineProperty(list, key, { value: e });
    return list;
  }
  get length() { return this.elements.length; }
  get method() { const method = lower(this.getAttribute('method') ?? ''); return method === 'post' || method === 'dialog' ? method : 'get'; }
  set method(value) { this.setAttribute('method', value); }
  get noValidate() { return this.hasAttribute('novalidate'); }
  set noValidate(value) { this.toggleAttribute('novalidate', !!value); }
  checkValidity() { return validateControls(this.elements, false); }
  reportValidity() { return validateControls(this.elements, true); }
  requestSubmit(submitter = null) {
    if (submitter !== null && (!isSubmit(need(submitter) && submitter) || ownerOf(submitter) !== this)) throw new TypeError('not a submit button of this form');
    if (!this.isConnected) return;
    if (!this.noValidate && !submitter?.hasAttribute('formnovalidate') && !this.reportValidity()) return;
    if (fire(this, new SubmitEvent('submit', { ...bubbling, submitter }))) send(this, submitter);
  }
  submit() { send(this, null); }
  reset() {
    if (!fire(this, new Event('reset', bubbling))) return;
    for (const e of this.elements) {
      if (e instanceof HTMLTextAreaElement) e.value = e.textContent;
      else if (e instanceof HTMLSelectElement) e.options.forEach(o => { o.selected = o.hasAttribute('selected'); });
      else if (e instanceof HTMLInputElement) {
        if (isText(e)) e.value = e.defaultValue;
        e.checked = e.hasAttribute('checked');
      }
    }
  }
}
ELEMENTS.form = HTMLFormElement;
class FormData {
  #list = new URLSearchParams();
  constructor(form, submitter = null) {
    if (form === undefined) return;
    if (!(form instanceof HTMLFormElement)) throw new TypeError('FormData needs a form');
    for (const e of form.elements) {
      if (!e.name || isDisabled(e) || e.localName === 'fieldset') continue;
      if (e instanceof HTMLSelectElement) {
        const chosen = e.multiple ? e.options.filter(o => o.selected) : [e.options[e.selectedIndex]];
        for (const o of chosen) if (o && !isDisabled(o)) this.append(e.name, o.value);
      } else if (e.localName === 'button' || /^(submit|image|reset|button|file)$/i.test(e.type) && e.localName === 'input') {
        if (e === submitter) this.append(e.name, e.value);
      } else if (!/^(checkbox|radio)$/i.test(e.type) || e.checked) this.append(e.name, e.value);
    }
  }
  [Symbol.iterator]() { return this.entries(); }
  static {
    for (const name of ['append', 'delete', 'get', 'getAll', 'has', 'set', 'entries', 'keys', 'values', 'forEach']) {
      this.prototype[name] = function (...args) { return this.#list[name](...args); };
    }
  }
}
function send(form, submitter) {
  if (form.method === 'dialog') { form.closest('dialog')?.close(submitter ? submitter.value : ''); return; }
  if (form.method === 'post') { failures.push(new Error(answer.refused = 'submitting a form with POST is not supported')); return; }
  const query = new URLSearchParams(new FormData(form, submitter)).toString();
  answer.navigate = absolute(form.getAttribute('action') || document.URL).replace(/[?#][^]*$/, '') + '?' + query;
}

// Clicks

/** Dispatches a click and then does what the clicked control does. */
function clickOn(element, event, dispatch) {
  let control = element;
  while (control && !(/^(button|label|summary|input)$/.test(control.localName) || control.localName === 'a' && control.hasAttribute('href'))) control = control.parentElement;
  if (!control) return dispatch(element, event);
  const kind = control.localName === 'input' ? lower(control.type) : control.localName;
  const checks = /^(checkbox|radio)$/.test(kind) && control.localName === 'input';
  const before = checks && control.checked;
  const group = kind === 'radio' && control.name ? [...document.querySelectorAll('input[type=radio i]')]
    .filter(e => e !== control && e.name === control.name && ownerOf(e) === ownerOf(control) && e.checked) : [];
  if (checks) {
    control.checked = kind === 'radio' || !before;
    for (const e of group) e.checked = false;
  }
  const proceed = dispatch(element, event);
  if (!proceed) {
    if (checks) { control.checked = before; for (const e of group) e.checked = true; }
    return false;
  }
  if (isDisabled(control)) return true;
  if (checks) {
    if (control.isConnected && control.checked !== before) {
      fire(control, new Event('input', { bubbles: true }));
      fire(control, new Event('change', { bubbles: true }));
    }
  } else if (isSubmit(control)) ownerOf(control)?.requestSubmit(control);
  else if (kind === 'reset' || kind === 'button' && /^reset$/i.test(control.type)) ownerOf(control)?.reset();
  else if (kind === 'label') {
    const labelled = control.hasAttribute('for') ? document.getElementById(control.getAttribute('for'))
      : control.querySelector('button, input:not([type=hidden i]), select, textarea');
    if (labelled && !labelled.contains(element) && !isDisabled(labelled)) { moveFocus(labelled); labelled.click(); }
  } else if (kind === 'summary') control.parentElement?.localName === 'details' && control.parentElement.toggleAttribute('open');
  else if (kind === 'a' && !/^\s*(#|javascript:)/i.test(control.getAttribute('href'))) answer.navigate = control.href;
  return true;
}

// Geometry. Boxes come from the renderer, so they agree with screenshots. When it has none for this
// page, a plain flow of blocks and lines with estimated text widths stands in. That flow knows
// inline styles in px and the usual element defaults, but no style sheets.

const UNSEEN = /^(head|script|style|template|title|meta|link|base|noscript|datalist|option|source|param)$/;
const BLOCK = /^(html|body|address|article|aside|blockquote|center|dd|details|dialog|div|dl|dt|fieldset|figcaption|figure|footer|form|h[1-6]|header|hr|legend|li|main|menu|nav|ol|p|pre|search|section|summary|table|caption|thead|tbody|tfoot|tr|ul)$/;
const FONT = { __proto__: null, h1: 32, h2: 24, h3: 18.72, h4: 16, h5: 13.28, h6: 10.72 };
const MARGIN = { __proto__: null, h1: 21.44, h2: 19.92, h3: 18.72, h4: 21.28, h5: 22.18, h6: 24.98, p: 16, ul: 16, ol: 16, dl: 16, pre: 16, blockquote: 16, figure: 16, hr: 8 };
const MAX_DEPTH = 300; // Deeper elements get no box.
let boxes = new Map(), boxesFor = '', hitOrder = null;
const px = text => { const m = /^\s*(\d+(?:\.\d+)?)(?:px)?\s*$/.exec(text ?? ''); return m ? +m[1] : null; };
function look(id) {
  const tag = tagOf(id), style = attrOf(id, 'style') === null ? null : styleOf(wrap(id));
  const display = style?.display || (BLOCK.test(tag) ? 'block' : 'inline');
  const gone = UNSEEN.test(tag) || display === 'none' || attrOf(id, 'hidden') !== null && !style?.display ||
    tag === 'input' && /^hidden$/i.test(attrOf(id, 'type') ?? '');
  return { tag, gone, block: !/^(inline|contents)/.test(display), width: px(style?.width), height: px(style?.height), boxed: display === 'inline-block' };
}
/** The size of a control or image, which sits on a line as one piece. */
function pieceSize(id, tag, size) {
  const label = text => text.trim().replace(/\s+/g, ' ').length * size / 2;
  const kind = lower(attrOf(id, 'type') ?? '');
  if (tag === 'button') return [label(call('textContent', id)) + 16, 21];
  if (tag === 'textarea') return [182, 36];
  if (tag === 'select') return [Math.max(0, ...idsIn(id, 'option').map(o => label(call('textContent', o)))) + 24, 19];
  if (tag === 'input') {
    if (/^(checkbox|radio)$/.test(kind)) return [13, 13];
    if (/^(submit|reset|button)$/.test(kind)) return [label(attrOf(id, 'value') ?? (kind === 'button' ? '' : kind)) + 16, 21];
    return [153, 21];
  }
  if (/^(img|canvas|video|iframe|svg|object|embed)$/.test(tag)) {
    const usual = /^(canvas|video|iframe|svg|object)$/.test(tag) ? [300, 150] : [0, 0];
    return [px(attrOf(id, 'width')) ?? usual[0], px(attrOf(id, 'height')) ?? usual[1]];
  }
  return null;
}
function place(id, x, y, width, size, seen, depth) {
  const { tag } = seen, height = size * 1.15;
  const pad = /^(ul|ol|menu)$/.test(tag) ? 40 : 0, edge = tag === 'body' ? 8 : 0;
  const box = { x: x + edge, y: y + edge, width: seen.width ?? Math.max(0, width - 2 * edge), height: 0 };
  boxes.set(id, box);
  const left = box.x + pad, room = Math.max(0, box.width - pad);
  let top = box.y, at = left, tall = 0, margin = 0;
  const newLine = () => { top += tall; at = left; tall = 0; };
  const put = (owners, w, h) => {
    if (tall === 0) { top += margin; margin = 0; }
    if (at > left && at + w > left + room) newLine();
    for (const o of owners) {
      const b = boxes.get(o);
      if (!b) boxes.set(o, { x: at, y: top, width: w, height: h });
      else {
        const right = Math.max(b.x + b.width, at + w), bottom = Math.max(b.y + b.height, top + h);
        b.x = Math.min(b.x, at);
        b.width = right - b.x;
        b.height = bottom - b.y;
      }
    }
    at += w;
    tall = Math.max(tall, h);
  };
  const walk = (parent, owners, deep) => {
    if (deep > MAX_DEPTH) return;
    for (let n = call('first', parent); n !== null; n = call('next', n)) {
      if (typeOf(n) === 3) {
        for (const word of call('data', n).match(/\s+|\S+/g) ?? []) {
          if (word.trim() !== '') put(owners, word.length * size / 2, height);
          else if (at > left) put(owners, size / 4, height);
        }
      }
      const child = tagOf(n);
      if (!child) continue;
      const inner = look(n);
      if (inner.gone) continue;
      if (child === 'br') { tall ||= height; newLine(); continue; }
      const piece = pieceSize(n, child, size);
      if (piece || inner.boxed) {
        const w = inner.width ?? (piece ? piece[0] : Math.min(room, call('textContent', n).trim().length * size / 2));
        const h = inner.height ?? piece?.[1] ?? height;
        put([...owners, n], w, h);
        if (child === 'button' || !piece) {
          const own = boxes.get(n), inset = child === 'button' ? 8 : 0;
          const content = place(n, own.x + inset, own.y + (inset && 1), Math.max(0, w - 2 * inset), size, { tag: 'span' }, deep + 1);
          boxes.set(n, { ...own, height: inner.height ?? Math.max(own.height, content) });
          tall = Math.max(tall, boxes.get(n).height);
        }
      } else if (inner.block) {
        if (tall) newLine();
        const space = MARGIN[child] ?? 0;
        top += Math.max(margin, space);
        margin = space;
        top += place(n, left, top, room, FONT[child] ?? size, inner, deep + 1);
      } else {
        const before = [at, top];
        walk(n, [...owners, n], deep + 1);
        if (!boxes.has(n)) boxes.set(n, { x: before[0], y: before[1], width: 0, height: 0 });
      }
    }
  };
  const cells = tag === 'tr' ? childElementsOf(id).map(n => [n, look(n)]).filter(([, cell]) => !cell.gone) : null;
  if (cells) for (const [i, [n, cell]] of cells.entries()) tall = Math.max(tall, place(n, left + i * room / cells.length, top, room / cells.length, size, cell, depth + 1));
  else walk(id, [], depth);
  if (tall) newLine();
  box.height = seen.height ?? top + margin - box.y;
  return box.height + 2 * edge;
}
let renders = true;
function rendered() {
  if (!renders) return null;
  try {
    const found = Object.entries(JSON.parse(call('layout', 1, view.width, view.height)));
    return new Map(found.map(([id, [x, y, width, height, ...content]]) => [+id, { x, y, width, height, content }]));
  } catch (e) {
    if (/unknown DOM operation/.test(e?.message)) renders = false;
    return null;
  }
}
function layOut() {
  const key = `${version} ${view.width} ${view.height}`;
  if (key === boxesFor) return boxes;
  boxesFor = key;
  hitOrder = null;
  boxes = rendered();
  if (boxes) return boxes;
  boxes = new Map();
  const root = elementFrom(call('first', 0), 'next');
  if (root !== null && !look(root).gone) place(root, 0, 0, view.width, 16, look(root), 0);
  return boxes;
}
class DOMRect {
  constructor(x = 0, y = 0, width = 0, height = 0) { Object.assign(this, { x, y, width, height, top: y, left: x, right: x + width, bottom: y + height }); }
}
const pageRectOf = element => { const b = layOut().get(idOf(element)); return b ? new DOMRect(b.x, b.y, b.width, b.height) : new DOMRect(); };
const rectOf = element => {
  const b = layOut().get(idOf(element));
  return b ? new DOMRect(b.x - scrolled.x, b.y - scrolled.y, b.width, b.height) : new DOMRect();
};
/** The size of the whole page, which is at least the viewport. */
function pageSize() {
  let { width, height } = view;
  for (const b of layOut().values()) {
    width = Math.max(width, Math.round(b.x + b.width));
    height = Math.max(height, Math.round(b.y + b.height));
  }
  return { width, height };
}
let scrollSent = true;
function scrollPage(x, y) {
  const size = pageSize(), within = (n, most) => Math.min(Math.max(Math.round(+n) || 0, 0), most);
  const next = { x: within(x, size.width - view.width), y: within(y, size.height - view.height) };
  if (next.x === scrolled.x && next.y === scrolled.y) return;
  Object.assign(scrolled, next);
  lookAgain();
  if (!scrollSent) return;
  scrollSent = false; // Several moves in one task give one event.
  addTimer(() => { scrollSent = true; fire(document, new Event('scroll', { bubbles: true })); }, 0, [], false);
}
/** Arguments of scrollTo and scrollBy: two numbers, or an object that may leave one out. */
const scrollArgs = (x, y, usual) => typeof x === 'object' && x !== null ? [x.left ?? usual.x, x.top ?? usual.y] : [x, y];
const scrollTo = (x, y) => scrollPage(...scrollArgs(x, y, scrolled));
const scrollBy = (x, y) => { const [dx, dy] = scrollArgs(x, y, { x: 0, y: 0 }); scrollPage(scrolled.x + (+dx || 0), scrolled.y + (+dy || 0)); };
function hit(x, y) {
  if (!(x >= 0 && y >= 0 && x < view.width && y < view.height)) return null;
  x += scrolled.x;
  y += scrolled.y;
  const layout = layOut();
  // Later elements lie above earlier ones, and children above their parent.
  hitOrder ??= idsIn(0).filter(id => layout.has(id));
  for (let i = hitOrder.length - 1; i >= 0; i--) {
    const id = hitOrder[i], b = layout.get(id);
    if (x >= b.x && y >= b.y && x < b.x + b.width && y < b.y + b.height) return wrap(id);
  }
  return document.documentElement;
}

// Install

const define = (Type, members) => {
  for (const [name, d] of Object.entries(Object.getOwnPropertyDescriptors(members))) Object.defineProperty(Type.prototype, name, d);
};
define(Document, {
  get activeElement() { return focused() ?? this.body; },
  get hidden() { return false; },
  get visibilityState() { return 'visible'; },
  hasFocus() { return true; },
  get scrollingElement() { return this.documentElement; },
  elementFromPoint(x, y) { return hit(+x, +y); },
});
define(Element, {
  getBoundingClientRect() { return rectOf(this); },
  getClientRects() { return layOut().has(idOf(this)) ? [rectOf(this)] : []; },
  scrollIntoView(how) {
    const b = pageRectOf(this), block = typeof how === 'object' && how !== null ? how.block ?? 'start' : how === false ? 'end' : 'start';
    if (!layOut().has(idOf(this))) return;
    const start = b.top, end = b.bottom - view.height, seen = scrolled.y >= end && scrolled.y <= start;
    scrollPage(scrolled.x, block === 'center' ? (start + end) / 2 : block === 'end' ? end
      : block !== 'nearest' ? start : seen ? scrolled.y : Math.abs(start - scrolled.y) < Math.abs(end - scrolled.y) ? start : end);
  },
  // Only the page itself scrolls, not boxes with `overflow`.
  get scrollTop() { return this === document.documentElement ? scrolled.y : 0; },
  set scrollTop(y) { if (this === document.documentElement) scrollPage(scrolled.x, y); },
  get scrollLeft() { return this === document.documentElement ? scrolled.x : 0; },
  set scrollLeft(x) { if (this === document.documentElement) scrollPage(x, scrolled.y); },
  get scrollHeight() { return this === document.documentElement ? pageSize().height : this.clientHeight; },
  get scrollWidth() { return this === document.documentElement ? pageSize().width : this.clientWidth; },
  get clientWidth() { return Math.round(rectOf(this).width); },
  get clientHeight() { return this === document.documentElement ? view.height : Math.round(rectOf(this).height); },
  dispatchEvent(event) {
    return event instanceof MouseEvent && event.type === 'click' ? clickOn(this, event, (e, sent) => plainDispatch.call(e, sent)) : plainDispatch.call(this, event);
  },
  click() {
    if (!isDisabled(this)) this.dispatchEvent(new PointerEvent('click', { ...bubbling, view: window }));
  },
});
define(HTMLElement, {
  // moveFocus checks the target after blur. Only preflight when focus could be lost.
  focus() { if (!active || canFocus(this)) moveFocus(this); },
  blur() { if (focused() === this) moveFocus(null); },
  get offsetWidth() { return Math.round(rectOf(this).width); },
  get offsetHeight() { return Math.round(rectOf(this).height); },
  get offsetLeft() { return Math.round(pageRectOf(this).left); },
  get offsetTop() { return Math.round(pageRectOf(this).top); },
  get tabIndex() { const n = parseInt(this.getAttribute('tabindex'), 10); return Number.isNaN(n) ? canFocus(this) ? 0 : -1 : n; },
  set tabIndex(value) { this.setAttribute('tabindex', value); },
});
for (const Type of [HTMLInputElement, HTMLTextAreaElement]) {
  define(Type, {
    get selectionStart() { return isText(this) ? selectionOf(this).start : null; },
    set selectionStart(n) { setSelection(this, n, Math.max(n, selectionOf(this).end)); },
    get selectionEnd() { return isText(this) ? selectionOf(this).end : null; },
    set selectionEnd(n) { setSelection(this, selectionOf(this).start, n); },
    setSelectionRange(start, end) { setSelection(this, start, end); },
    select() { setSelection(this, 0, this.value.length); },
  });
}
//! live/validity.js
//! live/resize.js
for (const [name, value] of Object.entries({
  fetch, Headers, Response, FormData, UIEvent, MouseEvent, PointerEvent, WheelEvent, KeyboardEvent, InputEvent,
  FocusEvent, SubmitEvent, HTMLFormElement, ValidityState, DOMRect, ResizeObserver, ResizeObserverEntry, scrollTo, scroll: scrollTo, scrollBy,
})) Object.defineProperty(window, name, { value, writable: true, configurable: true });
for (const [name, get] of Object.entries({
  innerWidth: () => view.width, innerHeight: () => view.height, devicePixelRatio: () => 1,
  scrollX: () => scrolled.x, scrollY: () => scrolled.y, pageXOffset: () => scrolled.x, pageYOffset: () => scrolled.y,
})) Object.defineProperty(window, name, { get, set: silent, configurable: true, enumerable: true });
const realTime = () => Date.now() - born;
globals.performance.now = realTime;

// Commands

const modifiers = n => ({ altKey: !!(n & 1), ctrlKey: !!(n & 2), metaKey: !!(n & 4), shiftKey: !!(n & 8) });
let over = null, pressed = null;
function mouse({ type, x, y, button = 'none', buttons = 0, clickCount = 0, modifiers: held = 0, deltaX = 0, deltaY = 0 }) {
  const init = { ...bubbling, view: window, clientX: x, clientY: y, buttons, detail: clickCount, ...modifiers(held),
    button: Math.max(0, ['left', 'middle', 'right', 'back', 'forward'].indexOf(button)) };
  const pointer = { ...init, pointerId: 1, pointerType: 'mouse', isPrimary: true, detail: 0 };
  target = hit(x, y);
  if (over !== target) {
    const chain = e => { const list = []; for (; e; e = e.parentElement) list.push(e); return list; };
    const old = over?.isConnected ? over : null, left = chain(old), entered = chain(target);
    over = target;
    const quiet = { ...init, bubbles: false, cancelable: false };
    if (old) fire(old, new MouseEvent('mouseout', { ...init, relatedTarget: target }));
    for (const e of left) if (!entered.includes(e)) fire(e, new MouseEvent('mouseleave', { ...quiet, relatedTarget: target }));
    if (target) fire(target, new MouseEvent('mouseover', { ...init, relatedTarget: old }));
    for (const e of entered.reverse()) if (!left.includes(e)) fire(e, new MouseEvent('mouseenter', { ...quiet, relatedTarget: old }));
  }
  if (!target) { if (type === 'mouseReleased') pressed = null; return; }
  let control = target;
  while (control && !/^(button|input|select|textarea)$/.test(control.localName)) control = control.parentElement;
  const usable = !control || !isDisabled(control);
  const both = (up, name) => { fire(target, new PointerEvent('pointer' + up, pointer)); return !usable || fire(target, new MouseEvent(name, init)); };
  if (type === 'mouseMoved') both('move', 'mousemove');
  else if (type === 'mouseWheel') { if (fire(target, new WheelEvent('wheel', { ...init, deltaX, deltaY }))) scrollBy(deltaX, deltaY); }
  else if (type === 'mousePressed') {
    pressed = target;
    if (!both('down', 'mousedown')) return;
    let next = target;
    while (next && !canFocus(next)) next = next.parentElement;
    moveFocus(next);
  } else if (type === 'mouseReleased') {
    const from = pressed;
    pressed = null;
    both('up', 'mouseup');
    let shared = from?.isConnected ? from : null;
    while (shared && !shared.contains(target)) shared = shared.parentElement;
    if (!shared || !usable) return;
    if (init.button !== 0) { fire(shared, new PointerEvent(init.button === 2 ? 'contextmenu' : 'auxclick', { ...pointer, detail: clickCount })); return; }
    clickOn(shared, new PointerEvent('click', { ...pointer, detail: clickCount }), fire);
    if (clickCount === 2 && shared.isConnected) fire(shared, new MouseEvent('dblclick', init));
  } else throw new Error('unknown mouse event type');
}
/** The last modal dialog in document order stands for the top of the top layer. */
function closeTopDialog() {
  [...document.querySelectorAll('dialog')].filter(d => d.matches(':modal')).at(-1)?.requestClose();
}
function key({ type, key: name = '', code = '', text = '', autoRepeat = false, modifiers: held = 0 }) {
  const at = focused() ?? document.body ?? document.documentElement;
  if (!at) return;
  const init = { ...bubbling, view: window, key: name, code, repeat: autoRepeat, ...modifiers(held) };
  if (type === 'keyUp') { fire(at, new KeyboardEvent('keyup', init)); return; }
  if (type !== 'char' && !fire(at, new KeyboardEvent('keydown', init))) return;
  if (name === 'Escape') { closeTopDialog(); return; } // The default action of Escape asks the top modal dialog to close.
  if (type === 'rawKeyDown' && !/^(Backspace|Delete|Tab)$/.test(name)) return;
  if (name === 'Backspace') edit('', 'deleteContentBackward', 1, 0);
  else if (name === 'Delete') edit('', 'deleteContentForward', 0, 1);
  else if (name === 'Tab') {
    const list = [...document.querySelectorAll('*')].filter(e => canFocus(e) && e.tabIndex >= 0 && layOut().has(idOf(e)));
    const from = list.indexOf(focused());
    moveFocus(held & 8 ? list.at(from < 0 ? -1 : from - 1) : list[(from + 1) % list.length]);
  } else if (text === '' || !fire(at, new KeyboardEvent('keypress', { ...init, key: name || text }))) return;
  else if (/^[\r\n]/.test(text)) {
    if (at instanceof HTMLTextAreaElement) edit('\n', 'insertLineBreak');
    else if (/^(button|a)$/.test(at.localName)) at.click();
    else if (at instanceof HTMLInputElement) {
      commit();
      const form = ownerOf(at), button = form?.elements.find(isSubmit);
      if (button) button.click(); else if (form?.elements.filter(isText).length === 1) form.requestSubmit();
    }
  } else if (text === ' ' && !isText(at) && /^(button|input)$/.test(at.localName)) at.click();
  else edit(text, 'insertText');
}
/** Reply fields for a result, which travels by value as JSON, or for an error. */
function given(value) {
  try { return { type: typeof value, value: JSON.stringify(value) ?? 'null' }; } catch (e) { return thrown(e); }
}
function thrown(error) { return { value: 'null', error: describe(error) || 'an empty error' }; }
//! live/cdp.js
const commands = {
  __proto__: null,
  ...remoteCommands,
  open() { prepare(); },
  /** With `key`, the result is awaited. A reply with `waiting` means to ask again with `await`. */
  eval({ expression: source, key: name = null }) {
    let value;
    try { value = runScript(`${source}`, 'expression'); } catch (e) { Object.assign(answer, thrown(e)); return; }
    if (name === null) { Object.assign(answer, given(value)); return; }
    promises.set(awaited = name, null);
    const done = f => result => { if (promises.has(name)) promises.set(name, f(result)); };
    Promise.resolve(value).then(done(given), done(thrown));
  },
  await({ key: name }) {
    if (promises.has(name)) awaited = name;
    else Object.assign(answer, thrown('the page changed before the promise settled'));
  },
  /** The host gave up. A later result is dropped. */
  forget({ key: name }) { promises.delete(name); },
  insert({ text }) { edit(`${text}`, 'insertText'); },
  mouse, key,
  tick() {},
  response({ id, ...response }) {
    const done = waiting.get(id);
    waiting.delete(id);
    done?.(response);
  },
};
// MCP. One command does what one tool asks for, and every reply says what the page did meanwhile.

const mcpRefs = new Map(); // The host's number for an element in its latest listing.
const webStorage = { local: window.localStorage, session: window.sessionStorage };
const { key: keyAt, getItem, setItem, clear: clearItems } = Storage.prototype; // As they are before a page can replace them.
function stored() {
  const read = area => Array.from({ length: area.length }, (_, i) => { const k = keyAt.call(area, i); return [k, getItem.call(area, k)]; });
  return { local: new Map(read(webStorage.local)), session: new Map(read(webStorage.session)) };
}
/** Replaces both areas with what the host has. */
function putStorage(storage) {
  for (const name of ['local', 'session']) {
    clearItems.call(webStorage[name]);
    for (const [k, value] of storage[name]) setItem.call(webStorage[name], k, value);
  }
  mcpGiven = mcpTaken = { ...mcpTaken, storage: stored() };
}
/** What the page did to an area: [key, new value or null]. The host merges that, since other tabs may use the area too. */
const storageChanges = (old, now) => [...[...now].filter(([k, value]) => old.get(k) !== value), ...[...old.keys()].filter(k => !now.has(k)).map(k => [k, null])];
const mcpNothing = { html: null, version: -1, state: '', console: 0, network: 0, storage: { local: new Map(), session: new Map() } };
let mcpTaken = mcpNothing, mcpGiven = mcpNothing; // What the host has, and what the last reply said.

/** Text for a result, as the tools print it. A number always has a point or an exponent. */
function shown(value) {
  if (typeof value === 'string') return value;
  if (typeof value === 'number' && Number.isFinite(value)) {
    const size = Math.abs(value);
    if (size >= 1e16 || size !== 0 && size < 1e-5) return value.toExponential();
    return Number.isInteger(value) ? `${value}.0` : `${value}`;
  }
  if (typeof value === 'function') return `${value}`;
  if (typeof value === 'symbol') return '';
  if (typeof value === 'bigint') return 'null';
  try {
    const text = JSON.stringify(value, null, 2) ?? 'null';
    return text[0] === '"' ? JSON.parse(text) : text; // Such as a Date.
  } catch { return describe(value); }
}
class ToolError extends Error {}
const refuse = message => { throw new ToolError(message); };
/** The element that a tool names by ref or selector. */
function seek({ ref, selector, label, problem }) {
  if (problem) refuse(problem);
  if (ref !== undefined) {
    const element = mcpRefs.get(ref);
    return element?.isConnected ? element : refuse(`stale ref '${label}'; call browser_snapshot to refresh the ref table`);
  }
  let found = null;
  try { found = document.querySelector(selector); } catch { /* A bad selector finds nothing. */ }
  return found;
}
const seekOne = at => seek(at) ?? refuse(`Element not found: ${at.selector}`);
const hasValue = e => e instanceof HTMLInputElement && lower(e.type) !== 'file' || e instanceof HTMLTextAreaElement;
const optionFor = (element, wanted) => {
  const options = element instanceof HTMLSelectElement ? element.options : [];
  return options.find(o => o.value === wanted) ?? options.find(o => o.text === wanted.trim());
};
const choose = (element, option) => { if (element.multiple) option.selected = true; else element.selectedIndex = element.options.indexOf(option); };
function putText(element, text, more) {
  if (hasValue(element)) { element.value = more ? element.value + text : text; userEdited.add(element); }
  else if (isEditable(element)) { if (more) element.append(text); else element.textContent = text; }
  else if (element instanceof HTMLSelectElement && !more) choose(element, optionFor(element, text) ?? refuse(`Option not found: ${text}`));
  else refuse(`${element.localName} is not a form field`);
}
const changed = element => { for (const type of ['input', 'change']) fire(element, new Event(type, { bubbles: true })); };
function fillField({ kind, value, ...at }) {
  const element = seek(at) ?? refuse(`${at.selector}: error:not found`);
  const name = at.label ?? at.selector;
  if (kind === 'check' || kind === 'uncheck') {
    if (!(element instanceof HTMLInputElement) || !/^(checkbox|radio)$/i.test(element.type)) refuse(`${name}: error:not a checkbox`);
    if (element.checked === (kind === 'check')) return;
    element.checked = kind === 'check';
    if (element.checked && lower(element.type) === 'radio' && element.name) {
      for (const e of document.querySelectorAll('input[type=radio i]')) {
        if (e !== element && e.name === element.name && ownerOf(e) === ownerOf(element)) e.checked = false;
      }
    }
  } else if (kind === 'select') choose(element, optionFor(element, value) ?? refuse(`${name}: error:no matching option`));
  else {
    try { putText(element, value, false); } catch (e) { throw e instanceof ToolError ? new ToolError(`${name}: error:${e.message}`) : e; }
  }
  changed(element);
}
const mcpTools = {
  __proto__: null,
  none() { return ''; },
  store({ storage }) { putStorage(storage); return ''; },
  eval({ expression: source, key: name }) {
    const value = runScript(`${source}`, 'expression');
    if (typeof value?.then !== 'function') return shown(value);
    promises.set(awaited = name, null);
    const done = field => result => { if (promises.has(name)) promises.set(name, { [field]: field === 'text' || typeof result === 'number' ? shown(result) : describe(result) }); };
    Promise.resolve(value).then(done('text'), done('failed'));
  },
  await(command) { commands.await(command); },
  forget(command) { commands.forget(command); },
  /** Whether an expression is true. One that throws is not true yet, unless it can never compile. */
  test({ expression: source }) {
    try { return runScript(`${source}`, 'expression') ? 'yes' : 'no'; } catch (e) {
      if (e instanceof SyntaxError) try { runScript(`if (0) {${source}\n}`, 'expression'); } catch { refuse(`Uncaught ${describe(e)}`); }
      return 'no';
    }
  },
  click({ at }) { seekOne(at).click(); },
  fill({ at, value }) { const element = seekOne(at); putText(element, value, false); changed(element); },
  type({ at, value }) { const element = seekOne(at); putText(element, value, true); fire(element, new Event('input', { bubbles: true })); },
  key({ at, value }) {
    const element = at ? seek(at) ?? refuse('Element not found for key press') : document;
    for (const type of ['keydown', 'keyup']) plainDispatch.call(element, new KeyboardEvent(type, { bubbles: true, key: value }));
  },
  select({ at, value }) {
    const element = seekOne(at);
    choose(element, optionFor(element, value) ?? refuse(`Option not found: ${value}`));
    element.dispatchEvent(new Event('change', { bubbles: true }));
  },
  form({ fields, submit }) {
    const problems = [];
    let filled = 0;
    for (const field of fields) {
      try { fillField(field); filled++; } catch (e) { if (!(e instanceof ToolError)) throw e; problems.push(e.message); }
    }
    if (problems.length) refuse(`Filled ${filled} fields; not submitted. Errors: ${problems.join('; ')}`);
    if (submit) (seek(submit) ?? refuse(`Submit target not found: ${submit.selector}`)).click();
    return `Filled ${filled} fields.`;
  },
  scroll({ at, direction, amount }) {
    if (at) {
      seekOne(at).scrollIntoView({ block: 'center' });
      return `Scrolled element into view. ${JSON.stringify(scrolled)}`;
    }
    const down = amount ?? view.height, across = amount ?? view.width;
    if (direction === 'top') scrollPage(scrolled.x, 0);
    else if (direction === 'bottom') scrollPage(scrolled.x, pageSize().height);
    else scrollBy(...{ up: [0, -down], down: [0, down], left: [-across, 0], right: [across, 0] }[direction]);
    return `Scrolled ${direction}. ${JSON.stringify({ ...scrolled, max_y: pageSize().height, viewport_h: view.height })}`;
  },
};
function mcp(command) {
  // The host has the last reply, unless it asks for `full` because that reply was lost.
  if (command.full) mcpGiven = mcpTaken = { ...mcpTaken, html: null, version: -1 };
  else mcpTaken = mcpGiven;
  mcpRefs.clear();
  const all = idsIn(0);
  if (command.total === all.length) for (const [number, at] of command.refs) mcpRefs.set(number, wrap(all[at]));
  answer.finish = mcpReply;
  try { answer.text = mcpTools[command.do](command); } catch (e) { answer.failed = typeof e === 'number' ? shown(e) : describe(e instanceof ToolError ? e.message : e); }
}
/** Field values that scripts or tools set, which the HTML lacks: [id, attribute, value or null, old]. */
function fieldState() {
  const state = [], differs = (id, name, now) => { const old = attrOf(id, name); if (now !== old) state.push([id, name, now, old]); };
  for (const id of idsIn(0, 'input')) {
    const element = wrap(id), kind = lower(element.type);
    if (kind === 'checkbox' || kind === 'radio') { if (inputChecked(element) !== element.hasAttribute('checked')) differs(id, 'checked', inputChecked(element) ? '' : null); }
    else if (kind !== 'password' && element.value !== element.defaultValue) differs(id, 'value', element.value);
  }
  for (const id of idsIn(0, 'option')) {
    const element = wrap(id);
    if (optionSelected(element) !== element.hasAttribute('selected')) differs(id, 'selected', optionSelected(element) ? '' : null);
  }
  for (const id of idsIn(0, 'textarea')) if (wrap(id).value !== wrap(id).textContent) state.push([id, '', wrap(id).value, null]);
  return state;
}
/** The document with current field values written into it. The page itself never sees that. */
function mcpHtml(state) {
  // dom() rather than call(), so that this does not count as a change.
  const write = (id, name, value) => { dom(value === null ? 'removeAttr' : 'setAttr', id, 0, NONE, name, value ?? ''); };
  const mark = `ichor-${Math.random().toString(36).slice(2)}`, areas = state.filter(([, name]) => name === '');
  const attributes = state.filter(([, name]) => name !== '');
  try {
    for (const [id, name, value] of attributes) write(id, name, value);
    for (const [i, [id]] of areas.entries()) write(id, mark, `${i}`);
    let html = '<!DOCTYPE html>\n' + dom('inner', 0, 0, NONE, '', '');
    for (const [i, [, , value]] of areas.entries()) {
      const tag = ` ${mark}="${i}">`, from = html.indexOf(tag), to = html.indexOf('</textarea>', from);
      if (from >= 0 && to >= 0) html = `${html.slice(0, from)}>\n${value.replace(/&/g, '&amp;').replace(/</g, '&lt;')}${html.slice(to)}`;
    }
    return html;
  } finally {
    for (const [id, name, , old] of attributes) write(id, name, old);
    for (const [id] of areas) write(id, mark, null);
  }
}
function mcpReply() {
  const fieldValues = fieldState(), state = JSON.stringify(fieldValues);
  const same = mcpGiven.html !== null && mcpGiven.version === version && mcpGiven.state === state;
  const html = same ? mcpGiven.html : mcpHtml(fieldValues);
  const all = idsIn(0), at = mcpRefs.size ? new Map(all.map((id, i) => [id, i])) : null;
  const refs = [...mcpRefs].map(([number, e]) => [number, at.get(idOf(e))]).filter(([, i]) => i !== undefined);
  const since = (entries, seen) => entries.count > seen ? entries.list.slice(seen - entries.count) : [];
  const { text = '', failed = answer.refused ?? null } = answer;
  const storage = stored(), local = storageChanges(mcpTaken.storage.local, storage.local), session = storageChanges(mcpTaken.storage.session, storage.session);
  const reply = { text, failed, html: html === mcpTaken.html ? null : html, refs, total: all.length,
    console: since(consoleLog, mcpTaken.console), network: since(network, mcpTaken.network), local, session };
  mcpGiven = { html, version, state, console: consoleLog.count, network: network.count, storage };
  return JSON.stringify(reply);
}
commands.mcp = mcp;
commands.open = ({ storage, cdp }) => { if (storage) putStorage(storage); if (cdp) arrive(cdp); prepare(); };
function runTimers() {
  const end = Date.now() + TIMER_BUDGET_MS;
  while (Date.now() < end && nextTimer(realTime()));
}
dispatch = (text, url) => {
  if (url !== undefined) bindPage(url);
  const command = JSON.parse(text);
  if (command.op === 'events') return JSON.stringify({ value: events(command), waiting: false, version, scrolled, requests: [], timer: null });
  if (command.op !== 'response') trimConsole();
  // A response continues the command that asked for it, so its result stays in the reply.
  if (command.op !== 'response') { answer = { value: 'null', type: 'undefined', errors: [] }; awaited = null; }
  let resized = false;
  for (const side of ['width', 'height']) {
    if (command[side] > 0 && command[side] !== view[side]) { view[side] = command[side]; resized = true; }
  }
  if (resized) mediaChanged();
  if (command.op !== 'await' && command.op !== 'tick') clock = Math.max(clock, realTime());
  try {
    if (!commands[command.op]) throw new Error('unknown command');
    commands[command.op](command);
  } catch (e) { report(e); }
  settle();
  if (stage !== 'loaded') advance();
  runTimers();
  clock = Math.max(clock, realTime());
  const settled = awaited !== null && promises.get(awaited);
  if (settled) {
    Object.assign(answer, settled);
    promises.delete(awaited);
    awaited = null;
  }
  answer.errors.push(...failures.splice(0).map(describe));
  let next = null;
  for (const timer of timers.values()) next = Math.min(next ?? Infinity, Math.max(0, Math.ceil(timer.due - realTime())));
  const { finish, value: result, ...rest } = answer;
  const value = finish ? finish() : result;
  if (finish) Object.assign(rest, { type: 'object', text: undefined }); // The text is in the value.
  const reply = JSON.stringify({ ...rest, waiting: awaited !== null, version, scrolled, requests: outgoing.splice(0), loaded: stage === 'loaded', timer: next, news: news() });
  return `{"value":${value},${reply.slice(1)}`;
};
}
