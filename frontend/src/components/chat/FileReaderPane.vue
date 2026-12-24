<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { abnormal, fileKind, fragments, resolveLines, rowHeight, visibleLines, type ReaderState, type ReaderTarget } from './fileReader'

const props = defineProps<{ file: File; text?: string; target?: ReaderTarget; active: boolean; state?: ReaderState }>()
const PdfReader = defineAsyncComponent(() => import('./FileReaderPdf.vue'))
const kind = computed(() => fileKind(props.file))
const WordReader = defineAsyncComponent(() => import('./WordReader.vue'))
const ExcelReader = defineAsyncComponent(() => import('./ExcelReader.vue'))
const isWord = computed(() => /\.docx$/i.test(props.file.name) || props.file.type.includes('wordprocessingml'))
const isExcel = computed(() => /\.xls[mx]$/i.test(props.file.name) || /spreadsheetml/i.test(props.file.type))
const isText = computed(() => !isWord.value && !isExcel.value && kind.value !== 'image' && kind.value !== 'pdf')
const viewport = ref<HTMLElement>()
const lines = shallowRef<string[]>([])
const loading = ref(false)
const error = ref('')
const notice = ref('')
const selected = ref<{ start?: number; end?: number }>({})
const query = ref('')
const search = ref('')
const hits = shallowRef<number[]>([])
const current = ref(0)
const imageUrl = ref('')
const scale = ref(1)
const rotation = ref(0)
const x = ref(0)
const y = ref(0)
let drag: { id: number; x: number; y: number } | undefined
function resetImage() {
  scale.value = 1
  rotation.value = x.value = y.value = 0
  drag = undefined
}
function beginDrag(e: PointerEvent) {
  if (!e.isPrimary || e.button !== 0) return
  ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
  drag = { id: e.pointerId, x: e.clientX - x.value, y: e.clientY - y.value }
}
function pan(e: PointerEvent) {
  if (drag?.id !== e.pointerId) return
  x.value = e.clientX - drag.x
  y.value = e.clientY - drag.y
}
function zoom(delta: number) {
  scale.value = Math.max(0.1, Math.min(8, scale.value + delta))
}

const top = ref(0)
const height = ref(500)
const first = computed(() => visibleLines(top.value, height.value).first)
const end = computed(() => visibleLines(top.value, height.value).end)
const rows = computed(() => {
  const start = first.value
  return lines.value.slice(start, end.value).map((text, i) => ({
    n: start + i + 1, abnormal: abnormal(text), parts: fragments(text, search.value),
  }))
})
function measure() {
  const el = viewport.value
  if (!props.active || !el?.clientHeight) return
  height.value = el.clientHeight
  top.value = el.scrollTop
}
let observer: ResizeObserver | undefined
onMounted(() => {
  if (typeof ResizeObserver === 'undefined') return
  observer = new ResizeObserver(measure)
  if (viewport.value) observer.observe(viewport.value)
})
onBeforeUnmount(() => {
  observer?.disconnect()
  if (props.state && !isWord.value && kind.value !== 'pdf') Object.assign(props.state, {
    top: viewport.value?.scrollTop, left: viewport.value?.scrollLeft, applied, query: query.value,
    zoom: scale.value, rotation: rotation.value, x: x.value, y: y.value,
  })
})
function goTo(line: number) {
  const el = viewport.value
  if (!el) return
  el.scrollTop = Math.max(0, (line - 1) * rowHeight - el.clientHeight / 3)
  el.scrollLeft = 0
  top.value = el.scrollTop
  const row = el.querySelector(`[data-line="${line}"]`)
  if (row) revealHit(row, el)
  else nextTick(() => revealHit(el.querySelector(`[data-line="${line}"]`), el))
}
function revealHit(row: Element | null, el: HTMLElement) {
  const match = row?.querySelector<HTMLElement>('.match')
  if (match && match.offsetLeft > el.clientWidth - 60) el.scrollLeft = match.offsetLeft - 100
}
function find(direction: number) {
  if (query.value !== search.value) {
    search.value = query.value
    const needle = search.value.toLowerCase()
    const results: number[] = []
    if (needle) lines.value.forEach((line, i) => { if (line.toLowerCase().includes(needle)) results.push(i + 1) })
    hits.value = results
    current.value = direction > 0 ? 0 : Math.max(0, results.length - 1)
    selected.value = {}
    notice.value = ''
  } else if (hits.value.length) {
    current.value = (current.value + direction + hits.value.length) % hits.value.length
  }
  const line = hits.value[current.value]
  if (line) {
    selected.value = { start: line, end: line }
    nextTick(() => goTo(line))
  }
}
function clearSearch() {
  query.value = search.value = ''
  current.value = 0
  hits.value = []
  selected.value = {}
}

let applied: number | undefined
function locate() {
  const target = props.target
  if (!props.active || !target || target.nonce === applied || loading.value || kind.value === 'pdf') return
  applied = target.nonce
  clearSearch()
  if (kind.value === 'image') {
    notice.value = '未能精确定位原文，仅展示原图。'
    return
  }
  const range = resolveLines(lines.value, target, kind.value !== 'text')
  notice.value = range.message
  if (range.start) {
    selected.value = range
    goTo(range.start)
  }
}
watch([() => props.active, () => props.target?.nonce], () => { measure(); locate() }, { flush: 'post' })
watch([() => props.file, () => kind.value === 'office' || kind.value === 'unknown' ? props.text : undefined],
  async ([file, text], _, onCleanup) => {
    let stale = false
    const url = kind.value === 'image' ? URL.createObjectURL(file) : ''
    onCleanup(() => { stale = true; if (url) URL.revokeObjectURL(url) })
    imageUrl.value = url
    resetImage()
    clearSearch()
    error.value = notice.value = ''
    lines.value = []
    top.value = 0
    applied = undefined
    loading.value = true
    try {
      if (isText.value) {
        const source = kind.value === 'text' ? await file.text() : text
        if (stale) return
        if (source) lines.value = source.split(/\r\n?|\n/)
        else if (kind.value === 'text') error.value = '文件内容为空。'
      }
    } catch {
      if (!stale) error.value = '读取正文失败，请重新打开文件。'
    } finally {
      if (!stale) {
        loading.value = false
        await nextTick()
        if (!stale) {
          const state = props.state
          if (state && viewport.value) {
            viewport.value.scrollTop = state.top ?? 0
            viewport.value.scrollLeft = state.left ?? 0
            applied = state.applied
            query.value = state.query ?? ''
            scale.value = state.zoom ?? 1
            rotation.value = state.rotation ?? 0
            x.value = state.x ?? 0
            y.value = state.y ?? 0
          }
          measure()
          locate()
        }
      }
    }
  }, { immediate: true })
</script>

<template>
  <section class="file-reader" :aria-label="file.name">
    <PdfReader v-if="kind === 'pdf'" :file="file" :state="state" :target="target" :active="active" />
    <WordReader v-else-if="isWord" :file="file" :text="text" :state="state" :target="target" :active="active" />
    <ExcelReader v-else-if="isExcel" :file="file" :text="text" :state="state" :target="target" :active="active" />
    <template v-else>
      <p v-if="kind === 'office' || kind === 'unknown'" class="reader-note">
        {{ kind === 'office' ? '暂不支持原版式预览。' : '此格式暂不支持原样预览。' }}
        {{ lines.length ? '以下为已有解析正文，可下载原件。' : '暂无解析正文，请下载原件查看。' }}
      </p>
      <div v-if="kind === 'image'" class="reader-tools">
        <button :disabled="scale <= 0.1" aria-label="缩小图片" @click="zoom(-0.25)">−</button>
        <span>{{ Math.round(scale * 100) }}%</span>
        <button :disabled="scale >= 8" aria-label="放大图片" @click="zoom(0.25)">+</button>
        <button @click="rotation += 90">旋转</button>
        <button @click="resetImage">复位</button>
      </div>
      <form v-else-if="lines.length" class="reader-tools" @submit.prevent="find(1)">
        <input v-model="query" type="search" aria-label="查找正文" placeholder="查找正文" @keydown.shift.enter.prevent="find(-1)" @input="!($event.target as HTMLInputElement).value && clearSearch()" />
        <span aria-live="polite">{{ search ? (hits.length ? `${current + 1}/${hits.length}` : '未找到') : `${lines.length} 行` }}</span>
        <button type="button" :disabled="!query" @click="find(-1)">上一行</button>
        <button :disabled="!query">下一行</button>
      </form>
      <p v-if="loading || error || notice" class="reader-note" role="status">{{ loading ? '正在读取…' : error || notice }}</p>
      <div ref="viewport" class="reader-viewport" :class="{ photo: kind === 'image' }" tabindex="0" @scroll="measure">
        <div v-if="kind === 'image'" class="photo-stage" @pointerdown="beginDrag" @pointermove="pan" @lostpointercapture="drag = undefined" @wheel.prevent="zoom($event.deltaY < 0 ? 0.1 : -0.1)">
          <img :key="imageUrl" :src="imageUrl" :alt="file.name" draggable="false" :style="{ transform: `translate(${x}px, ${y}px) rotate(${rotation}deg) scale(${scale})` }" @error="error = '浏览器无法解码此图片，请下载原件。'" />
        </div>
        <div v-else class="line-sheet" :style="{ height: `${lines.length * rowHeight}px`, '--row': `${rowHeight}px` }">
          <div :style="{ transform: `translateY(${first * rowHeight}px)` }">
            <div v-for="row in rows" :key="row.n" :data-line="row.n" class="source-line"
              :class="{ abnormal: row.abnormal, selected: row.n >= (selected.start ?? Infinity) && row.n <= (selected.end ?? 0) }">
              <span class="gutter" :title="row.abnormal ? '异常行' : undefined">{{ row.abnormal ? '! ' : '' }}{{ row.n }}</span><span v-for="(part, i) in row.parts" :key="i" :class="part.kind">{{ part.text }}</span>
            </div>
          </div>
        </div>
      </div>
    </template>
  </section>
</template>

<style scoped>
.file-reader { display:flex; flex-direction:column; flex:1; min-height:0; min-width:0; container-type:inline-size; color:var(--text); background:var(--surface); font-size:13px; overflow:hidden; font-variant-numeric:tabular-nums }
.file-reader :deep(.reader-tools) { display:flex;align-items:center;gap:4px;flex-wrap:wrap;padding:5px 8px;min-height:44px;flex:none;border-bottom:1px solid var(--line);background:var(--surface-muted);color:var(--text-secondary) }
.file-reader :deep(.reader-tools :is(button,input,select)) { border:1px solid var(--line); border-radius:6px;background:var(--surface);color:inherit;padding:4px 7px; min-height:32px;font:inherit }
.file-reader :deep(.reader-tools button) {background:transparent;border-color:transparent;min-width:32px;display:inline-flex;align-items:center;justify-content:center}
.file-reader :deep(.reader-tools button:not(:disabled):hover),.file-reader :deep(button[aria-pressed=true]) { cursor:pointer; color:var(--brand-text); background:var(--brand-soft) }
.file-reader :deep(.reader-tools button:disabled) { opacity:.45 }
.file-reader :deep(.reader-tools input[type=search]) { flex:1; min-width:80px; width:120px }
.file-reader :deep(.reader-note) { margin:0; padding:8px 12px; color:var(--text-secondary); background:var(--surface-muted); line-height:1.6 }
.file-reader :deep(:focus-visible){outline:2px solid var(--focus);outline-offset:-2px}
@media(pointer:coarse){.file-reader :deep(.reader-tools button){min-width:40px;min-height:40px}}
.reader-viewport { overflow:auto; flex:1; min-height:0; overscroll-behavior:contain; position:relative }
.photo { overflow:hidden;background:var(--workspace-canvas);padding:16px }
.photo-stage { width:100%; height:100%; display:grid; place-items:center; grid-template:100% / 100%; cursor:grab; touch-action:none; user-select:none }
.photo-stage:active { cursor:grabbing }
.photo-stage img { max-width:100%; max-height:100%; pointer-events:none }
.line-sheet { min-width:100%; width:max-content; font:13px/var(--row) Consolas,monospace; tab-size:4; user-select:text }
.source-line { height:var(--row); white-space:pre; padding-right:20px }
.gutter { display:inline-block; text-align:right; position:sticky; left:0; width:10ch; padding-right:1ch; margin-right:1ch; color:var(--text-muted); background:var(--surface-muted); user-select:none }
.abnormal .gutter { color:var(--danger); background:var(--sev-bg) }
.abnormal { background:color-mix(in srgb,var(--danger) 7%,transparent) }
.selected { background:color-mix(in srgb,var(--brand) 19%,transparent); box-shadow:inset 0 -1px var(--brand) }
.keyword { color:var(--brand); font-weight:600 }.string { color:var(--success) }.comment { color:var(--text-muted) }.number { color:var(--warning) }
.match { background:#ffe08b; color:#282010 }
</style>
