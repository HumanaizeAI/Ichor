#!/usr/bin/env python3
"""Prove each gate rule rejects the mistake it exists for."""
import pathlib
import tempfile
import unittest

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

    def test_empty_run_and_unexplained_exit_fail(self):
        self.assertTrue(judge()[1])
        self.assertTrue(judge(choice("a"), exit_code=2)[1])

    def test_cli_methods_exclude_skipped(self):
        source = """
class Cli(Case):
    def test_gzip(self): self.ok()
    @unittest.skip("x")
    def test_a(self): self.ok()
    def test_b(self): self.skipTest("x")
@unittest.skip("x")
class Off(Case):
    def test_c(self): self.ok()
"""
        self.assertEqual(gate.cli_methods(source), {"Cli.test_gzip"})
        self.assertTrue(gate.CLI_NAME.fullmatch("Cli.test_gzip"))
        self.assertFalse(gate.CLI_NAME.fullmatch("html keeps Cli.test_gzip"))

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


if __name__ == "__main__":
    unittest.main()
