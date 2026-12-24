<script lang="ts">
type Block =
  | { type: 'heading' | 'paragraph'; text: string }
  | { type: 'table'; rows: string[][] }
  | { type: 'image'; src: string; alt: string }
const cache = new WeakMap<File, Block[]>()
const IMAGE_MIME: Record<string, string> = {
  png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', gif: 'image/gif',
  webp: 'image/webp', bmp: 'image/bmp', svg: 'image/svg+xml',
}
function dataUrl(bytes: Uint8Array, mime: string) {
  let binary = ''
  for (let i = 0; i < bytes.length; i += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
  }
  return `data:${mime};base64,${btoa(binary)}`
}
</script>
<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ChevronDown, ChevronUp, Minus, Plus } from 'lucide-vue-next'
import { unzipSync } from 'fflate'
import type { ReaderState, ReaderTarget } from './fileReader'

const props = defineProps<{ file: File; text?: string; target?: ReaderTarget; active: boolean; state?: ReaderState }>()
const blocks = shallowRef<Block[]>([])
const loading = ref(true), failure = ref(false), retry = ref(0)
const canvas = ref<HTMLElement>()
const zoom = ref(props.state?.zoom ?? 1)
const query = ref(props.state?.query ?? '')
const matches = shallowRef<HTMLElement[]>([])
const index = ref(0), note = ref('')
const term = computed(() => query.value.trim())
const children = (el: Element, tag: string) => Array.from(el.children).filter(child => child.localName === tag)
const REL_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
function plain(el: Element) {
  return Array.from(el.getElementsByTagNameNS('*','t'), node => node.textContent ?? '').join('')
}
function relId(el: Element, attr: string) {
  return el.getAttribute(`r:${attr}`) || el.getAttributeNS(REL_NS, attr) || ''
}
function readRelations(archive: Record<string, Uint8Array>, path: string) {
  const map = new Map<string, string>()
  const raw = archive[path]
  if (!raw) return map
  const xml = new TextDecoder().decode(raw)
  if (/<!DOCTYPE/i.test(xml)) return map
  const doc = new DOMParser().parseFromString(xml, 'application/xml')
  for (const rel of Array.from(doc.getElementsByTagNameNS('*', 'Relationship'))) {
    const id = rel.getAttribute('Id') || ''
    const target = (rel.getAttribute('Target') || '').replace(/\\/g, '/')
    const type = rel.getAttribute('Type') || ''
    if (!id || !target || !/\/image$/i.test(type) || /^[a-z]+:/i.test(target) || target.startsWith('//')) continue
    const normalized = target.replace(/^\.?\//, '')
    const mediaPath = normalized.startsWith('word/') ? normalized : `word/${normalized}`
    if (mediaPath.includes('..') || !/^word\/media\/[^/]+$/.test(mediaPath)) continue
    map.set(id, mediaPath)
  }
  return map
}
// Read only OOXML text/tables/embedded media, never embedded HTML, external URLs or macros.
async function read(file: File): Promise<Block[]> {
  const saved = cache.get(file)
  if (saved) return saved
  if (file.size > 20*1024*1024) throw Error('size')
  const path = 'word/document.xml'
  const relsPath = 'word/_rels/document.xml.rels'
  let mediaBytes = 0
  const archive = unzipSync(new Uint8Array(await file.arrayBuffer()), {filter: part => {
    if (part.name === path) return part.originalSize <= 8*1024*1024
    if (part.name === relsPath) return part.originalSize <= 2*1024*1024
    if (/^word\/media\/[^/]+$/.test(part.name)) {
      mediaBytes += part.originalSize
      return part.originalSize <= 8*1024*1024 && mediaBytes <= 24*1024*1024
    }
    return false
  }})
  if (!archive[path]) throw Error('missing content')
  const xml = new TextDecoder().decode(archive[path])
  if (/<!DOCTYPE/i.test(xml)) throw Error('invalid markup')
  const doc = new DOMParser().parseFromString(xml, 'application/xml')
  const body = doc.getElementsByTagNameNS('*', 'body')[0]
  if (!body || body.children.length > 10000) throw Error('unsupported document')
  const rels = readRelations(archive, relsPath)
  const imageBlocks = new Map<string, Block>()
  function images(el: Element): Block[] {
    const refs = [
      ...Array.from(el.getElementsByTagNameNS('*', 'blip'), node => relId(node, 'embed')),
      ...Array.from(el.getElementsByTagNameNS('*', 'imagedata'), node => relId(node, 'id')),
    ]
    const found: Block[] = []
    for (const id of refs) {
      if (!id) continue
      const known = imageBlocks.get(id)
      if (known) { found.push(known); continue }
      if (imageBlocks.size >= 24) break
      const mediaPath = rels.get(id)
      const bytes = mediaPath ? archive[mediaPath] : undefined
      if (!mediaPath || !bytes) continue
      const ext = mediaPath.split('.').pop()?.toLowerCase() ?? ''
      const mime = IMAGE_MIME[ext]
      if (!mime) continue
      const docPr = el.getElementsByTagNameNS('*', 'docPr')[0]
      const alt = (docPr?.getAttribute('descr') || docPr?.getAttribute('title') || docPr?.getAttribute('name') || '文档内嵌图片').trim()
      const block: Block = { type: 'image', src: dataUrl(bytes, mime), alt }
      imageBlocks.set(id, block)
      found.push(block)
    }
    return found
  }
  const result: Block[] = []
  for (const el of body.children) {
    if (el.localName === 'tbl') {
      const rows = children(el, 'tr').map(row => children(row,'tc').map(cell => children(cell,'p').map(plain).join('\n')))
      if (rows.length) result.push({type:'table', rows})
      result.push(...images(el))
    } else if (el.localName === 'p') {
      const style = el.getElementsByTagNameNS('*', 'pStyle')[0]?.getAttribute('w:val') ?? ''
      const text = plain(el)
      if (text) result.push({type: /^(heading|title|标题|[1-6]$)/i.test(style) ? 'heading':'paragraph', text})
      result.push(...images(el))
    }
  }
  if (!result.length) throw Error('empty')
  cache.set(file,result)
  return result
}
function pieces(text: string) {
  if (!term.value) return [text]
  return text.split(new RegExp('('+term.value.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')+')','ig'))
}
function jump(delta: number) {
  if (!matches.value.length) return
  index.value = (index.value + delta + matches.value.length) % matches.value.length
  matches.value[index.value]?.scrollIntoView({block:'center',inline:'nearest'})
}
async function locate() {
  if (loading.value || !props.active || !canvas.value) return
  const t = props.target
  const changed = t && applied !== t.nonce
  if (changed) {
    applied = t.nonce
    query.value = t.quote?.trim() ?? ''
    note.value = '原件未提供可靠的页码映射。'
  }
  await nextTick()
  matches.value = Array.from(canvas.value?.querySelectorAll('mark') ?? [])
  index.value = 0
  if (changed && term.value) {
    if (matches.value.length === 1) {note.value = '已按原文定位。'; jump(0)}
    else note.value = matches.value.length ? '原文出现多次，请选择匹配项。' : '未找到完全匹配的原文。'
  }
}
let applied = props.state?.applied
watch([() => props.file, retry], async (_, __, cleanup) => {
  let stale = false
  cleanup(() => {stale = true})
  loading.value = true
  failure.value = false
  try {
    const result = await read(props.file)
    if (!stale) blocks.value = result
  } catch { if (!stale) failure.value = true }
  if (stale) return
  loading.value = false
  await nextTick()
  if (canvas.value) canvas.value.scrollTop = props.state?.top ?? 0
  void locate()
}, {immediate:true})
watch([() => props.target?.nonce, () => props.active], locate, {flush:'post'})
watch(term, () => {void locate()}, {flush:'post'})
onBeforeUnmount(() => {
  if (props.state) Object.assign(props.state, {top:canvas.value?.scrollTop, query:query.value, zoom:zoom.value, applied})
})
</script>
<template>
  <p v-if="loading" role="status">正在生成文档预览…</p>
  <template v-else>
    <div class="word-tools">
      <input v-model="query" type="search" aria-label="查找文档内容" placeholder="查找正文" maxlength="200" @keydown.enter="jump($event.shiftKey?-1:1)" />
      <span v-if="term">{{matches.length ? index+1 : 0}}/{{matches.length}}</span>
      <button aria-label="上一个匹配项" :disabled="!matches.length" @click="jump(-1)"><ChevronUp :size="16" /></button>
      <button aria-label="下一个匹配项" :disabled="!matches.length" @click="jump(1)"><ChevronDown :size="16" /></button>
      <button aria-label="缩小" :disabled="zoom<=0.6" @click="zoom-=0.2"><Minus :size="16" /></button>
      <button aria-label="重置缩放" @click="zoom=1">{{Math.round(zoom*100)}}%</button>
      <button aria-label="放大" :disabled="zoom>=2" @click="zoom+=0.2"><Plus :size="16" /></button>
    </div>
    <div class="word-note" role="status">
      <template v-if="failure">无法读取文档结构。{{text?'以下为已解析正文。':'可下载原件查看。'}} <button @click="retry++">重试</button></template>
      <template v-else>正文与内嵌图片预览 · 其余版式请以原件为准。</template> {{note}}
    </div>
    <div ref="canvas" class="word-canvas">
      <article v-if="!failure || text" :style="{fontSize:15*zoom+'px'}">
        <template v-for="(block,b) in (failure ? [{type:'paragraph' as const,text:text??''}] : blocks)" :key="b">
          <img v-if="block.type==='image'" class="word-image" :src="block.src" :alt="block.alt" loading="lazy" />
          <table v-else-if="block.type==='table'"><tbody><tr v-for="(row,r) in block.rows" :key="r">
            <td v-for="(cell,c) in row" :key="c"><template v-for="(slice,i) in pieces(cell)" :key="i"><mark v-if="i%2">{{slice}}</mark><template v-else>{{slice}}</template></template></td>
          </tr></tbody></table>
          <component v-else :is="block.type==='heading'?'h2':'p'"><template v-for="(slice,i) in pieces(block.text)" :key="i"><mark v-if="i%2">{{slice}}</mark><template v-else>{{slice}}</template></template></component>
        </template>
      </article>
    </div>
  </template>
</template>
<style scoped>
.word-tools,.word-note{padding:6px 12px;font-size:12px;background:var(--header-bg);color:var(--text-secondary);border-bottom:1px solid var(--line)}
.word-tools{display:flex;align-items:center;gap:3px;flex-wrap:wrap}input{flex:1;width:0;min-width:86px;background:var(--surface);border:1px solid var(--line);border-radius:6px;padding:7px;color:var(--text)}
button{display:inline-grid;place-items:center;border:0;background:none;color:var(--text);min-width:30px;height:32px;cursor:pointer;border-radius:6px}button:hover{background:var(--hover)}button:disabled{opacity:.4}
.word-canvas{flex:1;overflow:auto;min-height:0;padding:16px;background:var(--workspace-canvas)}article{max-width:840px;margin:auto;padding:clamp(16px,5%,50px);min-height:100%;box-shadow:var(--shadow-paper);background:var(--paper);color:rgb(26 36 53);line-height:1.8;white-space:pre-wrap;overflow-wrap:anywhere}
article h2{font-size:1.25em;margin:1em 0 .5em}article p{margin:.5em 0}table{border-collapse:collapse;width:100%;font-size:.93em}td{padding:6px;border:1px solid #ccd5de}tr:first-child{background:#eff3f8;font-weight:600}mark{background:#ffe291;color:inherit}
.word-image{display:block;max-width:100%;height:auto;margin:.75em auto;border-radius:4px}
</style>
