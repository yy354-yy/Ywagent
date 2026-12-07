import { defineStore } from 'pinia'
import { ref } from 'vue'
import type {
  CandidateSet,
  ChatMessage,
  Citation,
  FactCard,
  MessagePart,
  RunNode,
  SseEvent,
  ToolRun,
} from '@/api/types'

/** 常见运行失败码 → 值班可读文案（未知码保留原码） */
const RUN_ERROR_TEXT: Record<string, string> = {
  'AGENT-1420': '事件缓冲已过期，请重新发送问题',
  'AGENT-1002': '当前会话已有运行中的任务，请稍后再试',
  'AUTH-1403': '无权访问该会话或资源',
  'COMMON-0500': '服务内部错误，请稍后重试',
}

export const useSessionStore = defineStore('session', () => {
  const sessionId = ref<string | null>(null)
  const runId = ref<string | null>(null)
  const runStatus = ref<'idle' | 'running' | 'completed' | 'failed' | 'canceled'>('idle')
  const connectionState = ref<'idle' | 'connecting' | 'open' | 'retrying' | 'offline' | 'done'>('idle')
  const lastSequence = ref(0)
  const messages = ref<ChatMessage[]>([])
  const candidateSet = ref<CandidateSet | null>(null)
  const chosenCandidateIndex = ref<number | null>(null)
  const runNotice = ref('')
  const runNoticeTone = ref<'info' | 'warn' | 'error'>('info')
  const runNodes = ref<RunNode[]>([])
  const factCard = ref<FactCard | null>(null)
  const cancelRequested = ref(false)
  let runMessageStart = 0

  function ensureAiPart(): { msg: ChatMessage; part: Extract<MessagePart, { kind: 'ai' }> } {
    const last = messages.value.at(-1)
    if (last && last.parts.at(-1)?.kind === 'ai' && (last.parts.at(-1) as { streaming?: boolean }).streaming) {
      const part = last.parts.at(-1) as Extract<MessagePart, { kind: 'ai' }>
      return { msg: last, part }
    }
    const msg: ChatMessage = {
      id: `ai-${messages.value.length + 1}`,
      parts: [{ kind: 'ai', text: '', streaming: true, citations: [] }],
    }
    messages.value.push(msg)
    return { msg, part: msg.parts[0] as Extract<MessagePart, { kind: 'ai' }> }
  }

  function pushPart(part: MessagePart) {
    messages.value.push({ id: `msg-${messages.value.length + 1}`, parts: [part] })
  }

  function sendUser(text: string) {
    pushPart({ kind: 'user', who: '值班工程师 · 王工', text })
    runStatus.value = 'running'
  }

  /** 开新一轮运行：记录本轮生成内容的起点，重置连接/节点/事实卡状态 */
  function beginRun(id: string) {
    runId.value = id
    runStatus.value = 'running'
    runMessageStart = messages.value.length
    connectionState.value = 'connecting'
    lastSequence.value = 0
    runNotice.value = ''
    runNoticeTone.value = 'info'
    runNodes.value = []
    factCard.value = null
    candidateSet.value = null
    chosenCandidateIndex.value = null
    cancelRequested.value = false
  }

  function setConnection(state: typeof connectionState.value) {
    connectionState.value = state
  }

  function upsertNode(d: Record<string, unknown>) {
    const nodeId = String(d.node_id ?? '')
    if (!nodeId) return
    const attempt = Number(d.attempt ?? 1) || 1
    const status = String(d.status ?? '')
    const durationMs = d.duration_ms == null ? null : Number(d.duration_ms)
    const row: RunNode = { node_id: nodeId, attempt, status, duration_ms: durationMs }
    // node.completed 不带 attempt：优先更新同节点的最后一条运行中记录
    let index = runNodes.value.findIndex((n) => n.node_id === nodeId && n.attempt === attempt)
    if (index < 0) {
      for (let i = runNodes.value.length - 1; i >= 0; i -= 1) {
        if (runNodes.value[i].node_id === nodeId && runNodes.value[i].status === 'RUNNING') {
          index = i
          break
        }
      }
    }
    if (index >= 0) runNodes.value[index] = { ...runNodes.value[index], ...row }
    else runNodes.value.push(row)
  }

  /** 处理单条 SSE 事件 → 更新会话状态 */
  function applySseEvent(ev: SseEvent) {
    if (runId.value !== ev.runId) beginRun(ev.runId)
    lastSequence.value = Math.max(lastSequence.value, ev.id)
    const d = ev.data
    switch (ev.event) {
      case 'run.started':
        runStatus.value = 'running'
        break
      case 'node.started':
        upsertNode(d)
        break
      case 'node.completed':
        upsertNode(d)
        break
      case 'tool.completed':
        pushPart({
          kind: 'tool',
          tool: {
            tool_name: d.tool_name as string,
            status: d.status as string,
            duration_ms: d.duration_ms as number,
            summary: d.summary as string,
          },
        })
        break
      case 'evidence.ready':
        factCard.value = d.fact_card as FactCard
        pushPart({ kind: 'facts', card: factCard.value })
        break
      case 'text.delta': {
        const { part } = ensureAiPart()
        part.text += d.text as string
        break
      }
      case 'citations.ready': {
        const { part } = ensureAiPart()
        part.citations = d.citations as Citation[]
        part.streaming = false
        break
      }
      case 'candidates.ready':
        candidateSet.value = {
          candidate_set_id: d.candidate_set_id as string,
          expires_at: d.expires_at as string,
          options: d.options as CandidateSet['options'],
        }
        chosenCandidateIndex.value = null
        pushPart({
          kind: 'candidates',
          set: candidateSet.value,
          chosenIndex: null,
          remainMs: Math.max(0, (Date.parse(candidateSet.value.expires_at) || Date.now()) - Date.now()),
        })
        break
      case 'run.completed':
        runStatus.value = 'completed'
        connectionState.value = 'done'
        cancelRequested.value = false
        finishStreaming()
        break
      case 'run.failed': {
        runStatus.value = 'failed'
        connectionState.value = 'done'
        cancelRequested.value = false
        finishStreaming()
        const code = String(d.code ?? d.error_code ?? '')
        runNotice.value = code
          ? `运行失败（${code}）：${RUN_ERROR_TEXT[code] ?? String(d.message ?? '请稍后重试')}`
          : '本次运行失败，请稍后重试'
        runNoticeTone.value = 'error'
        break
      }
      case 'run.interrupted': {
        runStatus.value = 'failed'
        connectionState.value = 'done'
        finishStreaming()
        runNotice.value = d.error_code === 'AGENT-1420'
          ? '事件缓冲已过期，无法续传，请重新发送问题'
          : '本次运行已中断'
        runNoticeTone.value = 'error'
        break
      }
      case 'run.canceled': {
        runStatus.value = 'canceled'
        connectionState.value = 'done'
        cancelRequested.value = false
        finishStreaming()
        const reason = String(d.reason ?? '')
        if (reason === 'PERMISSION_REVOKED') {
          // 只清除本轮生成内容（runMessageStart 之后），保留用户提问
          messages.value.splice(runMessageStart)
          candidateSet.value = null
          chosenCandidateIndex.value = null
          runNodes.value = []
          factCard.value = null
          runNotice.value = '访问权限已撤销，本次运行已中断，已隐藏生成的回答'
          runNoticeTone.value = 'error'
        } else {
          runNotice.value = reason === 'USER' ? '已取消本次运行' : '本次运行已取消'
          runNoticeTone.value = 'warn'
        }
        break
      }
      default:
        break
    }
  }

  function finishStreaming() {
    for (const message of messages.value.slice(runMessageStart)) {
      for (const part of message.parts) if (part.kind === 'ai') part.streaming = false
    }
  }

  /** 直接灌入工具行（供本地补齐展示） */
  function addTools(tools: ToolRun[]) {
    for (const t of tools) pushPart({ kind: 'tool', tool: t })
  }

  function chooseCandidate(setId: string, index: number) {
    chosenCandidateIndex.value = index
    for (const message of messages.value) {
      for (const part of message.parts) {
        if (part.kind === 'candidates' && part.set.candidate_set_id === setId) part.chosenIndex = index
      }
    }
  }

  /** 载入历史会话（只读渲染）：user 进气泡，assistant 进正文 + 引用 */
  function loadHistory(id: string, rows: Array<{ role: string; content: string; citations?: Citation[] }>) {
    reset()
    sessionId.value = id
    for (const row of rows) {
      if (row.role === 'user') pushPart({ kind: 'user', who: '我', text: row.content })
      else if (row.content) pushPart({ kind: 'ai', text: row.content, streaming: false, citations: row.citations ?? [] })
    }
  }

  function reset() {
    messages.value = []
    candidateSet.value = null
    chosenCandidateIndex.value = null
    runMessageStart = 0
    runNotice.value = ''
    runNoticeTone.value = 'info'
    runNodes.value = []
    factCard.value = null
    cancelRequested.value = false
    connectionState.value = 'idle'
    lastSequence.value = 0
    runStatus.value = 'idle'
    sessionId.value = null
    runId.value = null
  }

  return {
    sessionId,
    runId,
    runStatus,
    connectionState,
    lastSequence,
    runNotice,
    runNoticeTone,
    runNodes,
    factCard,
    cancelRequested,
    messages,
    candidateSet,
    chosenCandidateIndex,
    sendUser,
    beginRun,
    setConnection,
    applySseEvent,
    addTools,
    chooseCandidate,
    loadHistory,
    reset,
  }
})
