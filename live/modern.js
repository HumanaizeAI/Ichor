// Installed inside web.js before page scripts run. Only the native callbacks can
// access V8's serializer and the system random and digest implementations.
{
const key = Symbol();
const state = signal => {
  const value = abortSignals.get(signal);
  if (!value) throw new TypeError('expected an AbortSignal');
  return value;
};
const abort = (signal, reason = new DOMException('The operation was aborted', 'AbortError')) => {
  if (state(signal).reason !== undefined) return;
  // All dependent signals have their reason before the first handler runs.
  const pending = new Set([signal]);
  for (const s of pending) {
    const data = state(s);
    data.reason = reason;
    for (const other of data.dependents) pending.add(other);
    data.dependents.clear();
  }
  for (const s of pending) {
    const { steps } = state(s);
    for (const step of steps) step(reason);
    steps.clear();
    EventTarget.prototype.dispatchEvent.call(s, new Event('abort'));
  }
};
class AbortSignal extends EventTarget {
  constructor(token = undefined) {
    super();
    if (token !== key) throw new TypeError('Illegal constructor');
    abortSignals.set(this, { reason: undefined, steps: new Set(), dependents: new Set() });
  }
  get aborted() { return state(this).reason !== undefined; }
  get reason() { return state(this).reason; }
  #handler = null;
  get onabort() { return this.#handler; }
  #notify = event => this.#handler(event);
  set onabort(value) {
    const fn = typeof value === 'function' ? value : null;
    if (fn && !this.#handler) this.addEventListener('abort', this.#notify);
    if (!fn && this.#handler) this.removeEventListener('abort', this.#notify);
    this.#handler = fn;
  }
  throwIfAborted() {
    const { reason } = state(this);
    if (reason !== undefined) throw reason;
  }
  static abort(reason = undefined) {
    const signal = new AbortSignal(key);
    abort(signal, reason);
    return signal;
  }
  static timeout(ms) {
    const delay = Math.trunc(+ms);
    if (!(delay >= 0 && delay < 2 ** 64)) throw new TypeError('invalid timeout');
    const signal = new AbortSignal(key);
    addTimer(() => abort(signal, new DOMException('The operation timed out', 'TimeoutError')), delay, [], false);
    return signal;
  }
  static any(signals) {
    if (Object(signals) !== signals) throw new TypeError('expected a sequence of signals');
    const sources = [...signals].map(state);
    const done = sources.find(s => s.reason !== undefined);
    if (done) return AbortSignal.abort(done.reason);
    const signal = new AbortSignal(key);
    for (const source of sources) {
      source.dependents.add(signal);
      state(signal).steps.add(() => source.dependents.delete(signal));
    }
    return signal;
  }
}
class AbortController {
  #signal = new AbortSignal(key);
  get signal() { return this.#signal; }
  abort(reason = undefined) { abort(this.#signal, reason); }
}

const structuredClone = {
  structuredClone(value, options = undefined) {
    if (!arguments.length) throw new TypeError('structuredClone needs a value');
    if (options != null && Object(options) !== options) throw new TypeError('invalid clone options');
    const transfer = options?.transfer;
    if (transfer !== undefined && Object(transfer) !== transfer) throw new TypeError('invalid transfer list');
    const list = transfer === undefined ? [] : [...transfer];
    if (list.some(x => Object(x) !== x)) throw new TypeError('expected a transferable object');
    const error = new DOMException('The value cannot be cloned', 'DataCloneError');
    if (new Set(list).size !== list.length) throw error;
    return cloneValue(value, list, error, EventTarget);
  }
}.structuredClone;
Object.defineProperty(window, 'structuredClone', { value: structuredClone, configurable: true, enumerable: true, writable: true });

const algorithms = { __proto__: null, 'sha-1': 1, 'sha-256': 256, 'sha-384': 384, 'sha-512': 512 };
class SubtleCrypto {
  constructor(token = undefined) {
    if (token !== key) throw new TypeError('Illegal constructor');
  }
  async digest(algorithm, data) {
    if (this !== subtle) throw new TypeError('Illegal invocation');
    const name = Object(algorithm) === algorithm ? algorithm.name : algorithm;
    if (name === undefined) throw new TypeError('expected a digest name');
    const id = algorithms[lower(name)];
    if (!id) throw new DOMException('Unsupported digest algorithm', 'NotSupportedError');
    const result = cryptoBytes(id, data);
    if (!result) throw new DOMException('Digest failed', 'OperationError');
    return result;
  }
}
class Crypto {
  constructor(token = undefined) {
    if (token !== key) throw new TypeError('Illegal constructor');
  }
  get subtle() {
    if (this !== crypto) throw new TypeError('Illegal invocation');
    return subtle;
  }
  randomUUID() {
    if (this !== crypto) throw new TypeError('Illegal invocation');
    const buffer = cryptoBytes();
    if (!buffer) throw new DOMException('Random generation failed', 'OperationError');
    const bytes = new Uint8Array(buffer);
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, n => n.toString(16).padStart(2, '0')).join('');
    return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
  }
}
const crypto = new Crypto(key), subtle = new SubtleCrypto(key);
pageInitializers.push(() => {
  const { protocol, hostname } = urlParts();
  const secure = /^(https:|file:)$/i.test(protocol) || /^http:$/i.test(protocol) &&
    /^(?:127(?:\.[0-9]{1,3}){3}|\[::1\]|(?:.*\.)?localhost\.?)$/i.test(hostname);
  if (!secure) {
    delete Crypto.prototype.randomUUID;
    delete Crypto.prototype.subtle;
    delete window.SubtleCrypto;
  }
});
const types = [AbortController, AbortSignal, Crypto, SubtleCrypto];
for (const name of ['abort', 'timeout', 'any']) Object.defineProperty(AbortSignal, name, { enumerable: true });
for (const Type of types) {
  for (const name of Object.getOwnPropertyNames(Type.prototype)) {
    if (name !== 'constructor') Object.defineProperty(Type.prototype, name, { enumerable: true });
  }
  Object.defineProperty(Type.prototype, Symbol.toStringTag, { value: Type.name, configurable: true });
  Object.defineProperty(window, Type.name, { value: Type, writable: true, configurable: true });
}
Object.defineProperty(window, 'crypto', { get: () => crypto, configurable: true, enumerable: true });
}
