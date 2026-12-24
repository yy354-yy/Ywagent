<script lang="ts">
type Sheet = { name: string; rows: string[][]; truncated: boolean }
const cache = new WeakMap<File, Sheet[]>()
const REL_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
const MAX_ROWS = 500
const MAX_COLS = 50
function parseXml(xml: string, label: string) {
  if (/<!DOCTYPE/i.test(xml)) throw Error(`invalid ${label} markup`)
  const doc = new DOMParser().parseFromString(xml, 'application/xml')
  if (doc.getElementsByTagName('parsererror').length) throw Error(`invalid ${label} markup`)
  return doc
}
function colIndex(ref: string) {
  const match = /^([A-Z]+)/i.exec(ref)
  if (!match) return -1
  let n = 0
  for (const ch of match[1].toUpperCase()) n = n * 26 + ch.charCodeAt(0) - 64
  return n - 1
}
function checkSize(bytes: Uint8Array, limit: number) {
  if (bytes.length > limit) throw Error('size')
}
</script>
<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { unzipSync } from 'fflate'
import type { ReaderState, ReaderTarget } from './fileReader'

const props = defineProps<{ file: File; text?: string; target?: ReaderTarget; active: boolean; state?: ReaderState }>()
const sheets = shallowRef<Sheet[]>([])
const index = ref(0)
const loading = ref(true), failure = ref(false), retry = ref(0)
const canvas = ref<HTMLElement>()
const maxRows = MAX_ROWS, maxCols = MAX_COLS
const currentSheet = computed(() => sheets.value[index.value] ?? { name: '', rows: [], truncated: false })
const columns = computed(() => Math.max(1, ...currentSheet.value.rows.map(row => row.length)))
// Read only OOXML cell values; never evaluate formulas, macros, external links or HTML.
async function read(file: File): Promise<Sheet[]> {
  const saved = cache.get(file)
  if (saved) return saved
  if (file.size > 20 * 1024 * 1024) throw Error('size')
  const workbookPath = 'xl/workbook.xml'
  const relsPath = 'xl/_rels/workbook.xml.rels'
  const sharedPath = 'xl/sharedStrings.xml'
  let sheetBytes = 0
  const archive = unzipSync(new Uint8Array(await file.arrayBuffer()), { filter: part => {
    if (part.name === workbookPath) return part.originalSize <= 4 * 1024 * 1024
    if (part.name === relsPath) return part.originalSize <= 2 * 1024 * 1024
    if (part.name === sharedPath) return part.originalSize <= 8 * 1024 * 1024
    if (/^xl\/worksheets\/[^/]+\.xml$/.test(part.name)) {
      sheetBytes += part.originalSize
      return part.originalSize <= 8 * 1024 * 1024 && sheetBytes <= 24 * 1024 * 1024
    }
    return false
  }})
  if (!archive[workbookPath] || !archive[relsPath]) throw Error('missing workbook')
  checkSize(archive[workbookPath], 4 * 1024 * 1024)
  const relsDoc = parseXml(new TextDecoder().decode(archive[relsPath]), 'relationships')
  const targets = new Map<string, string>()
  for (const rel of Array.from(relsDoc.getElementsByTagNameNS('*', 'Relationship'))) {
    const id = rel.getAttribute('Id') || ''
    const target = (rel.getAttribute('Target') || '').replace(/\\/g, '/')
    if (!id || !target || /^[a-z]+:/i.test(target) || target.startsWith('//')) continue
    const normalized = target.replace(/^\.?\//, '')
    const full = normalized.startsWith('xl/') ? normalized : `xl/${normalized}`
    if (full.includes('..') || !/^xl\/worksheets\/[^/]+\.xml$/.test(full)) continue
    targets.set(id, full)
  }
  const wbDoc = parseXml(new TextDecoder().decode(archive[workbookPath]), 'workbook')
  const meta = Array.from(wbDoc.getElementsByTagNameNS('*', 'sheet')).map((el, i) => ({
    name: el.getAttribute('name')?.trim() || `工作表${i + 1}`,
    rid: el.getAttribute('r:id') || el.getAttributeNS(REL_NS, 'id') || '',
  })).filter(item => targets.has(item.rid)).slice(0, 5)
  if (!meta.length) throw Error('empty')
  const shared: string[] = archive[sharedPath]
    ? Array.from(parseXml(new TextDecoder().decode(archive[sharedPath]), 'shared strings').getElementsByTagNameNS('*', 'si'),
        si => Array.from(si.getElementsByTagNameNS('*', 't'), t => t.textContent ?? '').join(''))
    : []
  const result: Sheet[] = []
  for (const item of meta) {
    const raw = archive[targets.get(item.rid)!]
    if (!raw) continue
    const doc = parseXml(new TextDecoder().decode(raw), 'worksheet')
    const rows: string[][] = []
    let truncated = false, lastRow = -1, lastCol = -1
    for (const rowEl of Array.from(doc.getElementsByTagNameNS('*', 'row'))) {
      let rowIdx = Number(rowEl.getAttribute('r')) - 1
      if (!Number.isInteger(rowIdx) || rowIdx < 0) rowIdx = rows.length
      if (rowIdx >= MAX_ROWS) { truncated = true; break }
      const row: string[] = []
      let nextCol = 0
      for (const cell of Array.from(rowEl.children).filter(el => el.localName === 'c')) {
        let col = colIndex(cell.getAttribute('r') || '')
        if (col < 0) col = nextCol
        nextCol = col + 1
        if (col >= MAX_COLS) { truncated = true; continue }
        const type = cell.getAttribute('t') || ''
        let value = ''
        if (type === 'inlineStr') {
          value = Array.from(cell.getElementsByTagNameNS('*', 't'), t => t.textContent ?? '').join('')
        } else {
          const rawValue = cell.getElementsByTagNameNS('*', 'v')[0]?.textContent ?? ''
          value = type === 's' ? (shared[Number(rawValue)] ?? '') : type === 'b' ? (rawValue === '1' ? 'TRUE' : 'FALSE') : rawValue
        }
        row[col] = value
        if (value !== '') lastCol = Math.max(lastCol, col)
      }
      if (row.some(value => value !== undefined && value !== '')) lastRow = Math.max(lastRow, rowIdx)
      rows[rowIdx] = row
    }
    const compact: string[][] = []
    for (let r = 0; r <= lastRow; r++) {
      const row = rows[r] ?? []
      compact.push(Array.from({ length: lastCol + 1 }, (_, c) => row[c] ?? ''))
    }
    if (compact.length) result.push({ name: item.name, rows: compact, truncated })
  }
  if (!result.length) throw Error('empty')
  cache.set(file, result)
  return result
}
watch([() => props.file, retry], async (_, __, cleanup) => {
  let stale = false
  cleanup(() => { stale = true })
  loading.value = true
  failure.value = false
  try {
    const parsed = await read(props.file)
    if (!stale) { sheets.value = parsed; index.value = 0 }
  } catch {
    if (!stale) failure.value = true
  }
  if (stale) return
  loading.value = false
  await nextTick()
  if (canvas.value) canvas.value.scrollTop = props.state?.top ?? 0
}, { immediate: true })
onBeforeUnmount(() => {
  if (props.state) Object.assign(props.state, { top: canvas.value?.scrollTop })
})
</script>
<template>
  <p v-if="loading" role="status">正在生成表格预览…</p>
  <template v-else>
    <div v-if="sheets.length > 1" class="excel-tools">
      <button v-for="(sheet, i) in sheets" :key="i" :class="{ active: i === index }" :aria-pressed="i === index" @click="index = i">{{ sheet.name }}</button>
    </div>
    <div class="excel-note" role="status">
      <template v-if="failure">无法读取表格结构。{{ text ? '以下为已解析正文。' : '可下载原件查看。' }} <button @click="retry++">重试</button></template>
      <template v-else>表格预览 · 最多显示 {{ maxRows }} 行 × {{ maxCols }} 列，完整内容或复杂样式请下载原件。<template v-if="currentSheet.truncated"> 当前工作表已截断。</template></template>
    </div>
    <div ref="canvas" class="excel-canvas">
      <div v-if="failure && text" class="excel-fallback">{{ text }}</div>
      <table v-else-if="!failure">
        <tbody>
          <tr v-for="(row, r) in currentSheet.rows" :key="r">
            <th scope="row">{{ r + 1 }}</th>
            <td v-for="c in columns" :key="c">{{ row[c - 1] ?? '' }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </template>
</template>
<style scoped>
.excel-tools,.excel-note{padding:6px 12px;font-size:12px;background:var(--header-bg);color:var(--text-secondary);border-bottom:1px solid var(--line)}
.excel-tools{display:flex;align-items:center;gap:4px;flex-wrap:wrap}
.excel-tools button{border:1px solid var(--line);background:var(--surface);color:var(--text);border-radius:6px;padding:4px 9px;font:inherit;cursor:pointer}
.excel-tools button.active{background:var(--brand-soft);border-color:var(--brand);color:var(--brand-text);font-weight:600}
.excel-note button{border:0;background:none;color:var(--brand);font:inherit;cursor:pointer;text-decoration:underline}
.excel-canvas{flex:1;overflow:auto;min-height:0;padding:12px;background:var(--workspace-canvas)}
table{border-collapse:collapse;min-width:100%;font-size:13px;line-height:1.55;background:var(--paper);color:rgb(26 36 53)}
td,th{padding:6px 9px;border:1px solid #ccd5de;text-align:left;vertical-align:top;white-space:pre-wrap;overflow-wrap:anywhere;max-width:320px}
th{min-width:38px;text-align:right;color:var(--text-muted);background:#f4f7fa;font-weight:500}
tr:first-child td{background:#eff3f8;font-weight:600}
.excel-fallback{white-space:pre-wrap;padding:16px;background:var(--paper);color:rgb(26 36 53);line-height:1.7}
</style>
