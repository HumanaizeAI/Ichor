#!/usr/bin/env python3
"""Lint gate: production hazard rules, then Blood and Python tests with a regression ratchet.

gate.py                          hazards, required names, then the Blood tests
gate.py run [--live] [SUITE...]  run Python suites from tests/ against CLI_BIN, by default all for that build
gate.py parity [--live]          run tests/coverage.py and list what is still unproven against Obscura

--live is implied when every named suite runs only on the V8 build, such as live or session.
make lint does all three. Every test must run and pass: a skipped, deleted or unreachable one
fails, whether or not it is required. A test that fails is added to tests/regressions.json.
Commit that file with the fix. From then on the test must exist and pass, and its name is
permanent: the gate compares the list with HEAD, and with GATE_BASE in CI, and rejects
dropped names. The same holds for the verified lists and every entry of the contract in
tests/obscura.json. Every listed suite must exist.

Python entries look like Cli.test_gzip. Suites in LIVE_SUITES run on the V8 build in make check-live,
which passes --live. make lint only checks that their required tests exist. In a suite that runs on both
builds, a class with `live = True` needs V8 and one with `live = False` needs the default build. Each is
left to the run that has it.
The same goes for Blood tests in live/, whose entries look like "live/geometry numbers are plain
JSON". scripts/build-live --test runs those.
"""
import ast
import importlib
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
          "mcp_live", "webdriver", "storage")
LIVE_SUITES = ("live", "platform", "blob", "session", "cli", "mcp", "server", "features", "identity",
               "mcp_live", "webdriver", "storage", "worker", "navigation", "elements", "observers", "inputs", "modules", "ranges", "modern")
UNLISTED = ("html_mismatches",)  # The Makefile runs it on its own.
LIVE = "live/"  # Starts the entry of a Blood test in live/.
VERIFIED = ("verified", "verified_live")  # In tests/obscura.json. The second needs the V8 build.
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
    problems, owner, classes = [], {}, {}
    known = dict.fromkeys(SUITES + LIVE_SUITES)
    for path in sorted(folder.glob("*.py")):
        if path.stem not in known and path.stem not in UNLISTED and suite_methods(path.read_text(encoding="utf-8")):
            problems.append(f"no gate runs tests/{path.name}, add it to SUITES or LIVE_SUITES in scripts/gate.py")
    for suite in known:
        path = folder / f"{suite}.py"
        if not path.is_file():
            problems.append(f"required suite missing: tests/{suite}.py")
            continue
        methods = suite_methods(path.read_text(encoding="utf-8"))
        if not methods:
            problems.append(f"no unskipped test in tests/{suite}.py")
        for name in sorted(methods):
            owner.setdefault(name, suite)
        for case in sorted({name.partition(".")[0] for name in methods}):
            if case in classes:  # An entry must point at one test, even when a method moves.
                problems.append(f"class {case} is in both tests/{classes[case]}.py and tests/{suite}.py, rename one")
            classes[case] = suite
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


def run_suite(path, stream=None, live=None, elsewhere=()):
    """Return (number passed, names to record, problems). Every test in the file must run and pass.

    With `live` set, classes that need the other build are left out, but only if `elsewhere` names
    this suite, which means the other build runs it too.
    """
    # Suites import each other, so tests/ goes before installed packages, one of which may be called mcp.
    # Standard modules that share a name with a suite, such as platform, are loaded first and so stay.
    for name in sorted({file.stem for file in path.parent.glob("*.py")} & sys.stdlib_module_names):
        importlib.import_module(name)
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location("suite_" + path.stem, path)
    module = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Only tests/cli.py's Parity class is run separately by make parity.
    oracle = {"Parity"} if path.stem == "cli" else set()
    cases = [case for case in vars(module).values() if isinstance(case, type) and issubclass(case, unittest.TestCase)
             and case.__module__ == spec.name and case.__name__ not in oracle]
    left = {case.__name__ for case in cases if live is not None and getattr(case, "live", None) is (not live)}
    lost = sorted(left) if path.stem not in elsewhere else []
    cases = [case for case in cases if case.__name__ not in left]
    suite = unittest.TestSuite(map(unittest.TestLoader().loadTestsFromTestCase, cases))
    expected = {test_name(test) for group in suite for test in group}
    expected |= {name for name in suite_methods(path.read_text(encoding="utf-8"))
                 if name.partition(".")[0] not in oracle | left}
    result = unittest.TextTestRunner(stream=stream, resultclass=Result).run(suite)
    failed = {test_name(test) for test, _ in result.failures + result.errors} - {None}
    failed |= {test_name(test) for test in result.unexpectedSuccesses}
    skipped = {test_name(test) for test, _ in result.skipped + result.expectedFailures}
    passed = (result.passed & expected) - failed - skipped
    problems = [f"failed: {name}" for name in sorted(failed)]
    problems += [f"skipped or did not run: {name}" for name in sorted(expected - passed - failed)]
    problems += [f"no gate runs {name} in {path.name}, its suite is not listed for the build it needs" for name in lost]
    if not expected:
        problems.append(f"no test in {path.name}" + (" for this build" if left else ""))
    return len(passed), failed, problems


def contract(text):
    """Every entry of tests/obscura.json that Ichor is measured against. New lists under source count by themselves."""
    data = json.loads(text)
    surface = data.get("surface", {})
    entries = {f"{key}: {item}" for key, items in data.get("source", {}).items() if isinstance(items, list) for item in items}
    entries |= {f"flag: {command} {flag}" for command, found in surface.get("flags", {}).items() for flag in found}
    entries |= {f"{key}: {item}" for key in ("dump", "slim") for item in surface.get(key, ())}
    entries |= {f"mcp: {tool} {arg}".rstrip() for tool, schema in surface.get("mcp", {}).items() for arg in ("", *schema["args"])}
    return entries | {f"case: {name}" for name in data.get("cases", {})}


def unverified(old, now):
    """IDs a newer tests/obscura.json lost. A V8-only one may move up to every build, but not the reverse."""
    (every, live), (now_every, now_live) = ([set(json.loads(text).get(key, ())) for key in VERIFIED] for text in (old, now))
    return (every - now_every) | (live - now_live - now_every)


def dropped(root, ref):
    """Names required at a git ref but no longer listed, or None when the ref does not exist."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    if git("rev-parse", "--verify", "--quiet", ref + "^{commit}").returncode:
        return None
    problems = []
    for path, lost in (("tests/regressions.json", lambda old, now: load_required(old) - load_required(now)),
                       ("tests/obscura.json", unverified),
                       ("tests/obscura.json", lambda old, now: contract(old) - contract(now))):
        old = git("show", f"{ref}:./{path}")
        if old.returncode == 0:  # Otherwise the file is newer than the ref.
            now = (root / path).read_text(encoding="utf-8")
            problems += [f"dropped from {path} since {ref}: {name}" for name in sorted(lost(old.stdout, now))]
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


def run_suites(names, live):
    live = live or bool(names) and set(names) <= set(LIVE_SUITES) - set(SUITES)
    known, other = (LIVE_SUITES, SUITES) if live else (SUITES, LIVE_SUITES)
    if unknown := set(names) - set(known):
        sys.exit(f"gate: not a suite for the {'V8' if live else 'default'} build: {', '.join(sorted(unknown))}"
                 + ("" if live else ", V8 suites need --live"))
    names = names or known
    if not os.access(os.environ.get("CLI_BIN", ""), os.X_OK):
        sys.exit("gate: set CLI_BIN to the build under test")  # Before a missing build is recorded as failures.
    total, failed, problems = 0, set(), []
    for name in names:
        print(f"== tests/{name}.py", file=sys.stderr, flush=True)
        passed, bad, found = run_suite(ROOT / f"tests/{name}.py", live=live, elsewhere=other)
        total, failed, problems = total + passed, failed | bad, problems + found
    if message := remember(REGRESSIONS, failed):
        problems.append(message)
    if problems:
        sys.exit("\n".join(problems))
    print(f"gate: {total} tests passed in {', '.join(names)}")


def tally(report, reference, live):
    """Lines that say how much of the contract is proven. They never claim parity, only what was measured."""
    verified = {name for key in VERIFIED[:1 + live] for name in reference.get(key, ())}
    rows = [("area", "present", "verified")]
    for area, count in sorted(report["advertised"].items()) + [("case", report["behavioral"])]:
        rows.append((area, count, str(sum(name.startswith(area + ":") for name in verified))))
    lines = ["  ".join(cell.ljust(12) for cell in row).rstrip() for row in rows]
    lines.append("present: the build offers it, or for a case gives Obscura's result. verified: pinned, so losing it fails.")
    if report["promotable"]:
        lines.append(f"{len(report['promotable'])} entries match but are not pinned yet, see promotable in the report")
    have, total = (sum(int(count.split("/")[i]) for _, count, _ in rows[1:]) for i in (0, 1))
    lines.append(f"Not a claim of parity: {total - have} of {total} entries are absent or differ, "
                 f"and {len(report['not_measured'])} areas are not measured")
    return lines


def parity(live):
    """Run the inventory of tests/coverage.py, show it and summarize it. Its exit status decides."""
    script, contract_file = ROOT / "tests/coverage.py", ROOT / "tests/obscura.json"
    reference = json.loads(contract_file.read_text(encoding="utf-8"))
    # Still being written. An entry in verified_live is permanent, so from the first one on the option must exist.
    if live and "--trusted-live" not in script.read_text(encoding="utf-8") and not reference.get("verified_live"):
        print("gate: NOT CHECKED against Obscura on the V8 build, tests/coverage.py has no --trusted-live yet")
        return
    run = subprocess.run([sys.executable, script, *(["--trusted-live"] if live else [])],
                         stdout=subprocess.PIPE, text=True, timeout=300)
    print(run.stdout, end="", flush=True)
    try:
        report = json.loads(run.stdout)
        if run.returncode == 0 and report["ok"] is True:
            print("\n".join(tally(report, reference, live)))
            return
        why = "\n".join(f"lost: {name}" for name in report.get("regressions", ()))
    except (ValueError, KeyError, TypeError) as error:
        why = f"unreadable report: {error!r}"
    sys.exit(f"gate: tests/coverage.py failed (exit {run.returncode})\n{why}".rstrip())


def main():
    command, live = sys.argv[1:2], "--live" in sys.argv[2:]
    rest = [arg for arg in sys.argv[2:] if arg != "--live"]
    if command == ["run"]:
        return run_suites(rest, live)
    if command == ["parity"] and not rest:
        return parity(live)
    if command:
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
