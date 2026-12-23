<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch, type Ref } from 'vue'
import { Plus, Send, Square } from 'lucide-vue-next'
import { accept, useAttachmentQueue, type PreparedAttachment } from '@/composables/attachmentQueue'
import AttachmentCard from './AttachmentCard.vue'

const props = defineProps<{ disabled?: boolean; busy?: boolean; centered?: boolean; previewOnly?: boolean; draftKey?: string }>()
const emit = defineEmits<{
  send: [text: string, attachments: PreparedAttachment[], accepted: () => void]
  stop: []
  preview: [file: File, text?: string]
}>()
const box = ref<HTMLTextAreaElement>()
const picker = ref<HTMLInputElement>()
const multiline = ref(false)
const dragging = ref(false)
const locked = computed(() => props.disabled || props.busy)
const drafts = new Map<string, { text: Ref<string>; queue: ReturnType<typeof useAttachmentQueue> }>()
const current = computed(() => {
  const key = props.draftKey ?? 'new'
  let entry = drafts.get(key)
  if (!entry) {
    entry = { text: ref(''), queue: useAttachmentQueue() }
    drafts.set(key, entry)
  }
  return entry
})
const draft = computed({ get: () => current.value.text.value ?? '', set: (value: string) => { current.value.text.value = value } })
const queue = computed(() => current.value.queue)
const items = computed(() => queue.value.items)
const blocker = computed(() => queue.value.blocker.value)
const canSend = computed(() => !locked.value && !blocker.value && !!(draft.value.trim() || items.value.length))
const expanded = computed(() => items.value.length > 0 || multiline.value || !!queue.value.warning.value)

// Measure the compact width even while expanded, so wrapping cannot oscillate between layouts.
function grow() {
  const el = box.value
  if (!el) return
  el.style.height = '0px'
  el.style.overflowY = 'hidden'
  if (!items.value.length) {
    el.classList.add('measure')
    multiline.value = !!draft.value && el.scrollHeight > 25
    el.classList.remove('measure')
  } else multiline.value = false
  el.style.height = `${draft.value ? el.scrollHeight : 24}px`
  el.style.overflowY = 'auto'
}
let observer: ResizeObserver | undefined
onMounted(() => {
  if (box.value && typeof ResizeObserver !== 'undefined') {
    let width = -1
    observer = new ResizeObserver(([entry]) => {
      if (entry.contentRect.width !== width) { width = entry.contentRect.width; grow() }
    })
    observer.observe(box.value)
  }
  grow()
})
watch([current, draft, () => items.value.length], grow, { flush: 'post' })
onBeforeUnmount(() => {
  observer?.disconnect()
  drafts.forEach(d => d.queue.clear())
  drafts.clear()
})
function submit() {
  if (!canSend.value) return
  const entry = current.value, original = draft.value, snapshot = entry.queue.items.slice()
  emit('send', original.trim(), entry.queue.prepared.value.slice(), () => {
    if (entry.text.value === original) entry.text.value = ''
    snapshot.forEach(entry.queue.remove)
  })
}
function onKey(e: KeyboardEvent) {
  if (e.key !== 'Enter' || e.shiftKey || e.isComposing || e.keyCode === 229) return
  e.preventDefault()
  if (!e.repeat) submit()
}
function enqueue(files: Iterable<File>) {
  if (locked.value) return
  if (props.previewOnly) {
    for (const file of files) emit('preview', file)
  } else queue.value.add(files)
}
function pick(e: Event) {
  const input = e.target as HTMLInputElement
  if (input.files) enqueue(input.files)
  input.value = ''
  void nextTick(() => box.value?.focus())
}
function paste(e: ClipboardEvent) {
  if (locked.value || !e.clipboardData) return
  const images = Array.from(e.clipboardData.files).filter(f => f.type.startsWith('image/'))
  if (!images.length) return
  if (!e.clipboardData.getData('text/plain')) e.preventDefault()
  enqueue(images)
}
function drop(e: DragEvent) {
  dragging.value = false
  if (!e.dataTransfer?.files.length) return
  e.preventDefault()
  enqueue(e.dataTransfer.files)
}
</script>

<template>
  <div class="composer" :class="{ centered }">
    <div class="input-bar" :class="{ expanded, dragging, attached: items.length }" @paste="paste"
      @dragover.prevent="dragging = !locked && !!$event.dataTransfer?.types.includes('Files')"
      @dragleave="dragging = false" @drop="drop">
      <div v-if="items.length" class="files" aria-label="待发送附件">
        <AttachmentCard v-for="i in items" :key="i.id" :name="i.file.name" :size="i.file.size" removable
          :disabled="locked" :can-preview="i.retryable !== false" :error="i.error" :retryable="i.retryable !== false"
          :status="i.phase === '上传中' || i.phase === '解析中' ? i.phase : ''" :truncated="i.truncated"
          :uploading="i.phase === '上传中'" :percent="i.percent" @remove="queue.remove(i)" @retry="queue.retry(i)"
          @preview="emit('preview', i.file, i.parts.find(p => p.text)?.text)" />
      </div>
      <div v-if="queue.warning.value || blocker" class="notice" role="status">
        {{ queue.warning.value || blocker }}
      </div>
      <input ref="picker" type="file" hidden multiple :accept="accept" @change="pick" />
      <button class="plus" type="button" aria-label="上传文件" :disabled="locked" title="上传文件（最多 6 个，每个不超过 20 MB）" @click="picker?.click()"><Plus :size="18" /></button>
      <textarea ref="box" v-model="draft" rows="1" :disabled="locked" aria-label="向智能运维助手提问"
        :placeholder="centered ? '输入问题，或上传文件进行分析…' : '继续提问，或上传文件进行分析…'" @keydown="onKey" />
      <button v-if="busy" type="button" class="go" aria-label="停止本次运行" title="停止本次运行" @click="emit('stop')"><Square :size="14" fill="currentColor" /></button>
      <button v-else type="button" class="go" aria-label="发送" :title="blocker || '发送 (Enter)'" :disabled="!canSend" @click="submit"><Send :size="18" /></button>
    </div>
  </div>
</template>

<style scoped>
.composer {
  flex: none; min-width: 0; padding: 12px var(--chat-gutter, 24px) max(16px, env(safe-area-inset-bottom));
}
.centered { margin-bottom: auto }
.input-bar {
  --plus-size: 38px; --send-size: 44px; --gap: 12px;
  display: grid; grid-template-columns: var(--plus-size) minmax(0, 1fr) var(--send-size);
  grid-template-areas: 'plus text send'; align-items: center; gap: 8px var(--gap);
  box-sizing: border-box; width: 100%; min-width: 0; max-width: var(--chat-content-max, 880px); min-height: 64px;
  margin-inline: auto; padding: 12px; border: 1px solid var(--line-strong); border-radius: 18px;
  background: var(--surface, var(--ink-surface)); box-shadow: var(--shadow-card); transition: border-color 120ms, box-shadow 120ms;
}
.input-bar.expanded { grid-template-areas: 'files files files' 'notice notice notice' 'text text text' 'plus . send'; row-gap: 0 }
.input-bar:focus-within, .input-bar.dragging { border-color: var(--focus); box-shadow: 0 0 0 2px color-mix(in srgb, var(--focus) 15%, transparent) }
.input-bar.dragging { background: var(--surface-muted) }
.files { grid-area: files; display: flex; gap: 8px; align-items: start; padding: 2px 2px 8px; overflow: auto; max-height: 110px; scrollbar-width: thin }
.notice { grid-area: notice; color: var(--text-secondary, var(--txt-2)); font-size: 12px; line-height: 18px; margin: 0 4px 4px }
.composer .input-bar textarea {
  display: block; grid-area: text; width: 100%; min-width: 0; min-height: 24px; max-height: 160px;
  margin: 0; padding: 0; color: var(--text, var(--txt)); font: 15px/24px var(--font-ui, sans-serif);
  resize: none; outline: none; border: none; background: transparent; box-shadow: none; scrollbar-width: thin;
}
.composer .expanded textarea { margin-bottom: 8px }
.composer .attached textarea { max-height: 72px }
.composer .expanded textarea.measure { width: calc(100% - var(--plus-size) - var(--send-size) - 2 * var(--gap)) }
.composer .input-bar textarea::placeholder { color: var(--text-muted, var(--txt-3)); white-space: nowrap; text-overflow: ellipsis }
.plus, .go {
  display: inline-grid; place-items: center; height: var(--plus-size); padding: 0; border: none; border-radius: 999px;
  cursor: pointer; transition: background-color 120ms, transform 120ms;
}
.plus { grid-area: plus; color: var(--text-secondary, var(--txt-2)); background: var(--surface-muted, var(--panel-2)) }
.plus:enabled:hover { color: var(--brand); background: var(--brand-soft) }
.go { grid-area: send; height: 36px; background: var(--brand-solid, #1552c9); color: white }
.go:enabled:hover { background: color-mix(in srgb, var(--brand-solid) 90%, black) }
.plus:focus-visible, .go:focus-visible { outline: 2px solid var(--focus); outline-offset: 2px }
button:disabled { cursor: default; opacity: .5 }
button:enabled:active { transform: scale(.98) }
@media (prefers-reduced-motion: reduce) { .input-bar, button { transition: none } }
@media (max-width: 600px) { .input-bar { --gap: 8px; padding: 10px } }
</style>
