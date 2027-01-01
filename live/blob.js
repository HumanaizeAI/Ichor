// Blob, File and FileReader for trusted pages, written for Ichor. Bytes live in memory and
// nothing here touches the host's files. scripts/build-live inserts this after platform.js.
const {} = (() => {
'use strict';
// Taken before page scripts run, which may replace the globals.
const { setTimeout: later, btoa, TextEncoder, TextDecoder, EventTarget, Event, DOMException } = globalThis;
const encoder = new TextEncoder();
const bufferSize = Object.getOwnPropertyDescriptor(ArrayBuffer.prototype, 'byteLength').get;
const isBuffer = value => { try { bufferSize.call(value); return true; } catch { return false; } };
const isObject = value => typeof value === 'object' ? value !== null : typeof value === 'function';
const optionsOf = value => {
  if (value !== undefined && value !== null && !isObject(value)) throw new TypeError('options must be an object');
  return value ?? {};
};
const scalar = value => `${value}`.replace(/\p{Surrogate}/gu, '\ufffd');
const mime = value => /^[ -~]*$/.test(value = `${value}`) ? value.toLowerCase() : '';
const integer = value => Number.isFinite(value = +value) ? Math.trunc(value) + 0 : 0;
/** One character for each byte. */
const binary = bytes => {
  const parts = [];
  for (let i = 0; i < bytes.length; i += 8192) parts.push(String.fromCharCode(...bytes.subarray(i, i + 8192)));
  return parts.join('');
};
let bytesOf;

class Blob {
  #bytes; #type; // The bytes never change, so slices and reads copy them out.
  static { bytesOf = blob => blob.#bytes; }
  constructor(parts = undefined, options = undefined) {
    if (parts !== undefined && (!isObject(parts) || typeof parts[Symbol.iterator] !== 'function')) {
      throw new TypeError('blob parts must be an iterable object');
    }
    const items = Array.from(parts ?? [], part =>
      isObject(part) && (#bytes in part) ? part.#bytes
        : ArrayBuffer.isView(part) ? new Uint8Array(part.buffer, part.byteOffset, part.byteLength).slice()
        : isBuffer(part) ? new Uint8Array(part).slice()
        : `${part}`);
    const { endings = 'transparent', type = '' } = optionsOf(options);
    if (`${endings}` !== 'transparent' && `${endings}` !== 'native') throw new TypeError('unknown endings value');
    const chunks = items.map(item => typeof item !== 'string' ? item
      : encoder.encode(`${endings}` === 'native' ? item.replace(/\r\n?/g, '\n') : item));
    this.#bytes = new Uint8Array(chunks.reduce((size, chunk) => size + chunk.length, 0));
    let at = 0;
    for (const chunk of chunks) {
      this.#bytes.set(chunk, at);
      at += chunk.length;
    }
    this.#type = mime(type);
  }
  get size() { return this.#bytes.length; }
  get type() { return this.#type; }
  slice(start = 0, end = undefined, contentType = '') {
    const size = this.#bytes.length;
    const at = value => value < 0 ? Math.max(size + value, 0) : Math.min(value, size);
    const from = at(integer(start));
    const to = end === undefined ? size : at(integer(end));
    const out = new Blob();
    out.#bytes = this.#bytes.subarray(from, Math.max(from, to));
    out.#type = mime(contentType);
    return out;
  }
  async arrayBuffer() { return this.#bytes.slice().buffer; }
  async bytes() { return this.#bytes.slice(); }
  async text() { return new TextDecoder().decode(this.#bytes); }
}

class File extends Blob {
  #name; #lastModified;
  constructor(parts, name, options = undefined) {
    if (arguments.length < 2 || parts === undefined) throw new TypeError('File needs its parts and a name');
    super(parts, options);
    this.#name = scalar(name);
    const { lastModified } = optionsOf(options);
    this.#lastModified = lastModified === undefined ? Date.now() : integer(lastModified);
  }
  get name() { return this.#name; }
  get lastModified() { return this.#lastModified; }
  get webkitRelativePath() { this.#name; return ''; }
}

class ProgressEvent extends Event {
  #computable; #loaded; #total;
  constructor(type, init = undefined) {
    super(type, init);
    this.#computable = !!init?.lengthComputable;
    this.#loaded = +(init?.loaded ?? 0);
    this.#total = +(init?.total ?? 0);
  }
  get lengthComputable() { return this.#computable; }
  get loaded() { return this.#loaded; }
  get total() { return this.#total; }
}

const EMPTY = 0, LOADING = 1, DONE = 2;
class FileReader extends EventTarget {
  #state = EMPTY; #result = null; #error = null; #read = 0; #handlers = {};
  static {
    for (const type of ['loadstart', 'progress', 'load', 'abort', 'error', 'loadend']) {
      Object.defineProperty(this.prototype, `on${type}`, {
        get() { return this.#handlers[type] ?? null; },
        set(value) { this.#handlers[type] = typeof value === 'function' ? value : null; },
        enumerable: true, configurable: true,
      });
    }
  }
  get readyState() { return this.#state; }
  get result() { return this.#result; }
  get error() { return this.#error; }
  readAsArrayBuffer(blob) { this.#start(blob, bytes => bytes.slice().buffer); }
  readAsBinaryString(blob) { this.#start(blob, binary); }
  readAsDataURL(blob) {
    this.#start(blob, bytes => `data:${blob.type || 'application/octet-stream'};base64,${btoa(binary(bytes))}`);
  }
  readAsText(blob, encoding = undefined) {
    // Only UTF-8 is decoded. Any other label throws instead of returning wrong text.
    const decoder = new TextDecoder(encoding);
    this.#start(blob, bytes => decoder.decode(bytes));
  }
  abort() {
    this.#result = null;
    if (this.#state !== LOADING) return;
    this.#state = DONE;
    this.#read++;
    this.#error = new DOMException('the read was aborted', 'AbortError');
    this.#fire('abort', 0, 0);
    if (this.#state !== LOADING) this.#fire('loadend', 0, 0);
  }
  #start(blob, convert) {
    const bytes = bytesOf(blob); // Throws a TypeError for anything but a Blob.
    if (this.#state === LOADING) throw new DOMException('the reader is busy', 'InvalidStateError');
    this.#state = LOADING;
    this.#result = this.#error = null;
    const read = ++this.#read, size = bytes.length;
    // A task, so microtasks queued after the call run first. An abort or a newer read ends this one.
    later(() => {
      if (read !== this.#read) return;
      this.#fire('loadstart', 0, size);
      if (read !== this.#read) return;
      if (size) this.#fire('progress', size, size);
      if (read !== this.#read) return;
      let failed = false;
      try { this.#result = convert(bytes); } catch (e) { this.#error = e; failed = true; }
      this.#state = DONE;
      this.#fire(failed ? 'error' : 'load', size, size);
      if (this.#state !== LOADING) this.#fire('loadend', size, size);
    }, 0);
  }
  #fire(type, loaded, total) {
    this.dispatchEvent(new ProgressEvent(type, { lengthComputable: true, loaded, total }));
  }
}
for (const [name, value] of Object.entries({ EMPTY, LOADING, DONE })) {
  for (const target of [FileReader, FileReader.prototype]) Object.defineProperty(target, name, { value, enumerable: true });
}

// Install with the property attributes Web IDL gives them.
for (const Type of [Blob, File, ProgressEvent, FileReader]) {
  for (const key of Object.getOwnPropertyNames(Type.prototype)) {
    if (key !== 'constructor') Object.defineProperty(Type.prototype, key, { enumerable: true });
  }
  Object.defineProperty(Type.prototype, Symbol.toStringTag, { value: Type.name, configurable: true });
  Object.defineProperty(globalThis, Type.name, { value: Type, writable: true, configurable: true });
}
return {};
})();
