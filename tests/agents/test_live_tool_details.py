import asyncio
import json
import threading
import unittest
from types import SimpleNamespace

from openjarvis.agents.live_stream import LiveRun, current_live, display_args, execute


class DetailsTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_arguments_and_unchanged_execution(self):
        events = []
        seen = []
        run = LiveRun(
            asyncio.get_running_loop(),
            lambda n, d: events.append((n, d)),
            threading.Event(),
            show_tool_details=True,
        )
        raw = json.dumps(
            {
                "query": "Kubernetes networking",
                "password": "test-secret",
                "nested": {"api_key": "test-key"},
            }
        )
        call = SimpleNamespace(name="retrieval", arguments=raw)

        def execute_original(c):
            seen.append(c.arguments)
            return SimpleNamespace(success=True, latency_seconds=0.125)

        token = current_live.set(run)
        try:
            execute(SimpleNamespace(execute=execute_original), call)
        finally:
            current_live.reset(token)
        args = json.loads(events[1][1]["arguments"])
        self.assertEqual(args["query"], "Kubernetes networking")
        self.assertEqual(args["password"], "[REDACTED]")
        self.assertEqual(args["nested"]["api_key"], "[REDACTED]")
        self.assertEqual(seen, [raw])
        self.assertEqual(events[2][1]["latency"], 125)

    def test_freeform(self):
        for raw, secret in [
            ("password=abc123", "abc123"),
            ("Authorization: Bearer abc.xyz", "abc.xyz"),
            (
                "-----BEGIN PRIVATE KEY-----\nsecretbody\n-----END PRIVATE KEY-----",
                "secretbody",
            ),
            ("https://user:secret@example.com", "secret@example"),
        ]:
            self.assertNotIn(secret, display_args(raw))
        self.assertEqual(display_args("plain search text"), "plain search text")

    def test_nested_and_limits(self):
        self.assertIn(
            "[REDACTED]", display_args({"headers": {"Authorization": "secret"}})
        )
        self.assertIn("too large", display_args("a" * 70000))
        self.assertIn("truncated", display_args("b" * 20000))
        self.assertEqual(display_args("{}"), "{}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
