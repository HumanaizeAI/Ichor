// The History API for same-document routes, written for Ichor. Entries only ever hold URLs that
// this document may show, so nothing here loads a page or moves it to another origin.
{
  // A structured clone of the values pages keep in history.state.
  const cloneState = (value, seen = new Map()) => {
    const refuse = () => { throw new DOMException('history state could not be cloned', 'DataCloneError'); };
    if (typeof value === 'function' || typeof value === 'symbol') refuse();
    if (typeof value !== 'object' || value === null) return value;
    if (seen.has(value)) return seen.get(value);
    if (value instanceof EventTarget || value instanceof Event) refuse();
    const tag = Object.prototype.toString.call(value).slice(8, -1);
    const again = v => cloneState(v, seen);
    let copy;
    if (tag === 'Object') copy = {};
    else if (tag === 'Array') copy = new Array(value.length);
    else if (tag === 'Map') copy = new Map();
    else if (tag === 'Set') copy = new Set();
    else if (tag === 'Date') copy = new Date(value.getTime());
    else if (tag === 'RegExp') copy = new RegExp(value.source, value.flags);
    else if (tag === 'Boolean' || tag === 'Number' || tag === 'String') copy = Object(value.valueOf());
    else if (tag === 'ArrayBuffer') copy = value.slice(0);
    else if (ArrayBuffer.isView(value)) {
      copy = new globalThis[tag](again(value.buffer), value.byteOffset, tag === 'DataView' ? value.byteLength : value.length);
    } else refuse();
    seen.set(value, copy);
    if (tag === 'Object' || tag === 'Array') for (const key of Object.keys(value)) {
      Object.defineProperty(copy, key, { value: again(value[key]), writable: true, enumerable: true, configurable: true });
    } else if (tag === 'Map') value.forEach((v, k) => copy.set(again(k), again(v)));
    else if (tag === 'Set') value.forEach(v => copy.add(again(v)));
    return copy;
  };

  // The canonical form of a reference. The leading space, which URL parsing strips, keeps Blood from
  // returning an absolute http URL as it was written. A reference it cannot parse keeps the space.
  const canonical = (base, url) => withText('resolve', 0, base, ` ${url}`);
  // What a new URL must share with the current one: scheme, user and host, or else all but the fragment.
  const fixed = url => (/^https?:\/\/[^/?#]*/.exec(url) ?? /^[^#]*/.exec(url))[0];
  const rewritten = url => {
    const next = canonical(document.baseURI, url);
    if (next.startsWith(' ') || fixed(next) !== fixed(canonical(documentUrl, documentUrl))) {
      throw new DOMException('history cannot show a URL of another origin', 'SecurityError');
    }
    return next;
  };

  class PopStateEvent extends Event {
    constructor(type, init) { super(type, init); this.state = init?.state ?? null; }
  }
  class HashChangeEvent extends Event {
    constructor(type, init) { super(type, init); this.oldURL = init?.oldURL ?? ''; this.newURL = init?.newURL ?? ''; }
  }

  const entries = [];
  pageInitializers.push(() => entries.push({ url: documentUrl, state: null }));
  let index = 0, state = null, restoration = 'auto';
  const change = (data, url, push) => {
    const entry = { url: url === undefined || url === null || `${url}` === '' ? documentUrl : rewritten(url), state: cloneState(data) };
    if (push) entries.splice(++index, entries.length, entry);
    else entries[index] = entry;
    documentUrl = entry.url;
    state = cloneState(entry.state);
  };
  const traverse = delta => {
    const entry = entries[index + delta];
    if (!entry) return;
    index += delta;
    const oldURL = documentUrl, newURL = documentUrl = entry.url;
    state = cloneState(entry.state);
    window.dispatchEvent(new PopStateEvent('popstate', { state }));
    const fragment = url => url.slice(url.indexOf('#') >>> 0);
    if (fragment(oldURL) !== fragment(newURL)) window.dispatchEvent(new HashChangeEvent('hashchange', { oldURL, newURL }));
  };

  class History {
    get length() { return entries.length; }
    get state() { return state; }
    get scrollRestoration() { return restoration; }
    set scrollRestoration(value) { if (value === 'auto' || value === 'manual') restoration = value; }
    pushState(data, unused, url) { change(data, url, true); }
    replaceState(data, unused, url) { change(data, url, false); }
    go(delta) {
      const by = Math.trunc(+delta) || 0;
      if (by === 0) throw new DOMException('reloading the page is not supported', 'NotSupportedError');
      addTimer(() => traverse(by), 0, [], false); // Traversal is a task, as in a browser.
    }
    back() { this.go(-1); }
    forward() { this.go(1); }
  }
  for (const [name, value] of Object.entries({ History, history: new History(), PopStateEvent, HashChangeEvent })) {
    Object.defineProperty(window, name, { value, enumerable: true });
  }
  window.onpopstate = window.onhashchange = null;
}
