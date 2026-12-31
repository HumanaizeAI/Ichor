#!/usr/bin/env python3
"""Lint gate: production hazard rules, then Blood and Python tests with a regression ratchet.

gate.py                  hazards, required names, then the Blood tests
gate.py run SUITE...     run Python suites from tests/ against CLI_BIN

make lint does both. Every test must run and pass: a skipped, deleted or unreachable one
fails, whether or not it is required. A test that fails is added to tests/regressions.json.
Commit that file with the fix. From then on the test must exist and pass, and its name is
permanent: the gate compares the list with HEAD, and with GATE_BASE in CI, and rejects
dropped names. The same holds for "verified" in tests/obscura.json.

Python entries look like Cli.test_gzip. The live, platform and session suites need
the V8 build, so make lint checks that their required tests exist and make check-live runs them.
The same goes for Blood tests in live/, whose entries look like "live/geometry numbers are plain
JSON". scripts/build-live --test runs those.
"""
import ast
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BLOOD = ROOT / ".tools/blood/blood"
REGRESSIONS = ROOT / "tests/regressions.json"
SUITES = ("cli", "mcp", "server", "features", "worker", "identity",
          "live", "platform", "session")  # These three run in make check-live.
ORACLE_CASES = {"Parity"}  # Run by make parity, which needs Obscura.
LIVE = "live/"  # Starts the entry of a Blood test in live/.
METHOD_NAME = re.compile(r"[A-Z]\w*\.test_\w+")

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
    passed, failed = set(), set()
    # Why nothing ran, such as a compile error outside the tests.
    problems = [f"refused: {refusal['name']}: {refusal['why']}" for refusal in report.get("refusals", ())]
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


def live_tests(folder):
    """Entries for the Blood tests written in each file of live/."""
    return {path.name: [LIVE + re.sub(r'\\(["\\])', r"\1", name) for name in
                        re.findall(r'^test "((?:\\.|[^"\\\n])*)"', path.read_text(encoding="utf-8"), re.M)]
            for path in sorted(folder.glob("*.blood"))}


def check_live(folder, required):
    """Return problems with the Blood tests in live/ that show without running them."""
    names = [name for tests in live_tests(folder).values() for name in tests]
    problems = [f"required live Blood test missing: {name}" for name in sorted(required - set(names))]
    problems += [f"two Blood tests are called {name}, rename one" for name in sorted(set(names)) if names.count(name) > 1]
    return problems if names else problems + ["no Blood test in live/"]


def run_live(package_folder, flags):
    """Run the Blood tests of live/ in the package scripts/build-live assembled, with the usual ratchet."""
    required = {name for name in load_required(REGRESSIONS.read_text(encoding="utf-8")) if name.startswith(LIVE)}
    problems = check_live(ROOT / "live", required)
    written = live_tests(ROOT / "live")
    # Taken from the repository, so a file that was not assembled counts as not run.
    names = {name for tests in written.values() for name in tests}
    targets = [LIVE + file for file, tests in written.items() if tests and (package_folder / "live" / file).is_file()]
    failed = set()
    if targets:  # With no target Blood would test the whole package.
        run = subprocess.run([BLOOD, "--frozen", "--json", "test", "--offline", *flags, *targets],
                             cwd=package_folder, capture_output=True, text=True, timeout=600)
        try:
            bad, found = judge(json.loads(run.stdout), run.returncode, {name.removeprefix(LIVE) for name in names},
                               package_name(package_folder))
        except (ValueError, KeyError, TypeError) as error:
            sys.exit("\n".join(problems + [f"gate: unreadable blood test report (exit {run.returncode}): {error!r}",
                                           run.stderr or run.stdout[:2000]]))
        failed = {LIVE + name for name in bad}
        problems += found
    elif names:
        problems.append("no file with a Blood test in live/ was assembled")
    if message := remember(REGRESSIONS, failed):
        problems.append(message)
    if problems:
        sys.exit("\n".join(problems))
    print(f"gate: {len(names)} Blood tests passed in {', '.join(targets)}")


def package_name(folder):
    return re.search(r'^\s*name:\s*"([^"]+)"', (folder / "package.blood").read_text(encoding="utf-8"), re.M)[1]


def suite_methods(source):
    """Test methods in the source. Decorated ones, or any that can skip, do not count, so they cannot be required."""
    return {f"{case.name}.{item.name}"
            for case in ast.parse(source).body if isinstance(case, ast.ClassDef) and not case.decorator_list
            for item in case.body if isinstance(item, ast.FunctionDef) and item.name.startswith("test_")
            and not item.decorator_list
            and not re.search(r"\b(?:skipTest|SkipTest)\b", ast.get_source_segment(source, item))}


def check_suites(folder, required):
    """Return problems with the Python suites or with required Class.test_name entries."""
    problems, owner = [], {}
    for suite in SUITES:
        path = folder / f"{suite}.py"
        if not path.is_file():
            problems.append(f"required suite missing: tests/{suite}.py")
            continue
        methods = suite_methods(path.read_text(encoding="utf-8"))
        if not methods:
            problems.append(f"no unskipped test in tests/{suite}.py")
        for name in sorted(methods):
            if name in owner:  # One could be deleted while the other satisfies the entry.
                problems.append(f"{name} is in both tests/{owner[name]}.py and tests/{suite}.py, rename one")
            owner[name] = suite
    return problems + [f"required Python test missing or able to skip: {name}" for name in sorted(required - set(owner))]


def test_name(test):
    test = getattr(test, "test_case", test)  # A subTest belongs to its method.
    return f"{type(test).__name__}.{test._testMethodName}" if isinstance(test, unittest.TestCase) else None


class Result(unittest.TextTestResult):
    def __init__(self, *args, **options):
        super().__init__(*args, **options)
        self.passed = set()

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed.add(test_name(test))


def run_suite(path, stream=None):
    """Return (number passed, names to record, problems). Every test in the file must run and pass."""
    # Loaded by path and last on sys.path, so tests/platform.py cannot replace the standard module.
    sys.path.append(str(path.parent))
    spec = importlib.util.spec_from_file_location("suite_" + path.stem, path)
    module = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cases = [case for case in vars(module).values() if isinstance(case, type) and issubclass(case, unittest.TestCase)
             and case.__module__ == spec.name and case.__name__ not in ORACLE_CASES]
    suite = unittest.TestSuite(map(unittest.defaultTestLoader.loadTestsFromTestCase, cases))
    expected = {test_name(test) for group in suite for test in group}
    expected |= {name for name in suite_methods(path.read_text(encoding="utf-8"))
                 if name.partition(".")[0] not in ORACLE_CASES}
    result = unittest.TextTestRunner(stream=stream, resultclass=Result).run(suite)
    failed = {test_name(test) for test, _ in result.failures + result.errors} - {None}
    failed |= {test_name(test) for test in result.unexpectedSuccesses}
    skipped = {test_name(test) for test, _ in result.skipped + result.expectedFailures}
    passed = (result.passed & expected) - failed - skipped
    problems = [f"failed: {name}" for name in sorted(failed)]
    problems += [f"skipped or did not run: {name}" for name in sorted(expected - passed - failed)]
    if not expected:
        problems.append(f"no test in {path.name}")
    return len(passed), failed, problems


def dropped(root, ref):
    """Names required at a git ref but no longer listed, or None when the ref does not exist."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    if git("rev-parse", "--verify", "--quiet", ref + "^{commit}").returncode:
        return None
    problems = []
    for path, names in (("tests/regressions.json", load_required),
                        ("tests/obscura.json", lambda text: set(json.loads(text)["verified"]))):
        old = git("show", f"{ref}:./{path}")
        if old.returncode == 0:  # Otherwise the file is newer than the ref.
            now = names((root / path).read_text(encoding="utf-8"))
            problems += [f"dropped from {path} since {ref}: {name}" for name in sorted(names(old.stdout) - now)]
    return problems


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


def run_suites(names):
    if not os.access(os.environ.get("CLI_BIN", ""), os.X_OK):
        sys.exit("gate: set CLI_BIN to the build under test")  # Before a missing build is recorded as failures.
    total, failed, problems = 0, set(), []
    for name in names:
        print(f"== tests/{name}.py", file=sys.stderr, flush=True)
        passed, bad, found = run_suite(ROOT / f"tests/{name}.py")
        total, failed, problems = total + passed, failed | bad, problems + found
    if message := remember(REGRESSIONS, failed):
        problems.append(message)
    if problems:
        sys.exit("\n".join(problems))
    print(f"gate: {total} tests passed in {', '.join(names)}")


def main():
    if sys.argv[1:2] == ["run"] and sys.argv[2:]:
        return run_suites(sys.argv[2:])
    if sys.argv[1:]:
        sys.exit(__doc__)
    problems = []
    for path in sorted(ROOT.rglob("*.blood")):
        name = path.relative_to(ROOT)
        if path.is_file() and not any(part.startswith(".") for part in name.parts):
            problems += hazards(name, path.read_text(encoding="utf-8"))

    try:
        required = load_required(REGRESSIONS.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        sys.exit(f"gate: {REGRESSIONS.relative_to(ROOT)}: {error}")
    required_methods = {name for name in required if METHOD_NAME.fullmatch(name)}
    required_live = {name for name in required if name.startswith(LIVE)}
    problems += check_suites(ROOT / "tests", required_methods)
    problems += check_live(ROOT / "live", required_live)
    problems += dropped(ROOT, "HEAD") or []  # A copy without git has no HEAD.
    base = os.environ.get("GATE_BASE", "")
    if base.strip("0"):  # All zeros when a push creates the branch.
        lost = dropped(ROOT, base)
        problems += [f"GATE_BASE is not a commit here: {base}"] if lost is None else lost
    run = subprocess.run([BLOOD, "--frozen", "--json", "test", "--offline"],
                         cwd=ROOT, capture_output=True, text=True, timeout=600)
    try:
        report = json.loads(run.stdout)
        failed, found = judge(report, run.returncode, required - required_methods - required_live, package_name(ROOT))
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
