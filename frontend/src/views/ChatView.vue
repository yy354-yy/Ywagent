<script setup lang="ts">
import { computed, inject, onUnmounted, provide, ref, shallowReactive, shallowRef, watch, type Ref } from 'vue'
import { useConversationFiles } from '@/composables/conversationFiles'
import { makeRequestId, request } from '@/api/client'
import { cancelRun as cancelRunApi, downloadChatFile, downloadConversationAttachment, fetchConversationMessages, previewChatFile, selectCandidateSet } from '@/api/endpoints'
import { MOCK_RUN_ID } from '@/api/mock'
import type { PreparedAttachment } from '@/composables/attachmentQueue'
import ContentDock from '@/components/chat/ContentDock.vue'
import MessageStream from '@/components/chat/MessageStream.vue'
import Composer from '@/components/chat/Composer.vue'
import { PanelLeftOpen, PanelRight, RotateCcw, X } from 'lucide-vue-next'
import UserBubble from '@/components/chat/UserBubble.vue'
import { useSessionStore } from '@/stores/session'
import { subscribeSse, type SseHandle } from '@/composables/useSse'
import { chatFilesFromMessage, type ChatFileItem } from '@/utils/chatFiles'

const session = useSessionStore()
const archive = useConversationFiles(session)
const toggleRail = inject<() => void>('toggleChatRail')
const railCollapsed = inject<Ref<boolean>>('chatRailCollapsed', ref(false))
const useMock = (import.meta.env.VITE_USE_MOCK ?? 'false').toLowerCase() === 'true'
const error = ref('')
/* 智能体未发布/已下架（AGENT-1421）：禁用输入并引导去配置页启用 */
const assistantUnavailable = ref(false)
function isAssistantUnavailable(err: unknown): boolean {
  const code = (err as { code?: string })?.code
    || (err as { data?: { code?: string } })?.data?.code
    || ''
  return code === 'AGENT-1421' || (err instanceof Error && err.message.includes('智能体未发布或已下架'))
}


const submitting = inject<Ref<boolean>>('chatSubmitting', ref(false))
const pending = shallowRef<{text: string; files: File[]; parts: PreparedAttachment[]}>()
const resuming = ref(false)
const disconnected = ref(false)
const dock = ref<InstanceType<typeof ContentDock>>()
let handle: SseHandle | null = null
let subscribeGen = 0
const sent = shallowReactive(new Map<string, PreparedAttachment[]>())
const retryLast = ref<(() => void) | null>(null)
const downloadingFileId = ref('')
function showFileError(message: string) {
  error.value = message
}

async function downloadFileCard(file: ChatFileItem) {
  if (downloadingFileId.value) return
  downloadingFileId.value = file.id
  error.value = ''
  try {
    await downloadChatFile(file, {
      conversationId: session.sessionId ?? file.conversationId ?? undefined,
      messageId: file.messageId || undefined,
    })
  } catch (err) {
    error.value = err instanceof Error ? err.message : '文件下载失败，请稍后重试'
  } finally {
    if (downloadingFileId.value === file.id) downloadingFileId.value = ''
  }
}
function preview(file: File, text?: string) { dock.value?.preview(file, text) }
/** Item72：点击生成文件卡片，经鉴权下载端点拉取内容并在右侧工作区预览，不跳对象存储 URL。 */
function previewFileCard(file: ChatFileItem) {
  if (file.status !== 'ready' || !file.downloadable) return
  dock.value?.openArtifact(file, signal => previewChatFile(file, signal))
}
function getParts(id: string) {
  return id === 'pending' ? pending.value?.parts ?? [] : sent.get(id) ?? []
}
function chatFile(id: string, index: number) {
  return [...new Set(getParts(id).map(a => a.file))][index]
}
provide('chatFile', chatFile)
provide('chatAttachment', (id: string, index: number) => {
  const historical = archive.history.value.find(f => f.id === 'history-' + id + '-' + index)
  if (historical) return () => dock.value?.openHistory(historical)
  const file = chatFile(id, index)
  if (file) return () => preview(file, getParts(id).find(a => a.file === file && a.text)?.text)
})
provide('chatDownload', (id: string, serverId: string | undefined, index: number, name: string) => {
  const conversationId = session.sessionId
  if (!conversationId || !serverId) return undefined
  return async () => {
    try {
      error.value = ''
      await downloadConversationAttachment(conversationId, serverId, index, name || 'attachment')
    } catch (err) {
      error.value = err instanceof Error ? err.message : '附件下载失败，请稍后重试'
    }
  }
})
const documents = computed(() => {
  const files = new Map<File, string>()
  for (const parts of sent.values()) {
    for (const part of parts) if (!files.has(part.file) || part.text) files.set(part.file, part.text)
  }
  return Array.from(files, ([file, text]) => ({file, text})).reverse()
})
const isEmptyChat = computed(() => !pending.value && !session.messages.length && session.runStatus !== 'running')
const conversationLabel = computed(() => session.conversationTitle || pending.value?.text || pending.value?.files[0]?.name || '新对话')
const fileInfo = computed(() => {
  const last = [...session.messages].reverse().find(m => m.parts.some(p => p.kind === 'user'))
  const files = pending.value?.files ?? [...new Set(getParts(last?.id ?? '').map(part => part.file))]
  if (!files.length) return ''
  const size = files.reduce((sum, f) => sum + f.size, 0)
  const type = files.length > 1 ? files.length + ' 个文件' : files[0].name.split('.').pop()?.toUpperCase() || '文件'
  return type + ' · ' + (size >= 1048576 ? (size/1048576).toFixed(1) + ' MB' : size >= 1024 ? (size/1024).toFixed(1) + ' KB' : size + ' B')
})
const task = computed(() => {
  if (pending.value) return ''
  const name = [...session.messages].reverse().find(m => m.timeline)?.timeline?.task
  return name === '普通问答' ? '' : name
})

function locateLog(messageId: string, name: string, line: number) {
  const index = session.messages.findIndex(m => m.id === messageId)
  const user = session.messages.slice(0, index).reverse().find(m => m.parts.some(p => p.kind === 'user'))
  const files = (sent.get(user?.id ?? '') ?? []).filter(a => a.file.name === name)
  const historical = archive.history.value.filter(f => f.id.startsWith('history-' + user?.id + '-') && f.name === name)
  if (historical.length === 1) { dock.value?.openHistory(historical[0], {line}); return }
  if (files.length !== 1) {
    error.value = '当前轮次没有唯一匹配的本地日志原件，请重新添加文件后查看。'
    return
  }
  error.value = ''
  dock.value?.preview(files[0].file, undefined, { line })
}
function detach() {
  subscribeGen++
  handle?.close()
  pending.value = undefined
  sent.clear()
  archive.reset()
  retryLast.value = null
  resuming.value = disconnected.value = false
  downloadingFileId.value = ''
  error.value = ''
  dock.value?.reset()
}
onUnmounted(detach)
watch(() => session.sessionId, (_, previous) => {
  // Preserve only a freshly accepted draft when it receives its first server ID.
  if (previous || !pending.value) detach()
}, { flush: 'sync' })

async function onSend(text: string, attachments: PreparedAttachment[], accepted: () => void) {
  const files = [...new Set(attachments.map(a => a.file))]
  if (submitting.value || session.runStatus === 'running') return
  error.value = ''
  if (!useMock) {
    submitting.value = true
    const conversationId = session.sessionId
    const fresh = !conversationId
    const generation = subscribeGen
    pending.value = { text, files, parts: attachments }
    try {
      let finalMessage = text
      const images: Array<{ name: string; dataUrl: string }> = []
      if (files.length) {
        for (const a of attachments) {
          if (a.docType === 'IMAGE' && a.dataUrl && images.length < 12) images.push({ name: a.name, dataUrl: a.dataUrl })
        }
        const block = attachments
          .map(a => a.docType === 'IMAGE' ? `【附件：${a.name}】（图片）` : `【附件：${a.name}】\n${a.text}`)
          .join('\n\n')
        finalMessage = `${text}\n<user_attachments>\n${block}\n</user_attachments>`
      }
      if (finalMessage.length > 300000) throw new Error('问题与附件合计超过 30 万字，请缩短内容。')
      const payload: Record<string, unknown> = {
        message: finalMessage,
        clientMessageId: makeRequestId(),
        conversationId: session.sessionId ?? undefined,
      }
      if (images.length) payload.images = images
      const result = await request<{ runId: string; conversationId: string; messageId: string }>('/api/v1/assistants/default/messages', {
        method: 'POST',
        body: payload,
      })
      if (!result.runId) throw new Error('无法读取运行标识')
      if (generation !== subscribeGen || session.sessionId !== conversationId) return
      accepted()
      session.sessionId = result.conversationId
      if (fresh && !session.conversationTitle) session.conversationTitle = (text.trim() || files[0]?.name || '').slice(0, 40)
      session.sendUser(text, files.map(file => file.name))
      Object.assign(session.messages.at(-1)!, { serverId: result.messageId })
      if (files.length) {
        sent.set(session.messages.at(-1)!.id, attachments)
        void archive.archive(result.conversationId, result.messageId, files)
      }
      retryLast.value = () => void onSend(text, attachments, () => {})
      subscribeRun(result.runId)
    } catch (err) {
      if (generation !== subscribeGen || session.sessionId !== conversationId) return
      assistantUnavailable.value = isAssistantUnavailable(err)
      error.value = (err as { code?: string })?.code === 'AUTH-1403'
        ? '当前角色没有对话权限或未获授权使用当前智能体，请联系管理员。'
        : err instanceof Error ? err.message : '无法发送消息'
    } finally {
      pending.value = undefined
      submitting.value = false
    }
    return
  }
  handle?.close()
  session.sendUser(text, files.map(f => f.name))
  if (files.length) sent.set(session.messages.at(-1)!.id, attachments)
  session.beginRun(MOCK_RUN_ID)
  accepted()
  handle = subscribeSse(
    {
      url: '/api/v1/messages/mock/events',
      body: { message: text },
      onStatus: (s) => session.setConnection(s === 'open' ? 'open' : s === 'retrying' ? 'retrying' : s === 'closed' ? 'done' : 'connecting'),
    },
    (ev) => session.applySseEvent(ev),
  )
}

/** run.completed 后按 final_message_id 兜底读取该条 assistant 的 artifacts（后端历史 DTO 携带时展示文件卡片）。 */
async function syncRunArtifacts(gen: number, finalMessageId: string) {
  const conversationId = session.sessionId
  if (!conversationId || !finalMessageId || useMock) return
  try {
    const rows = await fetchConversationMessages(conversationId, 100)
    if (gen !== subscribeGen || session.sessionId !== conversationId) return
    const finalRow = rows.find(row => row.role === 'assistant' && row.messageId === finalMessageId)
    if (finalRow) session.mergeFiles(chatFilesFromMessage(finalRow))
  } catch {
    /* 文件卡片兜底刷新失败不打断对话；重新打开历史会话时仍会展示 */
  }
}

function subscribeRun(runId: string, opts: { resume?: boolean; cursor?: number } = {}) {
  const gen = ++subscribeGen
  if (opts.resume) session.runStatus = 'running'
  else session.beginRun(runId)
  disconnected.value = false
  handle?.close()
  const liveHandle = subscribeSse(
    {
      url: `/api/v1/runs/${encodeURIComponent(runId)}/events`,
      runId,
      lastEventId: opts.cursor,
      onResumeNeeded: (hint) => {
        if (gen !== subscribeGen) return
        if (hint === 'BUFFER_EXPIRED') {
          disconnected.value = true
          error.value = '事件缓冲已过期，无法继续接收，请重新发送问题'
        }
      },
      onStatus: (state) => {
        if (gen !== subscribeGen) return
        if (state === 'open') {
          error.value = ''
          session.setConnection('open')
          disconnected.value = false
          resuming.value = false
        } else if (state === 'retrying') session.setConnection('retrying')
        else if (state === 'closed') session.setConnection(session.runStatus === 'running' ? 'offline' : 'done')
        else session.setConnection('connecting')
      },
    },
    (ev) => {
      if (gen !== subscribeGen) return
      resuming.value = false
      disconnected.value = false
      session.applySseEvent(ev)
      if (ev.event === 'run.completed') {
        const finalMessageId = typeof ev.data.final_message_id === 'string' ? ev.data.final_message_id : ''
        void syncRunArtifacts(gen, finalMessageId)
      }
    },
    (err) => {
      if (gen !== subscribeGen) return
      if (session.runStatus === 'running') {
        error.value = err instanceof Error ? `事件流异常：${err.message}` : '事件流异常'
      }
    },
  )
  handle = liveHandle
  void liveHandle.done.then(() => {
    if (gen !== subscribeGen) return
    resuming.value = false
    if (session.runStatus === 'running') {
      disconnected.value = true
      session.setConnection('offline')
    }
  })
}

function resumeRun() {
  if (!session.runId || resuming.value) return
  resuming.value = true
  error.value = ''
  subscribeRun(session.runId, { resume: true, cursor: session.lastSequence || undefined })
}

async function selectCandidate(setId: string, index: number) {
  if (useMock) { session.chooseCandidate(setId, index); return }
  if (submitting.value || session.runStatus === 'running') return
  submitting.value = true
  error.value = ''
  try {
    retryLast.value = null
    const result = await selectCandidateSet(setId, index)
    session.chooseCandidate(setId, index)
    if (result.runId) subscribeRun(result.runId)
    else session.runNotice = '该候选已处理，无需重复确认'
  } catch (err) {
    error.value = err instanceof Error ? err.message : '无法确认候选事件'
  } finally {
    submitting.value = false
  }
}

async function cancelRun() {
  if (!session.runId || session.cancelRequested) return
  if (useMock) {
    handle?.close()
    session.applySseEvent({ id: session.lastSequence + 1, runId: session.runId, event: 'run.canceled', data: { reason: 'USER' } })
    return
  }
  session.cancelRequested = true
  try {
    await cancelRunApi(session.runId)
  } catch (err) {
    session.cancelRequested = false
    error.value = err instanceof Error ? err.message : '无法取消运行'
  }
}
</script>

<template>
  <div class="chat-shell">
    <section class="chat-main" :class="{ 'is-empty': isEmptyChat }">
      <header class="conversation-head" :class="{ minimal: isEmptyChat }">
        <button v-if="railCollapsed && toggleRail" class="head-action" title="展开侧栏" aria-label="展开侧栏" @click="toggleRail()"><PanelLeftOpen :size="19" /></button>
        <div v-if="!isEmptyChat" class="heading">
          <h2 :title="conversationLabel">{{ conversationLabel }}</h2>
          <div v-if="task || fileInfo" class="meta">
            <span v-if="task" class="task">{{task}}</span>
            <span v-if="fileInfo">{{fileInfo}}</span>
          </div>
        </div>
        <button class="head-action dock-action" :aria-expanded="dock?.visible"
          :aria-label="dock?.visible ? '关闭阅读区' : '打开阅读区'" :title="dock?.visible ? '关闭阅读区' : '打开阅读区'" @click="dock?.toggle()">
          <PanelRight :size="19" />
        </button>
      </header>
      <MessageStream :sending="!!pending" :downloading-file-id="downloadingFileId" @locate="locateLog" @select-candidate="selectCandidate" @cite="dock?.cite($event)" @preview-file="previewFileCard" @download-file="downloadFileCard" @file-error="showFileError">
        <template #welcome>
          <div class="welcome-title">
            <img src="/ops-logo.png" width="54" height="54" alt="" />
            <h1>今天需要解决什么问题？</h1>
          </div>
        </template>
        <template #pending>
          <UserBubble v-if="pending" message-id="pending" who="我" :text="pending.text" :attachments="pending.files.map(f => f.name)" />
          <span v-if="pending" class="sending" role="status">发送中…</span>
        </template>
      </MessageStream>
      <div v-if="session.connectionState==='retrying'" class="notice" role="status">连接中断，正在恢复…</div>
      <div v-else-if="disconnected && session.runStatus === 'running'" class="notice" role="alert">
        连接已断开<button :disabled="resuming" @click="resumeRun">{{resuming?'连接中…':'继续接收'}}</button>
      </div>
      <div v-if="!submitting && ['failed','canceled'].includes(session.runStatus) && retryLast" class="notice">
        <button @click="retryLast()"><RotateCcw :size="14" />重新运行</button>
      </div>
      <div v-if="error && session.connectionState!=='retrying'" class="notice error" role="alert">
        <span>{{ error }}</span>
        <router-link v-if="assistantUnavailable" to="/assistant-config">智能体配置</router-link>
        <button aria-label="关闭提示" @click="error=''" v-if="!assistantUnavailable"><X :size="16" /></button>
      </div>
      <div v-if="archive.failures.size" class="notice error" role="alert">
        附件原件未保存到历史会话，请在离开前重试。<button @click="archive.retry">重新保存</button>
      </div>
      <div v-else-if="archive.saving.value" role="status" class="notice">正在保存附件原件…</div>
      <Composer :draft-key="session.sessionId || 'new'" @preview="preview" :centered="isEmptyChat"
        :disabled="session.runStatus === 'running' || submitting || assistantUnavailable"
        :busy="session.runStatus === 'running'" @send="onSend" @stop="cancelRun" />
    </section>
    <ContentDock ref="dock" :files="documents" :history="archive.history.value" />
  </div>
</template>

<style scoped>
.chat-shell {
  display:flex; position:relative; flex:1; height:100%; min-height:0; min-width:0;
  overflow:hidden; container:chat / inline-size; background:var(--app-bg);
}
.chat-main {
  display:flex; flex-direction:column; flex:1; min-width:0; min-height:0;
  position:relative; container:conversation / inline-size;
}
.chat-main.is-empty {overflow-y:auto; padding-bottom:clamp(32px,12vh,148px)}
.conversation-head {
  flex:none; display:flex; align-items:center; min-height:62px; gap:12px;
  padding:12px var(--chat-gutter); background:var(--header-bg);border-bottom:1px solid var(--line);
}
.conversation-head.minimal {background:transparent;border:none;padding-block:8px;min-height:52px}
.dock-action {margin-inline-start:auto}
.heading {flex:1;min-width:0}
h2 {margin:0;font-size:18px;line-height:26px;letter-spacing:-.015em;font-weight:650;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.meta {display:flex;align-items:center;gap:8px;margin-top:5px;font-size:12px;color:var(--text-secondary)}
.meta span {border-radius:6px;line-height:22px;padding-inline:8px;background:color-mix(in srgb,var(--line) 46%,transparent)}
.meta .task {color:var(--brand-text);background:var(--brand-soft);font-weight:550}
button {display:inline-flex;align-items:center;justify-content:center;gap:5px;cursor:pointer;color:var(--brand);background:transparent;border:none;border-radius:8px;font:inherit}
.head-action {width:36px;height:36px;flex:none;color:var(--text-secondary)}
button:hover,.head-action[aria-expanded=true] {background:var(--hover);color:var(--brand)}
.welcome-title {display:grid;justify-items:center;text-align:center;gap:16px}
.welcome-title img {object-fit:contain}
h1 {font-size:clamp(23px,3.6cqw,31px);font-weight:650;margin:0;line-height:1.4;letter-spacing:-.02em}
.sending {font-size:12px;color:var(--text-muted);align-self:flex-end}
.notice {display:flex;gap:10px;align-items:center;margin:4px auto;max-width:min(90%,880px);font-size:13px;color:var(--text-secondary);overflow-wrap:anywhere}
.notice button {flex:none;height:32px;padding-inline:8px}
.error {color:var(--danger)}
@media(max-height:560px){.chat-main.is-empty{padding-bottom:12px}.welcome-title img{display:none}}
@container conversation (max-width:520px){h2{font-size:16px}.conversation-head{gap:6px;padding:9px 12px}.meta{gap:4px}.meta span{padding-inline:5px}.welcome-title img{width:44px;height:44px}}
</style>
