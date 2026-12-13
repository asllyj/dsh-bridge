from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import FastMCP

from .store import BridgeError, BridgeStore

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


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()

