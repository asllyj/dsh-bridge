# dsh-bridge

A small, local **MCP mailbox** that gives DeepSeek Harness sessions names and
inboxes, so other agents can address them like peers instead of guessing at
terminals or screens.

> Status: **M1 — pull-based mailbox**. It stores and delivers messages over
> MCP. Push delivery into an idle DSH session (headless `ask`) is planned for
> M2.

## Why

DSH already runs multiple sessions and subagents, but a session has no stable
name that another agent can call. Multi-agent work needs three things:

1. **Identity** — a name, a charter, and a one-line `doing`;
2. **A mailbox** — messages survive while the target is busy or offline;
3. **Message discipline** — one pending message per sender/peer, explicit
   ack/reply, and provenance on every message.

dsh-bridge provides those three over MCP. Any MCP client can join: DSH, Claude
Code, Codex, Cursor, or a small script.

## What it is not

- It is not a terminal injector and does not read screens.
- It is not an orchestrator; it does not start agents or run commands.
- It is not a replacement for huddle. huddle coordinates terminal CLIs by
  injecting text; dsh-bridge gives MCP peers a mailbox. They can coexist.

## Architecture

```mermaid
flowchart LR
    A[DSH session] <-->|MCP stdio| B[dsh-bridge process]
    C[Any MCP client] <-->|MCP stdio| D[dsh-bridge process]
    B <--> E[(SQLite mailbox)]
    D <--> E
```

Each MCP client spawns its own bridge process. All processes share the same
SQLite file, so a message written by one client is visible to another.

## Install

```bash
python -m venv .venv
.venv/Scripts/pip install -e .        # Windows
# or: .venv/bin/pip install -e .     # macOS / Linux
.venv/Scripts/dsh-bridge              # stdio MCP server
```

The database defaults to `~/.dsh/bridge/bridge.db`. Override it with
`DSH_BRIDGE_DB`.

## DSH integration

Add a server row to the DSH profile patch:

```yaml
- insert:
    - id: mcp-server-dsh-bridge
      name: '@deepseek-ai/dsh-mcp-manager/server'
      config:
        serverName: dsh-bridge
        transport: stdio
        command: 'C:/path/to/dsh-bridge/.venv/Scripts/dsh-bridge.exe'
        env:
          DSH_BRIDGE_DB: 'C:/path/to/dsh-bridge/data/bridge.db'
        startupTimeoutMs: 30000
        toolLoading: on-demand
```

DSH runs MCP servers in a sandbox that may make `~/.dsh` read-only. Point
`DSH_BRIDGE_DB` at a writable workspace path; the bridge creates the file.

Copy `skill/SKILL.md` to `~/.agents/skills/dsh-bridge/SKILL.md` so DSH agents
know when and how to use the mailbox.

## Example

```text
bridge_register(name="api-auth", charter="Owns login", doing="fixing a 401")
bridge_register(name="infra-db", charter="Owns Postgres", doing="migrations")

bridge_send(from_peer="api-auth", to_peer="infra-db",
            body="Please truncate dev.users and restart Postgres.")

# infra-db later:
bridge_inbox(peer="infra-db")
bridge_reply(peer="infra-db", message_id="<id>", body="Done.")

# api-auth:
bridge_inbox(peer="api-auth")
bridge_ack(peer="api-auth", message_id="<id>")
```

## Protocol

- `bridge_register(name, charter, doing, kind, session_id)`
- `bridge_peers()`
- `bridge_send(from_peer, to_peer, body, replace=false)`
- `bridge_inbox(peer, include_acked=false)`
- `bridge_ack(peer, message_id)`
- `bridge_reply(peer, message_id, body)`
- `bridge_status()`

One pending message per sender/peer. `bridge_send` returns `pending_exists`
with the old message; `replace=true` supersedes it. Reading marks messages
`delivered`; `ack` closes them.

## Security

- Local stdio only; no network listener, no auth, no accounts.
- Messages are plain text in a local SQLite file.
- A message is **not** user authorization. Destructive actions must go back
  to the user.
- Do not send secrets, tokens, passwords or private keys through the mailbox.

## Roadmap

- M2: headless push — `bridge_ask` delivers into an idle DSH session via
  `dsh --profile headless --session-id` and returns the final answer.
- M2: queue/retry and a delivery worker.
- M3: optional DSH plugin packaging and a small web inspector.

## 中文

dsh-bridge 是一个本地 MCP 信箱：给 DSH 会话一个名字、职责和收件箱，让任何
支持 MCP 的 agent 都能按名字找到它、给它留言。M1 是拉取式信箱；M2 再加
headless 推送。它不做屏幕注入，也不替代 huddle。

## License

MIT
