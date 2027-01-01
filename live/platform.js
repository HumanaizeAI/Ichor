// Encoding, URL query and storage APIs for trusted pages, written for Ichor. No engine or
// network access is needed, so this file runs in any V8 context.
//
// scripts/build-live inserts it into web.js. It also works after web.js in the same script, where
// web.js must stay the script's result: a declaration that binds nothing leaves it unchanged.
// DOMException comes from web.js and is looked up only when an error is thrown.
const {} = (() => {
'use strict';
const QUOTA = 5 * 1024 * 1024; // UTF-16 units of keys and values in each storage area.
const fail = (message, name) => { throw new globalThis.DOMException(message, name); };
const need = (args, count) => {
  if (args.length < count) throw new TypeError(`${count} argument${count > 1 ? 's' : ''} required, got ${args.length}`);
};
const isObject = value => typeof value === 'object' ? value !== null : typeof value === 'function';
const optionsOf = value => {
  if (value !== undefined && value !== null && !isObject(value)) throw new TypeError('options must be an object');
  return value ?? {};
};
/** A string without lone surrogates. */
const scalar = value => `${value}`.replace(/\p{Surrogate}/gu, '\ufffd');

// UTF-8

/** Writes as many whole characters of `text` as fit in `bytes`. */
function writeUtf8(text, bytes) {
  let read = 0, written = 0;
  while (read < text.length) {
    let c = text.codePointAt(read);
    const units = c > 0xffff ? 2 : 1;
    if (c >= 0xd800 && c <= 0xdfff) c = 0xfffd;
    const size = c < 0x80 ? 1 : c < 0x800 ? 2 : c < 0x10000 ? 3 : 4;
    if (written + size > bytes.length) break;
    if (size === 1) bytes[written] = c;
    else {
      for (let i = size - 1; i > 0; i--, c >>= 6) bytes[written + i] = 0x80 | c & 0x3f;
      bytes[written] = 0xf00 >> size & 0xff | c;
    }
    written += size;
    read += units;
  }
  return { read, written };
}
const toUtf8 = text => {
  const bytes = new Uint8Array(text.length * 3);
  return bytes.slice(0, writeUtf8(text, bytes).written);
};

const freshState = () => ({ missing: 0, point: 0, low: 0x80, high: 0xbf });
/** Decodes `bytes` to UTF-16 units. `state` keeps a character split between calls. */
function readUtf8(state, bytes, fatal, end) {
  const units = new Uint16Array(bytes.length + 2);
  let count = 0;
  const bad = () => {
    Object.assign(state, freshState());
    if (fatal) throw new TypeError('the data is not valid UTF-8');
    units[count++] = 0xfffd;
  };
  for (let i = 0; i < bytes.length; i++) {
    const b = bytes[i];
    if (state.missing === 0) {
      if (b < 0x80) units[count++] = b;
      else if (b < 0xc2 || b > 0xf4) bad();
      else {
        state.missing = b < 0xe0 ? 1 : b < 0xf0 ? 2 : 3;
        state.point = b & 0x3f >> state.missing;
        // These bounds reject overlong forms, surrogates and values past U+10FFFF.
        state.low = b === 0xe0 ? 0xa0 : b === 0xf0 ? 0x90 : 0x80;
        state.high = b === 0xed ? 0x9f : b === 0xf4 ? 0x8f : 0xbf;
      }
    } else if (b < state.low || b > state.high) {
      bad();
      i--; // This byte may start the next character.
    } else {
      state.low = 0x80;
      state.high = 0xbf;
      state.point = state.point << 6 | b & 0x3f;
      if (--state.missing > 0) continue;
      if (state.point > 0xffff) {
        units[count++] = 0xd7c0 + (state.point >> 10);
        units[count++] = 0xdc00 | state.point & 0x3ff;
      } else units[count++] = state.point;
    }
  }
  if (end && state.missing) bad();
  return units.subarray(0, count);
}
function textOf(units) {
  const parts = [];
  for (let i = 0; i < units.length; i += 8192) parts.push(String.fromCharCode(...units.subarray(i, i + 8192)));
  return parts.join('');
}

const getterOf = (prototype, key) => Object.getOwnPropertyDescriptor(prototype, key).get;
const arrayName = getterOf(Object.getPrototypeOf(Uint8Array.prototype), Symbol.toStringTag);
const bufferSizes = [ArrayBuffer, globalThis.SharedArrayBuffer].filter(Boolean).map(B => getterOf(B.prototype, 'byteLength'));
function bytesOf(source) {
  if (source === undefined) return new Uint8Array();
  // A detached buffer has no bytes and cannot be viewed.
  if (ArrayBuffer.isView(source)) {
    return source.byteLength ? new Uint8Array(source.buffer, source.byteOffset, source.byteLength) : new Uint8Array();
  }
  for (const size of bufferSizes) {
    let length;
    try { length = size.call(source); } catch { continue; }
    return length ? new Uint8Array(source) : new Uint8Array();
  }
  throw new TypeError('expected an ArrayBuffer or a view of one');
}

class TextEncoder {
  #brand;
  get encoding() { this.#brand; return 'utf-8'; }
  encode(input = '') { this.#brand; return toUtf8(`${input}`); }
  encodeInto(source, destination) {
    this.#brand;
    need(arguments, 2);
    source = `${source}`;
    if (arrayName.call(destination) !== 'Uint8Array') throw new TypeError('destination must be a Uint8Array');
    return writeUtf8(source, destination);
  }
}

class TextDecoder {
  #encoding = 'utf-8';
  #fatal; #ignoreBOM; #state = freshState(); #started = false; #streaming = false;
  constructor(label = 'utf-8', options = {}) {
    label = `${label}`;
    options = optionsOf(options);
    if (/^[\t\n\f\r ]*(?:csshiftjis|ms932|ms_kanji|shift[-_]jis|sjis|windows-31j|x-sjis)[\t\n\f\r ]*$/i.test(label)) {
      this.#encoding = 'shift_jis';
    } else if (!/^[\t\n\f\r ]*(?:(?:unicode-1-1-)?utf-8|utf8|unicode11utf8|(?:x-)?unicode20utf8)[\t\n\f\r ]*$/i.test(label)) {
      throw new RangeError('unsupported encoding');
    }
    this.#fatal = !!options.fatal;
    this.#ignoreBOM = !!options.ignoreBOM;
  }
  get encoding() { return this.#encoding; }
  get fatal() { return this.#fatal; }
  get ignoreBOM() { return this.#ignoreBOM; }
  decode(input, options) {
    if (!this.#streaming) {
      this.#state = this.#encoding === 'shift_jis' ? { lead: 0 } : freshState();
      this.#started = false;
    }
    const bytes = bytesOf(input);
    this.#streaming = !!optionsOf(options).stream;
    if (this.#encoding === 'shift_jis') return textOf(readShiftJis(this.#state, bytes, this.#fatal, !this.#streaming));
    let units = readUtf8(this.#state, bytes, this.#fatal, !this.#streaming);
    if (units.length && !this.#started) {
      this.#started = true;
      if (!this.#ignoreBOM && units[0] === 0xfeff) units = units.subarray(1);
    }
    return textOf(units);
  }
}

// Base64

const ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
const functions = {
  btoa(data) {
    need(arguments, 1);
    data = `${data}`;
    if (/[^\0-\xff]/.test(data)) fail('the string has characters outside Latin-1', 'InvalidCharacterError');
    let output = '';
    for (let i = 0; i < data.length; i += 3) {
      const left = data.length - i;
      const group = data.charCodeAt(i) << 16 | (left > 1 ? data.charCodeAt(i + 1) << 8 : 0) | (left > 2 ? data.charCodeAt(i + 2) : 0);
      output += ALPHABET[group >> 18] + ALPHABET[group >> 12 & 63] +
        (left > 1 ? ALPHABET[group >> 6 & 63] : '=') + (left > 2 ? ALPHABET[group & 63] : '=');
    }
    return output;
  },
  atob(data) {
    need(arguments, 1);
    data = `${data}`.replace(/[\t\n\f\r ]+/g, '');
    if (data.length % 4 === 0) data = data.replace(/==?$/, '');
    if (data.length % 4 === 1 || /[^A-Za-z0-9+/]/.test(data)) fail('the string is not valid base64', 'InvalidCharacterError');
    let output = '', group = 0, bits = 0;
    for (let i = 0; i < data.length; i++) {
      group = (group << 6 | ALPHABET.indexOf(data[i])) & 0xffff;
      bits += 6;
      if (bits >= 8) output += String.fromCharCode(group >> (bits -= 8) & 0xff);
    }
    return output;
  },
};

// URLSearchParams

const decodePart = text => {
  text = text.replace(/\+/g, ' ');
  if (!text.includes('%')) return text;
  const bytes = toUtf8(text);
  let count = 0;
  for (let i = 0; i < bytes.length; i++, count++) {
    const hex = bytes[i] === 0x25 ? String.fromCharCode(...bytes.subarray(i + 1, i + 3)) : '';
    if (/^[0-9a-f]{2}$/i.test(hex)) {
      bytes[count] = parseInt(hex, 16);
      i += 2;
    } else bytes[count] = bytes[i];
  }
  return textOf(readUtf8(freshState(), bytes.subarray(0, count), false, true));
};
const encodePart = text => encodeURIComponent(text)
  .replace(/%20/g, '+').replace(/[!'()~]/g, c => '%' + c.charCodeAt(0).toString(16).toUpperCase());

const iteratorBase = Object.getPrototypeOf(Object.getPrototypeOf([][Symbol.iterator]()));
/** Walks the live list, so changes made during a loop are seen. */
class ParamsIterator {
  #list; #pick; #at = 0;
  constructor(list, pick) { this.#list = list; this.#pick = pick; }
  next() {
    if (this.#at >= this.#list.length) return { value: undefined, done: true };
    return { value: this.#pick(this.#list[this.#at++]), done: false };
  }
}
Object.setPrototypeOf(ParamsIterator.prototype, iteratorBase);
delete ParamsIterator.prototype.constructor;

let resetParams;
class URLSearchParams {
  #list = [];
  #changed;
  static {
    // Refill the existing list so iterators see changes to URL.search and URL.href.
    resetParams = (params, query, changed) => {
      params.#changed = changed;
      params.#list.length = 0;
      params.#parse(query);
    };
  }
  #parse(query) {
    for (const part of query.replace(/^\?/, '').split('&')) {
      if (part === '') continue;
      const at = part.indexOf('=');
      this.#list.push(at < 0 ? [decodePart(part), ''] : [decodePart(part.slice(0, at)), decodePart(part.slice(at + 1))]);
    }
  }
  constructor(init = '') {
    if (!isObject(init)) {
      this.#parse(scalar(init));
      return;
    }
    const iterate = init[Symbol.iterator];
    if (iterate !== undefined && iterate !== null) {
      if (typeof iterate !== 'function') throw new TypeError('init is not iterable');
      for (const pair of { [Symbol.iterator]: () => iterate.call(init) }) {
        if (!isObject(pair)) throw new TypeError('each entry must be a [name, value] pair');
        const items = [...pair].map(scalar);
        if (items.length !== 2) throw new TypeError('each entry must be a [name, value] pair');
        this.#list.push(items);
      }
      return;
    }
    const record = new Map();
    for (const key of Reflect.ownKeys(init)) {
      if (Reflect.getOwnPropertyDescriptor(init, key)?.enumerable) record.set(scalar(key), scalar(init[key]));
    }
    this.#list.push(...record);
  }
  get size() { return this.#list.length; }
  append(name, value) {
    need(arguments, 2);
    this.#list.push([scalar(name), scalar(value)]);
    this.#changed?.();
  }
  delete(name, value = undefined) {
    need(arguments, 1);
    this.#drop(this.#matching(name, value));
    this.#changed?.();
  }
  get(name) {
    need(arguments, 1);
    return this.#matching(name)[0]?.[1] ?? null;
  }
  getAll(name) {
    need(arguments, 1);
    return this.#matching(name).map(pair => pair[1]);
  }
  has(name, value = undefined) {
    need(arguments, 1);
    return this.#matching(name, value).length > 0;
  }
  set(name, value) {
    need(arguments, 2);
    name = scalar(name);
    value = scalar(value);
    const [first, ...rest] = this.#matching(name);
    if (!first) this.#list.push([name, value]);
    else {
      first[1] = value;
      this.#drop(rest);
    }
    this.#changed?.();
  }
  sort() {
    this.#list.sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0);
    this.#changed?.();
  }
  forEach(callback, thisArg = undefined) {
    need(arguments, 1);
    if (typeof callback !== 'function') throw new TypeError('callback must be a function');
    for (let i = 0; i < this.#list.length; i++) callback.call(thisArg, this.#list[i][1], this.#list[i][0], this);
  }
  entries() { return new ParamsIterator(this.#list, pair => [...pair]); }
  keys() { return new ParamsIterator(this.#list, pair => pair[0]); }
  values() { return new ParamsIterator(this.#list, pair => pair[1]); }
  toString() { return this.#list.map(pair => pair.map(encodePart).join('=')).join('&'); }
  #matching(name, value) {
    name = scalar(name);
    if (value !== undefined) value = scalar(value);
    return this.#list.filter(pair => pair[0] === name && (value === undefined || pair[1] === value));
  }
  /** Edits in place because iterators hold the list. */
  #drop(pairs) {
    const gone = new Set(pairs);
    let count = 0;
    for (const pair of this.#list) if (!gone.has(pair)) this.#list[count++] = pair;
    this.#list.length = count;
  }
}

// Storage. Each page has its own context, so areas start empty and end with the page.

const areas = new WeakMap(); // Storage object -> { items, used }
const areaOf = storage => {
  const area = areas.get(storage);
  if (!area) throw new TypeError('Illegal invocation');
  return area;
};
let creating = false;
class Storage {
  constructor() { if (!creating) throw new TypeError('Illegal constructor'); }
  get length() { return areaOf(this).items.size; }
  key(index) {
    const { items } = areaOf(this);
    need(arguments, 1);
    return [...items.keys()][index >>> 0] ?? null;
  }
  getItem(key) {
    const { items } = areaOf(this);
    need(arguments, 1);
    return items.get(`${key}`) ?? null;
  }
  setItem(key, value) {
    const area = areaOf(this);
    need(arguments, 2);
    key = `${key}`;
    value = `${value}`;
    const old = area.items.get(key);
    const used = area.used + value.length - (old === undefined ? -key.length : old.length);
    if (used > QUOTA) fail('the storage quota has been exceeded', 'QuotaExceededError');
    area.items.set(key, value);
    area.used = used;
  }
  removeItem(key) {
    const area = areaOf(this);
    need(arguments, 1);
    key = `${key}`;
    const old = area.items.get(key);
    if (old === undefined) return;
    area.items.delete(key);
    area.used -= key.length + old.length;
  }
  clear() {
    const area = areaOf(this);
    area.items.clear();
    area.used = 0;
  }
}
const { setItem, removeItem } = Storage.prototype;
/** Items also read, write, delete and list as properties unless a built-in member hides them. */
function createStorage() {
  creating = true;
  const target = new Storage();
  creating = false;
  const area = { items: new Map(), used: 0 };
  const shows = key => typeof key === 'string' && area.items.has(key) && !(key in target);
  const storage = new Proxy(target, {
    get: (_, key, receiver) => shows(key) ? area.items.get(key) : Reflect.get(target, key, receiver),
    has: (_, key) => shows(key) || key in target,
    set(_, key, value, receiver) {
      if (typeof key !== 'string' || receiver !== storage) return Reflect.set(target, key, value, receiver);
      setItem.call(storage, key, value);
      return true;
    },
    deleteProperty(_, key) {
      if (!shows(key)) return Reflect.deleteProperty(target, key);
      removeItem.call(storage, key);
      return true;
    },
    ownKeys: () => [...[...area.items.keys()].filter(shows), ...Reflect.ownKeys(target)],
    getOwnPropertyDescriptor: (_, key) => shows(key)
      ? { value: area.items.get(key), writable: true, enumerable: true, configurable: true }
      : Reflect.getOwnPropertyDescriptor(target, key),
    defineProperty(_, key, descriptor) {
      if (typeof key !== 'string') return Reflect.defineProperty(target, key, descriptor);
      if (descriptor.get || descriptor.set) return false;
      setItem.call(storage, key, descriptor.value);
      return true;
    },
    preventExtensions: () => false,
  });
  areas.set(storage, area);
  return storage;
}

// Install with the property attributes Web IDL gives them.

const tag = (prototype, name) => Object.defineProperty(prototype, Symbol.toStringTag, { value: name, configurable: true });
for (const Type of [TextEncoder, TextDecoder, URLSearchParams, Storage, ParamsIterator]) {
  for (const key of Object.getOwnPropertyNames(Type.prototype)) {
    if (key !== 'constructor') Object.defineProperty(Type.prototype, key, { enumerable: true });
  }
  if (Type === ParamsIterator) continue;
  tag(Type.prototype, Type.name);
  Object.defineProperty(globalThis, Type.name, { value: Type, writable: true, configurable: true });
}
tag(ParamsIterator.prototype, 'URLSearchParams Iterator');
Object.defineProperty(URLSearchParams.prototype, Symbol.iterator,
  { value: URLSearchParams.prototype.entries, writable: true, configurable: true });
for (const [name, value] of Object.entries(functions)) {
  Object.defineProperty(globalThis, name, { value, writable: true, enumerable: true, configurable: true });
}
for (const name of ['localStorage', 'sessionStorage']) {
  const storage = createStorage();
  Object.defineProperty(globalThis, name, { get: () => storage, enumerable: true, configurable: true });
}
// live/urlapi.js takes these and removes the property, so pages never see it.
Object.defineProperty(globalThis, 'urlTools', { value: { scalar, need, URLSearchParams, resetParams }, configurable: true });
return {};
})();
