#!/usr/bin/env python3
"""Identity command tests in temporary homes. Set CLI_BIN to test another build.

A failed method is added to tests/regressions.json, see scripts/gate.py.
"""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

import cli


class IdentityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = pathlib.Path(folder.name)
        self.file = self.home / ".ichor/identities.json"

    def run_cli(self, *args, home=None):
        env = {"HOME": str(self.home) if home is None else home, "PATH": "/usr/bin:/bin"}
        return subprocess.run([str(cli.BINARY), "identity", *args], capture_output=True, text=True,
                              cwd=self.home, env=env, timeout=60)

    def ok(self, *args):
        result = self.run_cli(*args)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        return result.stdout

    def fails(self, code, reason, *args, home=None):
        result = self.run_cli(*args, home=home)
        self.assertEqual((result.returncode, result.stdout), (code, ""))
        self.assertIn(reason, result.stderr)

    def test_identity_lifecycle(self):
        self.assertEqual(self.ok("list"), "")
        self.assertFalse(self.file.parent.exists(), "reading must not create files")
        self.ok("add", "work", "--user-agent", 'Work/1 "x" \\')
        self.ok("add", "home", "--user-agent", "Home/2")
        self.assertEqual(self.ok("list"), "home\nwork\n")
        self.assertEqual(self.ok("show", "work"), 'Work/1 "x" \\\n')
        self.assertEqual(self.ok("show", "home"), "Home/2\n")
        self.ok("remove", "work")
        self.assertEqual(self.ok("list"), "home\n")
        self.fails(1, "no identity named work", "show", "work")
        self.fails(1, "no identity named work", "remove", "work")

    def test_identity_add_never_overwrites(self):
        self.ok("add", "foo", "--user-agent", "First/1")
        before = self.file.read_bytes()
        self.fails(1, "already exists", "add", "foo", "--user-agent", "Second/2")
        self.assertEqual(self.file.read_bytes(), before)

    def test_identity_rejects_bad_input_without_writing(self):
        for name in ("", ".", "..", "../foo", "/tmp/foo", "a/b", "a.json", "a b", "é", "a" * 65):
            for command in ("add", "show", "remove"):
                with self.subTest(command=command, name=name):
                    self.fails(2, "identity names", command, name)
        for args in ((), ("add",), ("list", "foo"), ("show", "a", "b"), ("import", "foo")):
            with self.subTest(args=args):
                self.fails(2, "ichor: ", *args)
        for agent in ("", " ", "a\r\nCookie: b", "é", "a" * 1025):
            with self.subTest(agent=agent):
                self.fails(2, "--user-agent", "add", "foo", "--user-agent", agent)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_identity_requires_an_absolute_home(self):
        for home in ("", "relative"):
            with self.subTest(home=home):
                self.fails(1, "HOME", "add", "foo", home=home)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_identity_reports_a_blocked_folder(self):
        self.file.parent.write_text("keep")
        self.fails(1, "could not save identities", "add", "foo")
        self.assertEqual(self.file.parent.read_text(), "keep")

    def test_identity_files_are_private(self):
        self.ok("add", "foo")
        self.assertEqual(self.file.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        self.assertEqual({path.name for path in self.file.parent.iterdir()}, {"identities.json", "identities.lock"})

    def test_identity_keeps_a_damaged_file(self):
        self.file.parent.mkdir()
        for data in (b"{", b"", b"\xff", b'{"identities":[{"name":"../x","user_agent":"a"}]}',
                     b'{"identities":[{"name":"x","user_agent":"a\\nb"}]}'):
            with self.subTest(data=data):
                self.file.write_bytes(data)
                for args in (("list",), ("show", "x"), ("add", "foo"), ("remove", "x")):
                    self.fails(1, "damaged", *args)
                self.assertEqual(self.file.read_bytes(), data)

    def test_identity_concurrent_adds_keep_every_entry(self):
        names = [f"n{i:02}" for i in range(24)]
        with ThreadPoolExecutor(12) as pool:
            list(pool.map(lambda name: self.ok("add", name, "--user-agent", name + "/1"), names))
        self.assertEqual(self.ok("list").split(), names)
        saved = json.loads(self.file.read_text())["identities"]
        self.assertEqual(saved, [{"name": name, "user_agent": name + "/1"} for name in names])


def main():
    if not os.access(cli.BINARY, os.X_OK):
        sys.exit(f"not an executable: {cli.BINARY}")
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(IdentityTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    failed = set()
    for test, _ in result.failures + result.errors:
        test = getattr(test, "test_case", test)  # A subTest failure belongs to its method.
        if isinstance(test, unittest.TestCase):
            failed.add(f"{type(test).__name__}.{test._testMethodName}")
    if message := cli.gate.remember(cli.gate.REGRESSIONS, failed):
        print(message, file=sys.stderr)
    return not result.wasSuccessful()


if __name__ == "__main__":
    sys.exit(main())
