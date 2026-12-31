# Process isolation proof

Runs Ichor's real live engine (parser, DOM, Web APIs and V8) in a child process that has given up its access to the machine. It is an experiment for trusted local HTML. Nothing in the `ichor` command uses it, and it does not make public page scripts safe to turn on yet.

Run the proof with `python3 experiments/isolation/test.py`. It builds in a temporary folder and needs macOS, Homebrew's `node` and the Blood toolchain from `make setup`.

## How it works

`run_isolated` in `isolated.blood` takes the same arguments and gives the same kind of answer as `run_live`. It starts this program again with an empty environment and sends the page through a pipe. The child calls `isolation_confine` in `confine.cc` before it reads any of the page:

1. Close every descriptor except the three standard streams.
2. Enter a macOS sandbox that denies everything except reading the page size, which V8 needs.
3. Try to open files, connect, bind, fork and start a program. Each must be refused.
4. Set kernel limits: 1.5 GiB of added address space, processor time, no new descriptors, no new processes, no file writes and no core dumps.

If any step fails, the child exits without reading the page and the parent reports `this system cannot isolate pages`. The parent also kills the child at the deadline and limits the size of its answer.

## What the test proves on macOS 27.2.1 on arm64

- Native code in the box cannot read, stat, write or delete files, use an inherited descriptor, connect, send, resolve names, fork, start programs, signal its parent, reach the pasteboard or read the host name. The same code outside the box can do all of it.
- From outside, the page process shows as sandboxed, with only its three streams and without the parent's environment.
- V8 works in the box, with the same compilers on as in the live build.
- Endless scripts, endless promises, a full heap, unlimited array buffers, a huge result, a stopped child and a killed child each end only that page.

## Limits

- **macOS only.** Every other system is refused. Linux needs its own version of `confine.cc` (no new privileges, seccomp, Landlock and the same limits) and its own run of this test.
- `sandbox_init` is deprecated and its profile language is not documented. That is why step 3 tries the restrictions on every start.
- A process that is already in a sandbox cannot enter this one, so it is refused.
- Any kernel bug that the remaining system calls can reach is still open to native code in the child. Chrome accepts the same risk, but its sandbox has had years of review and this one has had none.
- The processor limit is a signal that native code could ignore. The parent's kill is the real deadline. If the parent dies first, only that signal is left.
- The memory limit counts address space, not memory in use.
- Side channels such as Spectre are not covered. A child must never hold data from more than one site.

## Before public pages can use it

- **Requests:** the child cannot fetch. External scripts, `fetch` and later requests must go to the parent as messages, and the parent must send them through the one guarded request path and treat every message as hostile.
- **Sessions:** this runs one page and exits. CDP pages need a child that stays open and takes `live_step` commands, with one child for each site.
- **Cookies and storage:** the parent must keep them and pass on only what that page's site may read.
- **Review:** someone other than the author should review `confine.cc` and the message parser, and the parser should be fuzzed.
