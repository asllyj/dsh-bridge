from __future__ import annotations

import json
import os
import signal
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_OUTPUT = 1_000_000
MAX_STDERR = 2000


def find_dsh() -> str | None:
    return (
        os.environ.get("DSH_BRIDGE_DSH")
        or shutil.which("dsh")
        or shutil.which("dsh.cmd")
    )


def build_command(
    dsh: str,
    prompt: str,
    profile: str = "headless",
    session_id: str | None = None,
    patch: str | None = None,
) -> list[str]:
    args: list[str] = ["--profile", profile]
    if patch:
        args += ["--patch", patch]
    if session_id:
        args += ["--session-id", session_id]
    args += ["--json", prompt]
    if dsh.lower().endswith((".cmd", ".bat")):
        return [os.environ.get("COMSPEC", "cmd.exe"), "/c", dsh] + args
    return [dsh] + args


@dataclass
class HeadlessResult:
    ok: bool
    text: str = ""
    session_id: str = ""
    turn: int | None = None
    usage: dict[str, Any] | None = None
    error: str = ""
    error_code: str = ""
    stderr: str = ""
    duration_s: float = 0.0
    command: list[str] = field(default_factory=list)


def parse_events(stdout: str) -> dict[str, Any]:
    session_id = ""
    final: dict[str, Any] | None = None
    turn: int | None = None
    usage: dict[str, Any] | None = None
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = event.get("type")
        if kind == "session":
            session_id = event.get("sessionId") or session_id
        elif kind == "status":
            if event.get("phase") == "turn_start":
                turn = event.get("turn")
            if event.get("phase") == "turn_end" and event.get("usage"):
                usage = event.get("usage")
        elif kind == "final":
            final = event
    if not final:
        return {
            "ok": False,
            "text": "",
            "session_id": session_id,
            "turn": turn,
            "usage": usage,
            "error": "no final event",
        }
    reason = final.get("reason") or {}
    ok = reason.get("kind") == "completed"
    return {
        "ok": ok,
        "text": final.get("text") or "",
        "session_id": final.get("sessionId") or session_id,
        "turn": turn,
        "usage": usage,
        "error": "" if ok else json.dumps(reason, ensure_ascii=False),
    }


def redact(text: str) -> str:
    text = (text or "").replace(str(Path.home()), "~")
    dsh_home = os.environ.get("DSH_HOME")
    if dsh_home:
        text = text.replace(dsh_home, "$DSH_HOME")
    return text


def classify_error(
    stderr: str, returncode: int, parsed: dict[str, Any]
) -> str:
    text = (stderr or "").lower()
    if "missing_credential" in text or "no api key" in text:
        return "executor_auth_missing"
    if "eperm" in text or "eacces" in text or "access is denied" in text:
        return "executor_not_ready"
    if not parsed.get("ok"):
        if parsed.get("error") == "no final event":
            return "no_final"
        return "executor_error"
    if returncode != 0:
        return "executor_exit"
    return ""


def _kill_tree(proc: subprocess.Popen[str]) -> None:
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            return
        except Exception:
            pass
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def run_headless(
    prompt: str,
    session_id: str | None = None,
    timeout: int = 180,
    cwd: str | None = None,
) -> HeadlessResult:
    dsh = find_dsh()
    if not dsh:
        return HeadlessResult(
            ok=False,
            error="dsh not found; set DSH_BRIDGE_DSH to the dsh executable",
            error_code="executor_unavailable",
        )
    profile = os.environ.get("DSH_BRIDGE_PROFILE") or "headless"
    patch = os.environ.get("DSH_BRIDGE_PATCH") or None
    command = build_command(dsh, prompt, profile, session_id, patch)
    started = time.time()
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    else:
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=cwd,
            **kwargs,
        )
    except FileNotFoundError as exc:
        return HeadlessResult(
            ok=False,
            error=f"executor not found: {exc}",
            error_code="executor_unavailable",
            duration_s=round(time.time() - started, 2),
            command=command,
        )
    except PermissionError as exc:
        return HeadlessResult(
            ok=False,
            error=f"executor not accessible: {exc}",
            error_code="executor_not_ready",
            duration_s=round(time.time() - started, 2),
            command=command,
        )
    except OSError as exc:
        return HeadlessResult(
            ok=False,
            error=f"{type(exc).__name__}: {exc}",
            error_code="executor_unavailable",
            duration_s=round(time.time() - started, 2),
            command=command,
        )
    timed_out = False
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            stdout, stderr = "", ""
    stdout = stdout or ""
    stderr = stderr or ""
    duration = round(time.time() - started, 2)
    if timed_out:
        return HeadlessResult(
            ok=False,
            error=f"timeout after {timeout}s",
            error_code="timeout",
            stderr=redact(stderr)[-MAX_STDERR:],
            duration_s=duration,
            command=command,
        )
    if len(stdout) > MAX_OUTPUT:
        return HeadlessResult(
            ok=False,
            error=f"headless output too large ({len(stdout)} bytes)",
            error_code="output_too_large",
            stderr=redact(stderr)[-MAX_STDERR:],
            duration_s=duration,
            command=command,
        )
    parsed = parse_events(stdout)
    parsed["stderr"] = redact(stderr)[-MAX_STDERR:]
    parsed["duration_s"] = duration
    parsed["command"] = command
    error_code = classify_error(stderr, proc.returncode, parsed)
    if error_code == "executor_not_ready":
        parsed["error"] = (
            "headless executor not ready: access to the DSH profile was "
            "denied (MCP sandbox?); run the bridge outside DSH"
        )
    elif error_code == "executor_auth_missing":
        parsed["error"] = (
            "headless executor missing credentials; set DSH_BRIDGE_PATCH "
            "or DEEPSEEK_API_KEY"
        )
    elif error_code == "executor_unavailable":
        parsed["error"] = (
            "headless executor unavailable; set DSH_BRIDGE_DSH"
        )
    if proc.returncode != 0 and not parsed.get("error"):
        parsed["ok"] = False
        parsed["error"] = f"dsh exited {proc.returncode}"
    parsed["error_code"] = error_code
    return HeadlessResult(**parsed)
