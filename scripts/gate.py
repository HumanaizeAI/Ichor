#!/usr/bin/env python3
"""Lint gate: production hazard rules, then Blood tests with a regression ratchet.

A failing Blood test, or tests/cli.py method, is added to tests/regressions.json. From then on that
test must exist and pass. Commit the file with the fix. A renamed test needs its
entry renamed by hand. Entries like Cli.test_gzip name methods in tests/cli.py:
the gate requires them to exist unskipped and make check runs them.
"""
import ast
import json
import os
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
BLOOD = ROOT / ".tools/blood/blood"
REGRESSIONS = ROOT / "tests/regressions.json"
CLI_TESTS = ROOT / "tests/cli.py"
CLI_NAME = re.compile(r"[A-Z]\w*\.test_\w+")

# Add a rule here for a static mistake the compiler accepts, and a case that
# trips it to scripts/test_gate.py. Test blocks and comments are not scanned.
FLAG = r"(?:\w+\.)*\w*allow_private\w*"
RULES = [
    (re.compile(r"\btls\s*\.\s*(?:Unaudited|Disabled)\b"),
     "production TLS must use tls.awslc.Live"),
    (re.compile(rf"\b\w*allow_private\w*\s*(?::|=(?!=))(?!\s*(?:bool|false|{FLAG})\s*(?:[,;)}}\n]|$))"),
     "private network access must come from the user's allow_private flag"),
    (re.compile(r"\bfetch_url\s*\([^\n]*\btrue\b"),
     "fetch_url must not hardcode private network access"),
    (re.compile(r'\bdefault:\s*"true"[^\n]*\)\s*\w*allow_private'),
     "private network access must be off by default"),
]


def production(source):
    """Blank comments and top-level test blocks, keeping line numbers."""
    source = re.sub(r'("(?:\\.|[^"\\\n])*")|//[^\n]*', lambda m: m[1] or "", source)
    lines, in_test = [], False
    for line in source.split("\n"):
        if in_test:
            in_test = line.rstrip() != "}"
            line = ""
        elif line.startswith('test "'):
            in_test = not line.rstrip().endswith("}")
            line = ""
        lines.append(line)
    return "\n".join(lines)


def hazards(name, source):
    code = production(source)
    return [f"{name}:{code.count(chr(10), 0, m.start()) + 1}: {why}"
            for rule, why in RULES for m in rule.finditer(code)]


def load_required(text):
    names = json.loads(text)
    if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
        raise ValueError("expected a JSON list of test names")
    return set(names)


def judge(report, exit_code, required, package):
    """Return (names to record, problems). Anything not proven passed is a problem."""
    passed, failed, problems = set(), set(), []
    for choice in report["choices"]:
        # Unqualified, so renaming the package keeps the record valid.
        name = choice["name"].removeprefix(package + ".")
        seen = choice["observation"]
        if choice["refusal"] or not seen:
            problems.append(f"not run: {name}: {choice['refusal'] or 'no result'}")
        elif seen["stop"] == "Complete":
            passed.add(name)
        else:
            failed.add(name)
            problems.append(f"failed: {name}: {seen['stop']}\n{seen['detail'].rstrip()}")
    problems += [f"required regression test missing or not passing: {name}"
                 for name in sorted(required - passed - failed)]
    if not passed:
        problems.append("no Blood test passed")
    if not problems and (exit_code != 0 or report["ok"] is not True):
        problems.append(f"blood test exited {exit_code} without naming a failure")
    return failed, problems


def cli_methods(source):
    """Test methods that unittest will run. Decorated or skipping ones do not count."""
    return {f"{case.name}.{item.name}"
            for case in ast.parse(source).body if isinstance(case, ast.ClassDef) and not case.decorator_list
            for item in case.body if isinstance(item, ast.FunctionDef) and not item.decorator_list
            and not re.search(r"\b(?:skipTest|SkipTest)\b", ast.get_source_segment(source, item))}


def record(path, names):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(sorted(names), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temp, path)


def remember(path, failed):
    """Require newly failed tests from now on. Return a message naming them, or None."""
    required = load_required(path.read_text(encoding="utf-8"))
    if new := failed - required:
        record(path, required | new)
        return "recorded in tests/regressions.json, commit it with the fix: " + ", ".join(sorted(new))


def main():
    problems = []
    for path in sorted(ROOT.rglob("*.blood")):
        name = path.relative_to(ROOT)
        if path.is_file() and not any(part.startswith(".") for part in name.parts):
            problems += hazards(name, path.read_text(encoding="utf-8"))

    try:
        required = load_required(REGRESSIONS.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        sys.exit(f"gate: {REGRESSIONS.relative_to(ROOT)}: {error}")
    required_cli = {name for name in required if CLI_NAME.fullmatch(name)}
    problems += [f"required CLI test missing or skipped: {name}"
                 for name in sorted(required_cli - cli_methods(CLI_TESTS.read_text(encoding="utf-8")))]
    manifest = (ROOT / "package.blood").read_text(encoding="utf-8")
    package = re.search(r'^\s*name:\s*"([^"]+)"', manifest, re.M)[1]
    run = subprocess.run([BLOOD, "--frozen", "--json", "test", "--offline"],
                         cwd=ROOT, capture_output=True, text=True, timeout=600)
    try:
        report = json.loads(run.stdout)
        failed, found = judge(report, run.returncode, required - required_cli, package)
    except (ValueError, KeyError, TypeError) as error:
        sys.exit("\n".join(problems + [f"gate: unreadable blood test report (exit {run.returncode}): {error!r}",
                                       run.stderr or run.stdout[:2000]]))
    problems += found
    if message := remember(REGRESSIONS, failed):
        problems.append(message)
    if problems:
        sys.exit("\n".join(problems))
    print(f"gate: {len(report['choices'])} tests passed, {len(required)} required regressions, no hazards")


if __name__ == "__main__":
    main()
