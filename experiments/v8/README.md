# V8 in a Blood process

This experiment asks whether a Blood program can host V8 directly and give scripts a DOM that Blood owns. It can, on Apple Silicon macOS.

`run_script` in `engine.blood` moves a `Dom` into a `std.hot` box and passes its handle to `native/glue.cc`. The glue creates a V8 isolate and runs the script. Each `getElementById` call and `textContent` read or write calls back into an exported Blood function in `dom.blood`, so JavaScript holds node indexes and never holds the text storage. When the script ends, Blood takes the changed `Dom` back.

A watchdog thread calls `TerminateExecution` at the deadline. The limit covers compilation, the script, its microtasks and converting the result to a string.

## Run it

You need Blood 0.0.29 and Homebrew's `node` 26 linked under `/opt/homebrew`. From this directory, with `blood` on your `PATH`:

```sh
blood build --offline -o v8probe && ./v8probe
blood test --offline
```

The program prints:

```text
script: Outcome.Value { 0: 42 }
Blood DOM: Hello from Blood, edited by V8
```

V8 comes from `libnode.147.dylib`. The glue uses only V8's C++ API. It never starts Node's runtime or a `node` process, and `process` and `require` are undefined in scripts.

## Benchmark

```sh
blood build v8probe.bench.main --offline -o v8bench
for i in 1 2 3 4 5 6 7; do ./v8bench; done
```

Each process runs the demo script 56 times, with a fresh isolate and a fresh DOM each time: one first run, five discarded warm-up runs and 50 measured runs. Every run must return `42` and the edited DOM text, or the benchmark exits with status 1.

Baseline from 31 December 2026 on an Apple M2 Max, macOS 27.2.1, Blood 0.0.29 default build, Node 26.15.1's V8 14.6. The machine was busy with other work (load average about 6.6), so treat the slowest runs as noise.

| Measure | Median of 7 processes | Range across processes |
| --- | --- | --- |
| First script in a process | 1.73 ms | 1.43 to 2.03 ms |
| Later scripts, per-process median | 0.63 ms | 0.59 to 0.74 ms |

The fastest later script took 0.54 ms and the slowest 1.98 ms.

Every timing covers boxing the DOM, allocating the 64 KiB result buffer, creating the isolate and context, starting and stopping the watchdog thread, compiling and running the script with its DOM callbacks, disposing of the isolate and taking the DOM back. The first script also pays for one-time V8 platform startup. Process launch, loading `libnode` and building the input DOM happen outside the timer.

These numbers describe one tiny script. They say nothing about real pages or sustained JavaScript speed.

## Limits

- **Run trusted scripts only.** V8 shares the Blood process, this Homebrew build has the V8 sandbox turned off, and there is no OS sandbox around it.
- **Memory has no recoverable limit.** A script that exhausts V8's heap aborts the whole process.
- **The deadline stops JavaScript only.** It cannot interrupt a callback while it is running inside Blood. Changes made to the DOM before a timeout or exception are kept.
- **The DOM is a stand-in.** It is a flat list with `getElementById` and `textContent`. There is no tree, no HTML parser, no events, timers, modules or network. Each lookup makes a new wrapper, so two lookups of one element are not `===`.
- **Unhandled promise rejections are ignored.**
- **Every script gets a new isolate.** This keeps scripts apart, at the startup cost measured above.
- **The link is tied to one library.** `package.blood` names `libnode.147`, and V8's C++ ABI changes between major versions. Blood 0.0.29 refused an include flag for `/opt/homebrew/opt/node@26`, so the manifest uses Homebrew's shared `include` and `lib` directories. Intel Macs, Linux and Windows are not set up.
- **`libnode` is a development shortcut.** It brings in OpenSSL, SQLite, ICU and other Homebrew libraries. A shipped program would need its own pinned, V8-only build.

This is a separate Blood package. The root package does not depend on it.
