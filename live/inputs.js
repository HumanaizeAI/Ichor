// Stepping and value sanitization for number, range and date-like inputs, and HTMLDialogElement,
// written for Ichor from the HTML standard. No engine or network access is needed.
//
// scripts/build-live appends this file to live/platform.js, so it runs inside web.js, after its
// classes and before any page script. It patches HTMLInputElement and reaches web.js bindings only
// by name, so web.js needs no change.
const {} = (() => {
'use strict';
const DAY = 864e5, WEEK = 7 * DAY, YEAR_MAX = 275760;
const invalid = message => new DOMException(message, 'InvalidStateError');
const pad = (n, width) => `${n}`.padStart(width, '0');

// Per type: the default step, the scale that turns one step into the units of valueAsNumber, and
// the default step base. Dates count milliseconds from the epoch, months count months from 1970-01.
const STEP = { __proto__: null,
  number: [1, 1], range: [1, 1], month: [1, 1], date: [1, DAY], week: [1, WEEK], time: [60, 1000],
  'datetime-local': [60, 1000] };
const DEFAULT_BASE = { __proto__: null, week: -3 * DAY }; // The Monday of 1970-W01.

const NUMBER_RE = /^-?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][-+]?\d+)?$/;
const numberOf = s => NUMBER_RE.test(s) && Number.isFinite(+s) ? +s : null;
const utc = (year, month, day) => { const t = new Date(0); t.setUTCFullYear(year, month, day); return t.getTime(); };
const leap = y => (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0;
const monthDays = (y, m) => m === 2 ? (leap(y) ? 29 : 28) : [4, 6, 9, 11].includes(m) ? 30 : 31;
const yearOk = y => y >= 1 && y <= YEAR_MAX;

const dateOf = s => {
  const m = /^(\d{4,})-(\d{2})-(\d{2})$/.exec(s);
  if (!m) return null;
  const [y, mo, d] = m.slice(1).map(Number);
  return yearOk(y) && mo >= 1 && mo <= 12 && d >= 1 && d <= monthDays(y, mo) ? utc(y, mo - 1, d) : null;
};
const monthOf = s => {
  const m = /^(\d{4,})-(\d{2})$/.exec(s);
  if (!m) return null;
  const [y, mo] = [+m[1], +m[2]];
  return yearOk(y) && mo >= 1 && mo <= 12 ? (y - 1970) * 12 + mo - 1 : null;
};
const isoWeeks = y => {
  const p = y => (y + Math.floor(y / 4) - Math.floor(y / 100) + Math.floor(y / 400)) % 7;
  return p(y) === 4 || p(y - 1) === 3 ? 53 : 52;
};
const weekOf = s => {
  const m = /^(\d{4,})-W(\d{2})$/.exec(s);
  if (!m) return null;
  const [y, w] = [+m[1], +m[2]];
  if (!yearOk(y) || w < 1 || w > isoWeeks(y)) return null;
  const jan4 = utc(y, 0, 4);
  const monday = jan4 - ((new Date(jan4).getUTCDay() + 6) % 7) * DAY;
  return monday + (w - 1) * WEEK;
};
const clockOf = s => {
  const m = /^(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,3}))?)?$/.exec(s);
  if (!m) return null;
  const [h, mi, sec] = [+m[1], +m[2], +(m[3] ?? 0)];
  if (h > 23 || mi > 59 || sec > 59) return null;
  return ((h * 60 + mi) * 60 + sec) * 1000 + +(`${m[4] ?? ''}000`.slice(0, 3));
};
const localOf = s => {
  const at = s.indexOf('T');
  if (at < 0) return null;
  const day = dateOf(s.slice(0, at)), time = clockOf(s.slice(at + 1));
  return day === null || time === null ? null : day + time;
};

// Text for a value in its units. Each result is a valid value for its type.
const clockText = ms => {
  const t = ((ms % DAY) + DAY) % DAY;
  const [h, mi, s, f] = [Math.floor(t / 36e5), Math.floor(t / 6e4) % 60, Math.floor(t / 1000) % 60, t % 1000];
  return `${pad(h, 2)}:${pad(mi, 2)}${s || f ? `:${pad(s, 2)}` : ''}${f ? `.${pad(f, 3)}` : ''}`;
};
const dayText = ms => {
  const d = new Date(ms);
  return `${pad(d.getUTCFullYear(), 4)}-${pad(d.getUTCMonth() + 1, 2)}-${pad(d.getUTCDate(), 2)}`;
};
const weekText = ms => {
  const thursday = ms + 3 * DAY;
  const y = new Date(thursday).getUTCFullYear();
  return `${pad(y, 4)}-W${pad(Math.floor((thursday - utc(y, 0, 1)) / WEEK) + 1, 2)}`;
};
const monthText = n => {
  const y = 1970 + Math.floor(n / 12), mo = ((n % 12) + 12) % 12 + 1;
  return `${pad(y, 4)}-${pad(mo, 2)}`;
};
/** The value for a number of units, or null when the type has no units. */
const unitsOf = (type, s) => {
  switch (type) {
    case 'number': case 'range': return numberOf(s);
    case 'date': return dateOf(s);
    case 'month': return monthOf(s);
    case 'week': return weekOf(s);
    case 'time': return clockOf(s);
    case 'datetime-local': return localOf(s);
    default: return null;
  }
};
const textOf = (type, n) => {
  switch (type) {
    case 'date': return dayText(n);
    case 'month': return monthText(Math.floor(n));
    case 'week': return weekText(n);
    case 'time': return clockText(n);
    case 'datetime-local': return `${dayText(n)}T${clockText(n)}`;
    default: return `${n}`;
  }
};

// Stored values go through value sanitization, as in a browser: an invalid value becomes empty, a
// range value is clamped and aligned to its step, and a range without a value shows its midpoint.
const attrUnits = (el, name, type = el.type) => { const v = el.getAttribute(name); return v === null ? null : unitsOf(type, v); };
const rangeBounds = el => {
  const lo = attrUnits(el, 'min') ?? 0;
  return [lo, Math.max(lo, attrUnits(el, 'max') ?? 100)];
};
const sanitize = (el, s) => {
  const type = el.type;
  if (type === 'range') {
    const [lo, hi] = rangeBounds(el);
    const step = stepOf(el, 1, 1);
    let n = Math.min(hi, Math.max(lo, numberOf(s) ?? (lo + hi) / 2));
    if (step !== null) { // Aligned to the step, and no further than the largest aligned value.
      n = lo + Math.round((n - lo) / step) * step;
      if (n > hi) n = lo + Math.floor((hi - lo) / step) * step;
    }
    return textOf(type, n);
  }
  return Object.hasOwn(STEP, type) && unitsOf(type, s) === null ? '' : s;
};

// The step in units, or null for step="any". A step attribute that is not a positive number leaves
// the default in place.
const stepOf = (el, dflt, scale) => {
  const attr = el.getAttribute('step');
  if (attr !== null && attr.toLowerCase() === 'any') return null;
  const given = attr === null ? null : numberOf(attr);
  return (given !== null && given > 0 ? given : dflt) * scale;
};

// Moves by `count` steps in direction `dir` (+1 up, -1 down), as the stepUp() and stepDown()
// methods do. Nothing is dispatched: a script's change fires no input or change event.
const stepBy = (el, count, dir) => {
  if (!Object.hasOwn(STEP, el.type)) throw invalid(`a ${el.type} input cannot be stepped`);
  const [dflt, scale] = STEP[el.type];
  const step = stepOf(el, dflt, scale);
  if (step === null) throw invalid('the step attribute is "any"');
  let n = Math.trunc(Number(count));
  if (!Number.isFinite(n)) n = 0;
  if (n < 0) { n = -n; dir = -dir; }
  const min = attrUnits(el, 'min'), max = attrUnits(el, 'max');
  if (min !== null && max !== null && min > max) return null;
  const origin = min ?? attrUnits(el, 'value') ?? DEFAULT_BASE[el.type] ?? 0;
  const k = x => (x - origin) / step;
  const EPS = 1e-9;
  const down = x => origin + Math.floor(k(x) + EPS) * step;
  const up = x => origin + Math.ceil(k(x) - EPS) * step;
  const at = i => Number((origin + i * step).toPrecision(15));
  let v = unitsOf(el.type, el.value) ?? 0;
  if (dir > 0 && max !== null && v > max) return null;
  if (dir < 0 && min !== null && v < min) return null;
  if (dir > 0 && min !== null && v < min) return up(min);
  if (dir < 0 && max !== null && v > max) return down(max);
  const misaligned = Math.abs(k(v) - Math.round(k(v))) > EPS;
  let index = Math.round(k(v)), left = n;
  if (misaligned) { // The first step lands on the aligned value in its direction.
    index = dir > 0 ? Math.ceil(k(v) - EPS) : Math.floor(k(v) + EPS);
    left = Math.max(n - 1, 0);
  }
  let target = at(index + dir * left);
  if (dir > 0 && max !== null && target > max) target = down(max);
  if (dir < 0 && min !== null && target < min) target = up(min);
  return target;
};
// min, max and step reflect their attributes, which the stepping above reads back.
for (const name of ['min', 'max', 'step']) {
  Object.defineProperty(HTMLInputElement.prototype, name, {
    configurable: true, enumerable: true,
    get() { return asText(this, name); },
    set(v) { setText(this, name, v); },
  });
}

// The value property keeps the native storage. It gains sanitization on get and set.
const rawValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
const storeValue = (el, text) => rawValue.set.call(el, text);
const applyStep = (el, count, dir) => {
  const target = stepBy(el, count, dir);
  if (target !== null) storeValue(el, textOf(el.type, target));
};
Object.defineProperty(HTMLInputElement.prototype, 'value', {
  configurable: true, enumerable: rawValue.enumerable,
  get() { return sanitize(this, rawValue.get.call(this)); },
  set(v) { storeValue(this, sanitize(this, `${v ?? ''}`)); },
});
Object.defineProperty(HTMLInputElement.prototype, 'valueAsNumber', {
  configurable: true,
  get() { return unitsOf(this.type, this.value) ?? NaN; },
  set(value) {
    if (!Object.hasOwn(STEP, this.type)) throw invalid(`a ${this.type} input has no valueAsNumber`);
    const n = Number(value);
    if (n === Infinity || n === -Infinity) throw new TypeError('valueAsNumber must be finite');
    storeValue(this, Number.isNaN(n) ? '' : textOf(this.type, n));
  },
});
for (const [name, dir] of [['stepUp', 1], ['stepDown', -1]]) {
  Object.defineProperty(HTMLInputElement.prototype, name, {
    configurable: true, writable: true,
    value: { [name](count = 1) { applyStep(this, count, dir); } }[name],
  });
}

// HTMLDialogElement. Its open state is the open attribute. A modal dialog is also tracked here.
const modal = new Set();
const restore = new WeakMap(); // The element that had focus before a dialog opened.
const beforeToggle = element => element.dispatchEvent(new Event('beforetoggle', { cancelable: true }));
class HTMLDialogElement extends HTMLElement {
  #returnValue = '';
  get returnValue() { return this.#returnValue; }
  set returnValue(value) { this.#returnValue = `${value}`; }
  show() {
    if (this.hasAttribute('open')) {
      if (modal.has(this)) throw invalid('the dialog is open as a modal');
      return;
    }
    if (!beforeToggle(this)) return;
    this.setAttribute('open', '');
    this.querySelector('[autofocus]')?.focus();
  }
  showModal() {
    if (this.hasAttribute('open')) {
      if (modal.has(this)) return;
      throw invalid('the dialog is already open');
    }
    if (!this.isConnected) throw invalid('the dialog is not connected');
    if (!beforeToggle(this)) return;
    armRemovalHooks();
    restore.set(this, document.activeElement);
    this.setAttribute('open', '');
    modal.add(this);
    this.querySelector('[autofocus]')?.focus();
  }
  close(result) {
    if (!this.hasAttribute('open')) return;
    if (result !== undefined) this.#returnValue = `${result}`;
    this.removeAttribute('open');
    modal.delete(this);
    // Focus goes back to where it was only when the dialog held it.
    const back = restore.get(this);
    restore.delete(this);
    if (back && this.contains(document.activeElement)) back.focus?.();
    setTimeout(() => this.dispatchEvent(new Event('close')), 0);
  }
  requestClose(result) {
    if (!this.hasAttribute('open')) return;
    if (this.dispatchEvent(new Event('cancel', { cancelable: true }))) this.close(result);
  }
}
ELEMENTS.dialog = HTMLDialogElement;
Object.defineProperty(globalThis, 'HTMLDialogElement', { value: HTMLDialogElement, writable: true, configurable: true });
PSEUDO.modal = id => tagOf(id) === 'dialog' && modal.has(wrap(id));

// Removal and moves take a dialog out of the top layer. The hooks are added at the first showModal()
// so that pages without a modal dialog keep the DOM methods unwrapped.
const dropped = (root, inclusive) => [...modal].filter(d => (inclusive || d !== root) && root.contains(d));
let hooked = false;
const armRemovalHooks = () => {
  if (hooked) return;
  hooked = true;
  hookNode('insertBefore', (self, [node]) => node instanceof Node && node.parentNode ? dropped(node, true) : []);
  hookNode('removeChild', (self, [node]) => node instanceof Node ? dropped(node, true) : []);
  hookNode('replaceChildren', self => dropped(self, false));
  hookText();
};
const hookNode = (name, victims) => {
  const original = Node.prototype[name];
  Object.defineProperty(Node.prototype, name, {
    configurable: true, writable: true,
    value: { [name](...args) {
      const gone = modal.size ? victims(this, args) : [];
      const result = original.apply(this, args);
      for (const d of gone) modal.delete(d);
      return result;
    } }[name],
  });
};
const hookText = () => {
  const text = Object.getOwnPropertyDescriptor(Node.prototype, 'textContent');
  Object.defineProperty(Node.prototype, 'textContent', {
    configurable: true, enumerable: text.enumerable, get: text.get,
    set(value) {
      const gone = modal.size ? dropped(this, false) : [];
      text.set.call(this, value);
      for (const d of gone) modal.delete(d);
    },
  });
};
return {};
})();
