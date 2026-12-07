<script setup lang="ts">
/* 智能问答：会话轨 + 对话流 + 运行工作区
 * M2-FE-01/03：流式输出 / 事实卡 / 引用 / 候选 / 取消 / 断线续传
 * 会话列表与历史消息均来自真实接口；工作区只展示本轮真实运行数据。 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { getToken, makeRequestId, request } from '@/api/client'
import {
  cancelRun as cancelRunApi,
  fetchConversationMessages,
  fetchConversations,
  selectCandidateSet,
  type AdminRow,
} from '@/api/endpoints'
import WorkspacePanel from '@/components/layout/WorkspacePanel.vue'
import MessageStream from '@/components/chat/MessageStream.vue'
import Composer from '@/components/chat/Composer.vue'
import RunDrawer from '@/components/chat/RunDrawer.vue'
import AppIcon from '@/components/icons/AppIcon.vue'
import { useSessionStore } from '@/stores/session'
import { useIncidentStore } from '@/stores/incident'
import { subscribeSse, type SseHandle } from '@/composables/useSse'

const session = useSessionStore()
const incident = useIncidentStore()
const runDrawerOpen = ref(false)
const useMock = (import.meta.env.VITE_USE_MOCK ?? 'false').toLowerCase() === 'true'
const error = ref('')
const submitting = ref(false)
const resuming = ref(false)
const disconnected = ref(false)
const conversations = ref<AdminRow[]>([])
const activeConversation = ref<string | null>(null)
const loadingHistory = ref(false)
const railCollapsed = ref(false)
const workHidden = ref(false)
let handle: SseHandle | null = null
let subscribeGen = 0

const hasWork = computed(() => Boolean(session.factCard || session.runNodes.length || session.messages.some((m) => m.parts.some((p) => p.kind === 'ai' && p.citations?.length))))

const runText = computed(() => ({
  idle: '待开始', running: '分析中', completed: '已完成', failed: '失败', canceled: '已取消',
}[session.runStatus]))

async function loadConversations() {
  if (!getToken()) return
  try {
    const page = await fetchConversations(1, 14)
    conversations.value = page.items
  } catch { /* 列表失败不阻塞对话 */ }
}

async function openConversation(id: string) {
  if (loadingHistory.value || session.runStatus === 'running') return
  loadingHistory.value = true
  error.value = ''
  try {
    const rows = await fetchConversationMessages(id, 60)
    const ordered = [...rows].reverse()
    session.loadHistory(id, ordered.map((r) => ({
      role: String(r.role ?? ''),
      content: String(r.content ?? ''),
      citations: (r.citations as never) ?? [],
    })))
    activeConversation.value = id
    workHidden.value = false
  } catch (e) {
    error.value = e instanceof Error ? e.message : '无法读取历史会话'
  } finally {
    loadingHistory.value = false
  }
}

function newConversation() {
  session.reset()
  activeConversation.value = null
  workHidden.value = false
  error.value = ''
}

function shortId(id: string): string {
  return id.length > 12 ? `${id.slice(-10)}` : id
}
function when(value: unknown): string {
  const raw = String(value ?? '')
  if (!raw) return ''
  const d = new Date(raw)
  if (Number.isNaN(d.getTime())) return raw.slice(0, 16)
  return `${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

onMounted(() => {
  void loadConversations()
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
onUnmounted(() => handle?.close())

watch(() => session.runStatus, (status) => {
  if (status === 'completed' || status === 'failed' || status === 'canceled') void loadConversations()
})

async function onSend(text: string) {
  workHidden.value = false
  if (!useMock) {
    if (submitting.value || session.runStatus === 'running') return
    error.value = ''
    submitting.value = true
    try {
      const result = await request<{ runId: string; conversationId: string }>('/api/v1/assistants/default/messages', {
        method: 'POST',
        body: { message: text, clientMessageId: makeRequestId(), conversationId: session.sessionId ?? undefined },
      })
      if (!result.runId) throw new Error('无法读取运行标识')
      session.sessionId = result.conversationId
      activeConversation.value = result.conversationId
      session.sendUser(text)
      subscribeRun(result.runId)
    } catch (err) {
      error.value = err instanceof Error ? err.message : '无法发送消息'
    } finally {
      submitting.value = false
    }
    return
  }
  handle?.close()
  session.reset()
  session.sendUser(text)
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
  workHidden.value = false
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
    <aside class="session-rail" :class="{ 'is-collapsed': railCollapsed }">
      <div class="sr-head">
        <span class="sr-title">会话</span>
        <button class="icon-btn" type="button" title="收起会话栏" @click="railCollapsed = !railCollapsed">
          <AppIcon :name="railCollapsed ? 'chevronRight' : 'chevronLeft'" :size="14" />
        </button>
      </div>
      <button class="sr-new" type="button" @click="newConversation">
        <AppIcon name="plus" :size="15" /><span>新建对话</span>
      </button>
      <div class="sr-scroll">
        <div class="sr-label">最近会话</div>
        <button
          v-for="c in conversations"
          :key="String(c.conversationId)"
          class="sr-item"
          :class="{ 'is-on': activeConversation === String(c.conversationId) }"
          type="button"
          :title="String(c.conversationId)"
          @click="openConversation(String(c.conversationId))"
        >
          <span class="sr-dot" />
          <span class="sr-body">
            <span class="sr-name mono">会话 {{ shortId(String(c.conversationId)) }}</span>
            <span class="sr-time">{{ when(c.lastActiveAt ?? c.createdAt) }}</span>
          </span>
        </button>
        <p v-if="!conversations.length" class="sr-empty">还没有会话，发一句话开始</p>
      </div>
      <div class="sr-foot">
        <span class="mono">SESSION · {{ activeConversation ? shortId(activeConversation) : 'NEW' }}</span>
      </div>
    </aside>

    <section class="chat-main">
      <header class="chat-top">
        <div class="ct-title">
          <span class="ct-name">{{ activeConversation ? `会话 ${shortId(activeConversation)}` : '新会话' }}</span>
          <span class="ct-run" :class="`is-${session.runStatus}`"><i />{{ runText }}</span>
          <span v-if="session.connectionState === 'retrying'" class="ct-conn">连接中断，正在续传…</span>
          <span v-else-if="disconnected" class="ct-conn warn">连接已断开</span>
        </div>
        <div class="ct-actions">
          <button v-if="disconnected && session.runStatus === 'running'" class="ghost-btn" :disabled="resuming" @click="resumeRun">
            {{ resuming ? '连接中…' : '继续接收' }}
          </button>
          <button class="ghost-btn" @click="runDrawerOpen = true">运行详情</button>
          <button v-if="session.runStatus === 'running'" class="ghost-btn danger" :disabled="session.cancelRequested" @click="cancelRun">
            {{ session.cancelRequested ? '正在停止…' : '取消' }}
          </button>
        </div>
      </header>

      <MessageStream @select-candidate="selectCandidate" @suggest="onSend" />
      <p v-if="error" role="alert" class="chat-error">{{ error }}</p>
      <RunDrawer v-model:open="runDrawerOpen" :run-id="session.runId" />
      <Composer
        :disabled="session.runStatus === 'running' || submitting"
        :busy="session.runStatus === 'running'"
        @send="onSend"
        @stop="cancelRun"
      />
    </section>

    <WorkspacePanel v-if="hasWork && !workHidden" @collapse="workHidden = true" />
  </div>
</template>

<style scoped>
.chat-shell { height: 100%; flex: 1; min-height: 0; display: grid; grid-template-columns: 236px minmax(0, 1fr) auto; }
.session-rail {
  display: flex; flex-direction: column; min-height: 0;
  border-right: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.012);
}
.session-rail.is-collapsed { width: 0; overflow: hidden; border: 0; }
.sr-head { height: 44px; flex: none; display: flex; align-items: center; justify-content: space-between; padding: 0 10px 0 14px; }
.sr-title { font-size: 11px; font-weight: 650; letter-spacing: 0.1em; color: var(--txt-3); }
.sr-new {
  margin: 2px 10px 10px; height: 34px; display: flex; align-items: center; gap: 8px; padding: 0 11px;
  border-radius: 10px; border: 1px solid var(--glass-line); background: rgba(255, 255, 255, 0.05);
  color: var(--txt); font-size: 12px; font-weight: 600;
}
.sr-new:hover { background: rgba(255, 255, 255, 0.08); }
.sr-scroll { flex: 1; min-height: 0; overflow-y: auto; padding: 0 8px 10px; }
.sr-label { padding: 8px 8px 6px; font-size: 10px; letter-spacing: 0.08em; color: var(--txt-3); }
.sr-item {
  display: flex; align-items: center; gap: 8px; width: 100%; padding: 8px 9px; margin-bottom: 2px;
  border: 1px solid transparent; border-radius: 10px; background: transparent; text-align: left;
}
.sr-item:hover { background: rgba(255, 255, 255, 0.04); }
.sr-item.is-on { background: rgba(76, 141, 255, 0.12); border-color: rgba(76, 141, 255, 0.22); }
.sr-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--txt-3); flex: none; }
.sr-item.is-on .sr-dot { background: var(--acc); box-shadow: 0 0 0 3px rgba(76, 141, 255, 0.16); }
.sr-body { min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.sr-name { font-size: 11px; color: var(--txt-2); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.sr-item.is-on .sr-name { color: var(--txt); }
.sr-time { font-size: 10px; color: var(--txt-3); }
.sr-empty { padding: 14px 10px; font-size: 11px; line-height: 1.6; color: var(--txt-3); }
.sr-foot { flex: none; padding: 10px 14px; border-top: 1px solid var(--line); font-size: 9.5px; letter-spacing: 0.1em; color: var(--txt-3); }

.chat-main { min-width: 0; min-height: 0; display: flex; flex-direction: column; }
.chat-top {
  flex: none; height: 44px; display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 0 18px; border-bottom: 1px solid var(--line);
}
.ct-title { display: flex; align-items: center; gap: 10px; min-width: 0; }
.ct-name { font-size: 12.5px; font-weight: 620; color: var(--txt); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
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
.ghost-btn.danger:hover { color: var(--sev); border-color: rgba(255, 90, 80, 0.3); }
.ghost-btn:disabled { opacity: 0.5; }
.chat-error { margin: 0; padding: 6px 20px; color: var(--sev); font-size: 11.5px; }

@media (max-width: 1280px) {
  .chat-shell { grid-template-columns: 208px minmax(0, 1fr) auto; }
}
@media (max-width: 1100px) {
  .session-rail { display: none; }
  .chat-shell { grid-template-columns: minmax(0, 1fr) auto; }
}
@media (max-width: 900px) {
  .chat-shell { grid-template-columns: minmax(0, 1fr); }
  .chat-top { padding: 0 12px; }
}
</style>
