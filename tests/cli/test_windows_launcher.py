import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows launcher")

spec = importlib.util.spec_from_file_location(
    "ojlauncher", Path(__file__).resolve().parents[2] / "scripts/launch-windows.py"
)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        self.p = patch.object(m, "STATE", self.state)
        self.p.start()
        self.id = "a" * 32
        self.token = "token"
        (self.state / "server.json").write_text(
            json.dumps({"pid": 100, "launch_token": self.token})
        )

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def test_controller_requests_stop(self):
        marker, stop = m.paths(self.id)
        stop.touch()
        fake = Mock()
        fake.poll.return_value = None
        with (
            patch.object(m, "ready", return_value=True),
            patch.object(m.subprocess, "Popen", return_value=fake) as pop,
            patch.object(m, "stop_jarvis") as shut,
        ):
            m.supervisor(self.id)
            shut.assert_called_once()
            self.assertEqual(
                pop.call_args.kwargs["env"]["OPENJARVIS_LOCAL_LAUNCH_ID"], self.id
            )
        self.assertFalse(marker.exists())
        self.assertFalse(stop.exists())

    def test_stale_shutdown_not_sent(self):
        marker, stop = m.paths(self.id)
        stop.touch()
        fake = Mock()
        fake.poll.return_value = None
        with (
            patch.object(m, "ready", return_value=True),
            patch.object(m.subprocess, "Popen", return_value=fake),
            patch.object(
                m, "registered_server", side_effect=[(100, "old"), (101, "new")]
            ),
            patch.object(m, "stop_jarvis") as shut,
        ):
            m.supervisor(self.id)
            shut.assert_not_called()

    def test_stop_no_server(self):
        r = Mock(returncode=1, stdout="", stderr="No running server found.")
        with (
            patch.object(m.subprocess, "run", return_value=r),
            patch.object(m, "listening", return_value=False),
        ):
            m.stop_jarvis()

    def test_stop_error(self):
        r = Mock(returncode=1, stdout="", stderr="Unknown process identity")
        with (
            patch.object(m.subprocess, "run", return_value=r),
            self.assertRaises(RuntimeError),
        ):
            m.stop_jarvis()

    def test_start_restart_launcher(self):
        root = self.state / "install"
        root.mkdir()
        jarvis = root / "jarvis.exe"
        jarvis.touch()
        marker, _ = m.paths(self.id)

        def start(*args, **kwargs):
            marker.touch()
            return Mock()

        for running in (False, True):
            marker.unlink(missing_ok=True)
            with (
                patch.object(m, "ROOT", root),
                patch.object(m, "JARVIS", jarvis),
                patch.object(m, "LOG", self.state / "log"),
                patch.object(m, "listening", return_value=running),
                patch.object(m, "stop_jarvis") as stop,
                patch.object(m.subprocess, "run") as check,
                patch.object(m.subprocess, "Popen", side_effect=start),
                patch.object(m.secrets, "token_hex", return_value=self.id),
                patch.object(m.webbrowser, "open") as browser,
            ):
                m.launch()
                stop.assert_called_once()
                browser.assert_called_once_with(m.BASE)
                self.assertEqual(check.call_count, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
