// Page-local URL records. These never perform a request or resolve a name on the network.
// It follows live/platform.js, and like that file binds nothing in the script that holds it.
const {} = (() => {
'use strict';
const { scalar, need, URLSearchParams, resetParams } = globalThis.urlTools;
delete globalThis.urlTools;
const ports = new Map([['http', '80'], ['https', '443'], ['ws', '80'], ['wss', '443'], ['ftp', '21'], ['file', '']]);
const schemePattern = /^[a-z][a-z0-9+.\-]*:/i;
const drive = /^[a-z][:|](?:\/|$)/i;
const clean = text => scalar(text).replace(/[\t\n\r]/g, '');
const escape = c => c.charCodeAt(0) < 128 ? '%' + c.charCodeAt(0).toString(16).toUpperCase().padStart(2, '0') : encodeURIComponent(c);
const opaque = text => text.replace(/[^\x20-\x7e]/gu, escape);
const userinfo = text => text.replace(/[^\x21-\x7e]|[#"<>?`{}^\/:;=@[\\\]|]/gu, escape);
const fragment = text => text.replace(/[^\x21-\x7e]|["<>`]/gu, escape);
function query(text, scheme) {
  const encoded = text.replace(/[^\x21-\x7e]|[#"<>]/gu, escape);
  return ports.has(scheme) ? encoded.replace(/'/g, '%27') : encoded;
}

// RFC 3492. Basic code points come first, followed by variable-length deltas.
function adapt(delta, count, first) {
  delta = Math.floor(delta / (first ? 700 : 2));
  delta += Math.floor(delta / count);
  let k = 0;
  while (delta > 455) {
    delta = Math.floor(delta / 35);
    k += 36;
  }
  return k + Math.floor(36 * delta / (delta + 38));
}
const digits = 'abcdefghijklmnopqrstuvwxyz0123456789';
function punycode(label) {
  const points = Array.from(label, c => c.codePointAt(0));
  let result = label.replace(/[^\x00-\x7f]/g, '');
  const basic = result.length;
  if (basic) result += '-';
  let count = basic, n = 128, delta = 0, bias = 72;
  while (count < points.length) {
    let next = Infinity;
    for (const p of points) if (p >= n && p < next) next = p;
    delta += (next - n) * (count + 1);
    n = next;
    for (const p of points) {
      if (p < n) delta++;
      if (p !== n) continue;
      let q = delta;
      for (let k = 36; ; k += 36) {
        const t = Math.max(1, Math.min(26, k - bias));
        if (q < t) break;
        result += digits[t + (q - t) % (36 - t)];
        q = Math.floor((q - t) / (36 - t));
      }
      result += digits[q];
      bias = adapt(delta, count + 1, count === basic);
      count++;
      delta = 0;
    }
    delta++;
    n++;
  }
  return 'xn--' + result;
}

// An xn-- label must decode to non-ASCII text that the host mapping would leave unchanged.
function validLabel(label) {
  const at = label.lastIndexOf('-');
  const out = Array.from(label.slice(0, Math.max(at, 0)));
  let n = 128, i = 0, bias = 72;
  for (let p = at > 0 ? at + 1 : 0; p < label.length;) {
    const old = i;
    for (let w = 1, k = 36; ; k += 36) {
      const digit = digits.indexOf(label[p++]);
      if (digit < 0) return false;
      i += digit * w;
      const t = Math.max(1, Math.min(26, k - bias));
      if (digit < t) break;
      w *= 36 - t;
    }
    bias = adapt(i - old, out.length + 1, old === 0);
    n += Math.floor(i / (out.length + 1));
    i %= out.length + 1;
    if (n > 0x10ffff) return false;
    out.splice(i++, 0, String.fromCodePoint(n));
  }
  const text = out.join('');
  return /[^\x00-\x7f]/.test(text) && text === text.toLowerCase().normalize('NFKC') &&
    !/^\p{Mark}|[\x80-\x9f\ud800-\udfff\ufffd\u200c\u200d]/u.test(text);
}

function ipv4(host) {
  const parts = host.replace(/\.$/, '').split('.');
  if (!/^(?:[0-9]+|0x[0-9a-f]*)$/.test(parts.at(-1))) return host;
  if (parts.length > 4) return null;
  let address = 0;
  for (const [i, part] of parts.entries()) {
    let n;
    if (/^0x[0-9a-f]*$/.test(part)) n = parseInt(part.slice(2) || '0', 16);
    else if (/^0[0-7]*$/.test(part)) n = parseInt(part, 8);
    else if (/^[1-9][0-9]*$/.test(part)) n = Number(part);
    else return null;
    const last = i === parts.length - 1;
    if (n >= (last ? 256 ** (4 - i) : 256)) return null;
    address += last ? n : n * 256 ** (3 - i);
  }
  return [24, 16, 8, 0].map(shift => address >>> shift & 255).join('.');
}

function ipv6(text) {
  if (text.includes('.')) {
    const start = text.lastIndexOf(':') + 1;
    const bytes = text.slice(start).split('.');
    if (!start || bytes.length !== 4 || bytes.some(b => !/^(0|[1-9]\d{0,2})$/.test(b) || +b > 255)) return null;
    const word = i => (bytes[i] * 256 + Number(bytes[i + 1])).toString(16);
    text = text.slice(0, start) + word(0) + ':' + word(2);
  }
  const halves = text.split('::');
  if (halves.length > 2) return null;
  const left = halves[0] ? halves[0].split(':') : [];
  const right = halves[1] ? halves[1].split(':') : [];
  const missing = 8 - left.length - right.length;
  if (halves.length === 1 ? missing !== 0 : missing < 1) return null;
  const words = left.concat(Array(missing).fill('0'), right);
  if (words.some(w => !/^[\da-f]{1,4}$/i.test(w))) return null;
  let at = -1, longest = 1, run = 0;
  for (let i = 0; i < 8; i++) {
    words[i] = parseInt(words[i], 16).toString(16);
    run = words[i] === '0' ? run + 1 : 0;
    if (run > longest) { longest = run; at = i + 1 - run; }
  }
  const out = at < 0 ? words.join(':') : words.slice(0, at).join(':') + '::' + words.slice(at + longest).join(':');
  return '[' + out + ']';
}

const forbidden = /[\0\t\r\n #\/:<>?@[\\\]^|]/;
function hostname(text, scheme) {
  if (text.startsWith('[')) return text.endsWith(']') ? ipv6(text.slice(1, -1)) : null;
  if (!ports.has(scheme)) return forbidden.test(text) ? null : opaque(text);
  if (!text) return scheme === 'file' ? '' : null;
  if (text.includes('%')) {
    try { text = decodeURIComponent(text); } catch { return null; }
  }
  text = text.toLowerCase();
  if (/[^\x00-\x7f]/.test(text)) {
    text = text.replace(/[。｡]/g, '.').replace(/[\u00ad\u200b\ufeff]/g, '').normalize('NFKC').toLowerCase().normalize();
  }
  if (!text || forbidden.test(text) || /[\x01-\x1f%\x7f-\x9f\ufffd\u200c\u200d]/.test(text)) return null;
  if (scheme === 'file' && text === 'localhost') return '';
  if (text.split('.').some(label => label.startsWith('xn--') && !validLabel(label.slice(4)))) return null;
  if (/[^\x00-\x7f]/.test(text)) {
    const labels = text.split('.');
    for (let i = 0; i < labels.length; i++) {
      if (/^\p{Mark}/u.test(labels[i])) return null;
      if (/[^\x00-\x7f]/.test(labels[i])) labels[i] = punycode(labels[i]);
    }
    text = labels.join('.');
  }
  return ipv4(text);
}

function port(text, scheme) {
  if (!text) return '';
  if (!/^\d+$/.test(text) || +text > 65535) return null;
  const value = String(+text);
  return value === ports.get(scheme) ? '' : value;
}

function setHost(u, text, mode) {
  const colon = text.indexOf(':', text.startsWith('[') ? text.indexOf(']') + 1 : 0);
  if (colon >= 0 && (mode === 'hostname' || u.scheme === 'file')) return false;
  const name = hostname(colon < 0 ? text : text.slice(0, colon), u.scheme);
  if (name === null || (!name && (colon >= 0 || u.username || u.password || u.port))) return false;
  u.hostname = name;
  if (colon >= 0) {
    let suffix = text.slice(colon + 1);
    if (mode) suffix = /^\d*/.exec(suffix)[0];
    if (suffix) {
      const value = port(suffix, u.scheme);
      if (value === null) return false;
      u.port = value;
    }
  }
  return true;
}

function authority(u, text) {
  const at = text.lastIndexOf('@');
  if (at >= 0) {
    if (u.scheme === 'file' || at === text.length - 1) return false;
    const auth = text.slice(0, at);
    const colon = auth.indexOf(':');
    u.username = userinfo(colon < 0 ? auth : auth.slice(0, colon));
    if (colon >= 0) u.password = userinfo(auth.slice(colon + 1));
    text = text.slice(at + 1);
  }
  return setHost(u, text);
}

function path(text, u) {
  const file = u.scheme === 'file';
  if (!text && !ports.has(u.scheme) && u.hostname !== null) return '';
  const parts = text.replace(/^\//, '').split('/');
  const out = [];
  for (let i = 0; i < parts.length; i++) {
    const part = parts[i];
    if (/^(?:\.|%2e){1,2}$/i.test(part)) {
      if (/^(?:\.|%2e){2}$/i.test(part) && !(file && out.length === 1 && drive.test(out[0]))) out.pop();
      if (i === parts.length - 1) out.push('');
    } else if (file && !out.length && drive.test(part)) out.push(part[0] + ':');
    else out.push(part);
  }
  return '/' + out.join('/').replace(/[^\x21-\x7e]|[#"<>?`{}^]/gu, escape);
}

// Keep delimiters in the record. Empty query and fragment markers survive serialization
// even though their getters return the empty string.
function parse(text, base) {
  let start = 0, end = text.length;
  while (start < end && text.charCodeAt(start) <= 32) start++;
  while (end > start && text.charCodeAt(end - 1) <= 32) end--;
  text = text.slice(start, end).replace(/[\t\r\n]/g, '');
  const prefix = schemePattern.exec(text)?.[0];
  if (!prefix && !base) return null;
  const scheme = prefix ? prefix.slice(0, -1).toLowerCase() : base.scheme;
  const special = ports.has(scheme), file = scheme === 'file';
  if (prefix) {
    text = text.slice(prefix.length);
    if (!special || base?.scheme !== scheme) base = null;
  }
  const hash = text.indexOf('#');
  const anchor = hash < 0 ? '' : fragment(text.slice(hash));
  if (hash >= 0) text = text.slice(0, hash);
  if (base?.opaque) return !text && anchor ? { ...base, anchor } : null;
  const question = text.indexOf('?');
  const search = question < 0 ? '' : query(text.slice(question), scheme);
  if (question >= 0) text = text.slice(0, question);
  if (special) text = text.replace(/\\/g, '/');
  const u = { scheme, username: '', password: '', hostname: file ? '' : null, port: '',
              path: '', opaque: false, search, anchor };
  if (text.startsWith('//') || (special && !file && !base)) {
    text = special && !file ? text.replace(/^\/+/, '') : text.slice(2);
    const slash = text.indexOf('/');
    const host = slash < 0 ? text : text.slice(0, slash);
    if (!(file && drive.test(host))) {
      if (!authority(u, host)) return null;
      text = slash < 0 ? '' : text.slice(slash);
    }
  } else if (base) {
    if (!text) return { ...base, search: search || base.search, anchor };
    // A drive letter replaces the base path but keeps its host.
    if (file && drive.test(text)) u.hostname = base.hostname;
    else {
      Object.assign(u, { username: base.username, password: base.password, hostname: base.hostname, port: base.port });
      if (!text.startsWith('/')) text = base.path.slice(0, base.path.lastIndexOf('/') + 1) + text;
      else if (file && drive.test(base.path.slice(1)) && !drive.test(text.slice(1))) text = base.path.slice(0, 3) + text;
    }
  } else if (!file && !text.startsWith('/')) {
    u.opaque = true;
    u.path = opaque(text);
    return u;
  }
  u.path = path(text, u);
  return u;
}

function read(input, base) {
  const text = scalar(input);
  if (base === undefined) return parse(text);
  const parent = parse(scalar(base));
  return parent && parse(text, parent);
}

function host(u) {
  return (u.hostname ?? '') + (u.port ? ':' + u.port : '');
}
function origin(u) {
  if (u.scheme === 'blob') {
    u = parse(u.path);
    if (!u || !['http','https'].includes(u.scheme)) return 'null';
  }
  return ports.has(u.scheme) && u.scheme !== 'file' ? u.scheme + '://' + host(u) : 'null';
}
function serialize(u) {
  let result = u.scheme + ':';
  if (u.hostname !== null) {
    result += '//';
    if (u.username || u.password) result += u.username + (u.password ? ':' + u.password : '') + '@';
    result += host(u);
  } else if (!u.opaque && u.path.startsWith('//')) result += '/.';
  return result + u.path + u.search + u.anchor;
}

const fromRecord = Symbol();
const formatParams = URLSearchParams.prototype.toString;
class URL {
  #data;
  #params;
  constructor(input, base = undefined) {
    need(arguments, 1);
    this.#data = base === fromRecord ? input : read(input, base);
    if (!this.#data) throw new TypeError('Invalid URL');
  }
  static canParse(input, base = undefined) {
    need(arguments, 1);
    return !!read(input, base);
  }
  static parse(input, base = undefined) {
    need(arguments, 1);
    const data = read(input, base);
    return data && new URL(data, fromRecord);
  }
  #reset() {
    if (this.#params) resetParams(this.#params, this.#data.search, () => { this.#data.search = null; });
  }
  // Serialize on demand so a sequence of appends doesn't repeatedly encode the whole list.
  #sync() {
    if (this.#data.search === null) {
      const text = formatParams.call(this.#params);
      this.#data.search = text ? '?' + text : '';
    }
  }
  get href() { this.#sync(); return serialize(this.#data); }
  set href(value) {
    const data = read(value);
    if (!data) throw new TypeError('Invalid URL');
    this.#data = data;
    this.#reset();
  }
  get origin() { return origin(this.#data); }
  get protocol() { return this.#data.scheme + ':'; }
  set protocol(value) {
    const match = schemePattern.exec(clean(value) + ':');
    if (!match) return;
    const scheme = match[0].slice(0, -1).toLowerCase();
    const u = this.#data;
    if (ports.has(u.scheme) !== ports.has(scheme) ||
        (scheme === 'file' && (u.username || u.password || u.port)) ||
        (u.scheme === 'file' && !u.hostname)) return;
    u.scheme = scheme;
    if (u.port === ports.get(scheme)) u.port = '';
  }
  get username() { return this.#data.username; }
  set username(value) {
    const text = scalar(value);
    if (this.#data.hostname && this.#data.scheme !== 'file') this.#data.username = userinfo(text);
  }
  get password() { return this.#data.password; }
  set password(value) {
    const text = scalar(value);
    if (this.#data.hostname && this.#data.scheme !== 'file') this.#data.password = userinfo(text);
  }
  #host(value, mode) {
    const text = clean(value);
    const u = this.#data;
    if (!u.opaque) setHost(u, text.split(ports.has(u.scheme) ? /[\\/?#]/ : /[/?#]/, 1)[0], mode);
  }
  get host() { return host(this.#data); }
  set host(value) { this.#host(value, 'host'); }
  get hostname() { return this.#data.hostname ?? ''; }
  set hostname(value) { this.#host(value, 'hostname'); }
  get port() { return this.#data.port; }
  set port(value) {
    const text = clean(value);
    const u = this.#data;
    if (!u.hostname || u.scheme === 'file') return;
    const digits = /^\d*/.exec(text)[0];
    if (!text || digits) u.port = port(digits, u.scheme) ?? u.port;
  }
  get pathname() { return this.#data.path; }
  set pathname(value) {
    const text = clean(value);
    const u = this.#data;
    if (!u.opaque) u.path = path(ports.has(u.scheme) ? text.replace(/\\/g, '/') : text, u);
  }
  get search() {
    this.#sync();
    return this.#data.search === '?' ? '' : this.#data.search;
  }
  set search(value) {
    const text = scalar(value);
    this.#data.search = text ? '?' + query(clean(text.replace(/^\?/, '')), this.#data.scheme) : '';
    this.#reset();
  }
  get searchParams() {
    if (!this.#params) {
      this.#params = new URLSearchParams();
      this.#reset();
    }
    return this.#params;
  }
  get hash() { return this.#data.anchor === '#' ? '' : this.#data.anchor; }
  set hash(value) {
    const text = scalar(value);
    this.#data.anchor = text ? '#' + fragment(clean(text.replace(/^#/, ''))) : '';
  }
  toString() { this.#sync(); return serialize(this.#data); }
  toJSON() { this.#sync(); return serialize(this.#data); }
}

for (const key of Object.getOwnPropertyNames(URL.prototype)) {
  if (key !== 'constructor') Object.defineProperty(URL.prototype, key, { enumerable: true });
}
for (const key of ['parse', 'canParse']) Object.defineProperty(URL, key, { enumerable: true });
Object.defineProperty(URL.prototype, Symbol.toStringTag, { value: 'URL', configurable: true });
Object.defineProperty(globalThis, 'URL', { value: URL, configurable: true, writable: true });
return {};
})();
