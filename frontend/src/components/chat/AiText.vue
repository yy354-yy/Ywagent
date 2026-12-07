<script setup lang="ts">
/* AI 流式正文：Markdown 排版 + 行内 [n] 引用 + 底部来源细线
 * 普通问答保持正文排版；只有真实结构化数据才由事实卡/工作区承接。 */
import { computed } from 'vue'
import type { Citation } from '@/api/types'
import AgentOrb from './AgentOrb.vue'
import { renderMarkdown } from '@/utils/markdown'

const props = defineProps<{ text: string; streaming: boolean; citations: Citation[] }>()

const html = computed(() => {
  const body = renderMarkdown(props.text)
  return props.streaming ? `${body}<span class="md-cursor" aria-hidden="true"></span>` : body
})

/* 引用源：按片段去重（同一篇文档会有多条，靠段序号区分），最多显示 8 条；
 * 序号沿用原始位置，保证正文里的 [n] 仍能对上。 */
const uniqueCitations = computed(() => {
  const seen = new Set<string>()
  const out: Array<{ c: Citation; n: number }> = []
  props.citations.forEach((c, i) => {
    const key = String(c.chunk_id ?? `${c.document_version_id ?? c.doc_id}:${c.chunk_seq ?? ''}`)
    if (seen.has(key) || out.length >= 8) return
    seen.add(key)
    out.push({ c, n: i + 1 })
  })
  return out
})

/** 章节路径只取末级，避免一行过长 */
function sectionLeaf(c: Citation): string {
  const raw = (c.section_path || c.section || '').trim()
  if (!raw) return ''
  const leaf = raw.split(' / ').pop() || raw
  return leaf.length > 26 ? `${leaf.slice(0, 26)}…` : leaf
}

function metaOf(c: Citation): string {
  const parts = [`v${c.version}`]
  if (c.chunk_seq) parts.push(`段 ${c.chunk_seq}`)
  const leaf = sectionLeaf(c)
  if (leaf) parts.push(leaf)
  if (c.page) parts.push(`P${c.page}`)
  return parts.join(' · ')
}
</script>

<template>
  <div class="ai fade-in">
    <div class="ai-head">
      <AgentOrb :size="22" :state="props.streaming ? 'streaming' : 'idle'" />
      <span class="ai-name">智能运维助手</span>
      <span v-if="props.streaming" class="ai-live"><i />生成中</span>
    </div>
    <!-- renderMarkdown 内部已做全量转义，只输出受控标签 -->
    <div class="ai-text md" v-html="html" />
    <div v-if="uniqueCitations.length" class="srcs">
      <div class="srcs-title">依据 · {{ uniqueCitations.length }} 条</div>
      <div v-for="item in uniqueCitations" :key="item.c.chunk_id ?? item.n" class="src-row">
        <span class="src-idx">{{ item.n }}</span>
        <span class="src-doc">{{ item.c.doc_name || item.c.doc_id }}</span>
        <span class="src-meta">{{ metaOf(item.c) }}</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.ai {
  width: 100%;
  max-width: 100%;
  color: var(--txt);
}
.ai-head {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-bottom: 8px;
}
.ai-name {
  font-size: 11.5px;
  font-weight: 640;
  color: var(--txt-2);
}
.ai-live {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin-left: 2px;
  font-size: 10px;
  color: var(--txt-3);
}
.ai-live i {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--acc);
  animation: live 1.4s ease-in-out infinite;
}
@keyframes live {
  50% {
    opacity: 0.25;
  }
}

/* ── Markdown 正文 ─────────────────────────────────────────── */
.md {
  font-size: 13.5px;
  line-height: 1.86;
  color: var(--txt);
  word-break: break-word;
}
.md :deep(p) {
  margin: 0 0 10px;
}
.md :deep(p:last-child) {
  margin-bottom: 0;
}
.md :deep(h3),
.md :deep(h4),
.md :deep(h5),
.md :deep(h6) {
  margin: 18px 0 8px;
  font-weight: 680;
  line-height: 1.35;
  letter-spacing: -0.015em;
  color: var(--txt);
}
.md :deep(h3) {
  font-size: 17px;
}
.md :deep(h4) {
  font-size: 15px;
}
.md :deep(h5) {
  font-size: 13.5px;
  color: var(--txt-strong);
}
.md :deep(h6) {
  font-size: 12.5px;
  color: var(--txt-2);
}
.md :deep(strong) {
  font-weight: 680;
  color: #f2f4f9;
}
.md :deep(em) {
  color: var(--txt-strong);
}
.md :deep(a) {
  color: #b9cbe4;
  text-decoration: underline;
  text-decoration-color: rgba(145, 168, 204, 0.4);
  text-underline-offset: 2px;
}
.md :deep(code) {
  padding: 1px 5px;
  border-radius: 5px;
  border: 1px solid rgba(187, 188, 203, 0.14);
  background: rgba(0, 0, 0, 0.3);
  font-family: var(--font-mono);
  font-size: 0.88em;
  color: #c9d6e6;
}
.md :deep(pre) {
  position: relative;
  margin: 12px 0;
  padding: 13px 15px;
  border-radius: 12px;
  border: 1px solid rgba(187, 188, 203, 0.13);
  background:
    radial-gradient(100% 80% at 0% 0%, rgba(255, 255, 255, 0.045), transparent 60%),
    rgba(5, 8, 13, 0.72);
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.05), 0 8px 22px rgba(0, 0, 0, 0.28);
  overflow-x: auto;
}
.md :deep(pre code) {
  padding: 0;
  border: 0;
  background: none;
  font-size: 12px;
  line-height: 1.7;
  color: #c3cede;
}
.md :deep(pre[data-lang])::before {
  content: attr(data-lang);
  position: absolute;
  top: 7px;
  right: 11px;
  font-family: var(--font-mono);
  font-size: 9px;
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: var(--txt-3);
}
.md :deep(ul),
.md :deep(ol) {
  margin: 6px 0 12px;
  padding-left: 20px;
}
.md :deep(li) {
  margin: 4px 0;
  padding-left: 2px;
}
.md :deep(li)::marker {
  color: rgba(145, 168, 204, 0.7);
}
.md :deep(blockquote) {
  margin: 12px 0;
  padding: 8px 13px;
  border-left: 2px solid rgba(145, 168, 204, 0.5);
  border-radius: 0 8px 8px 0;
  background: rgba(145, 168, 204, 0.055);
  color: var(--txt-2);
}
.md :deep(hr) {
  margin: 18px 0;
  border: 0;
  height: 1px;
  background: linear-gradient(90deg, transparent, rgba(187, 188, 203, 0.22), transparent);
}
.md :deep(.md-table-wrap) {
  margin: 12px 0;
  overflow-x: auto;
  border-radius: 11px;
  border: 1px solid rgba(187, 188, 203, 0.12);
  background: rgba(9, 13, 19, 0.55);
}
.md :deep(table) {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}
.md :deep(th) {
  padding: 8px 12px;
  text-align: left;
  font-weight: 640;
  font-size: 11px;
  letter-spacing: 0.04em;
  color: var(--txt-2);
  background: rgba(255, 255, 255, 0.035);
  border-bottom: 1px solid rgba(187, 188, 203, 0.13);
  white-space: nowrap;
}
.md :deep(td) {
  padding: 8px 12px;
  border-bottom: 1px solid rgba(187, 188, 203, 0.07);
  color: var(--txt);
  vertical-align: top;
}
.md :deep(tr:last-child td) {
  border-bottom: 0;
}
.md :deep(tbody tr:hover td) {
  background: rgba(255, 255, 255, 0.022);
}
.md :deep(.md-ref) {
  display: inline-grid;
  place-items: center;
  min-width: 15px;
  height: 15px;
  padding: 0 3px;
  margin: 0 1px 0 2px;
  border-radius: 4px;
  background: rgba(145, 168, 204, 0.16);
  color: #cdd8e8;
  font-family: var(--font-mono);
  font-size: 9.5px;
  line-height: 1;
  vertical-align: 4px;
  cursor: pointer;
}
.md :deep(.md-ref:hover) {
  background: rgba(145, 168, 204, 0.3);
}
.md :deep(.md-cursor) {
  display: inline-block;
  width: 7px;
  height: 14px;
  margin-left: 2px;
  background: var(--acc);
  vertical-align: -2px;
  animation: bk 1s steps(2) infinite;
}
@keyframes bk {
  50% {
    opacity: 0;
  }
}

/* 来源 */
.srcs {
  margin-top: 12px;
  padding-top: 9px;
  border-top: 1px solid var(--line);
}
.srcs-title {
  margin-bottom: 3px;
  font-family: var(--font-mono);
  font-size: 9.5px;
  letter-spacing: 0.12em;
  text-transform: uppercase;
  color: var(--txt-3);
}
.src-row {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 4px 0;
  font-size: 11.5px;
  color: var(--txt-2);
  border-bottom: 1px solid rgba(187, 188, 203, 0.045);
}
.src-row:last-child {
  border-bottom: 0;
}
.src-idx {
  flex: none;
  display: grid;
  place-items: center;
  width: 15px;
  height: 15px;
  border-radius: 4px;
  background: rgba(145, 168, 204, 0.14);
  color: #cdd8e8;
  font-family: var(--font-mono);
  font-size: 9.5px;
}
.src-doc {
  flex: none;
  max-width: 46%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--txt);
}
.src-meta {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: var(--font-mono);
  font-size: 10px;
  color: var(--txt-3);
}
</style>
