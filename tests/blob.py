"""In-memory File API tests. Run with CLI_BIN=.tools/ichor-live python3 scripts/gate.py run --live blob."""
import json
import unittest

import live


class BlobTests(unittest.TestCase):
    def evaluate(self, expression, script=""):
        result = live.run(f"<script>{script}</script>", "--eval", expression)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        return json.loads(result.stdout)

    def test_blob_bytes_and_file_metadata(self):
        self.assertEqual(self.evaluate(r"""(async () => {
          const raw = new Uint8Array([1, 65, 66, 2]);
          const file = new File([new Blob(['é']), new DataView(raw.buffer, 1, 2), '😀\ud800'],
                                'a\udfff', {type: 'TEXT/PLAIN', lastModified: -5.9});
          raw.fill(0);
          (await file.bytes()).fill(0);
          new Uint8Array(await file.arrayBuffer()).fill(0);
          const part = file.slice(-9, -3, 'X/Y');
          return [file instanceof Blob, file.name, file.type, file.lastModified, file.webkitRelativePath,
                  file.size, await file.text(), part instanceof File, part.type, await part.text(),
                  file.slice(4, 2).size, file.slice().type, [...await file.slice(-99, 2).bytes()],
                  new Blob([], {type:'bad\n'}).type, await new Blob(['a\rb\r\n'], {endings:'native'}).text()];
        })()"""), [True, "a�", "text/plain", -5, "", 11, "éAB😀�", False, "x/y", "AB😀",
                   0, "", [195, 169], "", "a\nb\n"])

    def test_blob_invalid_inputs(self):
        self.assertEqual(self.evaluate("""[
          () => new Blob('abc'), () => new Blob([], {endings:'other'}), () => new File([]),
          () => new File(undefined, 'x'), () => new FileReader().readAsText({size:5}),
          () => new FileReader().readAsDataURL(Object.create(Blob.prototype))
        ].map(f => { try { f() } catch(e) { return e.name } })"""), ["TypeError"] * 6)

    def test_reader_events_and_reuse(self):
        log = self.evaluate("log", """
          const r = new FileReader(), log = [r.readyState, r.result, r.error, r.onload];
          const file = new File(['é', 'x'], 'name.txt');
          r.addEventListener('loadstart', e => log.push(e.type, r.readyState));
          r.onprogress = e => log.push(e.lengthComputable, e.loaded, e.total);
          r.onload = function(e) {
            log.push(this === e.target, e.currentTarget === r, e instanceof ProgressEvent, r.result, r.readyState);
            if (r.result) r.readAsText(new Blob());
          };
          r.onloadend = e => log.push(e.type);
          r.readAsText(file);
          log.push(r.readyState === FileReader.LOADING);
          queueMicrotask(() => log.push('micro'));
        """)
        self.assertEqual(log, [0, None, None, None, True, "micro", "loadstart", 1, True, 3, 3,
                               True, True, True, "éx", 2, "loadstart", 1, True, True, True, "", 2, "loadend"])

    def test_reader_abort_and_busy(self):
        log = self.evaluate("log", """
          const r = new FileReader(), log = [], b = new Blob(['a']);
          r.onabort = () => log.push(r.error.name, r.result, r.readyState);
          r.onloadend = e => log.push(e.type);
          r.onload = () => log.push(r.result, r.error);
          r.abort();
          r.readAsText(b);
          try { r.readAsText(b) } catch(e) { log.push(e instanceof DOMException, e.name) }
          r.abort();
          log.push('sync');
          r.addEventListener('loadstart', () => r.abort(), {once: true});
          r.onabort = () => { log.push('restart'); r.readAsText(new Blob(['b'])) };
          r.readAsText(b);
        """)
        self.assertEqual(log, [True, "InvalidStateError", "AbortError", None, 2, "loadend", "sync",
                               "restart", "b", None, "loadend"])

    def test_reader_binary_and_scale(self):
        self.assertEqual(self.evaluate("""(async () => {
          const read = (method, blob) => new Promise(resolve => {
            const r = new FileReader();
            r.onload = () => resolve(r.result);
            r[method](blob);
          });
          const bytes = new Uint8Array([0, 255, 65]);
          const b = new Blob([bytes.buffer], {type:'Image/PNG'});
          const large = new Blob(Array(4096).fill(new Uint8Array(64).fill(65)));
          return [await read('readAsDataURL', b), await read('readAsDataURL', new Blob()),
                  await read('readAsBinaryString', b), [...new Uint8Array(await read('readAsArrayBuffer', b))],
                  await read('readAsText', b), (await read('readAsBinaryString', large)) === 'A'.repeat(262144)];
        })()"""), ["data:image/png;base64,AP9B", "data:application/octet-stream;base64,", "\0ÿA",
                   [0, 255, 65], "\0�A", True])
