import { defineStore } from 'pinia'
import { ref } from 'vue'
import { newTimeline, updateTimeline, type Timeline } from './runTimeline'
import type {
  CandidateSet,
  ChatMessage,
  Citation,
  FactCard,
  MessagePart,
  RunNode,
  SseEvent,
} from '@/api/types'

/** 常见运行失败码 → 值班可读文案（未知码不暴露内部细节） */
const RUN_ERROR_TEXT: Record<string, string> = {
  'AGENT-1420': '事件缓冲已过期，请重新发送问题',
  'AGENT-1002': '当前会话已有运行中的任务，请稍后再试',
  'AUTH-1403': '无权访问该会话或资源',
  'COMMON-0500': '服务内部错误，请稍后重试',
}

export const useSessionStore = defineStore('session', () => {
  const sessionId = ref<string | null>(null)
  const conversationTitle = ref('')
  const runId = ref<string | null>(null)
  const runStatus = ref<'idle' | 'running' | 'completed' | 'failed' | 'canceled'>('idle')
  const connectionState = ref<'idle' | 'connecting' | 'open' | 'retrying' | 'offline' | 'done'>('idle')
  const lastSequence = ref(0)
  const messages = ref<(ChatMessage & {
    timeline?: Timeline; createdAt?: string; serverId?: string
    historyFiles?: Array<{ name: string; text: string }>
  })[]>([])
  const candidateSet = ref<CandidateSet | null>(null)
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
    const stored = messages.value[messages.value.length - 1]
    return { msg: stored, part: stored.parts[0] as Extract<MessagePart, { kind: 'ai' }> }
  }

  function pushPart(part: MessagePart, createdAt?: string) {
    messages.value.push({ id: `msg-${messages.value.length + 1}`, parts: [part], createdAt })
  }

  function sendUser(text: string, attachments: string[] = []) {
    pushPart({ kind: 'user', who: '我', text, attachments })
    runStatus.value = 'running'
  }

  /** 开新一轮运行：记录本轮生成内容的起点，重置连接/节点/事实卡状态 */
  function beginRun(id: string) {
    runId.value = id
    runStatus.value = 'running'
    runMessageStart = messages.value.length
    const timeline = newTimeline(id)
    messages.value.push({ id: `run-${id}-${runMessageStart}`, parts: [], timeline })
    connectionState.value = 'connecting'
    lastSequence.value = 0
    runNotice.value = ''
    runNoticeTone.value = 'info'
    runNodes.value = timeline.stages
    factCard.value = null
    candidateSet.value = null
    cancelRequested.value = false
  }

  function setConnection(state: typeof connectionState.value) {
    connectionState.value = state
  }

  /** 处理单条 SSE 事件 → 更新会话状态 */
  function applySseEvent(ev: SseEvent) {
    const timeline = messages.value[runMessageStart]?.timeline
    const d = ev.data
    if (!timeline || timeline.status !== 'running' || runId.value !== ev.runId || timeline.runId !== ev.runId ||
        !Number.isSafeInteger(ev.id) || ev.id <= lastSequence.value ||
        (d.run_id !== undefined && d.run_id !== ev.runId) || (d.sequence !== undefined && d.sequence !== ev.id)) return
    lastSequence.value = ev.id
    updateTimeline(timeline, ev)
    switch (ev.event) {
      // Tool metadata lives under the matching stage, never in the answer body.
      case 'evidence.ready':
        factCard.value = d.fact_card as FactCard
        pushPart({ kind: 'facts', card: factCard.value })
        break
      case 'text.delta': {
        const { part } = ensureAiPart()
        if (typeof d.text === 'string') part.text += d.text
        break
      }
      // Advance sequence for reasoning events without retaining any private content.
      case 'reasoning.delta':
      case 'reasoning.done':
        break
      case 'citations.ready': {
        const { part } = ensureAiPart()
        part.citations = Array.isArray(d.citations) ? d.citations as Citation[] : []
        // 检索引用通常先于正文到达，流结束时再关闭消息。
        break
      }
      case 'candidates.ready':
        candidateSet.value = {
          candidate_set_id: d.candidate_set_id as string,
          expires_at: d.expires_at as string,
          options: d.options as CandidateSet['options'],
        }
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
        runNotice.value = Object.hasOwn(RUN_ERROR_TEXT, code) ? RUN_ERROR_TEXT[code] : '本次运行失败，请稍后重试'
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
      for (const part of message.parts) if (part.kind === 'ai') { part.streaming = false }
    }
  }

  function chooseCandidate(setId: string, index: number) {
    for (const message of messages.value) {
      for (const part of message.parts) {
        if (part.kind === 'candidates' && part.set.candidate_set_id === setId) part.chosenIndex = index
      }
    }
  }

  /** 载入历史会话（只读渲染）：user 进气泡，assistant 进正文 + 引用 */
  function loadHistory(
    id: string,
    rows: Array<{ role: string; content: string; citations?: Citation[]; createdAt?: string; messageId?: string }>,
    title = '',
  ) {
    reset()
    sessionId.value = id
    conversationTitle.value = title
    for (const row of rows) {
      if (row.role === 'user') {
        // 历史记录沿用发送时的附件封装，只显示文件名，避免正文混入解析文本。
        const content = row.content || ''
        const start = content.search(/(?:^|\r?\n)<user_attachments>\r?\n【附件：/)
        const text = start < 0 ? content : content.slice(0, start)
        const block = start < 0 ? '' : content.slice(start).replace(/\r?\n<\/user_attachments>\s*$/, '')
        const headers = Array.from(block.matchAll(/^【附件：([^\r\n]+)】(（图片）)?\r?$/gm))
        const historyFiles: Array<{ name: string; text: string }> = []
        for (const [i, match] of headers.entries()) {
          const name = match[1].replace(/(\.pdf) 第\d+页$/i, '$1')
          if (match[1] !== name && historyFiles.at(-1)?.name === name) continue
          if (/\.pdf（说明）$/i.test(name) && historyFiles.at(-1)?.name === name.slice(0,-4)) continue
          const body = block.slice(match.index! + match[0].length, headers[i+1]?.index)
          historyFiles.push({ name, text: match[2] ? '' : body.replace(/^\n/, '').replace(/(?:\r?\n){2}$/, '') })
          if (historyFiles.length === 12) break
        }
        pushPart({ kind: 'user', who: '我', text, attachments: historyFiles.map(f => f.name) }, row.createdAt)
        if (historyFiles.length) Object.assign(messages.value.at(-1)!, { serverId: row.messageId, historyFiles })
      } else if (row.role === 'assistant' && row.content) {
        pushPart({ kind: 'ai', text: row.content, streaming: false, citations: row.citations ?? [] }, row.createdAt)
      }
    }
  }

  function reset() {
    messages.value = []
    candidateSet.value = null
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
    conversationTitle.value = ''
    runId.value = null
  }

  return {
    sessionId,
    conversationTitle,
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
    sendUser,
    beginRun,
    setConnection,
    applySseEvent,
    chooseCandidate,
    loadHistory,
    reset,
  }
})
