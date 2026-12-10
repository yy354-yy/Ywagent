<script setup lang="ts">
/* 运行工作区：只渲染本轮真实数据（事实卡 / 运行节点 / 引用）
 * 没有数据时显示诚实空态，不构造规则版本、分析进度或置信度。 */
import { computed, ref, watch } from 'vue'
import AppIcon from '@/components/icons/AppIcon.vue'
import AgentOrb from '@/components/chat/AgentOrb.vue'
import { useSessionStore } from '@/stores/session'
import type { Citation } from '@/api/types'
import {
  COMMON_STATUS_LABELS,
  COMPLETENESS_LABELS,
  VERDICT_STATUS_LABELS,
  labelOf,
} from '@/utils/labels'

const DISPOSITION_TYPE_TEXT: Record<string, string> = {
  notify: '发送通知',
  analysis_task: '生成分析任务',
  attach_evidence: '附加证据',
  create_ticket: '建单（历史）',
}

const emit = defineEmits<{ collapse: [] }>()
const session = useSessionStore()
const tab = ref<'analysis' | 'run' | 'sources'>('analysis')

const fact = computed(() => session.factCard)

const lastAi = computed(() => {
  for (const m of [...session.messages].reverse()) {
    for (const p of [...m.parts].reverse()) {
      if (p.kind === 'ai') return p
    }
  }
  return null
})

const citations = computed<Citation[]>(() => {
  const part = lastAi.value
  if (!part || part.kind !== 'ai') return []
  const seen = new Set<string>()
  const out: Citation[] = []
  for (const c of part.citations) {
    const key = String(c.chunk_id ?? `${c.document_version_id ?? c.doc_id}:${c.chunk_seq ?? ''}`)
    if (seen.has(key)) continue
    seen.add(key)
    out.push(c)
  }
  return out
})

const nodes = computed(() => session.runNodes)
const doneNodes = computed(() => nodes.value.filter((n) => ['SUCCESS', 'SUCCEEDED', 'FAILED', 'SKIPPED'].includes(n.status)).length)

/* 打开工作区时落到有内容的那一页，避免先看到空态 */
watch([fact, citations, nodes], () => {
  if (tab.value !== 'analysis' || fact.value) return
  if (citations.value.length) tab.value = 'sources'
  else if (nodes.value.length) tab.value = 'run'
}, { immediate: true })

const verdictTone = (c?: string | null) => {
  const k = (c ?? '').toUpperCase()
  if (k === 'CONFIRMED') return 'sev'
  if (k === 'SUSPECTED' || k === 'MANUAL_REQUIRED') return 'warn'
  if (k === 'NORMAL') return 'ok'
  return 'na'
}
const nodeTone = (s: string) => {
  const k = (s || '').toUpperCase()
  if (k === 'RUNNING') return 'run'
  if (k === 'FAILED' || k === 'CANCELED' || k === 'CANCELLED') return 'bad'
  if (k === 'SUCCESS' || k === 'SUCCEEDED') return 'ok'
  return 'na'
}
function fmt(ms: number | null | undefined): string {
  if (ms == null) return '—'
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${ms}ms`
}
function sectionLeaf(path?: string | null): string {
  const raw = (path ?? '').trim()
  if (!raw) return ''
  const leaf = raw.split(' / ').pop() || raw
  return leaf.length > 24 ? `${leaf.slice(0, 24)}…` : leaf
}
const chip = computed(() => ({
  idle: '待开始',
  running: '分析中',
  completed: '已完成',
  failed: '失败',
  canceled: '已取消',
}[session.runStatus]))
</script>

<template>
  <aside class="work m-rail" aria-label="运行工作区">
    <header class="work-head">
      <AgentOrb :size="20" :state="session.runStatus === 'running' ? 'thinking' : 'idle'" />
      <div class="wh-title">
        <span class="wh-kicker">WORKSPACE</span>
        <span class="wh-name">运行工作区</span>
      </div>
      <span class="wh-run" :class="`is-${session.runStatus}`"><i />{{ chip }}</span>
      <button class="wh-fold focusable" type="button" title="收起工作区" @click="emit('collapse')">
        <AppIcon name="chevronRight" :size="13" />
      </button>
    </header>

    <nav class="work-tabs" aria-label="工作区视图">
      <button type="button" class="wt" :class="{ on: tab === 'analysis' }" @click="tab = 'analysis'">分析</button>
      <button type="button" class="wt" :class="{ on: tab === 'run' }" @click="tab = 'run'">
        运行<em v-if="nodes.length">{{ doneNodes }}/{{ nodes.length }}</em>
      </button>
      <button type="button" class="wt" :class="{ on: tab === 'sources' }" @click="tab = 'sources'">
        来源<em v-if="citations.length">{{ citations.length }}</em>
      </button>
    </nav>

    <div class="work-body">
      <!-- 分析 -->
      <template v-if="tab === 'analysis'">
        <template v-if="fact">
          <section class="blk">
            <div class="bk-title">根因结论</div>
            <div class="verdict" :class="`is-${verdictTone(fact.root_cause_status.conclusion)}`">
              <span class="vd-main"><i />{{ labelOf(VERDICT_STATUS_LABELS, fact.root_cause_status.conclusion) }}</span>
              <span class="vd-sub">
                证据 {{ labelOf(COMPLETENESS_LABELS, fact.root_cause_status.evidence_completeness) }}
                <template v-if="fact.root_cause_status.review_required"> · 需人工复核</template>
              </span>
            </div>
          </section>

          <section class="blk">
            <div class="bk-title">候选根因</div>
            <div v-for="(c, i) in fact.candidates" :key="`${c.asset_id}-${c.cause_code}-${i}`" class="cand">
              <div class="cand-top">
                <span class="mono">{{ c.cause_code }}</span>
                <span class="cand-cnt">支持 {{ c.supporting.length }} · 缺失 {{ c.missing.length }}</span>
              </div>
              <div v-if="c.supporting.length" class="cand-tags">
                <span v-for="s in c.supporting.slice(0, 4)" :key="s" class="tag ok">{{ s }}</span>
              </div>
              <div v-if="c.missing.length" class="cand-tags">
                <span v-for="s in c.missing.slice(0, 4)" :key="s" class="tag miss">{{ s }}</span>
              </div>
            </div>
            <p v-if="!fact.candidates.length" class="none">本轮未返回候选根因。</p>
          </section>

          <section class="blk">
            <div class="bk-title">影响范围</div>
            <dl class="kv">
              <dt>已观测</dt>
              <dd>{{ fact.impact.observed.join(' · ') || '—' }}</dd>
              <dt>潜在</dt>
              <dd>{{ fact.impact.potential.join(' · ') || '—' }}</dd>
            </dl>
          </section>

          <section class="blk">
            <div class="bk-title">证据条目</div>
            <div class="ev">
              <span class="ev-n mono">{{ fact.incident.biz_no }}</span>
              <span class="ev-t">{{ fact.incident.title || '—' }}</span>
            </div>
            <div v-for="m in fact.metrics" :key="`${m.metric_code}-${m.at}`" class="ev">
              <span class="ev-n mono">{{ m.metric_code }}</span>
              <span class="ev-t">{{ m.value }}{{ m.unit === 'percent' ? '%' : '' }}</span>
              <span class="ev-at mono">{{ m.at.slice(11, 19) }}</span>
            </div>
          </section>

          <section v-if="fact.intents?.length" class="blk">
            <div class="bk-title">处置动作</div>
            <div v-for="(it, i) in fact.intents" :key="`${it.type}-${i}`" class="ev">
              <span class="ev-n mono">{{ it.type }}</span>
              <span class="ev-t">{{ DISPOSITION_TYPE_TEXT[it.type] ?? it.type }}</span>
            </div>
          </section>
        </template>
        <div v-else class="none-state">
          <AppIcon name="activity" :size="18" />
          <p>本轮还没有返回事实卡。</p>
          <span>事件类问题会在这里给出结论、候选根因与影响范围。</span>
        </div>
      </template>

      <!-- 运行 -->
      <template v-else-if="tab === 'run'">
        <div v-if="nodes.length" class="time-line">
          <div v-for="n in nodes" :key="`${n.node_id}-${n.attempt}`" class="node">
            <span class="node-dot" :class="nodeTone(n.status)" />
            <div class="node-body">
              <div class="node-name mono">{{ n.node_id }}</div>
              <div class="node-meta">
                <span class="node-st" :class="nodeTone(n.status)">{{ labelOf(COMMON_STATUS_LABELS, n.status) }}</span>
                <span v-if="n.attempt > 1" class="mono">第 {{ n.attempt }} 次</span>
                <span class="mono node-ms">{{ fmt(n.duration_ms) }}</span>
              </div>
            </div>
          </div>
        </div>
        <div v-else class="none-state">
          <AppIcon name="git" :size="18" />
          <p>还没有收到运行节点。</p>
          <span>发送问题后，节点会按实际执行顺序出现在这里。</span>
        </div>
      </template>

      <!-- 来源 -->
      <template v-else>
        <div v-if="citations.length" class="src-list">
          <div v-for="(c, i) in citations" :key="c.chunk_id ?? `${c.doc_id}-${i}`" class="src">
            <span class="src-i">{{ i + 1 }}</span>
            <div class="src-body">
              <div class="src-doc">{{ c.doc_name || c.doc_id }}</div>
              <div class="src-meta mono">
                v{{ c.version }}<template v-if="c.chunk_seq"> · 段 {{ c.chunk_seq }}</template><template v-if="sectionLeaf(c.section_path || c.section)"> · {{ sectionLeaf(c.section_path || c.section) }}</template><template v-if="c.page"> · P{{ c.page }}</template>
              </div>
            </div>
          </div>
        </div>
        <div v-else class="none-state">
          <AppIcon name="doc" :size="18" />
          <p>本轮回答没有引用来源。</p>
          <span>知识库命中后会在这里列出文档、版本与命中段。</span>
        </div>
      </template>
    </div>
  </aside>
</template>

<style scoped>
.work {
  width: 100%;
  height: 100%;
  flex: none;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background:
    radial-gradient(120% 50% at 0% 0%, rgba(145, 168, 204, 0.06), transparent 60%),
    linear-gradient(180deg, rgba(18, 24, 34, 0.78), rgba(10, 14, 21, 0.86));
  backdrop-filter: blur(28px) saturate(1.1);
  -webkit-backdrop-filter: blur(28px) saturate(1.1);
}
.work-head {
  flex: none;
  height: 46px;
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 0 10px 0 16px;
  border-bottom: 1px solid var(--line);
}
.wh-title {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}
.wh-kicker {
  font-family: var(--font-mono);
  font-size: 8.5px;
  letter-spacing: 0.16em;
  color: var(--txt-3);
}
.wh-name {
  font-size: 12px;
  font-weight: 650;
  color: var(--txt);
}
.wh-run {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 10px;
  color: var(--txt-3);
}
.wh-run i {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--txt-3);
}
.wh-run.is-running i {
  background: var(--warn);
  animation: wr 1.5s ease-in-out infinite;
}
.wh-run.is-completed i {
  background: var(--ok);
}
.wh-run.is-failed i {
  background: var(--sev);
}
.wh-run.is-canceled i {
  background: var(--warn);
}
@keyframes wr {
  50% {
    opacity: 0.3;
  }
}
.wh-fold {
  flex: none;
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--txt-3);
}
.wh-fold:hover {
  background: rgba(255, 255, 255, 0.06);
  color: var(--txt-2);
}

.work-tabs {
  flex: none;
  display: flex;
  gap: 2px;
  padding: 8px 12px 0;
  border-bottom: 1px solid var(--line);
}
.wt {
  position: relative;
  display: inline-flex;
  align-items: baseline;
  gap: 5px;
  padding: 6px 10px 9px;
  border: 0;
  background: transparent;
  color: var(--txt-3);
  font-size: 12px;
  font-weight: 550;
}
.wt::after {
  content: '';
  position: absolute;
  left: 8px;
  right: 8px;
  bottom: -1px;
  height: 2px;
  border-radius: 2px;
  background: transparent;
}
.wt.on {
  color: var(--txt);
  font-weight: 640;
}
.wt.on::after {
  background: var(--acc);
  box-shadow: 0 0 10px rgba(145, 168, 204, 0.5);
}
.wt em {
  font-family: var(--font-mono);
  font-size: 9.5px;
  font-style: normal;
  color: var(--txt-3);
}
.work-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 14px 16px 20px;
}
.blk {
  margin-bottom: 18px;
}
.blk:last-child {
  margin-bottom: 0;
}
.bk-title {
  margin-bottom: 7px;
  font-size: 10px;
  font-weight: 650;
  letter-spacing: 0.1em;
  color: var(--txt-3);
}
.verdict {
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.03);
}
.verdict.is-sev {
  border-color: rgba(255, 122, 113, 0.3);
  background: rgba(255, 90, 80, 0.07);
}
.verdict.is-warn {
  border-color: rgba(226, 163, 54, 0.3);
  background: rgba(226, 163, 54, 0.07);
}
.verdict.is-ok {
  border-color: rgba(122, 205, 176, 0.26);
  background: rgba(122, 205, 176, 0.06);
}
.vd-main {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
  font-weight: 620;
  color: var(--txt);
}
.vd-main i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--txt-3);
}
.verdict.is-sev .vd-main i {
  background: var(--sev);
}
.verdict.is-warn .vd-main i {
  background: var(--warn);
}
.verdict.is-ok .vd-main i {
  background: var(--ok);
}
.vd-sub {
  display: block;
  margin-top: 3px;
  font-size: 10.5px;
  color: var(--txt-2);
}
.cand {
  padding: 8px 0;
  border-top: 1px solid rgba(255, 255, 255, 0.05);
}
.cand:first-of-type {
  border-top: 0;
}
.cand-top {
  display: flex;
  align-items: baseline;
  gap: 8px;
}
.cand-top .mono {
  font-size: 11px;
  color: var(--txt);
}
.cand-cnt {
  margin-left: auto;
  font-family: var(--font-mono);
  font-size: 9.5px;
  color: var(--txt-3);
}
.cand-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 5px;
}
.tag {
  padding: 1px 6px;
  border-radius: 5px;
  font-size: 9.5px;
}
.tag.ok {
  background: rgba(122, 205, 176, 0.1);
  color: #a4e0cb;
}
.tag.miss {
  background: rgba(226, 163, 54, 0.1);
  color: #efb95f;
}
.kv {
  display: grid;
  grid-template-columns: 62px minmax(0, 1fr);
  row-gap: 5px;
  column-gap: 10px;
}
.kv dt {
  font-size: 11px;
  color: var(--txt-3);
}
.kv dd {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.55;
  color: var(--txt-2);
  word-break: break-word;
}
.ev {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 5px 0;
  border-top: 1px solid rgba(255, 255, 255, 0.045);
  font-size: 11.5px;
}
.ev:first-of-type {
  border-top: 0;
}
.ev-n {
  flex: none;
  max-width: 62%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 10.5px;
  color: var(--txt);
}
.ev-t {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--txt-2);
}
.ev-at {
  margin-left: auto;
  font-size: 9.5px;
  color: var(--txt-3);
}
.time-line {
  position: relative;
  padding-left: 14px;
}
.time-line::before {
  content: '';
  position: absolute;
  left: 4px;
  top: 6px;
  bottom: 6px;
  width: 1px;
  background: var(--line);
}
.node {
  position: relative;
  display: flex;
  gap: 8px;
  padding: 6px 0;
}
.node-dot {
  position: absolute;
  left: -13px;
  top: 10px;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--txt-3);
  box-shadow: 0 0 0 3px rgba(16, 20, 23, 0.9);
}
.node-dot.ok {
  background: var(--ok);
}
.node-dot.run {
  background: var(--warn);
  animation: wr 1.5s ease-in-out infinite;
}
.node-dot.bad {
  background: var(--sev);
}
.node-body {
  min-width: 0;
  flex: 1;
}
.node-name {
  font-size: 10.5px;
  color: var(--txt);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.node-meta {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-top: 2px;
  font-size: 9.5px;
  color: var(--txt-3);
}
.node-st.ok {
  color: #a4e0cb;
}
.node-st.run {
  color: #efb95f;
}
.node-st.bad {
  color: #ff9b93;
}
.node-ms {
  margin-left: auto;
}
.src-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
}
.src {
  display: flex;
  gap: 9px;
  padding: 8px 10px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.022);
}
.src-i {
  flex: none;
  display: grid;
  place-items: center;
  width: 17px;
  height: 17px;
  border-radius: 5px;
  background: rgba(145, 168, 204, 0.14);
  color: #cdd8e8;
  font-family: var(--font-mono);
  font-size: 9.5px;
}
.src-body {
  min-width: 0;
}
.src-doc {
  font-size: 11.5px;
  color: var(--txt);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.src-meta {
  margin-top: 2px;
  font-size: 9.5px;
  color: var(--txt-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.none {
  font-size: 11px;
  color: var(--txt-3);
}
.none-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  margin-top: 36px;
  padding: 0 12px;
  text-align: center;
  color: var(--txt-3);
}
.none-state p {
  font-size: 12px;
  color: var(--txt-2);
}
.none-state span {
  font-size: 10.5px;
  line-height: 1.6;
}
</style>
