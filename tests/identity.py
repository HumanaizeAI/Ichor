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
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

import cli


class AgentHandler(cli.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.agents.append(self.headers.get("User-Agent"))
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


class IdentityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = pathlib.Path(folder.name)
        self.folder = self.home / ".config/ichor/identities"

    def config(self, name):
        return self.folder / name / "identity.json"

    def shown(self, name, **settings):
        self.assertEqual(json.loads(self.ok("show", name)), {
            **settings, "config": str(self.config(name)), "storage_dir": str(self.folder / name / "storage"),
            "has_cookies": False})

    def run_cli(self, *args, home=None, env=None):
        env = {"HOME": str(self.home) if home is None else home, "PATH": "/usr/bin:/bin", **(env or {})}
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

    def test_help_lists_each_identity_command(self):
        usage = [line.strip() for line in self.ok("--help").splitlines()]
        for command in ("add NAME", "show NAME", "remove NAME", "list", "profiles"):
            with self.subTest(command=command):
                self.assertTrue(any(line.startswith("ichor identity " + command) for line in usage))

    def test_identity_lifecycle(self):
        empty = self.run_cli("list")
        self.assertEqual((empty.returncode, empty.stdout, empty.stderr), (0, "", f"No identities in {self.folder}\n"))
        self.assertEqual(list(self.home.iterdir()), [], "reading must not create files")
        agent = 'Work/1 "x" \\'
        self.assertEqual(self.ok("add", "work", "--user-agent", agent), f'Saved identity "work" to {self.config("work")}\n')
        self.ok("add", "home.2", "--user-agent", "Home/2")
        self.assertEqual(self.ok("list"), f"{'home.2':20} \n{'work':20} \n")
        self.shown("work", user_agent=agent)
        self.assertEqual(self.ok("remove", "work"), 'Removed identity "work"\n')
        self.assertEqual(self.ok("list"), f"{'home.2':20} \n")
        self.assertFalse((self.folder / "work").exists())
        for command in ("show", "remove"):
            self.fails(1, 'No identity named "work"', command, "work")

    def test_identity_add_never_overwrites_without_force(self):
        self.ok("add", "foo", "--user-agent", "First/1")
        self.ok("add", "bar", "--user-agent", "Bar/1")
        before = self.config("foo").read_bytes()
        self.fails(1, "already exists; pass --force", "add", "foo", "--user-agent", "Second/2")
        self.assertEqual(self.config("foo").read_bytes(), before)
        self.ok("add", "foo", "--force", "--user-agent", "Second/2")
        self.shown("foo", user_agent="Second/2")
        self.ok("add", "foo", "--force")
        self.shown("foo")
        self.shown("bar", user_agent="Bar/1")
        self.ok("add", "new", "--force")

    def test_identity_profiles(self):
        case = json.loads((cli.ROOT / "tests/obscura.json").read_text())["cases"]["identity profiles"]
        profiles = self.ok("profiles")
        self.assertEqual(profiles, case["expect"][0]["stdout"])
        self.ok("add", "mac", "--profile", "4")
        self.ok("add", "both", "--profile", "7", "--user-agent", "Both/1")
        self.ok("add", "plain")
        self.assertEqual(self.ok("list"), f"{'both':20} profile=7\n{'mac':20} profile=4\n{'plain':20} \n")
        self.shown("mac", profile=4)
        self.fails(1, "profile 8 is out of range (0-7)", "add", "bad", "--profile", "8")
        for value in ("x", "-1"):
            self.fails(2, "", "add", "bad", "--profile=" + value)
        self.assertNotIn("bad", self.ok("list"))

    def test_identity_sends_its_user_agent(self):
        server = cli.ThreadingHTTPServer(("127.0.0.1", 0), AgentHandler)
        server.agents = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.ok("add", "mac", "--profile", "4")
        self.ok("add", "both", "--profile", "7", "--user-agent", "Both/1")
        self.ok("add", "plain")
        for args in (["mac"], ["both"], ["plain"], ["mac", "--user-agent", "Explicit/2"]):
            result = subprocess.run([str(cli.BINARY), "fetch", "-q", "--allow-private-network",
                                     f"http://127.0.0.1:{server.server_port}/", "--identity", *args],
                                    capture_output=True, text=True, cwd=self.home, env={"HOME": str(self.home)}, timeout=60)
            self.assertEqual((result.returncode, result.stderr), (0, ""))
        mac = self.ok("profiles").splitlines()[4].split(None, 2)[2]
        self.assertEqual(server.agents, [mac, "Both/1", "ichor/0.1.0", "Explicit/2"])

    def test_identity_help_lists_every_command(self):
        bare = self.run_cli()
        self.assertEqual((bare.returncode, bare.stdout), (2, ""))
        for text in (self.ok("help"), bare.stderr):
            for command in ("add", "list", "show", "remove", "profiles", "help"):
                self.assertRegex(text, rf"(?m)^  {command}\b")

    def test_identity_rejects_bad_input_without_writing(self):
        for name in ("", ".", "..", ".a", "a.", "../foo", "/tmp/foo", "a/b", "a b", "é", "a\x1b", "a" * 65):
            for command in ("add", "show", "remove"):
                with self.subTest(command=command, name=name):
                    self.fails(1, "Invalid identity name", command, name)
        for args in (("add",), ("list", "foo"), ("profiles", "foo"), ("show", "a", "b"), ("import", "foo"),
                     ("list", "--force"), ("show", "foo", "--profile", "1")):
            with self.subTest(args=args):
                self.fails(2, "ichor: ", *args)
        for agent in (" ", "a\r\nCookie: b", "é", "a" * 1025):
            with self.subTest(agent=agent):
                self.fails(2, "--user-agent", "add", "foo", "--user-agent", agent)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_identity_requires_an_absolute_home(self):
        for home in ("", "relative"):
            with self.subTest(home=home):
                self.fails(1, "HOME", "add", "foo", home=home)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_identity_uses_an_absolute_xdg_config_home(self):
        for value, folder in ((str(self.home / "xdg"), self.home / "xdg/ichor"), ("rel", self.home / ".config/ichor")):
            with self.subTest(value=value):
                result = self.run_cli("add", "foo", env={"XDG_CONFIG_HOME": value})
                self.assertEqual((result.returncode, result.stderr), (0, ""))
                self.assertTrue((folder / "identities/foo/identity.json").is_file())
        self.assertFalse((self.home / "rel").exists())

    def test_identity_reports_a_blocked_folder(self):
        self.folder.parent.mkdir(parents=True)
        self.folder.write_text("keep")
        self.fails(1, "could not save identity", "add", "foo")
        self.assertEqual(self.folder.read_text(), "keep")

    def test_identity_files_are_private(self):
        self.ok("add", "foo")
        for path in (self.folder.parent, self.folder, self.folder / "foo"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o700, path)
        self.assertEqual(self.config("foo").stat().st_mode & 0o777, 0o600)
        self.assertEqual([path.name for path in (self.folder / "foo").iterdir()], ["identity.json"])

    def test_identity_replaces_a_damaged_file_only_with_force(self):
        self.ok("add", "x")
        self.ok("add", "good")
        for data in (b"{", b"", b"\xff", b'{"user_agent":"a\\nb"}', b'{"profile":8}'):
            with self.subTest(data=data):
                self.config("x").write_bytes(data)
                rows = self.ok("list").splitlines()
                self.assertEqual(rows[0].rstrip(), "good")
                self.assertTrue(rows[1].startswith(f"{'x':20} error: Invalid identity JSON in "), rows)
                self.fails(1, "Invalid identity JSON", "show", "x")
                self.fails(1, "already exists", "add", "x")
                self.assertEqual(self.config("x").read_bytes(), data)
        self.ok("add", "x", "--force")
        self.shown("x")

    def test_identity_remove_stays_inside_its_folder(self):
        outside = self.home / "outside"
        outside.mkdir()
        (outside / "identity.json").write_text("{}")
        self.ok("add", "keep")
        self.ok("add", "gone")
        (self.folder / "gone/storage").mkdir()
        (self.folder / "gone/storage/cookies.json").write_text("[]")
        self.assertTrue(json.loads(self.ok("show", "gone"))["has_cookies"])
        (self.folder / "gone/storage/link").symlink_to(outside)
        (self.folder / "linked").symlink_to(outside)
        self.ok("remove", "gone")
        self.run_cli("remove", "linked")
        self.assertEqual((outside / "identity.json").read_text(), "{}")
        self.assertFalse((self.folder / "gone").exists())
        self.shown("keep")

    def test_identity_concurrent_adds(self):
        names = [f"n{i:02}" for i in range(16)]
        with ThreadPoolExecutor(12) as pool:
            list(pool.map(lambda name: self.ok("add", name, "--user-agent", name + "/1"), names))
            codes = list(pool.map(lambda _: self.run_cli("add", "same").returncode, range(12)))
        self.assertEqual([line.rstrip() for line in self.ok("list").splitlines()], [*names, "same"])
        self.assertEqual(sorted(codes), [0] + [1] * 11)
        for name in names:
            self.assertEqual(json.loads(self.config(name).read_text()), {"user_agent": name + "/1"})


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
