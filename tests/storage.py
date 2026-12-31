#!/usr/bin/env python3
"""MCP cookie and storage-state tests against loopback fixtures. Set CLI_BIN to test another build.

A failed method is added to tests/regressions.json, see scripts/gate.py.
"""
import json
import os
import sys
import threading
import unittest

import cli
import mcp

TOOLS = {"browser_get_cookies", "browser_set_cookie", "browser_clear_cookies", "browser_storage_state",
         "browser_set_storage_state"}


class StorageHandler(cli.Handler):
    """Every page prints the Cookie header it was sent."""

    def do_GET(self):
        path, _, query = self.path.partition("?")
        body = f"<p>[{self.headers.get('Cookie', '')}]</p>".encode()
        self.send_response(302 if path in ("/login", "/leave") else 200)
        if path == "/login":
            self.send_header("Set-Cookie", "sid=server; Path=/; HttpOnly")
            self.send_header("Set-Cookie", "deep=1; Path=/app")
            self.send_header("Set-Cookie", "locked=1; Secure")
            self.send_header("Location", "/show")
        elif path == "/leave":
            self.send_header("Location", f"http://localhost:{self.server.server_port}/show")
        elif path == "/expire":
            self.send_header("Set-Cookie", "sid=; Path=/; Max-Age=0")
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class StorageTests(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.server = cli.Server(("127.0.0.1", 0), StorageHandler)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.client = self.start()

    def start(self):
        client = mcp.Client("--allow-private-network")
        self.addCleanup(client.stop)
        return client

    def call(self, name, client=None, /, **arguments):
        reply = (client or self.client).request("tools/call", name="browser_" + name, arguments=arguments)
        self.assertIn("result", reply, reply)
        result = reply["result"]
        return result["isError"], result["content"][0]["text"]

    def ok(self, name, client=None, /, **arguments):
        failed, text = self.call(name, client, **arguments)
        self.assertFalse(failed, text)
        return text

    def fails(self, reason, name, /, **arguments):
        failed, text = self.call(name, **arguments)
        self.assertTrue(failed, text)
        self.assertIn(reason, text)
        self.assertNotIn(cli.SECRET, text)

    def sent(self, path="/show", client=None, base=None):
        """The cookies a navigation to `path` ended up sending."""
        self.ok("navigate", client, url=(base or self.base) + path)
        text = self.ok("markdown", client)
        header = text[text.index("[") + 1:text.rindex("]")].replace("\\", "")
        return sorted(header.split("; ")) if header else []

    def cookies(self, client=None, **arguments):
        text = self.ok("get_cookies", client, **arguments)
        return [] if text == "No cookies." else [json.loads(line) for line in text.splitlines()]

    def test_storage_tools_are_listed_and_work_without_a_page(self):
        tools = {tool["name"] for tool in self.client.request("tools/list")["result"]["tools"]}
        self.assertLessEqual(TOOLS, tools)
        self.assertEqual(self.ok("get_cookies"), "No cookies.")
        self.assertEqual(json.loads(self.ok("storage_state")), {"cookies": [], "origins": []})
        self.assertEqual(self.ok("clear_cookies"), "Cleared all cookies.")

    def test_server_cookies_follow_redirects_and_later_navigations(self):
        self.assertEqual(self.sent("/login"), ["sid=server"])
        self.assertEqual(self.sent("/app/page"), ["deep=1", "sid=server"])
        self.assertEqual(self.sent("/application"), ["sid=server"])
        rows = {row["name"]: row for row in self.cookies()}
        self.assertEqual(set(rows), {"sid", "deep"})  # A Secure cookie over HTTP is refused.
        self.assertEqual(rows["sid"], {"name": "sid", "value": "server", "domain": "127.0.0.1", "path": "/",
                                       "secure": False, "http_only": True})
        self.sent("/expire")
        self.assertEqual(self.sent(), [])

    def test_cookies_stay_on_their_exact_host(self):
        self.ok("set_cookie", name="here", value="1", domain="127.0.0.1")
        self.assertEqual(self.sent(), ["here=1"])
        self.assertEqual(self.sent("/leave"), [])  # Redirects to localhost, the same server under another name.
        self.assertEqual([row["name"] for row in self.cookies(domain="127.0.0.1")], ["here"])
        self.assertEqual(self.cookies(domain="localhost"), [])

    def test_set_and_clear_cookies_change_what_is_sent(self):
        self.assertEqual(self.ok("set_cookie", name="a", value="1", domain="127.0.0.1"), "Set cookie a on 127.0.0.1/")
        self.ok("set_cookie", name="p", value="2", domain="127.0.0.1", path="/app")
        self.ok("set_cookie", name="s", value="3", domain="127.0.0.1", secure=True)
        self.assertEqual(self.sent("/app/x"), ["a=1", "p=2"])
        self.ok("set_cookie", name="a", value="new", domain="127.0.0.1")
        self.assertEqual(self.sent(), ["a=new"])
        self.ok("clear_cookies")
        self.assertEqual(self.sent("/app/x"), [])

    def test_tabs_share_cookies_but_clients_do_not(self):
        self.sent("/login")
        self.ok("tab_new")
        self.assertEqual(self.sent(), ["sid=server"])
        self.assertEqual(self.sent(client=self.start()), [])
        server = mcp.HttpServer("--allow-private-network")
        self.addCleanup(server.stop)
        first, second = mcp.HttpClient(server), mcp.HttpClient(server)
        self.assertEqual(self.sent("/login", first), ["sid=server"])
        state = {"cookies": [], "origins": [{"origin": self.base, "localStorage": [["k", "v"]]}]}
        self.ok("set_storage_state", first, state=state)
        self.assertEqual(self.sent(client=second), [])
        self.assertEqual(self.cookies(second), [])
        self.assertEqual(json.loads(self.ok("storage_state", second)), {"cookies": [], "origins": []})
        self.assertEqual(self.sent(client=first), ["sid=server"])

    def test_storage_state_moves_a_session_to_another_client(self):
        self.sent("/login")
        origins = [{"origin": self.base, "localStorage": [["k", "é \" $x"], ["empty", ""]], "sessionStorage": [["s", "1"]]}]
        self.ok("set_storage_state", state={"cookies": [], "origins": origins})
        state = json.loads(self.ok("storage_state"))
        self.assertEqual(state["origins"], origins)
        other = self.start()
        self.assertEqual(self.ok("set_storage_state", other, state=state),
                         "Restored 3 web storage entries; processed 2 cookie entries.")
        self.assertEqual(json.loads(self.ok("storage_state", other)), state)
        self.assertEqual(self.sent("/app/x", other), ["deep=1", "sid=server"])

    def test_an_invalid_state_changes_nothing_and_echoes_no_values(self):
        self.ok("set_cookie", name="a", value="1", domain="127.0.0.1")
        before = self.ok("storage_state")
        good = {"name": "b", "value": cli.SECRET, "domain": "127.0.0.1"}
        for reason, state in (
            ("cookies must be an array", {"cookies": {}}),
            ("Each cookie requires string name, value and domain fields", {"cookies": [good, {"name": "c"}]}),
            ("missing field `origin`", {"cookies": [good], "origins": [{"localStorage": []}]}),
            ("Storage origins must be canonical", {"cookies": [good], "origins": [{"origin": self.base + "/path"}]}),
            ("invalid cookie value", {"cookies": [dict(good, value=cli.SECRET + "; Domain=x")]}),
        ):
            with self.subTest(reason=reason):
                self.fails(reason, "set_storage_state", state=state)
        self.fails("Missing state object", "set_storage_state")
        self.fails("Missing value parameter", "set_cookie", name="a", domain="127.0.0.1")
        self.assertEqual(self.ok("storage_state"), before)
        code, _, err = self.client.finish()
        self.assertEqual((code, err), (0, b""))


def main():
    if not os.access(cli.BINARY, os.X_OK):
        sys.exit(f"not an executable: {cli.BINARY}")
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(StorageTests))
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
