<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import type { Citation } from '@/api/types'
import UserBubble from './UserBubble.vue'
import FactPanel from './FactPanel.vue'
import AiText from './AiText.vue'
import CandidateList from './CandidateList.vue'
import ChatFileCard from './ChatFileCard.vue'
import RunTimeline from './RunTimeline.vue'
import { useSessionStore } from '@/stores/session'
import type { ChatFileItem } from '@/utils/chatFiles'

const session = useSessionStore()
const props = defineProps<{ sending?: boolean; downloadingFileId?: string }>()
watch(() => props.sending, value => { if (value) void nextTick(latest) })
/** Item69：失败/降级死卡片不渲染，失败说明由正文内联文字承载。 */
function visibleFiles(files: ChatFileItem[]) {
  return files.filter(file => file.status !== 'failed')
}
const emit = defineEmits<{
  selectCandidate: [setId: string, index: number]
  cite: [source: Citation]
  locate: [messageId: string, file: string, line: number]
  previewFile: [file: ChatFileItem]
  downloadFile: [file: ChatFileItem]
  fileError: [message: string]
}>()
type Row = typeof session.messages[number]
// One visual turn per run, preserving individual message IDs for files and citations.
const turns = computed(() => {
  const groups: Row[][] = []
  for (const row of session.messages) {
    const last = groups.at(-1)
    if (!last || row.timeline || row.parts[0]?.kind === 'user' || last[0].parts[0]?.kind === 'user') groups.push([row])
    else last.push(row)
  }
  return groups
})
function clock(row: Row) {
  const t = row.timeline?.start ?? Date.parse(row.createdAt ?? '')
  return Number.isFinite(t) ? new Date(t).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false }) : ''
}
const stream = ref<HTMLElement>()
const content = ref<HTMLElement>()
const following = ref(true)
function track() {
  const el = stream.value
  if (el) following.value = el.scrollHeight - el.scrollTop - el.clientHeight <= 80
}
function latest() {
  following.value = true
  if (stream.value) stream.value.scrollTop = stream.value.scrollHeight
}
let observer: ResizeObserver | undefined
onMounted(() => {
  latest()
  observer = new ResizeObserver(() => { if (following.value) latest(); else track() })
  if (content.value) observer.observe(content.value)
  if (stream.value) observer.observe(stream.value)
})
onUnmounted(() => observer?.disconnect())
watch([() => session.sessionId, () => session.messages.length], ([id], [old]) => {
  const row = session.messages.at(-1)
  if (id !== old || row?.timeline || row?.parts[0]?.kind === 'user') void nextTick(latest)
})
</script>
<template>
  <div ref="stream" class="stream" :class="{ 'is-empty': !sending && !turns.length }" role="log" aria-live="polite" @scroll.passive="track">
    <div ref="content" class="stream-body">
      <template v-for="rows in turns" :key="rows[0].id">
        <UserBubble v-if="rows[0].parts[0]?.kind === 'user'" :message-id="rows[0].id" :server-id="rows[0].serverId" v-bind="rows[0].parts[0]" />
        <article v-else class="assistant-turn">
          <img src="/ops-logo.png" alt="" width="38" height="38" />
          <div class="answer">
            <div class="byline">智能运维助手 <time>{{ clock(rows[0]) }}</time></div>
            <template v-for="msg in rows" :key="msg.id">
              <RunTimeline v-if="msg.timeline" :run="msg.timeline" :connection="session.connectionState" :canceling="session.cancelRequested" />
              <template v-for="(part, i) in msg.parts" :key="i">
                <FactPanel v-if="part.kind === 'facts'" :card="part.card" />
                <AiText v-else-if="part.kind === 'ai' && (part.text || part.citations.length)" :text="part.text" :streaming="part.streaming" :citations="part.citations"
                  @cite="emit('cite', $event)" @locate="(file,line) => emit('locate',msg.id,file,line)"
                  @download-error="emit('fileError', $event)" />
                <CandidateList v-else-if="part.kind === 'candidates'" :set="part.set" :chosen-index="part.chosenIndex" :remain-ms="part.remainMs"
                  @select="(id,index) => emit('selectCandidate',id,index)" />
                <div v-else-if="part.kind === 'files' && visibleFiles(part.files).length" class="file-cards">
                  <ChatFileCard v-for="file in visibleFiles(part.files)" :key="file.id" :file="file"
                    :downloading="downloadingFileId === file.id" @preview="emit('previewFile', $event)" @download="emit('downloadFile', $event)" />
                </div>
              </template>
            </template>
          </div>
        </article>
      </template>
      <p v-if="session.runNotice" role="status" class="run-notice" :class="session.runNoticeTone">{{session.runNotice}}</p>
      <slot v-if="sending" name="pending" />
      <div v-if="!sending && !turns.length && session.runStatus !== 'running'" class="welcome"><slot name="welcome" /></div>
    </div>
    <button v-if="!following && turns.length" class="latest" @click="latest">↓ 回到最新消息</button>
  </div>
</template>
<style scoped>
.stream{flex:1;min-height:0;min-width:0;overflow:auto;overscroll-behavior:contain;padding:20px var(--chat-gutter,24px);color:var(--text)}
.stream.is-empty{flex:none;margin-top:auto;padding-block:16px;overflow:visible}
.stream-body{display:flex;flex-direction:column;gap:24px;width:100%;max-width:var(--chat-content-max,880px);margin-inline:auto;container:messages / inline-size}
.assistant-turn{display:grid;grid-template-columns:38px minmax(0,1fr);gap:12px;align-items:start;padding-right:44px}
.assistant-turn img{object-fit:contain;background:var(--surface-muted);border:1px solid var(--line);border-radius:50%;padding:4px}
.answer{min-width:0;display:grid;grid-template-columns:minmax(0,1fr);gap:18px}
.byline{display:flex;align-items:center;gap:12px;font-size:14px;font-weight:650;line-height:24px;margin-bottom:-8px}
time{font-size:12px;font-variant-numeric:tabular-nums;color:var(--text-muted);font-weight:400}
.file-cards{display:flex;flex-direction:column;align-items:flex-start;gap:8px;min-width:0;max-width:100%}
.run-notice{margin:0;color:var(--text-secondary);font-size:14px;overflow-wrap:anywhere}.warn{color:var(--warning)}.error{color:var(--danger)}
.latest{display:block;position:sticky;bottom:4px;margin:0 auto;border:1px solid var(--line);background:var(--surface);color:var(--brand);padding:8px 14px;border-radius:20px;box-shadow:var(--shadow-card);cursor:pointer}
@container messages (max-width:600px){.assistant-turn{padding-right:0;gap:8px}}
@container messages (max-width:430px){.assistant-turn{position:relative;display:block}.assistant-turn img{position:absolute;inset:0 auto auto 0;width:28px;height:28px}.byline{padding-left:36px;min-height:28px}}
</style>
