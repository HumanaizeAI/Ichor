// Remote objects for CDP clients. scripts/build-live inserts this into live/session.js, before its
// commands. A handle keeps one page value alive under an id until the client releases it, and every
// reply here is a finished CDP result, so the host never looks inside a page value.

const MAX_HANDLES = 10_000;
const handles = new Map(); // Object id -> { value, group }.
let handleCount = 0;
// Pages cannot reach this class, so they cannot forge one. The private field test runs no trap of a thrown Proxy.
class ClientError extends Error { #own; static is(e) { return e === Object(e) && #own in e; } }
const failWith = message => { throw new ClientError(message); };
const heldBy = id => handles.get(id) ?? failWith('Could not find object with given id');
/** Runs one command. What goes wrong here is the client's error, sent as { failed }, and stays hidden from the page. */
const replying = work => {
  try {
    const value = work();
    if (value !== undefined) Object.assign(answer, { type: 'object', value: JSON.stringify(value) });
  } catch (e) { Object.assign(answer, refusal(e)); }
};
const refusal = e => ({ type: 'object', value: JSON.stringify({ failed: ClientError.is(e) ? e.message : describe(e) }) });

const SUBTYPES = [[Node, 'node'], [Error, 'error'], [RegExp, 'regexp'], [Date, 'date'], [Map, 'map'], [Set, 'set'],
  [WeakMap, 'weakmap'], [WeakSet, 'weakset'], [Promise, 'promise'], [ArrayBuffer, 'arraybuffer'], [DataView, 'dataview'],
  [Object.getPrototypeOf(Uint8Array), 'typedarray']];
const subtypeOf = value => {
  try { return Array.isArray(value) ? 'array' : SUBTYPES.find(([Type]) => value instanceof Type)?.[1]; } catch { /* A Proxy threw. */ }
};
const classOf = value => {
  try { const name = value.constructor?.name; if (typeof name === 'string' && name) return name; } catch { /* A page getter threw. */ }
  return 'Object';
};
function describeObject(value, subtype, className) {
  if (subtype === 'array' || subtype === 'typedarray') return `${className}(${value.length})`;
  if (subtype === 'map' || subtype === 'set') return `${className}(${value.size})`;
  if (subtype === 'arraybuffer' || subtype === 'dataview') return `${className}(${value.byteLength})`;
  if (subtype === 'regexp' || subtype === 'date') return `${value}`;
  if (subtype === 'error') { const head = describe(value), stack = value.stack; return typeof stack === 'string' && stack.startsWith(head) ? stack : head; }
  if (subtype === 'node') {
    if (!(value instanceof Element)) return value.nodeName;
    const id = value.getAttribute('id'), names = (value.getAttribute('class') ?? '').split(/\s+/).filter(Boolean);
    return value.localName + (id ? `#${id}` : '') + names.map(name => `.${name}`).join('');
  }
  return className;
}
/** A value as a CDP RemoteObject. `keep` holds the id prefix and the group of a new handle. */
function remote(value, keep) {
  const type = typeof value;
  if (value === undefined) return { type };
  if (value === null) return { type: 'object', subtype: 'null', value };
  if (type === 'string' || type === 'boolean') return { type, value };
  if (type === 'bigint') return { type, unserializableValue: `${value}n`, description: `${value}n` };
  if (type === 'number') {
    const text = Object.is(value, -0) ? '-0' : `${value}`;
    return Number.isFinite(value) && text !== '-0' ? { type, value, description: text } : { type, unserializableValue: text, description: text };
  }
  if (handles.size >= MAX_HANDLES) failWith('too many remote objects, release some');
  let made;
  if (type === 'symbol') made = { type, description: value.toString() };
  else if (type === 'function') made = { type, className: classOf(value), description: Function.prototype.toString.call(value) };
  else {
    const subtype = subtypeOf(value), className = classOf(value);
    let description = className;
    try { description = describeObject(value, subtype, className); } catch { /* A page getter threw. */ }
    made = { type, ...subtype && { subtype }, className, description };
  }
  const objectId = `${keep.prefix}${++handleCount}`;
  handles.set(objectId, { value, group: keep.group });
  return { ...made, objectId };
}
/** A value copied as JSON. Functions become empty objects and `undefined` stays itself, as in Chrome. */
function copied(value) {
  const type = typeof value;
  if (value === null || type !== 'object' && type !== 'function') {
    if (type === 'symbol') failWith('Object couldn\'t be returned by value');
    return remote(value);
  }
  let text;
  try { text = JSON.stringify(value); } catch (e) { failWith(`Object couldn't be returned by value: ${describe(e)}`); }
  const subtype = type === 'object' ? subtypeOf(value) : undefined;
  return { type, ...subtype === 'array' && { subtype }, value: text === undefined ? {} : JSON.parse(text) };
}
const thrownDetails = (error, keep) => {
  // Primitives have no description of their own, but clients print the one of an exception.
  const exception = { description: describe(error), ...remote(error, keep) };
  return { exceptionId: ++handleCount, text: 'Uncaught', lineNumber: 0, columnNumber: 0, exception };
};
const packed = keep => value => ({ result: keep.byValue ? copied(value) : remote(value, keep) });
const packedError = keep => error => {
  const exceptionDetails = thrownDetails(error, keep);
  return { result: exceptionDetails.exception, exceptionDetails };
};
/** Turns `pack` of a later result into the reply fields that the session's `await` hands over. */
const laterReply = pack => value => {
  try { return { type: 'object', value: JSON.stringify(pack(value)) }; } catch (e) { return refusal(e); }
};
/** Answers with what `produce` returns or throws. With `key`, a promise is awaited first. */
function finish({ key: name = null, ...keep }, produce) {
  let value;
  try { value = produce(); } catch (e) {
    if (ClientError.is(e)) throw e;
    return packedError(keep)(e);
  }
  if (name === null) return packed(keep)(value);
  promises.set(awaited = name, null);
  const done = pack => result => { if (promises.has(name)) promises.set(name, laterReply(pack)(result)); };
  const rejected = done(reason => {
    const reply = packedError(keep)(reason), { exceptionDetails: details } = reply;
    details.text += ' (in promise)';
    if (details.exception.subtype === 'error') details.text += ` ${describe(reason)}`;
    return reply;
  });
  // `await` reads a promise's own state, as V8's inspector does, so a `then` the page put on it is not asked.
  (async () => {
    let result;
    try { result = await value; } catch (reason) { return rejected(reason); }
    done(packed(keep))(result);
  })();
}
const UNSERIALIZABLE = { __proto__: null, NaN, Infinity, '-Infinity': -Infinity, '-0': -0 };
function argument(given) {
  if (given.objectId !== undefined) return heldBy(given.objectId).value;
  const raw = given.unserializableValue;
  if (raw === undefined) return given.value;
  if (raw in UNSERIALIZABLE) return UNSERIALIZABLE[raw];
  return /^-?\d+n$/.test(raw) ? BigInt(raw.slice(0, -1)) : failWith('unknown unserializableValue');
}

// Elements are named by their position in document order, which the host reads from the same markup.
// Some elements hold markup that one parser reads as text, so what is inside those does not count.
const OPAQUE = /^(template|noscript|iframe|noembed|noframes|xmp)$/;
function ordered() {
  const list = [];
  let inside = null;
  for (const id of idsIn(0)) {
    const element = wrap(id);
    if (inside?.contains(element)) continue;
    inside = OPAQUE.test(tagOf(id)) ? element : null;
    list.push(element);
  }
  return list;
}
function elementAt({ order, tag, count }) {
  if (order === null) return document;
  const list = ordered();
  if (list.length !== count || lower(list[order]?.localName ?? '') !== lower(tag)) failWith('the page structure cannot be matched to its markup');
  return list[order];
}
const EDITS = {
  __proto__: null,
  focus(element) { element.focus(); if (document.activeElement !== element) failWith('Element is not focusable'); },
  set(element, { name, value }) { element.setAttribute(name, value); },
  unset(element, { name }) { element.removeAttribute(name); },
  remove(element) { element.remove(); },
};

function propertiesOf(value, { own, accessors, keep }) {
  const list = [], seen = new Set();
  for (let at = Object(value); at !== null; at = own ? null : Object.getPrototypeOf(at)) {
    for (const key of Reflect.ownKeys(at)) {
      if (seen.has(key)) continue;
      seen.add(key);
      const d = Object.getOwnPropertyDescriptor(at, key);
      if (!d || accessors && !d.get && !d.set) continue;
      const row = { name: typeof key === 'symbol' ? key.toString() : key, configurable: d.configurable, enumerable: d.enumerable, isOwn: at === value };
      if (typeof key === 'symbol') row.symbol = remote(key, keep);
      if ('value' in d) Object.assign(row, { value: remote(d.value, keep), writable: d.writable });
      else for (const side of ['get', 'set']) if (d[side]) row[side] = remote(d[side], keep);
      list.push(row);
    }
  }
  return list;
}

// What clients set for this page: { scripts, bindings, media, agent, headers, blocked, pauses }. The host sends
// all of it before the page's own scripts run, and again when a client changes it.

let wishes = null; // Null when no CDP client looks after this page.
const usualNavigator = globals.navigator;
// Both histories are bounded separately. Their shared sequence preserves event order.
const bindingNotes = { count: 0, list: [] };
const MAX_CONSOLE_BATCH = 10_000;
let consoleNotes = [];
let noteCount = 0, clearedThrough = 0;
const heard = new Map(); // Session -> the last note it was told about, { log, call }.
const consoleCounts = new Map(), consoleTimers = new Map();
function setConsoleLabel(labels, key, value) {
  if (!labels.has(key) && labels.size >= LOG_MAX) labels.delete(labels.keys().next().value);
  labels.set(key, value);
}
function clearConsole() {
  clearedThrough = noteCount;
  consoleCounts.clear();
  for (const [id, { group }] of handles) if (/^[^/]*\/console$/.test(group)) handles.delete(id);
}
// Live listeners see the whole turn, including calls before console.clear(). Only the tail is replayed.
function trimConsole() {
  if (consoleNotes.length > LOG_MAX) consoleNotes = consoleNotes.slice(-LOG_MAX);
  if (clearedThrough) consoleNotes = consoleNotes.filter(entry => entry.n > clearedThrough);
  clearedThrough = 0;
}
function consoleNote(type, args) {
  if (consoleNotes.push({ n: ++noteCount, type, args, time: Date.now() }) > MAX_CONSOLE_BATCH) consoleNotes.shift();
}
const NAMES = { warn: 'warning', group: 'startGroup', groupCollapsed: 'startGroupCollapsed', groupEnd: 'endGroup' };
for (const name of ['log', 'info', 'warn', 'error', 'debug', 'trace', 'table', 'dir', 'dirxml', 'assert', 'clear', 'group', 'groupCollapsed', 'groupEnd']) {
  const usual = globals.console[name];
  globals.console[name] = (...args) => {
    if (!wishes) return usual?.(...args);
    if (name === 'assert' && args.shift()) return;
    if (name === 'clear') clearConsole();
    if (!args.length) {
      if (!['assert', 'trace', 'clear', 'group', 'groupCollapsed', 'groupEnd'].includes(name)) return;
      args.push('console.' + name);
    }
    consoleNote(NAMES[name] ?? name, args);
  };
}
globals.console.count = (label = 'default') => {
  if (!wishes) return;
  const key = String(label), count = (consoleCounts.get(key) ?? 0) + 1;
  setConsoleLabel(consoleCounts, key, count);
  consoleNote('count', [key + ': ' + count]);
};
globals.console.countReset = (label = 'default') => {
  if (!wishes) return;
  const key = String(label);
  if (!consoleCounts.delete(key)) consoleNote('warning', ["Count for '" + key + "' does not exist"]);
};
for (const name of ['time', 'timeLog', 'timeEnd']) {
  globals.console[name] = (label = 'default', ...args) => {
    if (!wishes) return;
    const key = String(label), start = consoleTimers.get(key), now = Date.now();
    if (name === 'time') {
      if (start !== undefined) consoleNote('warning', ["Timer '" + key + "' already exists"]);
      else setConsoleLabel(consoleTimers, key, now);
    } else if (start === undefined) consoleNote('warning', ["Timer '" + key + "' does not exist"]);
    else {
      const text = key + ': ' + (now - start) + ' ms';
      if (name === 'timeLog') consoleNote('log', [text, ...args]);
      else { consoleTimers.delete(key); consoleNote('timeEnd', [text]); }
    }
  };
}
function addBinding(name) {
  const value = (...args) => {
    if (args.length !== 1 || typeof args[0] !== 'string') throw new TypeError('Invalid arguments: should be exactly one string.');
    keep(bindingNotes, { n: ++noteCount, binding: name, payload: args[0] });
  };
  try { Object.defineProperty(globalThis, name, { value, configurable: true, enumerable: true, writable: true }); } catch { /* The page keeps its own. */ }
}
const bindingsOf = session => wishes?.bindings.find(b => b.session === session)?.names ?? [];
const bound = new Set();
function setUp(next) {
  // A session that adds its first binding does not hear about older calls.
  for (const { session } of next.bindings) {
    if (wishes && bindingsOf(session).length === 0) heard.set(session, { log: 0, ...heard.get(session), call: noteCount });
  }
  wishes = next;
  for (const { names } of next.bindings) for (const name of names) if (!bound.has(name)) { bound.add(name); addBinding(name); }
  const navigator = next.agent ? Object.freeze({ ...usualNavigator, userAgent: next.agent }) : usualNavigator;
  if (globalThis.navigator?.userAgent !== navigator.userAgent) {
    try { globalThis.navigator = navigator; } catch { /* The page keeps its own. */ }
  }
  for (const [id, { session, request }] of paused) {
    if (!next.pauses.some(p => p.session === session)) { paused.delete(id); depart(request); }
  }
  mediaChanged();
}
function arrive(cdp) {
  setUp(cdp);
  for (const source of cdp.scripts) { try { runScript(source, 'new document script'); } catch (e) { report(e); } settle(); }
}

// Requests of the page's scripts. A blocked one fails here and a paused one waits, so neither reaches the host.

const paused = new Map(); // Request id -> { session, request, told }.
let heldCount = 0;
const wildcard = pattern => new RegExp(`^${pattern.replace(/\\([*?])|([*?])|([\\^$.+()[\]{}|/])/g, (_, quoted, wild, other) => quoted ? `\\${quoted}` : wild === '*' ? '[^]*' : wild ? '[^]' : `\\${other}`)}$`);
const fits = (pattern, url) => wildcard(pattern).test(url);
function depart({ id, url, module }) {
  const { agent = '', headers = [] } = wishes ?? {};
  outgoing.push({ id, url, ...module && { module }, ...agent && { agent }, ...headers.length > 0 && { headers } });
}
/** Answers a request without the host. Its sender may still be running, so the answer comes later. */
const answerLater = (id, response) => { Promise.resolve().then(() => commands.response({ id, ...response })); };
function leave(request) {
  const { id, url, kind } = request;
  if (wishes?.blocked.some(pattern => fits(pattern, url))) { answerLater(id, { ok: false }); return; }
  const owner = wishes?.pauses.find(p => p.patterns.some(([pattern, only]) => (only === '' || only === kind) && fits(pattern, url)));
  if (!owner) { depart(request); return; }
  heldCount++;
  paused.set(id, { session: owner.session, request, told: false });
}
/** Grows when `events` has something new for a client. */
const news = () => noteCount + heldCount;
/** What one session has not heard yet, as [method, params as JSON], and whether the page has loaded. */
function events({ session, prefix, frame, context, console: wants, replay }) {
  const keep = { prefix, group: `${session}/console` }, from = heard.get(session) ?? { log: 0, call: 0 };
  const names = bindingsOf(session), rows = [];
  const add = (method, params) => { rows.push([method, JSON.stringify(params)]); };
  const shown = value => { try { return remote(value, keep); } catch { return { type: typeof value, description: '' }; } };
  if (wants && replay) trimConsole();
  const logs = wants ? consoleNotes.filter(e => replay || e.n > from.log) : [];
  const calls = bindingNotes.list.filter(e => e.n > from.call && names.includes(e.binding));
  const notes = calls.length ? logs.concat(calls).sort((a, b) => a.n - b.n) : logs;
  for (const { n, type, args, time, binding, payload } of notes) {
    if (binding !== undefined) add('Runtime.bindingCalled', { name: binding, payload, executionContextId: context });
    else {
      const values = args.map(shown);
      if (n <= clearedThrough) for (const value of values) handles.delete(value.objectId);
      add('Runtime.consoleAPICalled', { type, args: values, executionContextId: context, timestamp: time });
    }
  }
  heard.set(session, { log: wants ? noteCount : from.log, call: noteCount });
  for (const [id, entry] of paused) {
    if (entry.told || entry.session !== session) continue;
    entry.told = true;
    const { url, kind } = entry.request;
    add('Fetch.requestPaused', { requestId: `${prefix}${id}`, frameId: frame, resourceType: kind,
      request: { url: url.replace(/#[^]*$/, ''), method: 'GET', headers: {}, initialPriority: 'High', referrerPolicy: 'strict-origin-when-cross-origin' } });
  }
  return { loaded: stage === 'loaded', rows };
}

// Media queries. Width, height and orientation come from the viewport, the rest from what a client emulates.

const mediaLists = [];
const LENGTH = { px: 1, em: 16, rem: 16 };
function featureMatches(text) {
  const [, name, value] = /^\(\s*([a-z-]+)\s*(?::\s*([^)]*?)\s*)?\)$/.exec(text) ?? [];
  const emulated = wishes?.media.features.find(f => f.name === name && f.value !== '')?.value;
  const size = /^(min-|max-)?(width|height)$/.exec(name ?? '');
  if (size) {
    const now = view[size[2]];
    if (value === undefined) return !size[1] && now > 0;
    const [, n, unit] = /^([\d.]+)(px|em|rem)?$/.exec(value) ?? [];
    if (n === undefined || !unit && +n !== 0) return null;
    const length = n * (LENGTH[unit] ?? 1);
    return size[1] === 'min-' ? now >= length : size[1] === 'max-' ? now <= length : now === length;
  }
  const usual = { __proto__: null, orientation: view.height >= view.width ? 'portrait' : 'landscape', 'prefers-color-scheme': 'light',
    'prefers-reduced-motion': 'no-preference', 'prefers-contrast': 'no-preference', 'forced-colors': 'none', hover: 'hover', pointer: 'fine' }[name];
  if (usual === undefined) return null;
  const actual = emulated ?? usual;
  return value === undefined ? actual !== 'none' && actual !== 'no-preference' : actual === value;
}
/** Whether a media query list applies. A query that cannot be read never does. */
function mediaMatches(list) {
  return list === '' || list.split(',').some(query => {
    const parts = /^\s*(?:(not|only)\s+)?(?:(?!not\b|only\b|and\b)([a-z]+)(?=\s|$))?\s*([^]*?)\s*$/.exec(query);
    if (!parts) return false;
    const [, prefix, type, rest] = parts, tests = [];
    if (prefix && !type && prefix === 'only' || !type && rest === '') return false;
    if (rest !== '') {
      const conditions = (type ? rest.replace(/^and\s+/, '') : rest).split(/\s+and\s+/);
      if (type && !/^and\s/.test(rest)) return false;
      tests.push(...conditions.map(featureMatches));
      if (tests.includes(null)) return false;
    }
    const all = (!type || type === 'all' || type === (wishes?.media.type || 'screen')) && tests.every(Boolean);
    return prefix === 'not' ? !all : all;
  });
}
class MediaQueryList extends EventTarget {
  #last; onchange = null;
  constructor(media) { super(); Object.defineProperty(this, 'media', { value: media, enumerable: true }); this.#last = this.matches; }
  get matches() { return mediaMatches(this.media); }
  addListener(f) { this.addEventListener('change', f); }
  removeListener(f) { this.removeEventListener('change', f); }
  static update(list) {
    const now = list.matches;
    if (now === list.#last) return;
    list.#last = now;
    const event = Object.assign(new Event('change'), { matches: now, media: list.media });
    try { list.onchange?.call(list, event); } catch (e) { report(e); }
    fire(list, event);
  }
}
const updateMedia = MediaQueryList.update;
delete MediaQueryList.update;
const mediaChanged = () => { for (const list of mediaLists) updateMedia(list); lookAgain(); };
const matchMedia = text => {
  const list = new MediaQueryList(lower(`${text}`).trim());
  mediaLists.push(list);
  return list;
};

// Touch input

class TouchEvent extends UIEvent {
  constructor(type, init) { super(type, init); fields(this, init, { touches: [], targetTouches: [], changedTouches: [], ...KEYS }); }
}
for (const [name, value] of Object.entries({ MediaQueryList, matchMedia, TouchEvent })) Object.defineProperty(window, name, { value, writable: true, configurable: true });
const touches = new Map(); // Finger id -> its Touch now.
let tap = null; // Where a single finger went down, until it moves away or a handler cancels it.
const TAP_SLOP = 15;
/** `points` are the fingers that are down after the event. */
function touch({ type, points, modifiers: held = 0 }) {
  const now = new Map(points.map(p => [p.id, p])), changed = [];
  const made = (p, element) => Object.freeze({ identifier: p.id, target: element, clientX: p.x, clientY: p.y, screenX: p.x, screenY: p.y, pageX: p.x + scrolled.x, pageY: p.y + scrolled.y });
  if (type === 'touchStart') {
    for (const p of points) {
      const element = touches.has(p.id) ? null : hit(p.x, p.y);
      if (element) { touches.set(p.id, made(p, element)); changed.push(touches.get(p.id)); }
    }
    tap = touches.size === 1 && changed.length === 1 ? { x: changed[0].clientX, y: changed[0].clientY } : null;
  } else if (type === 'touchMove') {
    for (const [id, old] of touches) {
      const p = now.get(id);
      if (!p || p.x === old.clientX && p.y === old.clientY) continue;
      touches.set(id, made(p, old.target));
      changed.push(touches.get(id));
      if (tap && Math.hypot(p.x - tap.x, p.y - tap.y) > TAP_SLOP) tap = null;
    }
  } else {
    changed.push(...touches.values());
    touches.clear();
  }
  const all = [...touches.values()];
  for (const element of new Set(changed.map(t => t.target))) {
    const mine = list => listOf(list.filter(t => t.target === element));
    const event = new TouchEvent(lower(type), { bubbles: true, cancelable: type !== 'touchCancel', view: window, ...modifiers(held),
      touches: listOf(all), targetTouches: mine(all), changedTouches: mine(changed) });
    if (!fire(element, event)) tap = null;
  }
  if (type === 'touchCancel') tap = null;
  if (type !== 'touchEnd' || !tap) return;
  const at = { ...tap, modifiers: held };
  tap = null;
  mouse({ ...at, type: 'mouseMoved' });
  mouse({ ...at, type: 'mousePressed', button: 'left', buttons: 1, clickCount: 1 });
  mouse({ ...at, type: 'mouseReleased', button: 'left', clickCount: 1 });
}

const remoteCommands = {
  setup({ cdp }) { setUp(cdp); },
  discardConsole() { clearConsole(); consoleNotes.length = 0; },
  touch,
  /** What a client decided about a paused request. */
  decide({ id, session, what, url, ...response }) {
    replying(() => {
      const entry = paused.get(id);
      if (!entry || entry.session !== session) failWith('Invalid InterceptionId.');
      paused.delete(id);
      if (what === 'continue') depart({ ...entry.request, ...url && { url } }); else answerLater(id, response);
      return {};
    });
  },
  /** Evaluates source text. Replies { result, exceptionDetails? }. */
  object({ expression: source, ...options }) { replying(() => finish(options, () => runScript(source, 'expression'))); },
  /** Calls a function given as source text, with `self` as `this` when there is one. */
  call({ declaration, self, args, ...options }) {
    replying(() => {
      const target = self === undefined ? globalThis : heldBy(self).value, values = args.map(argument);
      return finish(options, () => {
        const f = runScript(`(${declaration}\n)`, 'expression');
        if (typeof f !== 'function') failWith('Given expression does not evaluate to a function');
        return Reflect.apply(f, target, values);
      });
    });
  },
  properties({ id, own, accessors, prefix }) {
    replying(() => {
      const { value, group } = heldBy(id), keep = { prefix, group }, proto = Object.getPrototypeOf(Object(value));
      return {
        result: propertiesOf(value, { own, accessors, keep }),
        internalProperties: proto === null ? [] : [{ name: '[[Prototype]]', value: remote(proto, keep) }],
      };
    });
  },
  release({ id }) { handles.delete(id); },
  releaseGroup({ group }) { for (const [id, held] of handles) if (held.group === group) handles.delete(id); },
  /** Where a held node is: { order, count }, with a null order for the document. */
  place({ id }) {
    replying(() => {
      const { value } = heldBy(id);
      if (!(value instanceof Node)) failWith('Object id doesn\'t reference a Node');
      if (value === document) return { order: null, count: 0 };
      const list = ordered(), order = list.indexOf(value);
      if (order < 0) failWith(value instanceof Element ? 'the element is not in the document' : 'only elements and the document can be found by object');
      return { order, count: list.length };
    });
  },
  /** The opposite of `place`. */
  resolve({ prefix, group, ...at }) { replying(() => ({ object: remote(elementAt(at), { prefix, group }) })); },
  scrollPage({ x, y }) { replying(() => { scrollPage(x, y); return {}; }); },
  edit({ what, ...at }) {
    replying(() => {
      const element = elementAt(at);
      if (element === document) failWith('Node is not an Element');
      EDITS[what](element, at);
      return {};
    });
  },
  exception({ id, prefix }) {
    replying(() => {
      const { value, group } = heldBy(id);
      if (!(value instanceof Error)) failWith('errorObjectId is not a JS error object');
      return { exceptionDetails: thrownDetails(value, { prefix, group }) };
    });
  },
};
