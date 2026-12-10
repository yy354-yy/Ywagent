<script setup lang="ts">
/* 事实卡：左侧 2px 强调竖线 + 分区键值（所有条目均来自 evidence.ready） */
import type { FactCard } from '@/api/types'
import {
  COMPLETENESS_LABELS,
  INCIDENT_STATUS_LABELS,
  SEVERITY_LABELS,
  VERDICT_STATUS_LABELS,
  labelOf,
} from '@/utils/labels'

const props = defineProps<{ card: FactCard }>()

const DISPOSITION_TYPE_TEXT: Record<string, string> = {
  notify: '发送通知',
  analysis_task: '生成分析任务',
  attach_evidence: '附加证据',
  create_ticket: '建单（历史）',
}
const sevTone = (s?: string) =>
  s === 'CRITICAL' || s === 'HIGH' ? 'sev' : s === 'MEDIUM' || s === 'WARNING' ? 'warn' : 'ok'

const conclusionTone = (c?: string | null) => {
  const k = (c ?? '').toUpperCase()
  if (k === 'CONFIRMED') return 'sev'
  if (k === 'SUSPECTED' || k === 'MANUAL_REQUIRED') return 'warn'
  if (k === 'NORMAL') return 'ok'
  return 'na'
}

function unitOf(u: string): string {
  if (u === 'percent' || u === '%') return '%'
  if (u === 'ms') return 'ms'
  return u ? ` ${u}` : ''
}
</script>

<template>
  <section class="fact fade-in" aria-label="事实卡">
    <header class="fact-head">
      <span class="fact-kicker">FACTS</span>
      <h3>事实确认</h3>
      <span class="concl" :class="`is-${conclusionTone(props.card.root_cause_status.conclusion)}`">
        <i />
        {{ labelOf(VERDICT_STATUS_LABELS, props.card.root_cause_status.conclusion) }}
      </span>
      <span class="complete">
        证据 {{ labelOf(COMPLETENESS_LABELS, props.card.root_cause_status.evidence_completeness) }}
      </span>
    </header>

    <div class="sec">
      <div class="st">事件</div>
      <dl class="kv">
        <dt>事件编号</dt>
        <dd class="mono">{{ props.card.incident.biz_no }}</dd>
        <dt>标题</dt>
        <dd>{{ props.card.incident.title ?? '—' }}</dd>
        <dt>严重度</dt>
        <dd>
          <span class="dot" :class="sevTone(props.card.incident.severity)" />
          <span :class="`txt-${sevTone(props.card.incident.severity)}`">{{ labelOf(SEVERITY_LABELS, props.card.incident.severity) }}</span>
        </dd>
        <dt>状态</dt>
        <dd><span class="dot warn" />{{ labelOf(INCIDENT_STATUS_LABELS, props.card.incident.status) }}</dd>
        <dt>对象</dt>
        <dd class="mono">{{ props.card.incident.asset || '—' }}</dd>
      </dl>
    </div>

    <div class="sec">
      <div class="st">影响范围</div>
      <dl class="kv">
        <dt>已观测</dt>
        <dd>{{ props.card.impact.observed.join(' · ') || '—' }}</dd>
        <dt>潜在</dt>
        <dd>{{ props.card.impact.potential.join(' · ') || '—' }}</dd>
        <dt v-if="props.card.impact.confirmed_no.length">已排否</dt>
        <dd v-if="props.card.impact.confirmed_no.length">{{ props.card.impact.confirmed_no.join(' · ') }}</dd>
      </dl>
    </div>

    <div v-if="props.card.metrics.length" class="sec">
      <div class="st">关键指标</div>
      <dl class="kv">
        <template v-for="m in props.card.metrics" :key="`${m.metric_code}-${m.at}`">
          <dt class="mono">{{ m.metric_code }}</dt>
          <dd>
            <span class="mono metric-val">{{ m.value }}{{ unitOf(m.unit) }}</span>
            <span class="at mono">{{ m.at.slice(11, 19) }}</span>
          </dd>
        </template>
      </dl>
    </div>

    <div v-if="props.card.intents?.length" class="sec">
      <div class="st">处置动作</div>
      <dl class="kv">
        <template v-for="(it, i) in props.card.intents" :key="`${it.type}-${i}`">
          <dt class="mono">{{ it.type }}</dt>
          <dd><span class="disp-st">{{ DISPOSITION_TYPE_TEXT[it.type] ?? it.type }}</span></dd>
        </template>
      </dl>
    </div>

    <div v-if="props.card.candidates.length" class="sec">
      <div class="st">候选根因</div>
      <div v-for="(c, i) in props.card.candidates" :key="`${c.asset_id}-${c.cause_code}-${i}`" class="cand">
        <span class="mono cause">{{ c.cause_code }}</span>
        <span class="sup">支持 {{ c.supporting.length }}</span>
        <span class="miss">缺失 {{ c.missing.length }}</span>
      </div>
    </div>
  </section>
</template>

<style scoped>
.fact {
  max-width: 100%;
  padding: 2px 0 2px 16px;
  border-left: 2px solid var(--acc);
}
.fact-head {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}
.fact-kicker {
  font-family: var(--font-mono);
  font-size: 9.5px;
  letter-spacing: 0.16em;
  color: var(--acc);
}
.fact-head h3 {
  font-size: 14.5px;
  font-weight: 680;
  color: var(--txt);
}
.concl {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 20px;
  padding: 0 8px;
  border-radius: 999px;
  border: 1px solid var(--line);
  font-size: 10.5px;
  color: var(--txt-2);
}
.concl i {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--txt-3);
}
.concl.is-sev {
  border-color: rgba(255, 122, 113, 0.34);
  color: #ff9b93;
  background: rgba(255, 90, 80, 0.1);
}
.concl.is-sev i {
  background: var(--sev);
}
.concl.is-warn {
  border-color: rgba(226, 163, 54, 0.34);
  color: #efb95f;
  background: rgba(226, 163, 54, 0.1);
}
.concl.is-warn i {
  background: var(--warn);
}
.concl.is-ok {
  border-color: rgba(122, 205, 176, 0.3);
  color: #a4e0cb;
  background: rgba(122, 205, 176, 0.08);
}
.concl.is-ok i {
  background: var(--ok);
}
.complete {
  margin-left: auto;
  font-family: var(--font-mono);
  font-size: 10px;
  color: var(--txt-3);
}
.sec {
  margin-bottom: 13px;
}
.sec:last-child {
  margin-bottom: 0;
}
.st {
  margin-bottom: 5px;
  font-size: 10px;
  font-weight: 650;
  letter-spacing: 0.1em;
  color: var(--txt-3);
}
.kv {
  display: grid;
  grid-template-columns: 88px minmax(0, 1fr);
  row-gap: 5px;
  column-gap: 14px;
}
.kv dt {
  font-size: 11.5px;
  color: var(--txt-3);
}
.kv dd {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--txt-strong);
  word-break: break-word;
}
.mono {
  font-family: var(--font-mono);
  font-size: 11.5px;
}
.kv dd.mono {
  color: var(--txt-2);
}
.dot {
  display: inline-block;
  width: 5px;
  height: 5px;
  margin-right: 6px;
  border-radius: 50%;
  background: var(--txt-3);
  vertical-align: 1px;
}
.dot.sev {
  background: var(--sev);
}
.dot.warn {
  background: var(--warn);
}
.dot.ok {
  background: var(--ok);
}
.txt-sev {
  color: #ff9b93;
}
.txt-warn {
  color: #efb95f;
}
.txt-ok {
  color: #a4e0cb;
}
.metric-val {
  color: var(--txt);
}
.at {
  margin-left: 8px;
  font-size: 10px;
  color: var(--txt-3);
}
.disp-st {
  font-family: var(--font-mono);
  font-size: 10.5px;
  color: var(--txt-2);
  border: 1px solid var(--line);
  border-radius: 5px;
  padding: 0 6px;
}
.cand {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 5px 0;
  border-top: 1px solid rgba(255, 255, 255, 0.05);
  font-size: 11.5px;
}
.cand:first-of-type {
  border-top: 0;
}
.cause {
  color: var(--txt);
}
.sup {
  color: var(--ok);
  font-family: var(--font-mono);
  font-size: 10px;
}
.miss {
  margin-left: auto;
  color: var(--warn);
  font-family: var(--font-mono);
  font-size: 10px;
}
</style>
