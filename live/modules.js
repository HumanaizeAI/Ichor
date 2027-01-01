// One module map per page. Cache compilation separately from graph traversal so a cycle
// can revisit a compiled record without waiting for its own dependencies.
function moduleLoader(request, install) {
  const cache = new Map();
  let remaining = 8 * 1024 * 1024; // UTF-16 source units across all graphs in this session.
  const [compile, evaluate] = install(async (referrer, specifier, attributes) => {
    if (attributes) throw new TypeError('unsupported import attributes');
    const base = /^https?:\/\//i.test(referrer) ? referrer : document.baseURI;
    const record = await graph(external(resolve(base, specifier)));
    const [done, namespace] = run(record);
    await done;
    return namespace;
  });

  function resolve(base, specifier) {
    if (!/^(?:\.\.?\/|\/|https?:\/\/)/i.test(specifier)) throw new TypeError('unsupported module specifier');
    return withText('resolve', 0, base, specifier);
  }
  function parse(source, url) {
    remaining -= source.length;
    if (remaining < 0) throw new RangeError('module source limit exceeded');
    const links = new Map();
    const [id, ...imports] = compile(source, url, links);
    return { id, url, imports, links, evaluation: null };
  }
  function external(url) {
    if (!url.startsWith(location.origin + '/')) throw new TypeError('module origin blocked');
    if (cache.has(url)) return cache.get(url);
    if (cache.size >= 256) throw new RangeError('module graph too large');
    const pending = new Promise(done => request(url, done, 'Script', true)).then(({ ok, body }) => {
      if (!ok) throw new TypeError('module request failed');
      return parse(body, url);
    });
    cache.set(url, pending);
    return pending;
  }
  async function graph(root) {
    const seen = new Set();
    async function visit(record, depth) {
      if (seen.has(record)) return;
      if (depth > 64) throw new RangeError('module graph too deep');
      seen.add(record);
      await Promise.all(record.imports.map(async name => {
        const child = await external(resolve(record.url, name));
        record.links.set(name, child.id);
        await visit(child, depth + 1);
      }));
    }
    const record = await root;
    await visit(record, 0);
    return record;
  }
  function run(record) { return record.evaluation ??= evaluate(record.id); }
  return async element => {
    const src = element.getAttribute('src');
    const root = src === null ? parse(element.text, document.baseURI) : external(element.src);
    const record = await graph(root);
    return () => run(record)[0];
  };
}
