import http from 'node:http'
import { randomUUID } from 'node:crypto'
import fs from 'node:fs'

export const name = 'dsh-bridge-executor'
export const inject = ['agents', 'agentDefaultModel']

const MAX_BODY = 1_000_000

function send(res, status, value) {
  const body = JSON.stringify(value)
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'content-length': Buffer.byteLength(body),
  })
  res.end(body)
}

async function readBody(req) {
  const chunks = []
  let size = 0
  for await (const chunk of req) {
    size += chunk.length
    if (size > MAX_BODY) throw new Error('request body too large')
    chunks.push(chunk)
  }
  const text = Buffer.concat(chunks).toString('utf8')
  return text ? JSON.parse(text) : {}
}

export async function apply(ctx, config) {
  const options = config ?? {}
  const host = options.host ?? '127.0.0.1'
  const port = Number(options.port ?? 7802)
  const cwd = options.cwd ?? process.cwd()
  let token = options.token ?? ''
  if (!token && options.tokenFile) {
    token = fs.readFileSync(options.tokenFile, 'utf8').trim()
  }
  const handles = new Map()

  const server = http.createServer(async (req, res) => {
    try {
      if (req.method === 'GET' && req.url === '/health') {
        send(res, 200, {
          ok: true,
          plugin: 'dsh-bridge-executor',
          pid: process.pid,
          live_agents: ctx.agents.list().length,
        })
        return
      }

      if (token) {
        const header = req.headers['x-bridge-token']
        const auth = req.headers.authorization
        if (header !== token && auth !== `Bearer ${token}`) {
          send(res, 401, { ok: false, error: 'unauthorized' })
          return
        }
      }

      if (req.method === 'POST' && req.url === '/cancel') {
        const body = await readBody(req)
        const sessionId = typeof body.session_id === 'string' ? body.session_id : ''
        if (!sessionId) {
          send(res, 400, { ok: false, error: 'session_id is required' })
          return
        }
        const agent = ctx.agents.get(sessionId)
        if (!agent) {
          send(res, 404, { ok: false, error: 'agent_not_live' })
          return
        }
        agent.cancel({ kind: 'user' }, { keepInbox: true })
        send(res, 200, { ok: true, session_id: sessionId })
        return
      }

      if (req.method !== 'POST' || req.url !== '/ask') {
        send(res, 404, { ok: false, error: 'not found' })
        return
      }

      const body = await readBody(req)
      const prompt = typeof body.prompt === 'string' ? body.prompt.trim() : ''
      if (!prompt) {
        send(res, 400, { ok: false, error: 'prompt is required' })
        return
      }

      let sessionId = typeof body.session_id === 'string' && body.session_id
        ? body.session_id
        : `session-${randomUUID()}`
      const sessionCwd = typeof body.cwd === 'string' && body.cwd
        ? body.cwd
        : cwd

      let agent = ctx.agents.get(sessionId)
      if (!agent) {
        let handle
        try {
          handle = await ctx.agents.resume({ resumeSessionId: sessionId })
        } catch {
          handle = await ctx.agents.create({
            sessionId,
            meta: { cwd: sessionCwd },
            agentOptions: ctx.agentDefaultModel.currentSelection(),
          })
        }
        handles.set(sessionId, handle)
        agent = handle.agent
      }

      const startSeq = agent.session.seq
      agent.followup({
        id: randomUUID(),
        role: 'user',
        content: [{ type: 'text', text: prompt }],
        source: { kind: 'user' },
      })
      await agent.whenIdle()

      const events = agent.session.snapshotEvents(startSeq)
      let text = ''
      for (let i = events.length - 1; i >= 0; i -= 1) {
        const event = events[i]
        if (event.type !== 'assistant/message') continue
        const blocks = event.data?.message?.content ?? []
        const parts = blocks
          .filter((block) => block?.type === 'text' && typeof block.text === 'string')
          .map((block) => block.text)
        if (parts.length > 0) {
          text = parts.join('\n')
          break
        }
      }

      send(res, 200, {
        ok: true,
        session_id: sessionId,
        text,
        agent_id: agent.id,
      })
    } catch (error) {
      console.error('[dsh-bridge-executor] ask failed', error)
      send(res, 500, {
        ok: false,
        error: error instanceof Error ? error.message : String(error),
      })
    }
  })

  await new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(port, host, resolve)
  })
  console.log(`[dsh-bridge-executor] listening on http://${host}:${port}`)

  ctx.effect(() => () => {
    server.close()
    for (const handle of handles.values()) {
      handle.dispose().catch(() => {})
    }
  })
}
