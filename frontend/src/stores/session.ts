import { defineStore } from 'pinia'
import { ref } from 'vue'
import { newTimeline, updateTimeline, type Timeline } from './runTimeline'
import type {
  CandidateSet,
  ChatMessage,
  Citation,
  ConversationMessageDto,
  FactCard,
  MessagePart,
  RunNode,
  SseEvent,
} from '@/api/types'
import {
  chatFileEventFromSse,
  chatFilesFromMessage,
  mergeChatFiles,
  normalizeChatFile,
  removeGeneratingChatFiles,
  type ChatFileItem,
} from '@/utils/chatFiles'

/** 文件生成节点开始时的临时进度占位 id（真实文件事件/节点结束/运行终态后移除）。 */
const GENERATING_FILE_ID = 'artifact-generating'
/** 本地进度文案：不让界面停在静态“文件生成中”像卡住；最终失败由正文流式文案说明。 */
const PROGRESS_PREPARING = '正在准备生成文件…'
const PROGRESS_RETRY = '生成未完成，正在调整方案…'
const PROGRESS_FINALIZING = '正在整理生成结果…'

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
  /** 待展示的文件生成进度文案；仅在已有前置流式文字后才落成进度占位卡，避免占位卡早于文字出现。 */
  let artifactProgress: string | null = null

  function ensureAiPart(): { msg: ChatMessage; part: Extract<MessagePart, { kind: 'ai' }> } {
    for (let i = messages.value.length - 1; i >= runMessageStart; i--) {
      const last = messages.value[i].parts.at(-1)
      if (last?.kind === 'ai' && (last as { streaming?: boolean }).streaming) {
        return { msg: messages.value[i], part: last as Extract<MessagePart, { kind: 'ai' }> }
      }
    }
    const msg: ChatMessage = {
      id: `ai-${messages.value.length + 1}`,
      parts: [{ kind: 'ai', text: '', streaming: true, citations: [] }],
    }
    // Item69：即使 files.ready 先到，正文流式文字也始终排在文件卡片之前。
    const filesAt = messages.value.findIndex((m, index) =>
      index >= runMessageStart && m.parts.some(part => part.kind === 'files'))
    const at = filesAt >= 0 ? filesAt : messages.value.length
    messages.value.splice(at, 0, msg)
    const stored = messages.value[at]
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
    artifactProgress = null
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
    const nodeId = typeof d.node_id === 'string' ? d.node_id : ''
    if (ev.event === 'node.started' && nodeId === 'artifact_generate' && d.skipped !== true) {
      // Item69：节点开始只记录阶段进度；必须等后端前置 text.delta 到达（已有正文）后才展示进度占位，
      // 避免占位卡早于文字出现。files.ready 替换为真实卡片，失败/终态直接清理，不留死卡片。
      setArtifactProgress(PROGRESS_PREPARING)
    }
    if (ev.event === 'tool.completed' && d.tool_name === 'artifact.python_generate') {
      const toolStatus = String(d.status ?? '').toUpperCase()
      if (toolStatus === 'FAILED') setArtifactProgress(PROGRESS_RETRY)
      else if (toolStatus === 'OK') setArtifactProgress(PROGRESS_FINALIZING)
    }
    if (ev.event === 'node.completed' && nodeId === 'artifact_generate') {
      artifactProgress = null
      removeGeneratingPlaceholder()
    }
    const fileEvent = chatFileEventFromSse(ev.event, d)
    if (fileEvent) {
      // Item69：失败/空代码/工具降级不展示“生成失败”死卡片（失败说明由正文内联文字承载），
      // 同时清理本轮所有本地“生成中”占位。
      artifactProgress = null
      if (fileEvent.files.some(file => file.status === 'failed')) clearRunGeneratingFiles()
      else removeGeneratingPlaceholder()
      applyFileEvent(fileEvent.action, fileEvent.files.filter(file => file.status !== 'failed'))
      return
    }
    // 兼容后端把产物元数据随 tool.completed / run.completed 携带（顶层或 result 内）。
    if (ev.event === 'tool.completed' || ev.event === 'run.completed') {
      const nested = typeof d.result === 'object' && d.result !== null && !Array.isArray(d.result)
        ? d.result as Record<string, unknown>
        : d
      const embedded = chatFilesFromMessage(nested).filter(file => file.status !== 'failed')
      if (embedded.length) applyFileEvent('upsert', embedded)
    }
    switch (ev.event) {
      // Tool metadata lives under the matching stage, never in the answer body.
      case 'evidence.ready':
        factCard.value = d.fact_card as FactCard
        pushPart({ kind: 'facts', card: factCard.value })
        break
      case 'text.delta': {
        const { part } = ensureAiPart()
        if (typeof d.text === 'string') part.text += d.text
        // 前置文字已展示后，才把节点阶段进度落成占位卡（且始终排在正文之后）。
        syncGeneratingPlaceholder()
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
        artifactProgress = null
        clearRunGeneratingFiles()
        break
      case 'run.failed': {
        runStatus.value = 'failed'
        connectionState.value = 'done'
        cancelRequested.value = false
        finishStreaming()
        artifactProgress = null
        clearRunGeneratingFiles()
        const code = String(d.code ?? d.error_code ?? '')
        runNotice.value = Object.hasOwn(RUN_ERROR_TEXT, code) ? RUN_ERROR_TEXT[code] : '本次运行失败，请稍后重试'
        runNoticeTone.value = 'error'
        break
      }
      case 'run.interrupted': {
        runStatus.value = 'failed'
        connectionState.value = 'done'
        finishStreaming()
        artifactProgress = null
        clearRunGeneratingFiles()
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
        artifactProgress = null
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
          clearRunGeneratingFiles()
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

  /** 合并本轮 SSE 文件事件到唯一的文件卡片 part；失败卡片永不进入展示列表。 */
  function applyFileEvent(action: 'upsert' | 'replace' | 'remove', files: ChatFileItem[]) {
    const visible = action === 'remove' ? files : files.filter(file => file.status !== 'failed')
    if (action !== 'remove' && !visible.length) return
    for (let i = messages.value.length - 1; i >= runMessageStart; i--) {
      const part = messages.value[i].parts.find(p => p.kind === 'files') as
        | Extract<MessagePart, { kind: 'files' }>
        | undefined
      if (part) {
        const current = action === 'remove' ? part.files : part.files.filter(file => file.status !== 'failed')
        part.files = mergeChatFiles(current, visible, action)
        return
      }
    }
    if (action === 'remove') return
    pushPart({ kind: 'files', files: visible })
  }

  /** 更新本地进度占位文案（只在占位存在时更新，不新建卡片）。 */
  function updateGeneratingPlaceholder(name: string) {
    for (let i = messages.value.length - 1; i >= runMessageStart; i--) {
      for (const part of messages.value[i].parts) {
        if (part.kind !== 'files') continue
        const placeholder = part.files.find(file => file.id === GENERATING_FILE_ID)
        if (placeholder) placeholder.name = name
      }
    }
  }

  function hasRunAiText(): boolean {
    for (let i = messages.value.length - 1; i >= runMessageStart; i--) {
      for (const part of messages.value[i].parts) {
        if (part.kind === 'ai' && part.text.trim()) return true
      }
    }
    return false
  }

  function hasGeneratingPlaceholder(): boolean {
    for (let i = messages.value.length - 1; i >= runMessageStart; i--) {
      for (const part of messages.value[i].parts) {
        if (part.kind === 'files' && part.files.some(file => file.id === GENERATING_FILE_ID)) return true
      }
    }
    return false
  }

  /** 进度文案变化：已有占位则更新文案；仅当已有前置文字且尚无占位时才创建占位卡。 */
  function setArtifactProgress(name: string) {
    artifactProgress = name
    syncGeneratingPlaceholder()
  }

  /** 同步进度占位：没有前置文字时不展示任何文件占位卡；有文字后占位卡始终排在正文之后。 */
  function syncGeneratingPlaceholder() {
    if (!artifactProgress || !hasRunAiText()) return
    updateGeneratingPlaceholder(artifactProgress)
    if (hasGeneratingPlaceholder()) return
    const placeholder = normalizeChatFile({
      id: GENERATING_FILE_ID, name: artifactProgress, status: 'generating',
    })
    if (placeholder) applyFileEvent('upsert', [placeholder])
  }

  /** 运行终态清理本轮仍为“生成中”的占位，不将其变成“生成失败”卡片。 */
  function clearRunGeneratingFiles() {
    for (let mi = messages.value.length - 1; mi >= runMessageStart; mi--) {
      const message = messages.value[mi]
      for (let pi = message.parts.length - 1; pi >= 0; pi--) {
        const part = message.parts[pi]
        if (part.kind !== 'files') continue
        part.files = removeGeneratingChatFiles(part.files)
        if (part.files.length === 0) {
          message.parts.splice(pi, 1)
          if (message.parts.length === 0 && !message.timeline) messages.value.splice(mi, 1)
        }
      }
    }
  }

  /** 移除本轮临时“生成中”占位卡片（真实 files.ready/file.failed 或节点结束时调用）。 */
  function removeGeneratingPlaceholder() {
    for (let mi = messages.value.length - 1; mi >= runMessageStart; mi--) {
      const message = messages.value[mi]
      for (let pi = message.parts.length - 1; pi >= 0; pi--) {
        const part = message.parts[pi]
        if (part.kind !== 'files') continue
        part.files = part.files.filter(file => file.id !== GENERATING_FILE_ID)
        if (part.files.length === 0) {
          message.parts.splice(pi, 1)
          if (message.parts.length === 0 && !message.timeline) messages.value.splice(mi, 1)
        }
      }
    }
  }

  /** 合并外部（历史刷新/产物接口）文件卡片到当前展示，不打断现有流式内容。 */
  function mergeFiles(files: ChatFileItem[], action: 'upsert' | 'replace' | 'remove' = 'upsert') {
    const visible = action === 'remove' ? files : files.filter(file => file.status !== 'failed')
    if (!visible.length) return
    applyFileEvent(action, visible)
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
    rows: ConversationMessageDto[],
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
      } else if (row.role === 'assistant') {
        // Item69：历史回放顺序固定为正文在前、文件卡片在后；失败/降级不渲染失败死卡片。
        const files = chatFilesFromMessage(row).filter(file => file.status !== 'failed')
        const artifactResult = (row as { artifact_result?: { ok?: boolean; error?: string } }).artifact_result
        if (row.content) {
          pushPart({ kind: 'ai', text: row.content, streaming: false, citations: row.citations ?? [] }, row.createdAt)
        } else if (artifactResult && artifactResult.ok === false && artifactResult.error) {
          pushPart({ kind: 'ai', text: `文件生成失败：${artifactResult.error}`, streaming: false, citations: row.citations ?? [] }, row.createdAt)
        }
        if (files.length) pushPart({ kind: 'files', files }, row.createdAt)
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
    artifactProgress = null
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
    mergeFiles,
    loadHistory,
    reset,
  }
})
