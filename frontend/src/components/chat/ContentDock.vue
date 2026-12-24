<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import type { HistoryFile, SavedFile } from '@/composables/conversationFiles'
import { ApiClientError, fetchOriginal, request } from '@/api/client'
import type { Citation } from '@/api/types'
import type { ChatFileItem } from '@/utils/chatFiles'
import { useSessionStore } from '@/stores/session'
import AppIcon from '@/components/icons/AppIcon.vue'
import CitationDetail from './CitationDetail.vue'
import FileReaderPane from './FileReaderPane.vue'
import { splitLayout, type ReaderTarget, type ReaderState } from './fileReader'

type Tab = {
  id: string; name: string; file?: File; text?: string; source?: Citation; target?: ReaderTarget
  hidden?: boolean; error?: string; loading?: boolean; request?: AbortController; locked?: boolean
  history?: HistoryFile; legacy?: boolean
  artifact?: ChatFileItem; loader?: (signal: AbortSignal) => Promise<File>
  state: ReaderState
}
const props = defineProps<{ history?: HistoryFile[]; files?: Array<File | {file: File; text?: string}> }>()
const session = useSessionStore()
const tabs = reactive<Tab[]>([])
const opened = computed(() => tabs.filter(t => !t.hidden))
const visible = ref(false), full = ref(false), current = ref('')
const active = computed(() => opened.value.find(t => t.id === current.value))
const root = ref<HTMLElement>()
const picker = ref<HTMLInputElement>()
function pickLocal(e: Event) {
  const el = e.target as HTMLInputElement
  openFiles(Array.from(el.files ?? []))
  el.value = ''
}
const remaining = ref(0), viewport = ref(window.innerWidth), width = ref(43)
const preference = 'ops.reader.width.v1'
try {
  const saved = Number(localStorage.getItem(preference))
  if (saved >= 30 && saved <= 70) width.value = saved
} catch { /* private browsing */ }
const split = computed(() => splitLayout(remaining.value, width.value, viewport.value))
const modal = computed(() => visible.value && (full.value || split.value.overlay))
let parent: HTMLElement | null = null
let observer: ResizeObserver | undefined
function measure() {
  viewport.value = window.innerWidth
  remaining.value = parent?.clientWidth ?? 0
}
onMounted(() => {
  parent = root.value!.parentElement
  measure()
  observer = new ResizeObserver(measure)
  if (parent) observer.observe(parent)
  window.addEventListener('resize', measure)
})
onBeforeUnmount(() => {
  observer?.disconnect()
  window.removeEventListener('resize', measure)
  reset()
})
function resize(px: number) {
  if (modal.value) return
  const { min, max } = split.value
  width.value = Math.max(min, Math.min(max, px)) * 100 / remaining.value
}
function persist() {
  try { localStorage.setItem(preference, String(width.value)) } catch { /* optional */ }
}
function drag(e: PointerEvent) {
  if (!parent || !(e.currentTarget as HTMLElement).hasPointerCapture(e.pointerId)) return
  resize(parent.getBoundingClientRect().right - e.clientX)
}
function step(n: number) { resize(split.value.size + n); persist() }
const local = computed(() => (props.files ?? []).map(f => f instanceof File ? {file:f,text:undefined} : f)
  .filter((f,i,all) => !tabs.some(t => t.file === f.file) && i === all.findIndex(a => a.file === f.file)))
const sources = computed(() => {
  const unique = new Map<string, Citation>()
  for (const msg of session.messages) for (const p of msg.parts) if (p.kind === 'ai') {
    for (const c of p.citations ?? []) if (c.document_version_id && !tabs.some(t => t.id === `doc-${c.document_version_id}`)) {
      unique.set(String(c.document_version_id), c)
    }
  }
  return [...unique.values()]
})
const historyList = computed(() => (props.history ?? []).filter(h => !tabs.some(t => t.id === h.id)))
const hasFiles = computed(() => Boolean(historyList.value.length || tabs.length || local.value.length || sources.value.length))
let serial = 0
function select(t: Tab) {
  t.hidden = false
  current.value = t.id
  visible.value = true
  if (t.history && !t.file && !t.loading && !t.locked && !t.legacy) void original(t)
  if (t.source && !t.file && !t.loading && !t.locked) void original(t)
  if (t.artifact && !t.file && !t.loading && !t.locked && !t.error) void loadArtifact(t)
  void nextTick(() => root.value?.querySelector('[aria-selected=true]')?.scrollIntoView({block:'nearest',inline:'nearest'}))
}
function add(id: string, name: string, file?: File) {
  const t = reactive<Tab>({ id, name, file, state: {} })
  tabs.push(t)
  return t
}
/** Item72：生成文件走鉴权下载拉取内存 File 后复用阅读区；不跳转对象存储链接。 */
async function loadArtifact(t: Tab) {
  if (!t.loader || t.loading || t.locked) return
  t.error = ''
  const controller = t.request = new AbortController()
  t.loading = true
  try {
    const file = await t.loader(controller.signal)
    if (controller.signal.aborted) return
    t.file = file
    t.text = undefined
    t.legacy = false
  } catch (err) {
    if (controller.signal.aborted) return
    const status = err instanceof ApiClientError ? err.status : 0
    t.locked = status === 401 || status === 403
    if (t.locked) t.file = undefined
    if (t.locked) t.error = '无权预览该文件。'
    else if (status === 404 || status === 410) t.error = '文件不存在或已失效，无法预览。'
    else if (err instanceof Error && !(err instanceof ApiClientError) && err.message) t.error = err.message
    else t.error = '加载文件预览失败，请重试。'
  } finally {
    if (!controller.signal.aborted) t.loading = false
  }
}
function openArtifact(file: ChatFileItem, loader: (signal: AbortSignal) => Promise<File>) {
  const id = `artifact-${file.id}`
  const tab = tabs.find(t => t.id === id) ?? add(id, file.name)
  tab.artifact = file
  tab.loader = loader
  tab.name = file.name
  tab.hidden = false
  if (!tab.file) {
    tab.error = ''
    tab.locked = false
    void loadArtifact(tab)
  }
  select(tab)
}
function preview(file: File, text?: string, target?: Omit<ReaderTarget, 'nonce'>) {
  const tab = tabs.find(t => t.file === file) ?? add(`file-${++serial}`, file.name, file)
  if (text) tab.text = text
  if (target) tab.target = { ...target, nonce: ++serial }
  select(tab)
}
function openHistory(h: HistoryFile, target?: Omit<ReaderTarget, 'nonce'>) {
  const tab = tabs.find(t => t.id === h.id) ?? add(h.id, h.name)
  tab.history = h
  if (target) tab.target = { ...target, nonce: ++serial }
  select(tab)
}
function openFiles(files: File[]) { for (const f of files) preview(f) }
function close() { visible.value = full.value = false }
function reset() {
  close()
  tabs.forEach(t => t.request?.abort())
  tabs.length = 0
  current.value = ''
}
function toggle() {
  if (visible.value) return close()
  if (active.value) return select(active.value)
  const existing = opened.value[0] ?? tabs[0]
  if (existing) return select(existing)
  const first = local.value[0]
  if (first) return preview(first.file, first.text)
  if (historyList.value.length) return openHistory(historyList.value.at(-1)!)
  if (sources.value[0]) return cite(sources.value[0])
  visible.value = true
}
function focusTab() { void nextTick(() => root.value?.querySelector<HTMLElement>('[aria-selected=true],.add')?.focus()) }
function hide(t: Tab) {
  const index = opened.value.indexOf(t)
  t.hidden = true
  t.request?.abort()
  t.loading = false
  if (t.source || t.history) { t.file = undefined; t.text = undefined; t.legacy = false }
  if (current.value === t.id) current.value = (opened.value[index] ?? opened.value[index - 1])?.id ?? ''
  focusTab()
}
function key(e: KeyboardEvent, t: Tab) {
  const list = opened.value, index = list.indexOf(t)
  const next: Record<string,number> = { ArrowLeft:index-1, ArrowRight:index+1, Home:0, End:list.length-1 }
  if (e.key === 'Delete') hide(t)
  else if (Object.hasOwn(next,e.key)) { select(list[(next[e.key]+list.length)%list.length]); focusTab() }
  else return
  e.preventDefault()
}
function cite(source: Citation) {
  const version = source.document_version_id
  const id = version ? `doc-${version}` : `source-${source.doc_id}-${source.version}`
  const tab = tabs.find(t => t.id === id) ?? add(id,source.doc_name || source.doc_id || '引用')
  tab.source = source
  tab.text = undefined
  tab.target = { page: source.page, line: source.line, endLine: source.end_line, quote: source.snippet, nonce: ++serial }
  select(tab)
}
function located(tab: Tab, text: string, page: number | null) {
  const target = tab.target
  tab.text = text
  if (target && (!target.quote || (!target.page && page))) tab.target = { ...target, page: target.page ?? page ?? undefined, quote: target.quote || text, nonce: ++serial }
}
async function original(t: Tab, save = false) {
  let file = t.file
  if (t.locked || t.loading) return
  t.error = ''
  if (t.history && !t.legacy) {
    const h = t.history
    const controller = t.request = new AbortController()
    t.loading = true
    try {
      const manifest = h.url ? await request<SavedFile[]>(h.url, { signal: controller.signal }) : []
      if (controller.signal.aborted) return
      if (!manifest.length) {
        t.legacy = true
        if (h.text) {
          const suffix = /\.log$/i.test(h.name) ? '.log' : '.txt'
          t.file = new File([h.text], h.name + '（历史解析正文）' + suffix, { type: 'text/plain' })
        }
        return
      }
      const meta = manifest.find(item => item.index === h.index && item.name === h.name)
      if (!meta) throw new Error('附件记录不匹配')
      const res = await fetchOriginal(h.url + '/' + meta.index, controller.signal)
      const blob = await res.blob()
      if (controller.signal.aborted) return
      if (blob.size !== meta.size) throw new Error('原件不完整')
      file = new File([blob], h.name, {type: blob.type})
      if (!save) t.file = file
    } catch (err) {
      if (controller.signal.aborted) return
      const status = err instanceof ApiClientError ? err.status : 0
      t.locked = status === 401 || status === 403
      if (t.locked) t.file = undefined
      t.error = t.locked ? '无权查看此附件。' : '读取历史附件失败，请重试。'
      return
    } finally { if (!controller.signal.aborted) t.loading = false }
  }
  if (t.source) {
    const version = String(t.source.document_version_id ?? '')
    if (!/^\d+$/.test(version)) { t.error = '缺少文档版本，无法定位原件。'; t.locked = true; return }
    const controller = t.request = new AbortController()
    t.loading = true
    try {
      const res = await fetchOriginal(`/api/v1/knowledge/attachments/${version}`, controller.signal)
      const blob = await res.blob()
      const head = new Uint8Array(await blob.slice(0, 8).arrayBuffer())
      if (controller.signal.aborted) return
      const pdf = String.fromCharCode(...head).startsWith('%PDF-')
      const zip = head[0] === 80 && head[1] === 75
      const name = pdf && !/\.pdf$/i.test(t.name) ? `${t.name}.pdf` : t.name
      file = new File([blob], name, { type: pdf ? 'application/pdf' : zip ? 'application/zip' : head.includes(0) ? blob.type : 'text/plain' })
      if (!save) t.file = file
    } catch (e) {
      if (controller.signal.aborted) return
      const status = e instanceof ApiClientError ? e.status : 0
      t.locked = [401,403,404,410].includes(status)
      t.error = [401,403].includes(status) ? '无权查看该文件。' : t.locked ? '原文件不存在或已失效。' : '读取原件失败。'
      if (t.locked) { t.file = undefined; t.text = undefined }
      return
    } finally { if (!controller.signal.aborted) t.loading = false }
  }
  if (!save || !file) return
  const a = document.createElement('a')
  const url = URL.createObjectURL(file)
  a.href = url
  a.download = file.name
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
const fullscreenButton = ref<HTMLButtonElement>()
watch(modal, (enabled, _, cleanup) => {
  if (!enabled) return
  const app = document.getElementById('app')
  const wasInert = app?.inert ?? false
  const previous = document.activeElement as HTMLElement | null
  if (app) app.inert = true
  ;(fullscreenButton.value ?? root.value)?.focus({preventScroll:true})
  cleanup(() => {
    if (app) app.inert = wasInert
    if (previous?.isConnected) previous.focus({preventScroll:true})
  })
}, {flush:'post'})
defineExpose({ preview, openArtifact, cite, openHistory, openFiles, toggle, reset, visible, hasFiles })
</script>
<template>
  <Teleport to="body" :disabled="!modal">
    <aside ref="root" v-show="visible" tabindex="-1" class="dock" :class="{full:modal}" :style="{width:split.size+'px'}"
      :role="modal?'dialog':undefined" :aria-modal="modal || undefined" aria-label="会话文件" @keydown.esc.stop="full ? full=false : close()">
      <div v-if="!modal" class="handle" role="separator" tabindex="0" aria-label="调整阅读区宽度" aria-orientation="vertical" :aria-valuenow="split.size" :aria-valuemin="split.min" :aria-valuemax="split.max"
        @pointerdown="($event.currentTarget as HTMLElement).setPointerCapture($event.pointerId)" @pointermove="drag" @lostpointercapture="persist"
        @keydown.left.prevent="step(16)" @keydown.right.prevent="step(-16)" />
      <input ref="picker" hidden type="file" multiple @change="pickLocal" />
      <header>
        <nav role="tablist" aria-label="打开的文件">
          <div v-for="t in opened" :key="t.id" :class="{chosen:current===t.id}">
            <button role="tab" :aria-selected="current===t.id" :tabindex="current===t.id || !active ? 0 : -1" :title="t.name" @click="select(t)" @keydown="key($event,t)">
              <AppIcon name="doc" :size="17" :class="{pdf:t.file?.type==='application/pdf'||/\.pdf$/i.test(t.name)}"/><span>{{t.name}}</span>
            </button>
            <button :aria-label="'关闭 '+t.name" title="关闭标签" @click="hide(t)"><AppIcon name="close" :size="15"/></button>
          </div>
        </nav>
        <button class="add" title="会话文件" aria-label="会话文件" @click="current=active?'':opened[0]?.id??''" :disabled="!opened.length"><AppIcon name="plus" :size="18"/></button>
        <button v-if="active?.file" :title="active.legacy?'下载解析正文':'下载原件'" :aria-label="active.legacy?'下载解析正文':'下载原件'" :disabled="active.loading" @click="original(active,true)"><svg viewBox="0 0 24 24"><path d="M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5"/></svg></button>
        <button v-if="!split.overlay && (active || full)" ref="fullscreenButton" :title="full?'退出全屏':'全屏'" :aria-label="full?'退出全屏':'全屏'" @click="full=!full"><svg viewBox="0 0 24 24"><path :d="full?'M3 9h6V3m6 18v-6h6M9 9 3 3m12 12 6 6':'M3 15v6h6m6-18h6v6M3 21l7-7m4-4 7-7'"/></svg></button>
        <button title="关闭阅读区" aria-label="关闭阅读区" @click="close"><AppIcon name="close" :size="18"/></button>
      </header>
      <section v-if="!active" class="library">
        <h3>会话文件</h3>
        <button class="pick" @click="picker?.click()"><AppIcon name="plus"/>打开本地文件</button>

        <p v-if="!hasFiles">本次对话还没有附件或引用。可打开本地文件阅读，不会自动发送。</p>
        <button v-for="t in tabs" :key="t.id" @click="select(t)"><AppIcon name="doc"/>{{t.name}}</button>
        <button v-for="(f,i) in local" :key="i" @click="preview(f.file,f.text)"><AppIcon name="doc"/>{{f.file.name}}</button>
        <button v-for="f in historyList" :key="f.id" @click="openHistory(f)"><AppIcon name="doc"/>{{f.name}}</button>
        <button v-for="c in sources" :key="c.document_version_id" @click="cite(c)"><AppIcon name="doc"/>{{c.doc_name || c.doc_id}}</button>
      </section>
      <section v-for="t in opened" v-show="current===t.id" :key="t.id" role="tabpanel" :aria-label="t.name">
        <CitationDetail v-if="!t.locked && t.source && (t.source.chunk_id!=null || t.source.chunk_seq!=null)" :source="t.source" @located="(text,page)=>located(t,text,page)" />
        <p v-if="t.legacy" role="status">{{ t.file ? '旧会话未保留原件，以下是当时保存的解析正文，可能不完整。' : '旧会话仅保留了附件名，没有可恢复的原件。请从本地重新选择文件。' }}</p>
        <button v-if="t.legacy && !t.file" @click="picker?.click()">打开本地文件</button>
        <p v-if="t.loading" role="status">{{t.artifact?'正在加载文件预览…':t.file?'正在下载…':'正在读取原件…'}}</p>
        <p v-if="t.error" role="alert">{{t.error}} <button v-if="!t.locked" @click="t.artifact ? loadArtifact(t) : original(t,!!t.file)">重试</button></p>
        <FileReaderPane v-if="t.file" :file="t.file" :text="t.text" :target="t.target" :state="t.state" :active="visible && current===t.id" />
      </section>
    </aside>
  </Teleport>
</template>
<style scoped>
.dock,section{display:flex;flex-direction:column;min-height:0;min-width:0}.dock{position:relative;flex:none;background:var(--surface);border-left:1px solid var(--line);color:var(--text);font-size:13px;z-index:9;outline:none}
section{flex:1;overflow:hidden}.library{overflow:auto;padding:20px}.library button{height:auto;padding:10px;overflow-wrap:anywhere;justify-content:start;text-align:left}.library svg{flex:none}.library .pick{color:var(--brand);background:var(--surface-muted);margin:8px 0}p{margin:0;padding:12px;color:var(--text-secondary)}
header,nav,nav div,button{display:flex;align-items:center;flex:none}header{background:var(--header-bg);padding:0 6px;border-bottom:1px solid var(--line);height:42px}nav{min-width:0;overflow-x:auto;scrollbar-width:thin;gap:3px;height:100%}nav div{border-radius:8px 8px 0 0;padding:2px;max-width:220px;min-width:120px}nav button[role=tab]{flex:1;min-width:0;padding-inline:6px;justify-content:start}span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.add{margin-right:auto}
button{gap:6px;justify-content:center;border:none;background:transparent;border-radius:6px;color:var(--text-secondary);min-width:32px;height:32px;font:inherit;cursor:pointer;transition:background 120ms}button:disabled{cursor:default;opacity:.45}button:focus-visible{outline:2px solid var(--focus);outline-offset:-2px}
button:hover:not(:disabled),.chosen{background:var(--brand-soft);color:var(--brand-text)}.chosen button{color:inherit;font-weight:600}.pdf{color:var(--danger)}svg{width:17px;height:17px;flex:none;stroke:currentColor;fill:none;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.handle{position:absolute;left:-5px;top:0;bottom:0;width:10px;cursor:col-resize;touch-action:none;z-index:2}.handle:is(:hover,:focus,:active)::before{content:'';display:block;margin-left:4px;height:100%;width:2px;background:var(--brand)}
.dock.full{position:fixed;inset:0;width:100%!important;height:100vh;height:100dvh;z-index:10000;isolation:isolate;overflow:hidden;border:0;background:var(--surface);padding-block:env(safe-area-inset-top) env(safe-area-inset-bottom)}
@media(pointer:coarse){button{min-width:40px;height:40px}header{height:48px}}
</style>
