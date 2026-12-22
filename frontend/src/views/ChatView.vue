<script setup lang="ts">
/* 智能问答工作台：会话轨 + 对话流 + 按需运行工作区
 * 模式 A 沉浸式对话：没有结构化运行数据时，右侧工作区宽度归零
 * 模式 B 智能诊断：出现节点/事实卡/引用时，工作区 400ms 展开
 * M2-FE-01/03：流式输出 / 事实卡 / 引用 / 候选 / 取消 / 断线续传 */
import { computed, nextTick, onBeforeUnmount, onMounted, onUnmounted, ref, watch } from 'vue'
import { makeRequestId, request, requestForm } from '@/api/client'
import { cancelRun as cancelRunApi, selectCandidateSet } from '@/api/endpoints'
import type { Citation } from '@/api/types'
import CitationDetail from '@/components/chat/CitationDetail.vue'
import WorkspacePanel from '@/components/layout/WorkspacePanel.vue'
import MessageStream from '@/components/chat/MessageStream.vue'
import Composer from '@/components/chat/Composer.vue'
import RunDrawer from '@/components/chat/RunDrawer.vue'
import { useSessionStore } from '@/stores/session'
import { useIncidentStore } from '@/stores/incident'
import { subscribeSse, type SseHandle } from '@/composables/useSse'
import { setDockWidth } from '@/composables/motion'

const session = useSessionStore()
const incident = useIncidentStore()
const runDrawerOpen = ref(false)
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


const submitting = ref(false)
const resuming = ref(false)
const disconnected = ref(false)
const workHidden = ref(true)   // 默认收起：发送/运行不自动弹出
const workDock = ref<HTMLElement | null>(null)
let handle: SseHandle | null = null
let subscribeGen = 0

const hasCitations = computed(() =>
  session.messages.some((m) => m.parts.some((p) => p.kind === 'ai' && p.citations?.length)),
)
/** 模式 B 的触发条件：只有真实运行数据才展开，不凭问题类型猜测 */
const hasWork = computed(() =>
  session.runStatus === 'running' || Boolean(session.factCard) || session.runNodes.length > 0 || hasCitations.value,
)
const workOpen = computed(() => hasWork.value && !workHidden.value)
const isEmptyChat = computed(() => !session.messages.length && session.runStatus !== 'running')

const runText = computed(() => ({
  idle: '待开始', running: '分析中', completed: '已完成', failed: '失败', canceled: '已取消',
}[session.runStatus]))

function newSession() {
  if (session.runStatus === 'running') return
  session.reset()
  error.value = ''
}

function shortId(id: string): string {
  return id.length > 12 ? `${id.slice(-10)}` : id
}

/* 顶部会话名：优先显示首问摘要，其次退回会话号 */
const conversationLabel = computed(() =>
  session.sessionId
    ? session.conversationTitle || `会话 ${shortId(session.sessionId)}`
    : '新会话',
)

/* 工作区宽度跟视口走：宽屏 380，窄屏 320，收起为 0 */
function dockTargetWidth(): number {
  if (!workOpen.value) return 0
  return window.innerWidth <= 1360 ? 320 : 380
}
function syncDock(animate = true) {
  setDockWidth(workDock.value, dockTargetWidth(), animate)
}
function onResize() {
  syncDock(false)
}

onMounted(() => {
  window.addEventListener('resize', onResize)
  void nextTick(() => syncDock(false))
  if (!useMock) return
  incident.loadMock('INC-20261130-000143')
  handle = subscribeSse(
    {
      url: '/api/v1/messages/mock/events',
      body: { message: '订单数据库连接压力这条事件，根因初步判断是什么？帮我确认影响范围。' },
      onStatus: (s) => session.setConnection(s === 'open' ? 'open' : s === 'retrying' ? 'retrying' : s === 'closed' ? 'done' : 'connecting'),
    },
    (ev) => session.applySseEvent(ev),
  )
})
onUnmounted(() => {
  handle?.close()
  window.removeEventListener('resize', onResize)
})

watch([hasWork, workHidden], () => nextTick(() => syncDock(true)))

const source = ref<Citation | null>(null)
watch(() => session.sessionId, () => {
  source.value = null
  error.value = ''
})

async function onSend(text: string, files: File[], accepted: () => void) {
  if (submitting.value || session.runStatus === 'running') return
  error.value = ''
  if (!useMock) {
    submitting.value = true
    const conversationId = session.sessionId
    const fresh = !conversationId
    try {
      let finalMessage = text
      const images: Array<{ name: string; dataUrl: string }> = []
      if (files.length) {
        const form = new FormData()
        files.forEach(file => form.append('files', file))
        type ExtractedAttachment = {
          name: string
          docType: string
          text: string
          chars: number
          dataUrl?: string
        }
        const { attachments } = await requestForm<{ attachments: ExtractedAttachment[] }>(
          '/api/v1/conversations/attachments/extract', form)
        if (session.sessionId !== conversationId) return
        if (attachments.length !== files.length) throw new Error('附件未全部解析，请减少文件数量后重试')
        const failed = attachments.find(a =>
          a.docType === 'IMAGE' ? !a.dataUrl : (!a.chars || !a.text.trim()))
        if (failed) throw new Error(`未能读取“${failed.name}”的内容，请检查文件或移除后重试`)
        for (const a of attachments) {
          if (a.docType === 'IMAGE' && a.dataUrl) images.push({ name: a.name, dataUrl: a.dataUrl })
        }
        const block = attachments
          .map(a => a.docType === 'IMAGE' ? `【附件：${a.name}】（图片）` : `【附件：${a.name}】\n${a.text}`)
          .join('\n\n')
        finalMessage = `${text}\n<user_attachments>\n${block}\n</user_attachments>`
      }
      const payload: Record<string, unknown> = {
        message: finalMessage,
        clientMessageId: makeRequestId(),
        conversationId: session.sessionId ?? undefined,
      }
      if (images.length) payload.images = images
      const result = await request<{ runId: string; conversationId: string }>('/api/v1/assistants/default/messages', {
        method: 'POST',
        body: payload,
      })
      if (!result.runId) throw new Error('无法读取运行标识')
      accepted()
      if (session.sessionId !== conversationId) return
      session.sessionId = result.conversationId
      if (fresh && !session.conversationTitle) session.conversationTitle = text.trim().slice(0, 40)
      session.sendUser(text, files.map(file => file.name))
      subscribeRun(result.runId)
    } catch (err) {
      if (session.sessionId !== conversationId) return
      assistantUnavailable.value = isAssistantUnavailable(err)
      error.value = (err as { code?: string })?.code === 'AUTH-1403'
        ? '当前角色没有对话权限或未获授权使用当前智能体，请联系管理员。'
        : err instanceof Error ? err.message : '无法发送消息'
    } finally {
      submitting.value = false
    }
    return
  }
  handle?.close()
  session.reset()
  session.sendUser(text)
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

function subscribeRun(runId: string, opts: { resume?: boolean; cursor?: number } = {}) {
  const gen = ++subscribeGen
  if (opts.resume) session.runStatus = 'running'
  else session.beginRun(runId)
  disconnected.value = false
  handle?.close()
  const liveHandle = subscribeSse(
    {
      url: `/api/v1/runs/${encodeURIComponent(runId)}/events`,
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
      <!-- 轻量状态栏：会话 / 运行状态 / 运行入口各出现一次 -->
      <header v-if="!isEmptyChat" class="chat-top">
        <div class="ct-title">
          <span class="ct-name" :title="conversationLabel">{{ conversationLabel }}</span>
          <span class="ct-sep" aria-hidden="true" />
          <span class="ct-run" :class="`is-${session.runStatus}`"><i />{{ runText }}</span>
          <span v-if="session.connectionState === 'retrying'" class="ct-conn">连接中断，正在续传…</span>
          <span v-else-if="disconnected" class="ct-conn warn">连接已断开</span>
        </div>
        <div class="ct-actions">
          <button v-if="session.sessionId || session.messages.length" class="ghost-btn" type="button" :disabled="session.runStatus === 'running'" @click="newSession">新会话</button>
          <button v-if="disconnected && session.runStatus === 'running'" class="ghost-btn" :disabled="resuming" @click="resumeRun">
            {{ resuming ? '连接中…' : '继续接收' }}
          </button>
          <button v-if="session.runId" class="ghost-btn" @click="runDrawerOpen = true">运行详情</button>
          <button v-if="session.runStatus === 'running'" class="ghost-btn danger" :disabled="session.cancelRequested" @click="cancelRun">
            {{ session.cancelRequested ? '正在停止…' : '取消' }}
          </button>
        </div>
      </header>

      <MessageStream @select-candidate="selectCandidate" @cite="source = $event" />
      <p v-if="error" role="alert" class="chat-error">{{ error }}</p>
      <div v-if="assistantUnavailable" class="chat-unavailable" role="status">
        <span>智能体已下架或尚未发布，对话暂不可用。</span>
        <router-link to="/assistant-config" class="chat-unavailable-link">去智能体配置启用 →</router-link>
      </div>
      <CitationDetail v-if="source" :source="source" @close="source = null" />
      <RunDrawer v-model:open="runDrawerOpen" :run-id="session.runId" />
      <Composer
        :centered="isEmptyChat"
        :disabled="session.runStatus === 'running' || submitting || assistantUnavailable"
        :busy="session.runStatus === 'running'"
        @send="onSend"
        @stop="cancelRun"
      />
    </section>

    <!-- 运行工作区：始终挂载以保留 Tab 状态，宽度由 GSAP 控制 0 ↔ 380 -->
    <div
      ref="workDock"
      class="work-dock"
      :aria-hidden="!workOpen"
      :inert="!workOpen ? true : undefined"
    >
      <WorkspacePanel @cite="source = $event" @collapse="workHidden = true" />
    </div>
    <button
      v-if="workHidden && !isEmptyChat"
      class="work-edge"
      type="button"
      :class="{ live: session.runStatus === 'running' }"
      @click="workHidden = false"
    >
      运行工作区
    </button>
  </div>
</template>

<style scoped>
.chat-shell {
  height: 100%;
  flex: 1;
  min-height: 0;
  display: flex;
  align-items: stretch;
  overflow: hidden;
}

.chat-main { position: relative; flex: 1; min-width: 0; min-height: 0; display: flex; flex-direction: column; }
.chat-main.is-empty { overflow-y: auto; padding-bottom: clamp(20px, 9vh, 110px); }
.chat-top {
  flex: none; height: 46px; display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 0 18px; border-bottom: 1px solid rgba(187, 188, 203, 0.08);
  background: rgba(10, 14, 21, 0.32);
  backdrop-filter: blur(18px) saturate(1.1);
  -webkit-backdrop-filter: blur(18px) saturate(1.1);
}
.ct-title { display: flex; align-items: center; gap: 9px; min-width: 0; }
.ct-name { font-size: 12.5px; font-weight: 620; color: var(--txt); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.ct-sep { width: 1px; height: 12px; background: rgba(187, 188, 203, 0.16); flex: none; }
.ct-run { display: inline-flex; align-items: center; gap: 5px; font-size: 10.5px; color: var(--txt-3); }
.ct-run i { width: 5px; height: 5px; border-radius: 50%; background: var(--txt-3); }
.ct-run.is-running i { background: var(--warn); animation: run-pulse 1.5s ease-in-out infinite; }
.ct-run.is-completed i { background: var(--ok); }
.ct-run.is-failed i { background: var(--sev); }
.ct-run.is-canceled i { background: var(--warn); }
@keyframes run-pulse { 50% { opacity: 0.3; } }
.ct-conn { font-size: 10.5px; color: var(--txt-3); }
.ct-conn.warn { color: var(--warn); }
.ct-actions { display: flex; align-items: center; gap: 4px; }
.ghost-btn {
  height: 26px; padding: 0 9px; border: 1px solid transparent; border-radius: 8px;
  background: transparent; color: var(--txt-3); font-size: 11px;
}
.ghost-btn:hover { color: var(--txt-2); border-color: var(--line); background: rgba(255, 255, 255, 0.035); }
.ghost-btn.danger:hover { color: var(--sev); border-color: rgba(229, 134, 127, 0.3); }
.ghost-btn:disabled { opacity: 0.5; }
.rail-open { display: inline-flex; align-items: center; gap: 3px; margin-right: 2px; }
.chat-unavailable {
  display: flex;
  align-items: center;
  gap: 12px;
  margin: 0 auto 10px;
  padding: 10px 14px;
  border: 1px solid var(--line-hi);
  border-left: 2px solid var(--warn);
  border-radius: 8px;
  background: var(--panel-2);
  font-size: 13px;
  color: var(--txt-2);
  max-width: 720px;
}
.chat-unavailable-link {
  color: var(--acc);
  text-decoration: none;
  font-weight: 500;
  white-space: nowrap;
}
.chat-unavailable-link:hover { text-decoration: underline; }
.chat-error {
  flex: none;
  align-self: center;
  max-width: min(880px, 90%);
  overflow-wrap: anywhere;
  margin: 0;
  padding: 7px 14px;
  border-radius: 12px;
  background: var(--sev-bg);
  color: var(--sev);
  font-size: 13px;
  text-align: center;
}
.work-dock {
  flex: none;
  width: 0;
  min-width: 0;
  overflow: hidden;
  visibility: hidden;
  border-left: 1px solid rgba(187, 188, 203, 0.09);
}

.work-edge {
  flex: none; width: 26px; align-self: stretch; margin: 8px 6px 8px 0;
  border: 1px solid var(--line); border-radius: 8px; background: var(--panel);
  color: var(--txt-3); font-size: 12px; writing-mode: vertical-rl; letter-spacing: 2px;
  cursor: pointer;
}
.work-edge:hover { color: var(--txt); border-color: var(--acc); }
.work-edge.live { color: var(--acc); border-color: var(--acc); }

@media (max-width: 900px) {
  .chat-top { padding: 0 12px; }

}
</style>
