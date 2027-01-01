// Included in the persistent page's scope. Keep the object live across edits and resets.
const states = new WeakMap(), errors = new WeakMap();
const kinds = [HTMLInputElement, HTMLTextAreaElement, HTMLSelectElement, HTMLButtonElement];
const emailAddress = /^[a-z0-9.!#$%&'*+/=?^_\x60{|}~-]+@[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$/i;
const decimal = s => /^-?(?:\d+|\d*\.\d+)(?:e[+-]?\d+)?$/i.test(s) && Number.isFinite(+s) ? +s : NaN;

function missing(e) {
  if (e.type === 'radio') {
    const group = [e];
    if (e.name) for (const other of e.getRootNode().querySelectorAll('input[type=radio i]')) {
      if (other !== e && other.name === e.name && ownerOf(other) === ownerOf(e)) group.push(other);
    }
    return group.some(r => r.required) && !group.some(r => r.checked);
  }
  if (!e.required || e instanceof HTMLButtonElement || /^(hidden|range|color|submit|image|button|reset)$/.test(e.type)) return false;
  if (e.type === 'checkbox') return !e.checked;
  if (e instanceof HTMLSelectElement) {
    const i = e.selectedIndex;
    return i < 0 || (i === 0 && !e.multiple && !(+e.getAttribute('size') > 1) &&
      e.options[0].parentElement === e && e.value === '');
  }
  return !(isText(e) && (e.readOnly || isDisabled(e))) && e.value === '';
}

class ValidityState {
  #control;
  constructor(key, e) {
    if (key !== states) throw new TypeError('Illegal constructor');
    this.#control = e;
  }
  get [Symbol.toStringTag]() { return 'ValidityState'; }
  get customError() { return errors.has(this.#control); }
  get valueMissing() { return missing(this.#control); }
  get typeMismatch() {
    const { type, value, multiple } = this.#control;
    if (!value) return false;
    if (type === 'url') return !/^[a-z][a-z0-9+.-]*:/i.test(value.trim());
    return type === 'email' && (multiple ? value.split(',') : [value]).some(s => !emailAddress.test(s.trim()));
  }
  get patternMismatch() {
    const { type, pattern, value, multiple } = this.#control;
    if (!value || !/^(text|search|tel|url|email|password)$/.test(type)) return false;
    if (!this.#control.hasAttribute('pattern')) return false;
    try {
      const re = new RegExp('^(?:' + pattern + ')$', 'v');
      return (type === 'email' && multiple ? value.split(',').map(s => s.trim()) : [value]).some(s => !re.test(s));
    } catch { return false; }
  }
  get #number() { return this.#control.type === 'number' ? decimal(this.#control.value) : NaN; }
  get rangeUnderflow() { return this.#number < decimal(this.#control.min); }
  get rangeOverflow() { return this.#number > decimal(this.#control.max); }
  get stepMismatch() {
    const n = this.#number, e = this.#control;
    if (!Number.isFinite(n) || lower(e.step) === 'any') return false;
    const step = decimal(e.step), min = decimal(e.min);
    const base = Number.isFinite(min) ? min : decimal(e.defaultValue) || 0;
    const count = (n - base) / (step > 0 ? step : 1);
    return Math.abs(count - Math.round(count)) > 1e-8;
  }
  get badInput() { return this.#control.type === 'number' && !!this.#control.value && Number.isNaN(this.#number); }
  #lengthError(attr) {
    const e = this.#control;
    if (!userEdited.has(e) || !/^(textarea|text|search|tel|url|email|password)$/.test(e.type)) return false;
    const limit = e.getAttribute(attr), n = e.value.length;
    return n > 0 && /^\d+$/.test(limit) && (attr === 'minlength' ? n < +limit : n > +limit);
  }
  get tooShort() { return this.#lengthError('minlength'); }
  get tooLong() { return this.#lengthError('maxlength'); }
  get valid() {
    return !(this.customError || this.valueMissing || this.typeMismatch || this.patternMismatch ||
      this.badInput || this.rangeUnderflow || this.rangeOverflow || this.stepMismatch || this.tooShort || this.tooLong);
  }
}

// Snapshot failures before listeners can edit the form. Cancellation suppresses focus only.
function validateControls(controls, report) {
  const invalid = controls.filter(e => e.willValidate && !e.validity.valid);
  const unhandled = invalid.filter(e => fire(e, new Event('invalid', { cancelable: true })));
  if (report) {
    const first = unhandled.find(e => canFocus(e) && e.willValidate && !e.validity.valid);
    if (first) moveFocus(first);
  }
  return invalid.length === 0;
}

reflect(HTMLInputElement, ['min', 'max', 'step', 'pattern'], asText, setText);
for (const Type of kinds) define(Type, {
  get form() { return ownerOf(this); },
  get willValidate() {
    if (isDisabled(this) || this.closest('datalist')) return false;
    if (this instanceof HTMLButtonElement) return this.type === 'submit';
    return !/^(hidden|button|reset)$/.test(this.type) && !(isText(this) && this.readOnly);
  },
  get validity() {
    if (!states.has(this)) states.set(this, new ValidityState(states, this));
    return states.get(this);
  },
  setCustomValidity(message) {
    if (!arguments.length) throw new TypeError('Missing message');
    const text = String(message);
    if (text) errors.set(this, text); else errors.delete(this);
  },
  get validationMessage() {
    if (!this.willValidate || this.validity.valid) return '';
    return errors.get(this) ?? (this.validity.valueMissing ? 'Please fill out this field.' : 'Please enter a valid value.');
  },
  checkValidity() { return validateControls([this], false); },
  reportValidity() { return validateControls([this], true); },
});
for (const Type of [HTMLInputElement, HTMLButtonElement]) define(Type, {
  get formNoValidate() { return this.hasAttribute('formnovalidate'); },
  set formNoValidate(value) { this.toggleAttribute('formnovalidate', !!value); },
});
