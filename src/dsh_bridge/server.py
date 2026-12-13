from __future__ import annotations

import os
import queue
import threading
from typing import Any

from mcp.server.fastmcp import FastMCP

from .executor import cancel_executor, executor_url, run_executor
from .headless import run_headless
from .store import MAX_BODY, NAME_RE, BridgeError, BridgeStore

HOST = os.environ.get("DSH_BRIDGE_HOST", "127.0.0.1")
PORT = int(os.environ.get("DSH_BRIDGE_PORT", "7801"))

mcp = FastMCP("dsh-bridge", host=HOST, port=PORT)
_store: BridgeStore | None = None
_job_queue: queue.Queue = queue.Queue(maxsize=20)
_job_worker_lock = threading.Lock()
_job_worker_started = False


def store() -> BridgeStore:
    global _store
    if _store is None:
        _store = BridgeStore()
    return _store


def _call(fn, *args, **kwargs) -> Any:
    try:
        return fn(*args, **kwargs)
    except BridgeError as exc:
        return {"ok": False, "error": str(exc)}


def _target_peer(to_peer: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    peers = {p["name"]: p for p in store().peers()}
    target = peers.get(to_peer)
    if not target:
        return None, {"ok": False, "error": f"unknown peer: {to_peer}"}
    if not target.get("session_id"):
        return None, {
            "ok": False,
            "error": (
                f"peer {to_peer} has no session_id; use bridge_spawn or "
                "bridge_register with session_id"
            ),
        }
    if not target.get("worker"):
        return None, {
            "ok": False,
            "error": f"peer {to_peer} is not an authorized worker",
            "hint": "register with worker=true or use bridge_spawn",
        }
    return target, None


def _prepare_reply(result) -> tuple[str, str, str | None]:
    text = result.text.strip() or "(no text in final)"
    result_id = None
    reply_body = text
    if len(text) > MAX_BODY:
        result_id = store().save_result(text)
        marker = f"\n\n[truncated; result_id={result_id}]"
        reply_body = text[: MAX_BODY - len(marker)] + marker
    return text, reply_body, result_id


def _run_ask_job(
    job_id: str,
    session_id: str,
    prompt: str,
    timeout: int,
) -> None:
    started = store().start_job(job_id)
    if not started.get("ok"):
        return
    if executor_url():
        result = run_executor(
            prompt, session_id=session_id, timeout=timeout
        )
    else:
        result = run_headless(
            prompt, session_id=session_id, timeout=timeout
        )
    if not result.ok:
        if result.error_code == "timeout" and executor_url():
            cancel_executor(session_id)
        status = (
            "timed_out" if result.error_code == "timeout" else "failed"
        )
        store().fail_job(
            job_id,
            status,
            result.error_code or "executor_error",
            result.error,
        )
        return
    job = store().get_job(job_id)
    if job.get("cancel_requested_at"):
        store().cancel_job(job_id)
        return
    _text, reply_body, result_id = _prepare_reply(result)
    store().finish_job(job_id, reply_body, result_id)


def _ensure_job_worker() -> None:
    global _job_worker_started
    with _job_worker_lock:
        if _job_worker_started:
            return
        _job_worker_started = True
        threading.Thread(
            target=_job_worker,
            name="dsh-bridge-job-worker",
            daemon=True,
        ).start()


def _job_worker() -> None:
    while True:
        job_id, session_id, prompt, timeout = _job_queue.get()
        try:
            _run_ask_job(job_id, session_id, prompt, timeout)
        finally:
            _job_queue.task_done()


@mcp.tool()
def bridge_register(
    name: str,
    charter: str = "",
    doing: str = "",
    kind: str = "dsh",
    session_id: str = "",
    worker: bool = False,
) -> Any:
    """Register or update a peer.

    name: lowercase 2-32 chars, [a-z][a-z0-9_-]*
    charter: what this peer is responsible for
    doing: one line about current work
    kind: dsh | mcp | other
    session_id: optional DSH session id
    worker: authorize this peer as an ask target
    """
    return _call(
        store().register, name, charter, doing, kind, session_id, worker
    )


@mcp.tool()
def bridge_peers() -> Any:
    """List registered peers with their charter, doing and last_seen."""
    return {"ok": True, "peers": store().peers()}


@mcp.tool()
def bridge_send(
    from_peer: str,
    to_peer: str,
    body: str,
    replace: bool = False,
) -> Any:
    """Send a message to a peer.

    One pending message per sender/peer is allowed. If one exists, this
    returns pending_exists unless replace=true.
    """
    return _call(store().send, from_peer, to_peer, body, replace)


@mcp.tool()
def bridge_inbox(peer: str, include_acked: bool = False) -> Any:
    """Read messages for a peer. Reading marks pending messages delivered."""
    return {"ok": True, "messages": _call(store().inbox, peer, include_acked)}


@mcp.tool()
def bridge_ack(peer: str, message_id: str) -> Any:
    """Acknowledge a message as the recipient."""
    return _call(store().ack, peer, message_id)


@mcp.tool()
def bridge_reply(peer: str, message_id: str, body: str) -> Any:
    """Reply to a message as the recipient; the original is acked."""
    return _call(store().reply, peer, message_id, body)


@mcp.tool()
def bridge_status() -> Any:
    """Show database path, peer/message/job counts and recovered jobs."""
    return _call(store().status)


@mcp.tool()
def bridge_spawn(
    name: str,
    charter: str = "",
    doing: str = "spawned worker",
    prompt: str = "Reply with READY.",
    timeout: int = 180,
) -> Any:
    """Spawn a new headless DSH session and register it as a peer.

    The bridge runs `dsh --profile headless` with the configured patch and
    records the returned session id, so later bridge_ask calls can continue
    that session. Requires a working headless DSH (see DSH_BRIDGE_DSH and
    DSH_BRIDGE_PATCH).
    """
    if not NAME_RE.match(name):
        return {
            "ok": False,
            "error": "name must match ^[a-z][a-z0-9_-]{1,31}$",
        }
    timeout = max(5, min(int(timeout), 600))
    if executor_url():
        result = run_executor(prompt, timeout=timeout)
    else:
        result = run_headless(prompt, timeout=timeout)
    if not result.ok:
        return {
            "ok": False,
            "error": result.error,
            "error_code": result.error_code,
            "stderr": result.stderr,
            "duration_s": result.duration_s,
        }
    try:
        peer = store().register(
            name, charter, doing, "dsh", result.session_id, worker=True
        )
    except BridgeError as exc:
        return {"ok": False, "error": str(exc)}
    return {
        "ok": True,
        "peer": peer,
        "reply": result.text,
        "session_id": result.session_id,
        "usage": result.usage,
        "duration_s": result.duration_s,
    }


@mcp.tool()
def bridge_ask(
    from_peer: str,
    to_peer: str,
    body: str,
    timeout: int = 180,
    replace: bool = False,
) -> Any:
    """Send a message and push it into the target DSH session.

    The target must be a peer registered with a DSH session_id (use
    bridge_spawn or bridge_register with session_id). The bridge runs
    `dsh --profile headless --session-id`, waits for the final answer, stores
    it as a reply, and returns it. If the target is busy or headless fails,
    the message stays pending and the error is returned.
    """
    target, target_error = _target_peer(to_peer)
    if target_error:
        return target_error
    active = store().active_jobs()
    if active >= 20:
        return {
            "ok": False,
            "error": "queue_full",
            "active": active,
            "limit": 20,
        }
    timeout = max(5, min(int(timeout), 600))
    sent = store().send(
        from_peer,
        to_peer,
        body,
        replace,
        job_owner=from_peer,
        job_worker=to_peer,
    )
    if not sent.get("ok"):
        return sent
    message_id = sent["message"]["id"]
    job_id = sent["job"]["id"]
    started = store().start_job(job_id)
    if not started.get("ok"):
        return started
    prompt = (
        f"[dsh-bridge] message {message_id} from {from_peer} via the MCP "
        f"mailbox.\n{body}\n\nReply with your final answer only."
    )
    if executor_url():
        result = run_executor(
            prompt, session_id=target["session_id"], timeout=timeout
        )
    else:
        result = run_headless(
            prompt, session_id=target["session_id"], timeout=timeout
        )
    if not result.ok:
        status = (
            "timed_out" if result.error_code == "timeout" else "failed"
        )
        failed = store().fail_job(
            job_id,
            status,
            result.error_code or "executor_error",
            result.error,
        )
        return {
            "ok": False,
            "error": result.error,
            "error_code": result.error_code or "executor_error",
            "stderr": result.stderr,
            "message_id": message_id,
            "job_id": job_id,
            "job": failed.get("job"),
            "queued": False,
            "duration_s": result.duration_s,
        }
    reply_text, reply_body, result_id = _prepare_reply(result)
    reply = store().finish_job(job_id, reply_body, result_id)
    if not reply.get("ok"):
        return reply
    return {
        "ok": True,
        "message_id": message_id,
        "job_id": job_id,
        "job": reply.get("job"),
        "reply": reply_text,
        "reply_message": reply.get("message"),
        "result_id": result_id,
        "session_id": result.session_id,
        "usage": result.usage,
        "duration_s": result.duration_s,
    }


@mcp.tool()
def bridge_ask_start(
    from_peer: str,
    to_peer: str,
    body: str,
    timeout: int = 180,
    replace: bool = False,
) -> Any:
    """Start an ask as a background job and return a job_id immediately.

    Poll bridge_ask_result(job_id) for status and the final reply. This avoids
    the MCP tool-call timeout for long agent turns.
    """
    target, target_error = _target_peer(to_peer)
    if target_error:
        return target_error
    timeout = max(5, min(int(timeout), 600))
    sent = store().send(
        from_peer,
        to_peer,
        body,
        replace,
        job_owner=from_peer,
        job_worker=to_peer,
    )
    if not sent.get("ok"):
        return sent
    message_id = sent["message"]["id"]
    job_id = sent["job"]["id"]
    prompt = (
        f"[dsh-bridge] message {message_id} from {from_peer} via the MCP "
        f"mailbox.\n{body}\n\nReply with your final answer only."
    )
    try:
        _job_queue.put_nowait(
            (job_id, target["session_id"], prompt, timeout)
        )
    except queue.Full:
        store().fail_job(
            job_id, "failed", "queue_full", "job queue is full"
        )
        return {
            "ok": False,
            "error": "queue_full",
            "message_id": message_id,
            "job_id": job_id,
            "limit": 20,
        }
    _ensure_job_worker()
    return {
        "ok": True,
        "message_id": message_id,
        "job_id": job_id,
        "job": sent.get("job"),
        "status": "queued",
    }


@mcp.tool()
def bridge_ask_result(job_id: str) -> Any:
    """Read an async ask job and its reply, if it has succeeded."""
    return _call(_ask_result, job_id)


def _ask_result(job_id: str) -> dict[str, Any]:
    job = store().get_job(job_id)
    result: dict[str, Any] = {"ok": True, "job": job}
    if job["status"] == "succeeded" and job.get("reply_message_id"):
        message = store().get_message(job["reply_message_id"])
        result["reply"] = message["body"]
        result["reply_message"] = message
    if job.get("result_id"):
        result["result_id"] = job["result_id"]
    return result


@mcp.tool()
def bridge_ask_cancel(job_id: str) -> Any:
    """Request cancellation of a queued or running ask job."""
    job = store().get_job(job_id)
    if job["status"] in (
        "succeeded",
        "failed",
        "timed_out",
        "cancelled",
        "unknown",
    ):
        return {"ok": True, "job": job, "already_terminal": True}
    peers = {p["name"]: p for p in store().peers()}
    worker = peers.get(job["worker"])
    session_id = worker.get("session_id") if worker else ""
    store().request_cancel(job_id)
    executor_cancelled = False
    if executor_url() and session_id:
        executor_cancelled = cancel_executor(session_id)
    return {
        "ok": True,
        "job": store().get_job(job_id),
        "executor_cancelled": executor_cancelled,
    }


@mcp.tool()
def bridge_jobs(limit: int = 20) -> Any:
    """List recent headless jobs and their terminal/unknown status."""
    return {"ok": True, "jobs": _call(store().jobs, limit)}


@mcp.tool()
def bridge_result(result_id: str) -> Any:
    """Fetch the full text behind a truncated bridge_ask result."""
    return _call(store().get_result, result_id)


def main() -> None:
    transport = os.environ.get(
        "DSH_BRIDGE_TRANSPORT", "stdio"
    ).strip().lower()
    if transport in ("http", "streamable_http"):
        transport = "streamable-http"
    if transport == "streamable-http":
        mcp.run(transport="streamable-http")
    elif transport == "sse":
        mcp.run(transport="sse")
    elif transport == "stdio":
        mcp.run()
    else:
        raise SystemExit(f"unknown DSH_BRIDGE_TRANSPORT: {transport}")


if __name__ == "__main__":
    main()
