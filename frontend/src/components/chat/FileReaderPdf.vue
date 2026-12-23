<script setup lang="ts">
import { ChevronLeft, ChevronRight, Hand, TextSelect, Minus, Plus, Search, X } from 'lucide-vue-next'
import { onMounted, onBeforeUnmount, nextTick, ref, shallowRef, watch } from 'vue'
import { getDocument, GlobalWorkerOptions, TextLayer, type PDFDocumentProxy, type RenderTask } from 'pdfjs-dist'
import worker from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import { validIndex, type ReaderTarget, type ReaderState } from './fileReader'

const props = defineProps<{ file: File; active: boolean; state?: ReaderState; target?: ReaderTarget }>()
GlobalWorkerOptions.workerSrc = worker
// Vite resolves the manifest to local hashed assets. Only request resources named in it.
const assets = import.meta.glob<string>([
  '/node_modules/pdfjs-dist/cmaps/*.bcmap', '/node_modules/pdfjs-dist/standard_fonts/*.{pfb,ttf}',
], { query: '?url', import: 'default', eager: true, exhaustive: true })
async function resource(name: string) {
  const url = assets['/node_modules/pdfjs-dist/' + name]
  if (!url) throw new Error('Missing PDF resource')
  const response = await fetch(url)
  if (!response.ok) throw new Error('PDF resource unavailable')
  return new Uint8Array(await response.arrayBuffer())
}
class LocalMaps {
  async fetch({ name }: { name: string }) {
    return { cMapData: await resource(`cmaps/${name}.bcmap`), isCompressed: true }
  }
}
class LocalFonts {
  fetch({ filename }: { filename: string }) { return resource(`standard_fonts/${filename}`) }
}

type Bookmark = Awaited<ReturnType<PDFDocumentProxy['getOutline']>>[number]
const outline = shallowRef<Pick<Bookmark, 'title' | 'dest'>[]>([])
function flatten(items: Bookmark[], depth = 0) {
  for (const item of items) {
    if (item.dest) outline.value.push({ title: '　'.repeat(depth) + item.title, dest: item.dest })
    if (item.items?.length) flatten(item.items, depth + 1)
  }
}
const doc = shallowRef<PDFDocumentProxy>()
const page = ref(1)
const scale = ref(props.state?.zoom ?? 1)
const fit = ref(props.state?.fit ?? 'width')
const effective = ref(scale.value)
const viewportSize = ref({width:0,height:0})
const panning = ref(false)
const searchOpen = ref(!!props.state?.query)
const searchBox = ref<HTMLInputElement>()
let drag: {x:number;y:number;id:number} | undefined
function panStart(e:PointerEvent) {
  const el=viewport.value
  if(!panning.value || !el || e.button!==0) return
  el.setPointerCapture(e.pointerId)
  drag={x:e.clientX+el.scrollLeft,y:e.clientY+el.scrollTop,id:e.pointerId}
}
function pan(e:PointerEvent){
  if(!viewport.value || drag?.id!==e.pointerId) return
  viewport.value.scrollLeft=drag.x-e.clientX
  viewport.value.scrollTop=drag.y-e.clientY
}
function zoom(delta:number){
  scale.value=Math.max(.25,Math.min(4,Math.round((effective.value+delta)*100)/100))
  fit.value='manual'
}
function openSearch(){
  searchOpen.value=!searchOpen.value
  if(searchOpen.value) void nextTick(()=>searchBox.value?.focus())
  else {clear();query.value='';revision.value++}
}
const viewport = ref<HTMLElement>()
const surface = ref<HTMLElement>()
const message = ref('')
const error = ref('')
const loading = ref(true)
const searching = ref(false)
const query = ref('')
const hits = shallowRef<{ page: number; start: number; length: number }[]>([])
const current = ref(0)
const citedPage = ref(false)
const revision = ref(0)
let operation = 0
let applied: number | undefined
let searched = ''
let pendingReveal = false
let restore = props.state?.top != null
let observer: ResizeObserver | undefined
let timer: number | undefined
function measure(){
  const el=viewport.value
  if(!el?.clientWidth || !props.active) return
  const width=el.clientWidth, height=el.clientHeight
  if(width!==viewportSize.value.width || height!==viewportSize.value.height) viewportSize.value={width,height}
}
onMounted(()=>{
  observer=new ResizeObserver(()=>{
    clearTimeout(timer)
    timer=window.setTimeout(measure,120)
  })
  if(viewport.value) observer.observe(viewport.value)
  measure()
})
onBeforeUnmount(()=>{
  observer?.disconnect()
  clearTimeout(timer)
  if(props.state) Object.assign(props.state,{page:page.value,fit:fit.value,zoom:scale.value,query:query.value,applied,top:viewport.value?.scrollTop,left:viewport.value?.scrollLeft})
})
const cache = new Map<number, string>()

function clear() {
  operation++
  searching.value = false
  citedPage.value = false
  hits.value = []
  message.value = searched = ''
  current.value = 0
}
function jump(n: number) {
  if (!doc.value) return
  clear()
  if (!validIndex(n, doc.value.numPages)) message.value = '页码超出文档范围。'
  else page.value = n
  revision.value++
}
async function bookmark(select: HTMLSelectElement) {
  const pdf = doc.value
  const dest = outline.value[Number(select.value)]?.dest
  select.value = ''
  if (!pdf || !dest) return
  clear()
  const job = operation
  try {
    const point = typeof dest === 'string' ? await pdf.getDestination(dest) : dest
    if (!point) throw new Error()
    const index = typeof point[0] === 'number' ? point[0] : await pdf.getPageIndex(point[0])
    if (job === operation) jump(index + 1)
  } catch { if (job === operation) message.value = '该目录项没有有效的页码。' }
}
function showHit(index: number) {
  current.value = (index + hits.value.length) % hits.value.length
  page.value = hits.value[current.value].page
  revision.value++
}
async function find(direction: number, citation?: ReaderTarget) {
  const pdf = doc.value
  const needle = citation?.quote ?? query.value
  if (!pdf || !needle.trim()) return
  if (!citation && needle === searched && hits.value.length) return showHit(current.value + direction)
  clear()
  const job = operation
  searching.value = true
  const results: typeof hits.value = []
  const limit = citation?.page ?? pdf.numPages
  const pattern = new RegExp(needle.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), citation ? 'g' : 'gi')
  try {
    let hasText = false
    for (let n = citation?.page ?? 1; n <= limit; n++) {
      let text = cache.get(n)
      if (text === undefined) {
        const source = await (await pdf.getPage(n)).getTextContent()
        if (job !== operation) return
        text = source.items.map(item => 'str' in item ? item.str : '').join('')
        cache.set(n, text)
      }
      if (text.trim()) hasText = true
      for (const match of text.matchAll(pattern)) {
        results.push({ page: n, start: match.index, length: needle.length })
        if (citation && (results.length > 1 || text.indexOf(needle, match.index + 1) !== -1)) {
          message.value = '引用文字重复，无法唯一定位。'
          return
        }
      }
    }
    if (!results.length) {
      message.value = citation ? '未精确匹配引用文字，可能为扫描页或文字分段不同。' : hasText ? '未找到匹配文字。' : '文档无可搜索文字层，可能是扫描件。'
      return
    }
    hits.value = results
    if (!citation) searched = needle
    showHit(direction > 0 ? 0 : -1)
  } catch {
    if (job === operation) message.value = '提取 PDF 文字失败，无法精确定位。'
  } finally {
    if (job === operation) {
      searching.value = false
      if (!hits.value.length) revision.value++
    }
  }
}
function locate() {
  const target = props.target
  if (!props.active || !doc.value || !target || applied === target.nonce) return
  restore = false
  applied = target.nonce
  query.value = ''
  if (target.page != null) {
    jump(target.page)
    if (!validIndex(target.page, doc.value.numPages)) return
  } else {
    clear()
    revision.value++
  }
  if (target.quote?.trim()) void find(1, target)
  else message.value = target.page != null ? '已定位到引用页；缺少引用原文，未标注页内位置。' : 'PDF 引用缺少页码或原文，无法精确定位。'
  citedPage.value = target.page != null
}
function reveal() {
  const el = viewport.value
  if (!el || !props.active || !pendingReveal) return
  pendingReveal = false
  const mark = el.querySelector('mark')
  el.scrollTop = el.scrollLeft = 0
  if (mark) {
    const rect = mark.getBoundingClientRect()
    const bounds = el.getBoundingClientRect()
    el.scrollTop = rect.top - bounds.top - el.clientHeight / 3
    el.scrollLeft = rect.left - bounds.left - el.clientWidth / 3
  }
}
watch([() => props.active, () => props.target?.nonce], () => { measure(); locate(); reveal() }, { flush: 'post' })
watch(() => props.file, async (file, _, onCleanup) => {
  let stale = false
  let task: ReturnType<typeof getDocument> | undefined
  onCleanup(() => { stale = true; operation++; void task?.destroy() })
  clear()
  cache.clear()
  applied = props.state?.applied
  doc.value = undefined
  page.value = props.state?.page ?? 1
  outline.value = []
  error.value = ''
  query.value = props.state?.query ?? ''
  loading.value = true
  surface.value?.replaceChildren()
  try {
    if (file.size > 128 * 1024 * 1024) {
      error.value = 'PDF 超过 128 MB，请下载后查看。'
      loading.value = false
      return
    }
    const data = await file.arrayBuffer()
    if (stale) return
    task = getDocument({ data, isEvalSupported: false, useWorkerFetch: false,
      CMapReaderFactory: LocalMaps, StandardFontDataFactory: LocalFonts })
    const pdf = await task.promise
    if (stale) return
    doc.value = pdf
    locate()
    void pdf.getOutline().then(items => {
      if (!stale && items) {
        flatten(items)
        outline.value = outline.value.slice()
      }
    }).catch(() => { /* A damaged outline must not block the page. */ })
  } catch (e) {
    if (stale) return
    loading.value = false
    error.value = e instanceof Error && e.name === 'PasswordException' ? 'PDF 受密码保护，请下载后打开。' : 'PDF 加载失败，请检查文件或下载原件。'
  }
}, { immediate: true })

function highlight(layer: TextLayer) {
  const hit = hits.value[current.value]
  if (!hit || hit.page !== page.value) return
  let offset = 0
  let marked = false
  for (const span of layer.textDivs) {
    const text = span.textContent ?? ''
    const start = Math.max(0, hit.start - offset)
    const end = Math.min(text.length, hit.start + hit.length - offset)
    if (start < end && span.parentNode) {
      const mark = document.createElement('mark')
      mark.textContent = text.slice(start, end)
      span.replaceChildren(text.slice(0, start), mark, text.slice(end))
      marked = true
    }
    offset += text.length
  }
  if (!marked) message.value = '没有可标注的文字层。'
}
watch([doc, page, scale, revision, fit, viewportSize, () => props.active], async ([pdf, n, manual, rev, mode, size, active], old, onCleanup) => {
  if (!pdf || !surface.value || !active || !size.width) return
  const scroll = viewport.value
  const keep = old[0] === pdf && old[1] === n && old[3] === rev && !!scroll
  const relative = keep && scroll ? scroll.scrollTop / Math.max(1, scroll.scrollHeight) : 0
  if (!loading.value && keep && surface.value.querySelector('canvas') && old[2] === manual && old[4] === mode && (mode==='manual' || old[5]===size)) return
  let stale = false
  let render: RenderTask | undefined
  let layer: TextLayer | undefined
  onCleanup(() => { stale = true; render?.cancel(); layer?.cancel() })
  error.value = ''
  loading.value = true
  if (!keep) surface.value.replaceChildren()
  try {
    const source = await pdf.getPage(n)
    if (stale) return
    const base = source.getViewport({scale:1})
    const byWidth = Math.max(1,size.width-36) / base.width
    const zoom = mode==='manual' ? manual : Math.min(4,byWidth,mode==='page' ? Math.max(1,size.height-36)/base.height : Infinity)
    effective.value=zoom
    const view = source.getViewport({ scale: zoom })
    const ratio = Math.min(devicePixelRatio || 1, Math.sqrt(16000000 / (view.width * view.height)), 8192 / Math.max(view.width, view.height))
    const canvas = document.createElement('canvas')
    canvas.width = Math.floor(view.width * ratio)
    canvas.height = Math.floor(view.height * ratio)
    const container = document.createElement('div')
    container.className = 'pdf-text'
    container.style.setProperty('--scale-factor', String(zoom))
    render = source.render({ canvasContext: canvas.getContext('2d')!, viewport: view, transform: [ratio, 0, 0, ratio, 0, 0] })
    await render.promise
    if (stale) return
    const el = surface.value
    el.style.width = `${view.width}px`
    el.style.height = `${view.height}px`
    el.replaceChildren(canvas, container)
    layer = new TextLayer({ textContentSource: source.streamTextContent(), container, viewport: view })
    await layer.render()
    if (stale) return
    highlight(layer)
    if(restore && scroll) {
      scroll.scrollTop=props.state?.top ?? 0
      scroll.scrollLeft=props.state?.left ?? 0
      restore=false
    } else if (keep && scroll) scroll.scrollTop=relative*scroll.scrollHeight
    else pendingReveal = true
    await nextTick()
    if (!stale) reveal()
  } catch {
    if (!stale) error.value = layer ? '本页文字层不可用，仅显示页面。' : '本页渲染失败，请尝试其他页或下载原件。'
  } finally { if (!stale) loading.value = false }
}, { flush: 'post' })
</script>

<template>
  <div v-if="doc" class="reader-tools pdf-toolbar">
    <button title="上一页" aria-label="上一页" :disabled="page === 1" @click="jump(page - 1)"><ChevronLeft /></button>
    <input aria-label="PDF 页码" type="number" min="1" :max="doc.numPages" :value="page" @keydown.enter="($event.target as HTMLInputElement).blur()" @change="jump(($event.target as HTMLInputElement).valueAsNumber); ($event.target as HTMLInputElement).value = String(page)" />
    <span>/ {{ doc.numPages }}</span>
    <button title="下一页" aria-label="下一页" :disabled="page === doc.numPages" @click="jump(page + 1)"><ChevronRight /></button>
    <button title="缩小" aria-label="缩小 PDF" :disabled="effective <= .25" @click="zoom(-.1)"><Minus /></button>
    <select aria-label="PDF 缩放" :value="fit" @change="fit=($event.target as HTMLSelectElement).value as typeof fit; if(fit==='manual') scale=1">
      <option value="width">适合宽度</option><option value="page">适合页面</option><option value="manual">{{fit==='manual'?Math.round(effective*100):100}}%</option>
    </select>
    <button title="放大" aria-label="放大 PDF" :disabled="effective >= 4" @click="zoom(.1)"><Plus /></button>
    <button title="拖动画布" aria-label="拖动画布" :aria-pressed="panning" @click="panning=!panning"><Hand v-if="!panning"/><TextSelect v-else/></button>
    <button title="搜索与目录" aria-label="搜索与目录" :aria-expanded="searchOpen" @click="openSearch"><Search/></button>
  </div>
  <form v-if="doc && searchOpen" class="reader-tools" @submit.prevent="find(1)" @keydown.esc.stop="openSearch">
    <select v-if="outline.length" aria-label="PDF 目录" @change="bookmark($event.target as HTMLSelectElement)">
      <option value="" disabled selected>目录</option>
      <option v-for="(item,i) in outline" :key="i" :value="i">{{item.title}}</option>
    </select>
    <input ref="searchBox" type="search" v-model="query" aria-label="搜索 PDF" placeholder="搜索 PDF" @keydown.shift.enter.prevent="find(-1)" />
    <span v-if="hits.length && query===searched">{{ current + 1 }}/{{ hits.length }}</span>
    <button type="button" aria-label="上一处" :disabled="!query.trim()" @click="find(-1)"><ChevronLeft/></button>
    <button aria-label="下一处" :disabled="!query.trim()"><ChevronRight/></button>
    <button type="button" aria-label="关闭搜索" @click="openSearch"><X/></button>
  </form>
  <p v-if="error || searching || (loading && !doc) || message" role="status" class="reader-note">{{ error || (searching ? '正在检索…' : loading ? '正在加载 PDF…' : message) }}</p>
  <div ref="viewport" class="pdf-scroll" :class="{panning}" tabindex="0" @pointerdown="panStart" @pointermove="pan" @lostpointercapture="drag=undefined"><div ref="surface" class="pdf-page" :class="{ cited: citedPage }" /></div>
</template>

<style scoped>
.reader-tools select { max-width:7.2em }
.reader-tools svg{width:17px;height:17px;stroke-width:1.8}
.pdf-toolbar {justify-content:center}
.reader-tools input[type=number] { width:3.3em;appearance:textfield;text-align:center }
input::-webkit-inner-spin-button,input::-webkit-outer-spin-button{appearance:none;margin:0}
.pdf-scroll { flex:1; min-height:0; overflow:auto; scrollbar-gutter:stable; overscroll-behavior:contain; padding:16px; background:var(--workspace-canvas) }
.pdf-scroll.panning{touch-action:none;cursor:grab}.panning:active{cursor:grabbing}.panning .pdf-page{pointer-events:none;user-select:none}
.pdf-page {margin:auto;position:relative;background:var(--paper,#fff);box-shadow:var(--shadow-paper)}
.pdf-page.cited {outline:1px solid var(--line-strong)}
.pdf-page :deep(canvas) { display:block; width:100%; height:100% }
.pdf-page :deep(.pdf-text) { position:absolute; inset:0; overflow:clip; line-height:1; text-size-adjust:none; forced-color-adjust:none; transform-origin:0 0; user-select:text }
.pdf-page :deep(.pdf-text :is(span,br)) { position:absolute; color:transparent; white-space:pre; cursor:text; transform-origin:0 0 }
.pdf-page :deep(.pdf-text mark) { background:rgba(255,195,0,.48); color:transparent }
.pdf-page :deep(.pdf-text ::selection) { background:rgba(56,137,240,.35) }
</style>
