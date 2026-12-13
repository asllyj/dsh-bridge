from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any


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
        )
    profile = os.environ.get("DSH_BRIDGE_PROFILE") or "headless"
    patch = os.environ.get("DSH_BRIDGE_PATCH") or None
    command = build_command(dsh, prompt, profile, session_id, patch)
    started = time.time()
    try:
        proc = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=cwd,
        )
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr if isinstance(exc.stderr, str) else ""
        return HeadlessResult(
            ok=False,
            error=f"timeout after {timeout}s",
            stderr=stderr[-2000:],
            duration_s=round(time.time() - started, 2),
            command=command,
        )
    except OSError as exc:
        return HeadlessResult(
            ok=False,
            error=f"{type(exc).__name__}: {exc}",
            duration_s=round(time.time() - started, 2),
            command=command,
        )
    parsed = parse_events(proc.stdout)
    parsed["stderr"] = (proc.stderr or "")[-2000:]
    parsed["duration_s"] = round(time.time() - started, 2)
    parsed["command"] = command
    if proc.returncode != 0 and not parsed.get("error"):
        parsed["ok"] = False
        parsed["error"] = f"dsh exited {proc.returncode}"
    return HeadlessResult(**parsed)
