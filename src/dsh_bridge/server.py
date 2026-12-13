from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from .headless import run_headless
from .store import NAME_RE, BridgeError, BridgeStore

mcp = FastMCP("dsh-bridge")
_store: BridgeStore | None = None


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


@mcp.tool()
def bridge_register(
    name: str,
    charter: str = "",
    doing: str = "",
    kind: str = "dsh",
    session_id: str = "",
) -> Any:
    """Register or update a peer.

    name: lowercase 2-32 chars, [a-z][a-z0-9_-]*
    charter: what this peer is responsible for
    doing: one line about current work
    kind: dsh | mcp | other
    session_id: optional DSH session id
    """
    return _call(store().register, name, charter, doing, kind, session_id)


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
    """Show the database path, peer count and message status counts."""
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
    result = run_headless(prompt, timeout=timeout)
    if not result.ok:
        return {
            "ok": False,
            "error": result.error,
            "stderr": result.stderr,
            "duration_s": result.duration_s,
        }
    try:
        peer = store().register(
            name, charter, doing, "dsh", result.session_id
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
    peers = {p["name"]: p for p in store().peers()}
    target = peers.get(to_peer)
    if not target:
        return {"ok": False, "error": f"unknown peer: {to_peer}"}
    if not target.get("session_id"):
        return {
            "ok": False,
            "error": (
                f"peer {to_peer} has no session_id; use bridge_spawn or "
                "bridge_register with session_id"
            ),
        }
    timeout = max(5, min(int(timeout), 600))
    sent = store().send(from_peer, to_peer, body, replace)
    if not sent.get("ok"):
        return sent
    message_id = sent["message"]["id"]
    prompt = (
        f"[dsh-bridge] message {message_id} from {from_peer} via the MCP "
        f"mailbox.\n{body}\n\nReply with your final answer only."
    )
    result = run_headless(
        prompt, session_id=target["session_id"], timeout=timeout
    )
    if not result.ok:
        return {
            "ok": False,
            "error": result.error,
            "stderr": result.stderr,
            "message_id": message_id,
            "queued": True,
            "duration_s": result.duration_s,
        }
    reply_text = result.text.strip() or "(no text in final)"
    reply = store().reply(to_peer, message_id, reply_text)
    return {
        "ok": True,
        "message_id": message_id,
        "reply": reply_text,
        "reply_message": reply.get("message"),
        "session_id": result.session_id,
        "usage": result.usage,
        "duration_s": result.duration_s,
    }


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
