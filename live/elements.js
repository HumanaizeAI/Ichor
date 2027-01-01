// A page has one registry. Keep the DOM hooks inactive until its first definition.
{
  const names = new Map(), constructors = new Map(), waiting = new Map();
  // An absent entry can still upgrade. null marks an upgrade in progress or a failed one.
  const state = new WeakMap();
  let defining = false;
  const unsupported = message => new DOMException(message, 'NotSupportedError');
  const check = name => {
    if (!customName(name)) throw new DOMException('invalid custom element name', 'SyntaxError');
  };
  const invoke = (node, callback, ...args) => {
    if (callback) try { Reflect.apply(callback, node, args); } catch (error) { report(error); }
  };

  // super() must return the existing wrapper during upgrade, including to class field initializers.
  const construct = Type => {
    const def = constructors.get(Type);
    if (!def) throw new TypeError('Illegal constructor');
    let node = def.current;
    if (node === null) throw new TypeError('element already constructed');
    if (node === undefined) {
      const id = learnTag(withText('element', 0, def.name), def.name);
      node = wrapAs(id, HTMLElement);
      state.set(node, def);
    } else def.current = null;
    Object.setPrototypeOf(node, Type.prototype);
    return node;
  };
  const create = name => {
    const def = names.get(name);
    if (!def) return;
    try {
      const node = new def.Type();
      if (state.get(node) !== def) throw new TypeError('invalid custom element constructor');
      if (node.parentNode || node.hasChildNodes() || node.getAttributeNames().length) {
        throw unsupported('constructor added a parent, children or attributes');
      }
      return node;
    } catch (error) {
      report(error);
      const failed = wrapAs(learnTag(withText('element', 0, name), name), HTMLElement);
      state.set(failed, null);
      return failed;
    }
  };
  const upgrade = (node, def) => {
    if (state.has(node)) return;
    state.set(node, null);
    const attrs = def.observed.size ? node.attributes : [];
    const connected = node.isConnected;
    const previous = def.current;
    def.current = node;
    try {
      if (new def.Type() !== node || def.current !== null) throw new TypeError('invalid custom element constructor');
      state.set(node, def);
    } catch (error) {
      report(error);
      return;
    } finally {
      def.current = previous;
    }
    for (const attr of attrs) if (def.observed.has(attr.localName)) {
      invoke(node, def.attributeChangedCallback, attr.localName, null, attr.value, attr.namespaceURI);
    }
    if (connected) invoke(node, def.connectedCallback);
  };

  // Snapshot in shadow-including tree order before constructors or callbacks can move nodes.
  const candidates = (id, childrenOnly = false, name) => {
    const result = [];
    const pending = [idsIn(id, shadows.size ? '*' : name).reverse()];
    if (!childrenOnly) pending[0].push(id);
    while (pending.length) {
      const branch = pending[pending.length - 1];
      if (!branch.length) { pending.pop(); continue; }
      const at = branch.pop(), tag = tagOf(at);
      if (name ? tag === name : names.has(tag)) {
        const node = wrap(at);
        if (node.namespaceURI === HTML && node.localName === tag) result.push(node);
      }
      const root = shadows.get(at);
      if (root) pending.push(idsIn(idOf(root)).reverse());
    }
    return result;
  };
  const upgradeTree = (id, name) => {
    for (const node of candidates(id, false, name)) upgrade(node, names.get(tagOf(idOf(node))));
  };
  const move = (id, parent, childrenOnly = false) => {
    const from = topOf(id) === 0, to = parent != null && topOf(parent) === 0;
    if (!from && !to) return;
    const nodes = candidates(id, childrenOnly);
    return () => {
      if (from) for (const node of nodes) invoke(node, state.get(node)?.disconnectedCallback);
      if (to) for (const node of nodes) {
        if (state.has(node)) invoke(node, state.get(node)?.connectedCallback);
        else upgrade(node, names.get(tagOf(idOf(node))));
      }
    };
  };
  const attribute = (node, name, space) => {
    const def = state.get(node);
    const local = space == null ? name : name.slice(name.indexOf(':') + 1);
    if (!def?.observed.has(local)) return;
    const old = attrOf(idOf(node), name);
    return value => {
      if (old !== null || value !== null) invoke(node, def.attributeChangedCallback, local, old, value, space);
    };
  };

  class CustomElementRegistry {
    constructor(key) { if (key !== KEY) throw new TypeError('Illegal constructor'); }
    get(name) { return names.get(`${name}`)?.Type; }
    getName(Type) { return constructors.get(Type)?.name ?? null; }
    whenDefined(name) {
      try { name = `${name}`; check(name); } catch (e) { return Promise.reject(e); }
      if (names.has(name)) return Promise.resolve(names.get(name).Type);
      if (!waiting.has(name)) waiting.set(name, Promise.withResolvers());
      return waiting.get(name).promise;
    }
    upgrade(root) { upgradeTree(need(root)); }
    define(name, Type, options) {
      name = `${name}`;
      check(name);
      if (defining || names.has(name) || constructors.has(Type)) throw unsupported('duplicate or nested definition');
      if (options?.extends !== undefined) throw unsupported('customized built-in elements are unavailable');
      const def = { name, Type, observed: new Set() };
      defining = true;
      try {
        Reflect.construct(Object, [], Type);
        for (const key of ['connectedCallback', 'disconnectedCallback', 'adoptedCallback', 'attributeChangedCallback']) {
          const fn = Type.prototype[key];
          if (fn !== undefined && typeof fn !== 'function') throw new TypeError('invalid lifecycle callback');
          def[key] = fn;
        }
        if (def.attributeChangedCallback) {
          const attrs = Type.observedAttributes;
          if (attrs !== undefined) for (const attr of attrs) def.observed.add(`${attr}`);
        }
      } finally { defining = false; }
      names.set(name, def);
      constructors.set(Type, def);
      custom ??= { construct, create, move, attribute, upgradeTree };
      upgradeTree(0, name);
      waiting.get(name)?.resolve(Type);
      waiting.delete(name);
    }
  }
  PSEUDO.defined = id => !customName(tagOf(id)) || wrap(id).namespaceURI !== HTML || !!state.get(wrap(id));
  Object.defineProperty(window, 'customElements', { value: new CustomElementRegistry(KEY), enumerable: true });
  window.CustomElementRegistry = CustomElementRegistry;
}
