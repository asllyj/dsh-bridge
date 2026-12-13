# dsh-bridge

A small, local **MCP mailbox** that gives DeepSeek Harness sessions names and
inboxes, so other agents can address them like peers instead of guessing at
terminals or screens.

> Status: **v0.3.0-alpha.3 — tokenized executor + serial queue**. The bridge
> uses a DSH Host plugin (`executor-plugin/`) for `bridge_spawn` /
> `bridge_ask`; the plugin runs the ask through `ctx.agents` inside DSH,
> avoiding the external `dsh` profile-write blocker. Async jobs are serialized
> through one worker; the executor can require a loopback token file; only
> worker peers are ask targets.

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

### Streamable HTTP

```bash
DSH_BRIDGE_TRANSPORT=streamable-http DSH_BRIDGE_PORT=7801 dsh-bridge
```

DSH can connect to it with a server row:

```yaml
- insert:
    - id: mcp-server-dsh-bridge-http
      name: '@deepseek-ai/dsh-mcp-manager/server'
      config:
        serverName: dsh-bridge
        transport: streamable-http
        url: 'http://127.0.0.1:7801/mcp'
        startupTimeoutMs: 30000
        toolLoading: on-demand
```

DSH's MCP client supports `stdio` and `streamable-http`; no shim is needed.
The server binds loopback only by default. A local token/Origin policy is
planned before this is treated as a long-running service.

### DSH-native executor

Install `executor-plugin/` with DSH's Plugin Manager, then point the bridge at
it:

```bash
DSH_BRIDGE_EXECUTOR_URL=http://127.0.0.1:7802
```

The plugin listens on loopback and runs each ask through `ctx.agents`:
`agent.followup()` plus `agent.whenIdle()`, reading the last assistant message
after the request. `bridge_spawn` creates a session; `bridge_ask` continues it.
`POST /cancel` aborts the live agent for a session.
This is the reliable push path on a DSH install where an external sidecar
cannot write `~/.dsh`. If the variable is unset, the bridge falls back to the
headless `dsh` path.

The executor can require a local token. Write a token file (do not commit it),
point the plugin's `tokenFile` at it, and point the bridge at the same file:

```bash
DSH_BRIDGE_EXECUTOR_TOKEN_FILE=D:/path/to/executor.token
```

`/ask` and `/cancel` then require `x-bridge-token` or a Bearer header.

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
          DSH_BRIDGE_EXECUTOR_URL: 'http://127.0.0.1:7802'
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

# async: start returns a job immediately, then poll
bridge_ask_start(from_peer="api-auth", to_peer="worker",
                 body="Review the diff and reply with PASS or FAIL.")
bridge_ask_result(job_id="job_...")
bridge_ask_cancel(job_id="job_...")

# inspect the job; fetch a long result if the reply was truncated
bridge_jobs(limit=5)
bridge_result(result_id="res_...")
```

## Protocol

- `bridge_register(name, charter, doing, kind, session_id, worker=false)`
- `bridge_peers()`
- `bridge_send(from_peer, to_peer, body, replace=false)`
- `bridge_inbox(peer, include_acked=false)`
- `bridge_ack(peer, message_id)`
- `bridge_reply(peer, message_id, body)`
- `bridge_spawn(name, charter, doing, prompt, timeout)`
- `bridge_ask(from_peer, to_peer, body, timeout, replace=false)`
- `bridge_ask_start(from_peer, to_peer, body, timeout, replace=false)`
- `bridge_ask_result(job_id)`
- `bridge_ask_cancel(job_id)`
- `bridge_jobs(limit=20)`
- `bridge_result(result_id)`
- `bridge_status()`

One pending message per sender/peer. `bridge_send` returns `pending_exists`
with the old message; `replace=true` supersedes it. Reading marks messages
`delivered`; `ack` closes them.

## Job and error semantics

`bridge_ask` creates a job before running headless. Job states are `queued`,
`running`, `succeeded`, `failed`, `timed_out` and `unknown`. A restarted
bridge marks non-terminal jobs `unknown`; it never auto-retries an ask whose
external outcome is uncertain.

`bridge_ask_start` returns immediately and runs the job in a background
queue; poll `bridge_ask_result` every 2-5 seconds. The queue runs one job at a
time (limit 20) and returns `queue_full` when saturated. `bridge_ask_cancel`
sets `cancel_requested_at`, asks the executor to abort the live agent, and
closes the original message. Only peers registered with `worker=true` (or
created by `bridge_spawn`) are valid ask targets.

Structured error codes include `executor_unavailable`, `executor_not_ready`,
`executor_auth_missing`, `timeout`, `no_final`, `output_too_large` and
`executor_error`. `executor_not_ready` is usually DSH's MCP sandbox denying
the headless child; run the bridge outside DSH.

`replace=true` is refused while the old job is `queued` or `running`. A job
produces at most one reply; if the model output exceeds the mailbox limit, the
full text is stored and the reply carries a `result_id` for `bridge_result`.

## Security

- Local stdio only; no network listener, no auth, no accounts.
- Messages are plain text in a local SQLite file.
- A message is **not** user authorization. Destructive actions must go back
  to the user.
- Do not send secrets, tokens, passwords or private keys through the mailbox.

## Roadmap

- v0.3.0-alpha.3 (done): executor token, single serial queue, queue limit,
  formal plugin install.
- v0.3.0: full Windows lifecycle/acceptance, crash drill, cleanup.
- v0.3.0: DSH integration, lifecycle, Windows acceptance.

## 中文

dsh-bridge 是一个本地 MCP 信箱：给 DSH 会话一个名字、职责和收件箱，让任何
支持 MCP 的 agent 都能按名字找到它、给它留言。v0.3.0-alpha.3 加了 DSH 原生
执行器插件、异步 job、串行队列和本地 token：`bridge_spawn` /
`bridge_ask_start` 通过 `ctx.agents` 在 DSH 宿主内运行，`bridge_ask_result`
轮询，`bridge_ask_cancel` 取消；只有 `worker=true` 的 peer 能作为 ask 目标。
stdio / Streamable HTTP 传输都保留。它不做屏幕注入，也不替代 huddle。

## License

MIT
