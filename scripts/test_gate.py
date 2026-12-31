#!/usr/bin/env python3
"""Prove each gate rule rejects the mistake it exists for."""
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import gate


def choice(name, stop="Complete", refusal=""):
    seen = None if refusal else {"stop": stop, "detail": "1 != 2\n"}
    return {"name": "pkg." + name, "refusal": refusal, "observation": seen}


def judge(*choices, required=(), exit_code=0):
    return gate.judge({"choices": list(choices), "ok": exit_code == 0}, exit_code, set(required), "pkg")


class Hazards(unittest.TestCase):
    def test_rejected(self):
        for code in (
            "provide { tls.Unaudited } {",
            "provide { tls.Disabled } {",
            'let u = "http://a.test" provide { tls.Unaudited } {',
            "Config { allow_private_ips: true }",
            "Config { allow_private_ips: !false }",
            "Config { allow_private_ips: allow_private || true }",
            "config.allow_private_ips = true",
            "let allow_private = true",
            "fetch_url(url, true, 30)",
            '@cli.Command(help: "x", default: "true")\n    allow_private_network: bool,',
            'test "a" { x() }\nprovide { tls.Disabled } {',
            'test "a" {\n    x()\n}\nprovide { tls.Disabled } {',
        ):
            with self.subTest(code):
                self.assertEqual(len(gate.hazards("a.blood", code)), 1)

    def test_allowed(self):
        for code in (
            "provide { tls.awslc.Sys, tls.awslc.Live } {",
            "Config { allow_http: true, allow_private_ips: allow_private }",
            "Config { allow_private_ips: o.allow_private_network, x: 1 }",
            "Config { allow_private_ips: false }",
            "fn f(url: str, allow_private: bool, timeout: u64)",
            "    allow_private_network: bool,",
            "fetch_url(url, o.allow_private_network, o.timeout)",
            "if allow_private == true {",
            "// never tls.Unaudited",
            'test "a" {\n    provide { tls.Disabled } { fetch_url(u, true, 1) }\n}',
        ):
            with self.subTest(code):
                self.assertEqual(gate.hazards("a.blood", code), [])

    def test_line_number(self):
        found = gate.hazards("a.blood", 'test "a" {\n}\n// x\ntls.Disabled')
        self.assertTrue(found[0].startswith("a.blood:4:"), found)


class Ratchet(unittest.TestCase):
    def test_pass(self):
        self.assertEqual(judge(choice("a"), required=["a"]), (set(), []))

    def test_failure_is_recorded(self):
        for stop in ("Failed", "Timeout", "SomethingNew"):
            failed, problems = judge(choice("a"), choice("b", stop), exit_code=1)
            self.assertEqual(failed, {"b"})
            self.assertTrue(problems)

    def test_missing_required_name_fails(self):
        failed, problems = judge(choice("a"), required=["gone"])
        self.assertEqual(failed, set())
        self.assertIn("gone", problems[0])

    def test_uncompiled_test_fails_without_being_recorded(self):
        failed, problems = judge(choice("a"), choice("b", refusal="type error"), exit_code=1)
        self.assertEqual(failed, set())
        self.assertIn("type error", problems[0])

    def test_compile_error_outside_tests_is_shown(self):
        report = {"choices": [], "refusals": [{"name": "request", "why": "unbound_name: x"}], "ok": False}
        failed, problems = gate.judge(report, 2, {"a"}, "pkg")
        self.assertEqual((failed, problems[0]), (set(), "refused: request: unbound_name: x"))

    def test_empty_run_and_unexplained_exit_fail(self):
        self.assertTrue(judge()[1])
        self.assertTrue(judge(choice("a"), exit_code=2)[1])

    def test_suite_methods_exclude_skipped(self):
        source = """
class Handler(Base):
    def do_GET(self): pass
class Cli(Case):
    def test_gzip(self): self.ok()
    @unittest.skip("x")
    def test_a(self): self.ok()
    def test_b(self): self.skipTest("x")
    def test_node(self):
        if not NODE: self.skipTest("x")
@unittest.skip("x")
class Off(Case):
    def test_c(self): self.ok()
"""
        self.assertEqual(gate.suite_methods(source), {"Cli.test_gzip"})
        self.assertTrue(gate.METHOD_NAME.fullmatch("Cli.test_gzip"))
        self.assertFalse(gate.METHOD_NAME.fullmatch("html keeps Cli.test_gzip"))

    def test_every_required_suite_is_run(self):
        makefile = (gate.ROOT / "Makefile").read_text(encoding="utf-8")
        run = {kind: re.search(rf"^{kind} := (.*)$", makefile, re.M)[1].split() for kind in ("SUITES", "LIVE_SUITES")}
        self.assertEqual((*run["SUITES"], *run["LIVE_SUITES"]), gate.SUITES)
        self.assertEqual(run["LIVE_SUITES"], ["live", "platform", "session"])

    def test_suites(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = pathlib.Path(folder)

            def write(suite, case, body="self.ok()"):
                (folder / f"{suite}.py").write_text(f"class {case}(Case):\n    def test_a(self): {body}\n")

            for suite in gate.SUITES:
                write(suite, suite.title())
            self.assertEqual(gate.check_suites(folder, {"Mcp.test_a", "Live.test_a"}), [])
            self.assertEqual(gate.check_suites(folder, {"Mcp.test_gone"}),
                             ["required Python test missing or able to skip: Mcp.test_gone"])
            write("server", "Mcp")
            self.assertIn("in both", gate.check_suites(folder, set())[0])
            write("server", "Server", 'self.skipTest("x")')
            self.assertEqual(gate.check_suites(folder, {"Server.test_a"}),
                             ["no unskipped test in tests/server.py",
                              "required Python test missing or able to skip: Server.test_a"])
            (folder / "server.py").unlink()
            self.assertEqual(gate.check_suites(folder, set()), ["required suite missing: tests/server.py"])

    def run_suite(self, body, head=""):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "sample.py"
            path.write_text(f"import unittest\n{head}\nclass T(unittest.TestCase):\n{body}\n"
                            "class Parity(unittest.TestCase):\n    def test_p(self): self.fail()\n")
            return gate.run_suite(path, io.StringIO())

    def test_run_passes(self):
        self.assertEqual(self.run_suite("    def test_a(self): pass"), (1, set(), []))

    def test_run_records_failures(self):
        for body in ("    def test_a(self): self.fail()",
                     "    def test_a(self): 1 / 0",
                     "    def test_a(self):\n        with self.subTest(1): self.fail()",
                     "    @unittest.expectedFailure\n    def test_a(self): pass"):
            with self.subTest(body):
                self.assertEqual(self.run_suite(body), (0, {"T.test_a"}, ["failed: T.test_a"]))

    def test_run_rejects_every_way_to_not_run(self):
        ok = "\n    def test_a(self): pass"
        for body, head in (
            ("    @unittest.skip('x')" + ok, ""),
            ("    @unittest.expectedFailure\n    def test_a(self): self.fail()", ""),
            ("    def test_a(self): self.skipTest('x')", ""),
            ("    def test_a(self):\n        with self.subTest(1): self.skipTest('x')", ""),
            ("    def setUp(self): self.skipTest('x')" + ok, ""),
            ("    @classmethod\n    def setUpClass(cls): raise unittest.SkipTest('x')" + ok, ""),
            ("    @classmethod\n    def setUpClass(cls): raise OSError('x')" + ok, ""),
            ("    __unittest_skip__ = True" + ok, ""),
            (ok + "\n    del test_a", ""),
            (ok + "\n    test_a = None", ""),
            (ok, "def setUpModule(): raise unittest.SkipTest('x')"),
        ):
            with self.subTest(body + head):
                passed, failed, problems = self.run_suite(body, head)
                self.assertEqual((passed, failed), (0, set()))
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("T.test_a", problems[0])

    def test_required_names_cannot_be_dropped(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = pathlib.Path(folder)
            (folder / "tests").mkdir()

            def git(*args):
                subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t.test", "-c", "commit.gpgsign=false",
                                "-c", "core.hooksPath=/dev/null", *args], cwd=folder, check=True, capture_output=True)

            def write(required, verified):
                gate.record(folder / "tests/regressions.json", required)
                (folder / "tests/obscura.json").write_text(json.dumps({"verified": verified}))

            write({"a", "b"}, ["cmd:fetch"])
            self.assertEqual(gate.dropped(folder, "HEAD"), None)
            git("init", "-q")
            git("add", ".")
            git("commit", "-qm", "x")
            write({"a", "b", "c"}, ["cmd:fetch", "cmd:serve"])
            self.assertEqual(gate.dropped(folder, "HEAD"), [])
            write({"a", "c"}, [])
            self.assertEqual(gate.dropped(folder, "HEAD"),
                             ["dropped from tests/regressions.json since HEAD: b",
                              "dropped from tests/obscura.json since HEAD: cmd:fetch"])
            self.assertEqual(gate.dropped(folder, "no-such-ref"), None)

    def test_record_round_trips(self):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "r.json"
            gate.record(path, {"b, é", "a"})
            self.assertEqual(gate.load_required(path.read_text(encoding="utf-8")), {"a", "b, é"})

    def test_remember_adds_only_new_names(self):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "r.json"
            gate.record(path, {"a"})
            self.assertIsNone(gate.remember(path, {"a"}))
            self.assertIn("Cli.test_b", gate.remember(path, {"a", "Cli.test_b"}))
            self.assertEqual(gate.load_required(path.read_text(encoding="utf-8")), {"a", "Cli.test_b"})

    def test_invalid_baseline_is_rejected(self):
        for text in ("", "{}", "[1]", '[""]', "null"):
            with self.subTest(text), self.assertRaises(ValueError):
                gate.load_required(text)


class LiveBlood(unittest.TestCase):
    """Blood tests in live/, with a stand-in for the compiler that prints a prepared report."""

    def run_live(self, *choices, required=(), source='test "a" {\n}\ntest "b \\"q\\"" {\n}\n', assembled=True, exit_code=0):
        """Return (exit message or None, required names afterwards)."""
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            (root / "live").mkdir()
            (root / "live/x.blood").write_text(source)
            (root / "package/live").mkdir(parents=True)
            (root / "package/package.blood").write_text('Package {\n    name: "pkg"\n}\n')
            if assembled:
                shutil.copy(root / "live/x.blood", root / "package/live")
            (root / "report").write_text(json.dumps({"choices": list(choices), "ok": exit_code == 0}))
            (root / "blood").write_text(f'#!/bin/sh\ncat "{root}/report"\nexit {exit_code}\n')
            (root / "blood").chmod(0o755)
            gate.record(root / "r.json", set(required))
            stop = None
            with mock.patch.multiple(gate, ROOT=root, BLOOD=root / "blood", REGRESSIONS=root / "r.json"), \
                    mock.patch("sys.stdout", io.StringIO()):
                try:
                    gate.run_live(root / "package", [])
                except SystemExit as error:
                    stop = str(error)
            return stop, gate.load_required((root / "r.json").read_text(encoding="utf-8"))

    def test_pass(self):
        # Entries without the prefix belong to other runs.
        self.assertEqual(self.run_live(choice("a"), choice('b "q"'), required=["live/a", "other", "Cli.test_a"]),
                         (None, {"live/a", "other", "Cli.test_a"}))

    def test_failure_is_recorded_with_its_prefix(self):
        stop, required = self.run_live(choice("a"), choice('b "q"', "Failed"), required=["b"], exit_code=1)
        self.assertIn('recorded in tests/regressions.json, commit it with the fix: live/b "q"', stop)
        self.assertEqual(required, {"b", 'live/b "q"'})

    def test_every_way_to_not_run_fails(self):
        both = choice("a"), choice('b "q"')
        for why, choices, options in (
            ("skipped", both[:1], {}),
            ("refused", (both[0], choice('b "q"', refusal="type error")), {"exit_code": 1}),
            ("deleted", both, {"required": ["live/gone"]}),
            ("not assembled", both, {"assembled": False}),
            ("no tests", (), {"source": "// test\n"}),
            ("same name twice", both[:1], {"source": 'test "a" {\n}\n' * 2}),
            ("unexplained exit", both, {"exit_code": 2}),
        ):
            with self.subTest(why):
                before = set(options.get("required", ()))
                stop, required = self.run_live(*choices, **options)
                self.assertTrue(stop)
                self.assertEqual(required, before)

    def test_static_check_needs_no_v8(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = pathlib.Path(folder)
            (folder / "x.blood").write_text('test "a" {\n}\n// test "b" {\n')
            self.assertEqual(gate.check_live(folder, {"live/a"}), [])
            self.assertEqual(gate.check_live(folder, {"live/b"}), ["required live Blood test missing: live/b"])
        self.assertTrue(any(gate.live_tests(gate.ROOT / "live").values()))


class Benchmarks(unittest.TestCase):
    """The Makefile's own rules, with stand-ins for the compiler, node and every script."""

    def make(self, *args):
        with tempfile.TemporaryDirectory() as folder:
            folder = pathlib.Path(folder)
            shutil.copy(gate.ROOT / "Makefile", folder)
            (folder / "benchmarks/results").mkdir(parents=True)
            for name in ("browser", "runtime", "http", "queries", "load", "report"):
                (folder / f"benchmarks/{name}.cjs").touch()
            # Logs its name and arguments, and saves to the path after --json as a benchmark does.
            stub = ('#!/bin/sh\necho "${0##*/} $*" >> "$LOG"\n'
                    'while [ $# -gt 1 ]; do [ "$1" = --json ] && echo x > "$2"; shift; done\nexit 0\n')
            for name in (".tools/blood/blood", ".tools/obscura/obscura", ".tools/ichor-live", "scripts/build-live",
                         "bin/node", "bin/python3"):
                path = folder / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(stub)
                path.chmod(0o755)
            env = {"PATH": f"{folder}/bin:/usr/bin:/bin", "LOG": str(folder / "log")}  # No MAKEFLAGS from an outer make.
            subprocess.run(["make", *args], cwd=folder, env=env, check=True, capture_output=True, timeout=30)
            return (folder / "log").read_text().splitlines()

    def test_bench_browser_order_and_flags(self):
        saved = ".tools/bench-browser/"
        runs = [f"node benchmarks/{script} --runs 7 --json {saved}{name}.json" for script, name in (
            ("browser.cjs", "browser"), ("browser.cjs --live", "livebrowser"), ("runtime.cjs", "runtime"),
            ("http.cjs", "http"), ("queries.cjs", "queries"), ("load.cjs", "load"))]
        for flags, built in (((), "-o"), (("LIVE_FLAGS=--static-v8",), "--static-v8 -o")):
            with self.subTest(flags):
                log = self.make("-j8", "bench-browser", *flags)
                self.assertEqual([" ".join(line.split()) for line in log[:2]],
                                 ["blood --frozen build --release --offline -o .tools/bench",
                                  f"build-live --release {built} .tools/ichor-live"])
                self.assertEqual(log[2:-1], runs)
                self.assertTrue(log[-1].startswith("node benchmarks/report.cjs "), log[-1])

    def test_live_targets_forward_flags(self):
        for target in ("live", "check-live"):
            with self.subTest(target):
                self.assertEqual(self.make(target)[0].strip(), "build-live")
                self.assertEqual(self.make(target, "LIVE_FLAGS=--static-v8")[0], "build-live --static-v8")
        self.assertIn("build-live --test --static-v8", self.make("check-live", "LIVE_FLAGS=--static-v8"))


if __name__ == "__main__":
    unittest.main()
