<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { BookOpen, ChevronRight, FileText } from 'lucide-vue-next'
import type { Citation } from '@/api/types'
import { downloadFile } from '@/api/client'
import { renderMarkdown } from '@/utils/markdown'
import { isAgentArtifactDownloadHref } from '@/utils/chatFiles'
import { chartBlocks } from './chartData'
import AnswerChart from './AnswerChart.vue'
const props = defineProps<{ text: string; streaming: boolean; citations: Citation[] }>()
const emit = defineEmits<{ cite: [source: Citation]; locate: [file: string, line: number]; downloadError: [message: string] }>()
const displayed = ref(props.text)
let frame = 0
watch([() => props.text, () => props.streaming], () => {
  if (!props.streaming) { cancelAnimationFrame(frame); frame = 0; displayed.value = props.text }
  else if (!frame) frame = requestAnimationFrame(() => { frame = 0; displayed.value = props.text })
})
onBeforeUnmount(() => cancelAnimationFrame(frame))
const logRefs = computed(() => {
  const refs = new Map<string, { file: string; line: number }>()
  if (props.streaming) return []
  for (const m of props.text.matchAll(/([\w.\-\u4e00-\u9fff]+\.log)(?::|：|#L|\s+第\s*)(\d{1,8})/gi)) {
    refs.set(m[0], { file: m[1], line: Number(m[2]) })
    if (refs.size >= 12) break
  }
  return [...refs.values()]
})
async function onBodyClick(ev: MouseEvent) {
  const anchor = (ev.target as HTMLElement).closest<HTMLAnchorElement>('a')
  if (anchor) {
    const href = anchor.getAttribute('href') ?? ''
    if (isAgentArtifactDownloadHref(href)) {
      ev.preventDefault()
      const filename = (anchor.textContent || '生成文件').trim()
      void downloadFile(href, filename).catch(err => {
        emit('downloadError', err instanceof Error ? err.message : '文件下载失败，请稍后重试')
      })
      return
    }
  }
  const button = (ev.target as HTMLElement).closest<HTMLButtonElement>('button')
  if (!button) return
  if (button.hasAttribute('data-copy')) {
    const code = button.parentElement?.querySelector('code')
    if (!code) return
    try {
      await navigator.clipboard.writeText(code.textContent ?? '')
      button.textContent = '已复制'
    } catch { button.textContent = '复制失败，请手动选择' }
    window.setTimeout(() => { button.textContent = '复制' }, 1800)
    return
  }
  const source = props.citations[Number(button.dataset.citeN) - 1]
  if (source) emit('cite', source)
}
// Preserve escaped markup and never match citations inside links, code or element attributes.
const blocks = computed(() => chartBlocks(displayed.value, props.streaming))
const html = (sourceText: string) => renderMarkdown(sourceText).replace(
  /<code\b[^>]*>[\s\S]*?<\/code>|<a\b[^>]*>[\s\S]*?<\/a>|<[^>]*>|\[[Ee]?(\d{1,3})\]/g,
  (raw, digits?: string) => {
    if (raw.startsWith('<pre ')) return raw + '<button data-copy type="button">复制</button>'
    const n = Number(digits)
    if (!n || !props.citations[n - 1]) return raw
    return `<button class="md-ref" type="button" data-cite-n="${n}" aria-label="查看来源 ${n}">${n}</button>`
  },
)
function meta(c: Citation) {
  const location = c.page ? `第 ${c.page} 页` : c.line ? `第 ${c.line} 行` : c.chunk_seq != null ? `段 ${c.chunk_seq}` : ''
  return [c.version && `v${c.version}`,location,c.section_path || c.section || c.snippet].filter(Boolean).join(' · ')
}
</script>
<template>
  <div class="response">
    <template v-for="(block,index) in blocks" :key="index">
      <div v-if="block.language==='markdown'" class="answer-body" @click="onBodyClick" v-html="html(block.raw)" />
      <AnswerChart v-else :block="block">
        <div v-if="block.table" class="answer-body" @click="onBodyClick" v-html="html(block.raw)" />
      </AnswerChart>
    </template>
    <section v-if="citations.length || logRefs.length" class="references">
      <h3><BookOpen :size="17" />引用来源</h3>
      <div class="ref-list">
        <button v-for="(c,i) in citations" :key="i" type="button" :title="[c.doc_name,meta(c)].join(' ')" @click="emit('cite', c)">
          <span><FileText :size="16" :class="{pdf:/\.pdf$/i.test(c.doc_name ?? '')}" />{{i+1}}. {{c.doc_name || c.doc_id || '来源文档'}}</span>
          <small>{{meta(c)}}</small><ChevronRight :size="16" />
        </button>
        <button v-for="r in logRefs" :key="r.file+':'+r.line" type="button" @click="emit('locate',r.file,r.line)">
          <span><FileText :size="16" />{{r.file}}</span><small>第 {{r.line}} 行</small><ChevronRight :size="16" />
        </button>
      </div>
    </section>
  </div>
</template>
<style scoped>
.response{min-width:0;max-width:100%;font-size:15px;line-height:1.7;color:var(--text);overflow-wrap:anywhere;container:response / inline-size}
.answer-body :deep(:is(p,ul,ol,blockquote,pre,.md-table-wrap)){margin:10px 0}
.answer-body :deep(:is(h3,h4,h5,h6)),.references h3{font-size:16px;line-height:26px;margin:18px 0 6px;font-weight:650}
.answer-body :deep(h3){font-size:21px;line-height:32px}.answer-body :deep(h4){font-size:18px;line-height:28px}
.answer-body :deep(> :first-child){margin-top:0}.answer-body :deep(> :last-child){margin-bottom:0}
.answer-body :deep(:is(ol,ul)){padding-inline-start:23px}.answer-body :deep(ol){list-style:decimal}.answer-body :deep(ul){list-style:disc}
.answer-body :deep(blockquote){border-left:3px solid var(--line-strong);padding-left:14px;color:var(--text-secondary)}.answer-body :deep(a){color:var(--brand)}
.answer-body :deep(code){font:13px/21px var(--font-mono);padding:2px 5px;border-radius:4px;background:var(--surface-muted)}
.answer-body :deep(pre){position:relative;border:1px solid var(--line);border-radius:10px;background:var(--surface-muted);padding:8px 14px}
.answer-body :deep(pre::before){content:attr(data-lang);display:block;height:24px;font:12px/24px var(--font-mono);color:var(--text-muted)}
.answer-body :deep(pre code){display:block;white-space:pre;overflow:auto;padding:6px 0;max-width:100%}
.answer-body :deep(button){color:var(--brand);background:none;border:none;cursor:pointer;font-size:12px}.answer-body :deep([data-copy]){position:absolute;right:8px;top:4px;min-height:30px}
.answer-body :deep(.md-ref){font-weight:600;background:var(--brand-soft);border-radius:5px;min-width:20px;padding:2px 4px;margin-inline:2px}
.answer-body :deep(.md-table-wrap){overflow:auto}.answer-body :deep(table){width:100%;border-collapse:collapse;font-size:14px}.answer-body :deep(:is(th,td)){border:1px solid var(--line);padding:6px 10px;text-align:left;min-width:6em}.answer-body :deep(th){background:var(--surface-muted)}
.references h3{display:flex;align-items:center;gap:8px}.references svg{color:var(--brand)}.references .pdf{color:var(--danger)}
.ref-list{border:1px solid var(--line);border-radius:10px;overflow:hidden}.ref-list button{display:grid;align-items:center;gap:12px;grid-template-columns:minmax(0,36%) minmax(0,1fr) 16px;width:100%;padding:9px 12px;border:0;background:var(--surface);text-align:left;cursor:pointer;color:var(--brand);font-size:13px}
.ref-list button+button{border-top:1px solid var(--line)}.ref-list button:hover,.ref-list button:focus-visible{background:var(--surface-muted)}.ref-list button:focus-visible{outline-offset:-2px}
.ref-list :is(span,small){min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.ref-list span svg{display:inline;vertical-align:middle;margin-right:5px}.ref-list small{color:var(--text-secondary);font-size:13px}
@container response (max-width:450px){.ref-list button{grid-template-columns:1fr 16px;gap:4px}.ref-list small{grid-row:2}.ref-list button>svg{grid-column:2;grid-row:1/3}}
</style>
