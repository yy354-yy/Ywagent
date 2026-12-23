<script setup lang="ts">
/* 运行工作区：只渲染本轮真实数据（事实卡 / 运行节点 / 引用）
 * 没有数据时显示诚实空态，不构造规则版本、分析进度或置信度。 */
import { computed, ref, watch } from 'vue'
import AppIcon from '@/components/icons/AppIcon.vue'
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

const emit = defineEmits<{ cite: [source: Citation] }>()
const session = useSessionStore()
const tab = ref<'analysis' | 'run' | 'sources'>('analysis')

/* 节点中文名与职责说明（M4-82）：点击节点展开详情 */
const NODE_META: Record<string, { label: string; desc: string }> = {
  decision: { label: '意图决策', desc: '分析你的问题属于哪类，决定走哪条处理路径' },
  retrieve: { label: '知识检索', desc: '从知识库召回与问题相关的资料片段' },
  compose: { label: '组织回答', desc: '汇总工具结果与检索内容，生成最终回答' },
  factcard: { label: '事实卡', desc: '整理故障分析的关键事实与结论状态' },
  plan_execute: { label: '工具取证', desc: '按计划逐步调用工具收集证据' },
  format: { label: '结构化输出', desc: '把检索结果整理成结构化列表' },
  validate: { label: '结论校验', desc: '校验根因分析的证据是否支撑结论' },
}
const expandedNode = ref<string | null>(null)

function nodeMeta(nodeId: string): { label: string; desc: string } {
  return NODE_META[nodeId] ?? { label: nodeId, desc: '' }
}

function toggleNode(nodeId: string, attempt: number): void {
  const key = `${nodeId}-${attempt}`
  expandedNode.value = expandedNode.value === key ? null : key
}

const fact = computed(() => session.factCard)

// 编号只在一轮回答内有效；旧回答从各自的行内引用或文末依据打开。
const citations = computed<Citation[]>(() => {
  for (const message of [...session.messages].reverse()) {
    for (const part of [...message.parts].reverse()) {
      if (part.kind === 'user') return []
      if (part.kind === 'ai' && part.citations.length) return part.citations
    }
  }
  return []
})

const nodes = computed(() => session.runNodes)

/* 打开工作区时落到有内容的那一页，避免先看到空态 */
watch([fact, citations, () => nodes.value.length], () => {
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
</script>

<template>
  <aside class="work" aria-label="会话详情">
    <nav class="work-tabs" aria-label="工作区视图">
      <button type="button" class="wt" :class="{ on: tab === 'analysis' }" @click="tab = 'analysis'">分析</button>
      <button type="button" class="wt" :class="{ on: tab === 'run' }" @click="tab = 'run'">
        执行过程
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
          <p>暂无分析结果</p>
        </div>
      </template>

      <!-- 运行 -->
      <template v-else-if="tab === 'run'">
        <div v-if="nodes.length" class="time-line">
          <div v-for="n in nodes" :key="`${n.node_id}-${n.attempt}`" class="node"
               role="button" @click="toggleNode(n.node_id, n.attempt)">
            <span class="node-dot" :class="nodeTone(n.status)" />
            <div class="node-body">
              <div class="node-name">{{ nodeMeta(n.node_id).label }}</div>
              <div class="node-meta">
                <span class="node-st" :class="nodeTone(n.status)">{{ labelOf(COMMON_STATUS_LABELS, n.status) }}</span>
                <span v-if="n.attempt > 1" class="mono">第 {{ n.attempt }} 次</span>
                <span class="mono node-ms">{{ fmt(n.duration_ms) }}</span>
              </div>
            </div>
          </div>
          <div v-for="n in nodes" :key="`detail-${n.node_id}-${n.attempt}`"
               v-show="expandedNode === `${n.node_id}-${n.attempt}`" class="node-detail">
            <div class="node-desc">{{ nodeMeta(n.node_id).desc || '该节点暂无说明。' }}</div>
            <div class="mono">节点标识：{{ n.node_id }} · 耗时：{{ fmt(n.duration_ms) }} · 尝试：{{ n.attempt }} 次</div>
          </div>
        </div>
        <div v-else class="none-state">
          <AppIcon name="git" :size="18" />
          <p>暂无执行记录</p>
        </div>
      </template>

      <!-- 来源 -->
      <template v-else>
        <div v-if="citations.length" class="src-list">
          <button v-for="(c, i) in citations" :key="i" type="button" class="src src-click"
                  title="查看命中分段" @click="emit('cite', c)">
            <span class="src-i">{{ i + 1 }}</span>
            <span class="src-body">
              <span class="src-doc">{{ c.doc_name || c.doc_id || '来源文档' }}</span>
              <span class="src-meta">
                <template v-if="c.version">v{{ c.version }}</template><template v-if="c.chunk_seq != null"> · 段 {{ c.chunk_seq }}</template><template v-if="sectionLeaf(c.section_path || c.section)"> · {{ sectionLeaf(c.section_path || c.section) }}</template><template v-if="c.page"> · P{{ c.page }}</template>
              </span>
            </span>
            <span class="src-arrow" aria-hidden="true">›</span>
          </button>
        </div>
        <div v-else class="none-state">
          <AppIcon name="doc" :size="18" />
          <p>暂无引用</p>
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
  color: var(--ok);
}
.tag.miss {
  background: rgba(226, 163, 54, 0.1);
  color: var(--warn);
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

.node { cursor: pointer; }
.node:hover .node-name { color: var(--txt-strong); }
.node-detail { margin: -6px 0 10px; padding: 8px 10px; border-left: 2px solid var(--line); font-size: 12px; color: var(--txt-2); }
.node-desc { margin-bottom: 4px; }
.node-st.ok {
  color: var(--ok);
}
.node-st.run {
  color: var(--warn);
}
.node-st.bad {
  color: var(--sev);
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
.src.src-click { cursor: pointer; }
.src.src-click:hover { border-color: var(--acc); }
.src.src-click { font: inherit; text-align: left; align-items: center; color: var(--txt); }
.src-doc, .src-meta { display: block; }
.src-arrow { margin-left: auto; color: var(--txt-2); }
.src.src-click:hover { background: color-mix(in srgb, var(--acc) 7%, transparent); }
.src-i {
  flex: none;
  display: grid;
  place-items: center;
  width: 17px;
  height: 17px;
  border-radius: 5px;
  background: rgba(145, 168, 204, 0.14);
  color: var(--txt-2);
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
