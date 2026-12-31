This is a Blood package (`package.blood` + `.blood` files).
Run `blood guide` for syntax/laws, `blood guide std` for typed stdlib signatures, and `blood guide list` for all topics.
Run `blood check` and `blood test` after edits (both auto-sync disk).

<!-- software-factory:pstack:start -->

### pstack

Read `.pstack/plugin/skills/poteto-mode/SKILL.md` and the matching playbook.
For bugs use `.pstack/plugin/skills/poteto-mode/playbooks/bug-fix.md` and `.pstack/plugin/skills/tdd/SKILL.md`.
For other work choose `feature.md`, `refactoring.md`, `perf-issue.md` or `investigation.md` in the same directory.
Use `.pstack/plugin/skills/blast-radius/SKILL.md` to scope checks. Keep this repo's tests and approvals in force.

Restore from a trusted factory checkout with `python3.14 "${FACTORY_HOME:-../software-factory}/scripts/rollout_pstack.py" --apply .`.
Set `FACTORY_HOME` if it lives elsewhere. Only its `scripts/update_pstack.py` may fetch or update the plugin.
<!-- software-factory:pstack:end -->

### Ichor

The product is Ichor. The command and Blood namespace are `ichor`. Read `PLAN.md` for scope, tracks and proposed gates.

- Use [Ponytail](.agents/skills/ponytail/SKILL.md) in full mode.
- Write original Blood. Do not add Rust, a sidecar or an Obscura wrapper. The only
  exceptions are a thin C++ layer over V8 and original JavaScript for Web APIs.
- Obscura is a test oracle only. Do not copy or translate its source. Never pass
  credentials, profiles or cookies to a reference process.
- Send every request through the one guarded request path. Never log URLs, headers or
  response bodies, because they can hold secrets.
- Run `benchmarks/run.py` before and after changing fetching, parsing, output or startup.
- Do not claim a feature in `README.md` until its test passes.

For each reproducible failure add a regression to the lint gate. Use a compiler
rule or a small source check for static mistakes and a fixture for behavior.
Prove the check fails for the original reason and passes after the fix.
Run `make check` before handoff.

To restore pstack here, set `FACTORY_HOME=../software_factory` with an underscore.
