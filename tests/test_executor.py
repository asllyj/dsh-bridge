import json
import os
import pathlib
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from dsh_bridge.executor import run_executor


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("content-length", "0"))
        raw = self.rfile.read(length) if length else b"{}"
        self.server.last_body = json.loads(raw)
        self.server.last_token = self.headers.get("x-bridge-token")
        payload = json.dumps(self.server.payload).encode("utf-8")
        self.send_response(self.server.status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args) -> None:
        pass


class ExecutorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.payload = {"ok": True, "text": "PONG", "session_id": "s1"}
        self.server.status = 200
        self.server.last_body = None
        self.server.last_token = None
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self.thread.start()
        host, port = self.server.server_address
        self.url = f"http://{host}:{port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def test_ok_and_session(self) -> None:
        with patch.dict(
            os.environ, {"DSH_BRIDGE_EXECUTOR_URL": self.url}, clear=False
        ):
            result = run_executor("hello", session_id="s1")
        self.assertTrue(result.ok)
        self.assertEqual(result.text, "PONG")
        self.assertEqual(result.session_id, "s1")
        self.assertEqual(self.server.last_body["prompt"], "hello")
        self.assertEqual(self.server.last_body["session_id"], "s1")

    def test_executor_error(self) -> None:
        self.server.payload = {"ok": False, "error": "boom"}
        with patch.dict(
            os.environ, {"DSH_BRIDGE_EXECUTOR_URL": self.url}, clear=False
        ):
            result = run_executor("hello")
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "executor_error")
        self.assertIn("boom", result.error)

    def test_unavailable(self) -> None:
        with patch.dict(
            os.environ,
            {"DSH_BRIDGE_EXECUTOR_URL": "http://127.0.0.1:1"},
            clear=False,
        ):
            result = run_executor("hello", timeout=2)
        self.assertFalse(result.ok)
        self.assertIn(
            result.error_code, {"executor_unavailable", "timeout"}
        )

    def test_token_file(self) -> None:
        with tempfile.TemporaryDirectory() as raw_dir:
            token_path = pathlib.Path(raw_dir) / "executor.token"
            token_path.write_text("secret-token", encoding="utf-8")
            with patch.dict(
                os.environ,
                {
                    "DSH_BRIDGE_EXECUTOR_URL": self.url,
                    "DSH_BRIDGE_EXECUTOR_TOKEN": "",
                    "DSH_BRIDGE_EXECUTOR_TOKEN_FILE": str(token_path),
                },
                clear=False,
            ):
                result = run_executor("hello")
        self.assertTrue(result.ok)
        self.assertEqual(self.server.last_token, "secret-token")


if __name__ == "__main__":
    unittest.main()
