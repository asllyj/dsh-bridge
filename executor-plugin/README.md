# dsh-bridge-executor

A small DSH Host bundle used by `dsh-bridge` Phase B. It exposes a
loopback-only HTTP endpoint and runs each ask through `ctx.agents`:

- `POST /ask` with `{ prompt, session_id?, cwd? }`
- `GET /health`

The plugin creates or resumes an agent, queues the prompt with
`agent.followup()`, waits for `agent.whenIdle()`, and returns the last
assistant message after the request started. It binds `127.0.0.1` and uses
the configured `token` when set.

This is a development prototype; install it with DSH's Plugin Manager as a
local bundle.
