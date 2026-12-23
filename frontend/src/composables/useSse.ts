/* POST fetch-stream SSE 解析器
 * 协议：07-接口契约 §4 —— event/data 行、run_id+sequence、Last-Event-ID 断线恢复
 * 三场景（05 §5）：缓冲过期(BUFFER_EXPIRED) / 已完成(ALREADY_COMPLETED) / 仍运行(STILL_RUNNING)
 * - 重连自动携带 Last-Event-ID（续传 > N，独占下界）
 * - sequence 单调：同一 run_id 内 id <= 上次的直接丢弃
 * - 指数退避：1s/2s/4s/8s 封顶 + 抖动
 * - VITE_USE_MOCK=true：mock 流可用；VITE_SSE_MOCK_DROP=n 可模拟第 n 个事件后断线
 */
import { getToken, makeRequestId } from '@/api/client'
import type { SseEvent, SseEventType } from '@/api/types'
import { buildMockSseEvents, MOCK_RUN_ID } from '@/api/mock'

const USE_MOCK = (import.meta.env.VITE_USE_MOCK ?? 'false').toLowerCase() === 'true'
/** mock 断线演示：第 N 个事件后人为中断（0/未设 = 不断线） */
const MOCK_DROP_AT = Number.parseInt(import.meta.env.VITE_SSE_MOCK_DROP ?? '0', 10) || 0

const TERMINAL_EVENTS: ReadonlySet<string> = new Set([
  'run.completed', 'run.failed', 'run.canceled', 'run.interrupted',
])

export interface SseOptions {
  url: string
  runId?: string
  body?: unknown
  signal?: AbortSignal
  /** 重连场景判定回调：服务端断开且非正常结束时给出 hint，由调用方决定是否 resume */
  onResumeNeeded?: (hint: ResumeHint) => void
  /** Last-Event-ID：从该 sequence 之后（> N，独占下界）恢复 */
  lastEventId?: number
  /** 最大重连次数 */
  maxRetries?: number
  /** 连接状态回调：connecting/open/retrying/closed，用于界面提示 */
  onStatus?: (state: SseConnectionState) => void
}

export type ResumeHint =
  | 'BUFFER_EXPIRED' // AGENT-1420，run.interrupted，停止重连
  | 'ALREADY_COMPLETED' // 直接重播缓冲后关闭
  | 'STILL_RUNNING' // 携带 Last-Event-ID 重连续播

export type SseConnectionState = 'connecting' | 'open' | 'retrying' | 'closed'

export interface SseHandle {
  close: () => void
  done: Promise<void>
  /** 已收到的最大 sequence（用于手动“继续接收”时作 Last-Event-ID） */
  cursor: () => number | undefined
}

/** 按行增量解析 SSE 文本 → 事件（id 行即 sequence，单调递增） */
export function parseSseChunk(buffer: string): { events: SseEvent[]; rest: string } {
  const events: SseEvent[] = []
  const blocks = buffer.replace(/\r\n/g, '\n').split('\n\n')
  const rest = blocks.pop() ?? ''
  for (const block of blocks) {
    let id: number | null = null
    let event = ''
    let dataLines: string[] = []
    for (const line of block.split('\n')) {
      if (line.startsWith(':')) continue // 注释/心跳（15s 一次，不占 sequence）
      const idx = line.indexOf(':')
      const field = idx === -1 ? line : line.slice(0, idx)
      let value = idx === -1 ? '' : line.slice(idx + 1)
      if (value.startsWith(' ')) value = value.slice(1)
      if (field === 'id') id = Number.parseInt(value, 10)
      else if (field === 'event') event = value
      else if (field === 'data') dataLines.push(value)
    }
    if (id === null || Number.isNaN(id) || !event || dataLines.length === 0) continue
    let data: Record<string, unknown> = {}
    try {
      data = JSON.parse(dataLines.join('\n')) as Record<string, unknown>
    } catch {
      continue
    }
    events.push({
      id,
      event: event as SseEventType,
      data,
      runId: (data.run_id as string) ?? MOCK_RUN_ID,
      ts: data.ts as string | undefined,
    })
  }
  return { events, rest }
}

/** 从事件流推断断线场景（05 §5 三场景） */
export function inferResumeHint(events: SseEvent[]): ResumeHint {
  for (const ev of events) {
    if (ev.event === 'run.interrupted' && ev.data.error_code === 'AGENT-1420') {
      return 'BUFFER_EXPIRED'
    }
    if (ev.event === 'run.failed') {
      const code = (ev.data.code as string) ?? ''
      if (code === 'CONV-1022') return 'BUFFER_EXPIRED'
      return 'ALREADY_COMPLETED'
    }
    if (TERMINAL_EVENTS.has(ev.event)) return 'ALREADY_COMPLETED'
  }
  // 服务端断流但未见终态事件 → 仍运行，应带 Last-Event-ID 续传
  return 'STILL_RUNNING'
}

/**
 * 订阅 SSE 流（mock 或真实）。
 * - 按 run_id 分组回调 onEvent，sequence 单调去重
 * - 断线后指数退避重连，自动携带 Last-Event-ID（= 已收到的最大 sequence）
 */
export function subscribeSse(
  options: SseOptions,
  onEvent: (ev: SseEvent) => void,
  onError?: (err: unknown) => void,
): SseHandle {
  const { url, body, signal, onResumeNeeded, lastEventId, maxRetries = 3, onStatus } = options
  const controller = new AbortController()
  if (signal) {
    if (signal.aborted) controller.abort()
    else signal.addEventListener('abort', () => controller.abort(), { once: true })
  }
  const lastByRun = new Map<string, number>()
  let retried = 0
  let closed = false

  const cursorOf = (): number | undefined => {
    // dispatch 保证单调，任一 run 的最新值即全局最新 sequence
    return [...lastByRun.values()].at(-1) ?? undefined
  }

  const dispatch = (ev: SseEvent) => {
    if (closed || controller.signal.aborted || (options.runId && ev.runId !== options.runId)) return false
    const seen = lastByRun.get(ev.runId) ?? lastEventId
    if (seen !== undefined && ev.id <= seen) return false
    lastByRun.set(ev.runId, ev.id)
    onEvent(ev)
    return true
  }

  const done = (async () => {
    onStatus?.('connecting')
    if (USE_MOCK) {
      // mock：按 sequence 间隔推演；VITE_SSE_MOCK_DROP 模拟断线后带 Last-Event-ID 重入
      const all = buildMockSseEvents()
      let resumeFrom = lastEventId
      onStatus?.('open')
      for (;;) {
        let dropped = false
        let emitted = 0
        for (const ev of all) {
          if (closed || controller.signal.aborted) return
          if (resumeFrom !== undefined && ev.id <= resumeFrom) continue
          if (MOCK_DROP_AT > 0 && emitted >= MOCK_DROP_AT) {
            dropped = true
            break
          }
          await sleep(120)
          dispatch(ev)
          emitted++
          if (TERMINAL_EVENTS.has(ev.event)) {
            onStatus?.('closed')
            return
          }
        }
        if (!dropped || closed || controller.signal.aborted) {
          onStatus?.('closed')
          return
        }
        // 模拟断线：退避后携带 Last-Event-ID 续传
        if (++retried > maxRetries) {
          onStatus?.('closed')
          return
        }
        onStatus?.('retrying')
        await sleep(backoff(retried))
        resumeFrom = cursorOf()
        onStatus?.('open')
      }
    }

    let cursor = lastEventId
    while (!closed && !controller.signal.aborted) {
      try {
        const token = getToken()
        const res = await fetch(url, {
          method: body === undefined ? 'GET' : 'POST',
          headers: {
            'Content-Type': 'application/json; charset=utf-8',
            'X-Request-ID': makeRequestId(),
            Accept: 'text/event-stream',
            ...(token ? { Authorization: `Bearer ${token}` } : {}),
            ...(cursor !== undefined ? { 'Last-Event-ID': String(cursor) } : {}),
          },
          body: body !== undefined ? JSON.stringify(body) : undefined,
          signal: controller.signal,
        })
        if (!res.ok || !res.body) throw new Error(`SSE HTTP ${res.status}`)
        onStatus?.('open')

        const reader = res.body.getReader()
        const decoder = new TextDecoder()
        let buffer = ''
        let terminated = false
        for (;;) {
          const { done: streamDone, value } = await reader.read()
          if (streamDone) break
          buffer += decoder.decode(value, { stream: true })
          const parsed = parseSseChunk(buffer)
          buffer = parsed.rest
          for (const ev of parsed.events) {
            if (!dispatch(ev)) continue
            if (TERMINAL_EVENTS.has(ev.event)) {
              if (inferResumeHint([ev]) === 'BUFFER_EXPIRED') onResumeNeeded?.('BUFFER_EXPIRED')
              terminated = true
              void reader.cancel().catch(() => {})
              break
            }
          }
          if (terminated) break
        }

        if (closed || controller.signal.aborted) {
          onStatus?.('closed')
          return
        }
        if (terminated) {
          onStatus?.('closed')
          return // 正常终态：不再重连
        }
        // 服务端断流且未收到终态 → STILL_RUNNING，携带 Last-Event-ID 续传
        onResumeNeeded?.('STILL_RUNNING')
        if (++retried > maxRetries) {
          onStatus?.('closed')
          return
        }
        cursor = cursorOf() ?? cursor
        onStatus?.('retrying')
        await sleep(backoff(retried))
      } catch (err) {
        if (controller.signal.aborted || closed) {
          onStatus?.('closed')
          return
        }
        onError?.(err)
        if (++retried > maxRetries) {
          onStatus?.('closed')
          return
        }
        cursor = cursorOf() ?? cursor
        onStatus?.('retrying')
        await sleep(backoff(retried))
      }
    }
  })()

  return {
    close: () => {
      closed = true
      controller.abort()
    },
    done,
    cursor: cursorOf,
  }
}

function backoff(retry: number): number {
  // 指数退避 1s→2s→4s→8s 封顶，加 ±20% 抖动防雪崩
  const base = Math.min(1000 * 2 ** (retry - 1), 8000)
  return Math.round(base * (0.8 + Math.random() * 0.4))
}

function sleep(ms: number): Promise<void> {
  return new Promise((r) => setTimeout(r, ms))
}
