# dsh-bridge

A small, local **MCP mailbox** that gives DeepSeek Harness sessions names and
inboxes, so other agents can address them like peers instead of guessing at
terminals or screens.

> Status: **M2 — mailbox + headless push**. `bridge_ask` delivers into a DSH
> session with `dsh --profile headless --session-id` and returns the final
> answer. The push needs a working headless DSH; if DSH's MCP sandbox blocks
> the child from writing `~/.dsh`, run the bridge outside DSH or use the
> mailbox.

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

Headless push uses these environment variables:

- `DSH_BRIDGE_DSH` — path to `dsh` / `dsh.cmd` (default: resolve from `PATH`);
- `DSH_BRIDGE_PROFILE` — DSH profile for headless runs (default: `headless`);
- `DSH_BRIDGE_PATCH` — patch overlay for headless. Use
  `config/headless-account.yml` to enable the stored DeepSeek account.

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
          DSH_BRIDGE_DSH: 'C:/path/to/dsh.cmd'
          DSH_BRIDGE_PATCH: 'C:/path/to/dsh-bridge/config/headless-account.yml'
        startupTimeoutMs: 30000
        toolLoading: on-demand
```

DSH runs MCP servers in a sandbox that may make `~/.dsh` read-only. Point
`DSH_BRIDGE_DB` at a writable workspace path; the bridge creates the file.
The same sandbox may prevent the headless child from writing sessions, so
`bridge_ask` can work only when the bridge runs outside DSH's MCP sandbox;
inside DSH, use the mailbox (`send` / `inbox` / `reply`).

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

### Push into a DSH session

```text
# create a headless worker and remember its session id
bridge_spawn(name="worker", charter="Review worker", prompt="Reply with READY.")

# push a message into that session and get the final answer
bridge_ask(from_peer="api-auth", to_peer="worker",
           body="Review the diff and reply with PASS or FAIL.")
```

## Protocol

- `bridge_register(name, charter, doing, kind, session_id)`
- `bridge_peers()`
- `bridge_send(from_peer, to_peer, body, replace=false)`
- `bridge_inbox(peer, include_acked=false)`
- `bridge_ack(peer, message_id)`
- `bridge_reply(peer, message_id, body)`
- `bridge_spawn(name, charter, doing, prompt, timeout)`
- `bridge_ask(from_peer, to_peer, body, timeout, replace=false)`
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

- M2 (done): headless push — `bridge_ask` delivers into a DSH session via
  `dsh --profile headless --session-id` and returns the final answer.
- M3: queue/retry and a delivery worker for busy sessions.
- M3: optional DSH plugin packaging and a small web inspector.

## 中文

dsh-bridge 是一个本地 MCP 信箱：给 DSH 会话一个名字、职责和收件箱，让任何
支持 MCP 的 agent 都能按名字找到它、给它留言。M2 还支持用 headless 把消息
推进 DSH 会话并取回最终回答；如果 DSH 的 MCP 沙箱挡住宿主写入，走信箱模式。
它不做屏幕注入，也不替代 huddle。

## License

MIT
