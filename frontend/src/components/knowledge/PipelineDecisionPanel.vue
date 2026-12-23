<script setup lang="ts">
/* 知识流水线 LLM 决策结果面板：展示模型路由/实际模型、应用分段配置、理由与置信度、
 * 是否回退/回退原因、边界收敛调整、tokens/latency、证据摘要。 */
import { computed } from 'vue'
import {
  modeLabel,
  type PipelineDecisionView,
} from '@/utils/knowledgePipeline'

const props = defineProps<{
  decision: PipelineDecisionView
}>()

const d = computed(() => props.decision)

/** 实际生效配置：应用配置优先，缺省回落到决策字段 */
const applied = computed(() => {
  const a = d.value.appliedConfig
  return {
    mode: a.mode || d.value.mode || '',
    separatorPreset: a.separatorPreset || d.value.separatorPreset || '',
    separator: a.separator !== null ? a.separator : d.value.separator,
    chunkSize: a.chunkSize ?? d.value.chunkSize,
    overlap: a.overlap ?? d.value.overlap,
    parentSize: a.parentSize ?? d.value.parentSize,
  }
})

const routeText = computed(() => d.value.modelRouteKey || '平台默认对话路由')
const confidenceText = computed(() => {
  const c = d.value.confidence
  if (c === null || c === undefined || !Number.isFinite(c)) return '—'
  const pct = c >= 0 && c <= 1 ? Math.round(c * 100) : Math.round(c)
  return `${pct}%`
})
const tokensText = computed(() => {
  if (d.value.tokens === null && d.value.promptTokens === null && d.value.completionTokens === null) return '—'
  const total = d.value.tokens ?? ((d.value.promptTokens ?? 0) + (d.value.completionTokens ?? 0))
  const detail = [
    d.value.promptTokens !== null ? `输入 ${d.value.promptTokens}` : '',
    d.value.completionTokens !== null ? `输出 ${d.value.completionTokens}` : '',
  ].filter(Boolean).join(' · ')
  return detail ? `${total}（${detail}）` : String(total)
})
const latencyText = computed(() => (d.value.latencyMs === null ? '—' : `${d.value.latencyMs} ms`))
const separatorText = computed(() => {
  const raw = applied.value.separator
  if (raw === null || raw === undefined || raw === '') return '—'
  const shown = String(raw).replace(/\n/g, '\\n').replace(/\t/g, '\\t')
  return shown.length > 40 ? `${shown.slice(0, 40)}…` : shown
})
const evidenceRows = computed(() => {
  const e = d.value.evidenceSummary
  if (!e) return []
  const rows: { k: string; v: string }[] = []
  if (e.docType) rows.push({ k: '文档类型', v: e.docType })
  if (e.totalChars !== null) rows.push({ k: '总字符数', v: String(e.totalChars) })
  if (e.sectionCount !== null) rows.push({ k: '章节数', v: String(e.sectionCount) })
  if (e.sampledSections !== null) rows.push({ k: '采样章节', v: String(e.sampledSections) })
  if (e.truncated !== null) rows.push({ k: '摘要是否截断', v: e.truncated ? '是' : '否' })
  return rows
})
</script>

<template>
  <div class="decision">
    <div v-if="d.fallback" class="fallback-banner" role="status">
      <strong>LLM 规划已回退默认机械分段</strong>
      <span v-if="d.fallbackReason">{{ d.fallbackReason }}</span>
      <span v-else>模型失败/超时/输出非法，已自动回退，不阻断入库。</span>
    </div>

    <div v-else-if="d.present" class="decided-banner" role="status">
      <strong>LLM 自动规划完成</strong>
      <span>已按模型建议应用分段参数并完成切分/索引。</span>
    </div>

    <p v-if="!d.present" class="hint">尚未产生决策记录（文档可能仍在解析/规划中，或本次运行未启用 LLM 规划）。</p>

    <template v-else>
      <div class="model-grid">
        <div class="kv">
          <span class="k">模型路由</span>
          <span class="v">{{ routeText }}</span>
        </div>
        <div class="kv">
          <span class="k">实际模型</span>
          <span class="v">{{ d.modelName || '—' }}</span>
        </div>
        <div class="kv">
          <span class="k">模型供应商</span>
          <span class="v">{{ d.provider || '—' }}</span>
        </div>
        <div class="kv">
          <span class="k">模型配置 ID</span>
          <span class="v mono">{{ d.configId ?? '—' }}</span>
        </div>
        <div class="kv">
          <span class="k">置信度</span>
          <span class="v">{{ confidenceText }}</span>
        </div>
        <div class="kv">
          <span class="k">规划耗时</span>
          <span class="v">{{ latencyText }}</span>
        </div>
        <div class="kv">
          <span class="k">Token 消耗</span>
          <span class="v">{{ tokensText }}</span>
        </div>
        <div class="kv">
          <span class="k">提示词版本</span>
          <span class="v">{{ d.promptVersion || '—' }}</span>
        </div>
      </div>

      <section class="block">
        <h4>应用配置（实际生效）</h4>
        <div class="config-grid">
          <div class="kv">
            <span class="k">分段方式</span>
            <span class="v">{{ applied.mode ? modeLabel(applied.mode) : '—' }}<span v-if="applied.mode" class="mono sub">（{{ applied.mode }}）</span></span>
          </div>
          <div class="kv">
            <span class="k">分段符预设</span>
            <span class="v mono">{{ applied.separatorPreset || '—' }}</span>
          </div>
          <div class="kv">
            <span class="k">分段符</span>
            <span class="v mono">{{ separatorText }}</span>
          </div>
          <div class="kv">
            <span class="k">每段最大字数</span>
            <span class="v">{{ applied.chunkSize ?? '—' }}</span>
          </div>
          <div class="kv">
            <span class="k">相邻段重叠字数</span>
            <span class="v">{{ applied.overlap ?? '—' }}</span>
          </div>
          <div class="kv">
            <span class="k">父段最大字数（模板兜底）</span>
            <span class="v">{{ applied.parentSize ?? '—' }}</span>
          </div>
        </div>
        <p style="margin: 8px 0 0; font-size: 11.5px; color: var(--txt-3); line-height: 1.55">
          已知限制：父段参数当前仅校验/记录，切分仍按章节，不按 parent_size 截断。
        </p>
      </section>

      <section class="block">
        <h4>决策理由</h4>
        <p v-if="d.reason" class="reason">{{ d.reason }}</p>
        <p v-else class="hint">模型未给出理由。</p>
        <div v-if="d.adjustments.length" class="adjust">
          <span class="k">边界收敛调整</span>
          <ul>
            <li v-for="(item, idx) in d.adjustments" :key="idx">{{ item }}</li>
          </ul>
        </div>
      </section>

      <details v-if="evidenceRows.length" class="evidence">
        <summary>结构摘要（仅白名单计数，不展示正文/提示词/模型原始输出）</summary>
        <dl class="evidence-grid">
          <div v-for="row in evidenceRows" :key="row.k">
            <dt>{{ row.k }}</dt>
            <dd>{{ row.v }}</dd>
          </div>
        </dl>
      </details>
    </template>
  </div>
</template>

<style scoped>
.decision { display: flex; flex-direction: column; gap: 14px; }
.fallback-banner,
.decided-banner {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--line);
  font-size: 12px;
  line-height: 1.6;
}
.fallback-banner {
  border-color: color-mix(in srgb, var(--warn, #e3bd78) 45%, var(--line));
  background: color-mix(in srgb, var(--warn, #e3bd78) 10%, transparent);
  color: var(--txt);
}
.fallback-banner strong { color: var(--warn, #e3bd78); font-weight: 620; }
.fallback-banner span { color: var(--txt-2); }
.decided-banner {
  border-color: color-mix(in srgb, var(--ok, #69c08b) 40%, var(--line));
  background: color-mix(in srgb, var(--ok, #69c08b) 8%, transparent);
}
.decided-banner strong { color: var(--ok, #69c08b); font-weight: 620; }
.decided-banner span { color: var(--txt-2); }

.model-grid,
.config-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px 16px;
}
.kv { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.k {
  color: var(--txt-3);
  font-size: 10.5px;
  letter-spacing: 0.03em;
}
.v {
  color: var(--txt);
  font-size: 12.5px;
  line-height: 1.5;
  word-break: break-word;
}
.sub { color: var(--txt-3); font-size: 11px; margin-left: 4px; }
.block {
  padding-top: 12px;
  border-top: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.block h4 {
  margin: 0;
  font-size: 12px;
  font-weight: 620;
  color: var(--txt-2);
  letter-spacing: 0.02em;
}
.reason {
  margin: 0;
  padding: 9px 11px;
  border-radius: 10px;
  background: rgba(0, 0, 0, 0.18);
  border: 1px solid var(--line);
  color: var(--txt);
  font-size: 12.5px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}
.hint { margin: 0; color: var(--txt-3); font-size: 11.5px; line-height: 1.6; }
.adjust { display: flex; flex-direction: column; gap: 4px; }
.adjust ul { margin: 0; padding-left: 18px; color: var(--txt-2); font-size: 12px; line-height: 1.65; }
.evidence {
  border-top: 1px solid var(--line);
  padding-top: 10px;
  font-size: 12px;
  color: var(--txt-2);
}
.evidence summary { cursor: pointer; color: var(--txt-2); font-size: 12px; }
.evidence-grid {
  margin: 8px 0 0;
  padding: 9px 11px;
  border-radius: 9px;
  background: rgba(0, 0, 0, 0.24);
  border: 1px solid var(--line);
  display: flex;
  flex-wrap: wrap;
  gap: 6px 18px;
  font-size: 11.5px;
}
.evidence-grid div { display: flex; gap: 6px; }
.evidence-grid dt { color: var(--txt-3); margin: 0; }
.evidence-grid dd { margin: 0; color: var(--txt-2); }
@media (max-width: 640px) {
  .model-grid, .config-grid { grid-template-columns: 1fr; }
}
</style>
