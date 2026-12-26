import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server.routes import router


class ShutdownTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.id = "a" * 32
        self.token = "b" * 32
        self.marker = self.root / f"launcher-{self.id}.ready"
        self.stop = self.root / f"launcher-{self.id}.stop"
        self.marker.write_text(json.dumps({"pid": 12345, "daemon_token": self.token}))
        self.env = patch.dict(
            os.environ,
            {
                "OPENJARVIS_LOCAL_LAUNCH_ID": self.id,
                "OPENJARVIS_DAEMON_LAUNCH_TOKEN": self.token,
            },
        )
        self.env.start()
        self.paths = patch(
            "openjarvis.server.routes.get_config_dir", return_value=self.root
        )
        self.paths.start()
        app = FastAPI()
        app.include_router(router)
        self.client = TestClient(
            app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 12345)
        )
        self.headers = {
            "origin": "http://127.0.0.1:5173",
            "sec-fetch-site": "same-origin",
            "x-openjarvis-local-shutdown": "1",
        }

    def tearDown(self):
        self.client.close()
        self.paths.stop()
        self.env.stop()
        self.tmp.cleanup()

    def post(self, headers):
        return self.client.post("/api/local/shutdown", headers=headers)

    def test_local_request(self):
        self.assertEqual(self.post(self.headers).status_code, 202)
        self.assertEqual(self.stop.read_text(), "shutdown requested\n")

    def test_cross_origin(self):
        self.assertEqual(
            self.post({**self.headers, "origin": "https://example.com"}).status_code,
            403,
        )
        self.assertFalse(self.stop.exists())

    def test_missing_header(self):
        self.assertEqual(
            self.post({"origin": "http://127.0.0.1:5173"}).status_code, 403
        )
        self.assertFalse(self.stop.exists())

    def test_stale_token(self):
        self.marker.write_text(json.dumps({"daemon_token": "stale"}))
        self.assertEqual(self.post(self.headers).status_code, 409)
        self.assertFalse(self.stop.exists())

    def test_manual_launch(self):
        os.environ.pop("OPENJARVIS_LOCAL_LAUNCH_ID")
        self.assertEqual(self.post(self.headers).status_code, 409)
        self.assertFalse(self.stop.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
