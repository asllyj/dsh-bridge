from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def executor_url() -> str | None:
    value = os.environ.get("DSH_BRIDGE_EXECUTOR_URL", "").strip()
    return value or None


def executor_token() -> str:
    token = os.environ.get("DSH_BRIDGE_EXECUTOR_TOKEN", "").strip()
    if token:
        return token
    path = os.environ.get("DSH_BRIDGE_EXECUTOR_TOKEN_FILE", "").strip()
    if not path:
        return ""
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


@dataclass
class ExecutorResult:
    ok: bool
    text: str = ""
    session_id: str = ""
    error: str = ""
    error_code: str = ""
    stderr: str = ""
    usage: dict[str, Any] | None = None
    duration_s: float = 0.0
    command: list[str] = field(default_factory=list)


def run_executor(
    prompt: str,
    session_id: str | None = None,
    timeout: int = 180,
) -> ExecutorResult:
    base = executor_url()
    if not base:
        return ExecutorResult(
            ok=False,
            error="executor URL is not configured (DSH_BRIDGE_EXECUTOR_URL)",
            error_code="executor_unavailable",
        )
    url = base.rstrip("/") + "/ask"
    payload: dict[str, Any] = {"prompt": prompt}
    if session_id:
        payload["session_id"] = session_id
    headers = {"Content-Type": "application/json"}
    token = executor_token()
    if token:
        headers["x-bridge-token"] = token
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers=headers, method="POST"
    )
    started = time.time()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:2000]
        return ExecutorResult(
            ok=False,
            error=f"executor HTTP {exc.code}: {detail}",
            error_code="executor_error",
            stderr=detail,
            duration_s=round(time.time() - started, 2),
        )
    except TimeoutError:
        return ExecutorResult(
            ok=False,
            error=f"executor timeout after {timeout}s",
            error_code="timeout",
            duration_s=round(time.time() - started, 2),
        )
    except urllib.error.URLError as exc:
        return ExecutorResult(
            ok=False,
            error=f"executor unavailable: {exc.reason}",
            error_code="executor_unavailable",
            duration_s=round(time.time() - started, 2),
        )
    except OSError as exc:
        return ExecutorResult(
            ok=False,
            error=f"executor unavailable: {exc}",
            error_code="executor_unavailable",
            duration_s=round(time.time() - started, 2),
        )
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return ExecutorResult(
            ok=False,
            error="executor returned invalid JSON",
            error_code="executor_error",
            stderr=body[-2000:],
            duration_s=round(time.time() - started, 2),
        )
    ok = parsed.get("ok") is True
    return ExecutorResult(
        ok=ok,
        text=parsed.get("text") or "",
        session_id=parsed.get("session_id") or "",
        error="" if ok else (parsed.get("error") or "executor failed"),
        error_code="" if ok else "executor_error",
        stderr=(parsed.get("error") or "")[:2000],
        duration_s=round(time.time() - started, 2),
    )


def cancel_executor(session_id: str, timeout: int = 10) -> bool:
    base = executor_url()
    if not base:
        return False
    url = base.rstrip("/") + "/cancel"
    headers = {"Content-Type": "application/json"}
    token = executor_token()
    if token:
        headers["x-bridge-token"] = token
    request = urllib.request.Request(
        url,
        data=json.dumps({"session_id": session_id}).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8", "replace"))
        return payload.get("ok") is True
    except (OSError, ValueError):
        return False
