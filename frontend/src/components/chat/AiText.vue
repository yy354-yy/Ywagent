<script setup lang="ts">
/* AI 流式正文：无边框流式排版 + 行内 [n] 引用上标 + 底部来源细线 */
import { computed } from 'vue'
import type { Citation } from '@/api/types'

const props = defineProps<{ text: string; streaming: boolean; citations: Citation[] }>()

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

/* 将文本按 [n] 切段，n 渲染为上标 */
const segments = computed(() => {
  const out: Array<{ ref: number | null; text: string }> = []
  const re = /\[(\d+)\]/g
  let last = 0
  let m: RegExpExecArray | null
  while ((m = re.exec(props.text))) {
    if (m.index > last) out.push({ ref: null, text: props.text.slice(last, m.index) })
    out.push({ ref: Number(m[1]), text: '' })
    last = m.index + m[0].length
  }
  if (last < props.text.length) out.push({ ref: null, text: props.text.slice(last) })
  return out
})
</script>

<template>
  <div class="ai fade-in">
    <div class="ai-head">
      <span class="ai-mark" aria-hidden="true">AI</span>
      <span class="ai-name">智能运维助手</span>
      <span v-if="props.streaming" class="ai-live"><i />生成中</span>
    </div>
    <div class="ai-text">
      <span v-for="(seg, i) in segments" :key="i">
        <sup v-if="seg.ref !== null" class="ref">{{ seg.ref }}</sup>
        <template v-else>{{ seg.text }}</template>
      </span>
      <span v-if="props.streaming" class="cursor" />
    </div>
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
  margin-bottom: 7px;
}
.ai-mark {
  display: grid;
  place-items: center;
  width: 22px;
  height: 22px;
  border-radius: 7px;
  border: 1px solid rgba(76, 141, 255, 0.34);
  background: rgba(76, 141, 255, 0.12);
  color: #a9c8ff;
  font-family: var(--font-mono);
  font-size: 9px;
  font-weight: 650;
  letter-spacing: 0.02em;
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
.ai-text {
  font-size: 13.5px;
  line-height: 1.86;
  color: var(--txt);
  white-space: pre-wrap;
  word-break: break-word;
}
.ref {
  display: inline-grid;
  place-items: center;
  min-width: 15px;
  height: 15px;
  padding: 0 3px;
  margin: 0 1px 0 2px;
  border-radius: 4px;
  background: rgba(76, 141, 255, 0.16);
  color: #a9c8ff;
  font-family: var(--font-mono);
  font-size: 9.5px;
  line-height: 1;
  vertical-align: 4px;
  cursor: pointer;
}
.ref:hover {
  background: rgba(76, 141, 255, 0.3);
}
.cursor {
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
  border-bottom: 1px solid rgba(255, 255, 255, 0.035);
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
  background: rgba(76, 141, 255, 0.14);
  color: #a9c8ff;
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
