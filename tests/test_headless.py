import unittest

from dsh_bridge.headless import (
    build_command,
    classify_error,
    parse_events,
    redact,
)


class HeadlessTest(unittest.TestCase):
    def test_build_command_exe(self) -> None:
        cmd = build_command(
            r"C:\tools\dsh.exe",
            "hello",
            session_id="session-1",
            patch=r"C:\tools\account.yml",
        )
        self.assertEqual(cmd[0], r"C:\tools\dsh.exe")
        self.assertIn("--patch", cmd)
        self.assertIn("--session-id", cmd)
        self.assertEqual(cmd[-2:], ["--json", "hello"])

    def test_build_command_cmd(self) -> None:
        cmd = build_command(r"C:\tools\dsh.cmd", "hello")
        self.assertIn("/c", cmd)
        self.assertEqual(cmd[2], r"C:\tools\dsh.cmd")

    def test_parse_completed(self) -> None:
        stdout = "\n".join(
            [
                '{"type":"session","sessionId":"session-1"}',
                '{"type":"status","phase":"turn_start","turn":1}',
                '{"type":"status","phase":"turn_end","usage":{"totalTokens":9}}',
                '{"type":"final","sessionId":"session-1",'
                '"reason":{"kind":"completed"},"text":"PONG"}',
            ]
        )
        parsed = parse_events(stdout)
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["text"], "PONG")
        self.assertEqual(parsed["session_id"], "session-1")
        self.assertEqual(parsed["turn"], 1)

    def test_parse_error(self) -> None:
        stdout = (
            '{"type":"final","sessionId":"s","reason":'
            '{"kind":"error","error":{"message":"boom"}},"text":""}'
        )
        parsed = parse_events(stdout)
        self.assertFalse(parsed["ok"])
        self.assertIn("boom", parsed["error"])

    def test_parse_no_final(self) -> None:
        parsed = parse_events('{"type":"session","sessionId":"s"}')
        self.assertFalse(parsed["ok"])
        self.assertEqual(parsed["error"], "no final event")

    def test_classify_error(self) -> None:
        self.assertEqual(
            classify_error(
                "MISSING_CREDENTIAL: no API key", 1, {"ok": False}
            ),
            "executor_auth_missing",
        )
        self.assertEqual(
            classify_error("EPERM: access denied", 1, {"ok": False}),
            "executor_not_ready",
        )
        self.assertEqual(
            classify_error("", 1, {"ok": True, "error": ""}),
            "executor_exit",
        )
        self.assertEqual(
            classify_error(
                "", 1, {"ok": False, "error": "no final event"}
            ),
            "no_final",
        )
        self.assertEqual(
            classify_error("", 0, {"ok": False, "error": "boom"}),
            "executor_error",
        )

    def test_redact_home(self) -> None:
        from pathlib import Path

        text = redact(str(Path.home()) + r"\secret.txt")
        self.assertIn("~", text)
        self.assertNotIn(str(Path.home()), text)


if __name__ == "__main__":
    unittest.main()
