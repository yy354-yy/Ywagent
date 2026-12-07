<script setup lang="ts">
/* M3-09 报表页：六项口径（根因分布 / 规则命中频次 / 判准率 / 漏判 / MTTR / 通知降噪率）。
 * 后端：core/api/v1/report.py + core/modules/report/service.py（口径表驱动、Redis 缓存）。
 * 契约按 raw snake_case 消费：formula / rows 的键由后端口径声明决定，不做 camelCase 改写。 */
import { computed, onMounted, ref } from 'vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import { fetchReport, fetchReportMetrics, fetchReportsAll } from '@/api/endpoints'
import type { ReportMetricDto, ReportResultDto } from '@/api/types'

const metrics = ref<ReportMetricDto[]>([])
const allResults = ref<ReportResultDto[]>([])
const result = ref<ReportResultDto | null>(null)
const loading = ref(false)
const error = ref('')
const activeCode = ref('')

function toLocalInput(d: Date): string {
  const pad = (v: number): string => String(v).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}

function toIso(local: string): string {
  const d = new Date(local)
  return Number.isNaN(d.getTime()) ? new Date().toISOString() : d.toISOString()
}

const now = new Date()
const startInput = ref(toLocalInput(new Date(now.getTime() - 24 * 3600 * 1000)))
const endInput = ref(toLocalInput(now))
const business = ref('')
const environment = ref('')

function range(): { start: string; end: string; business?: string; environment?: string } {
  return {
    start: toIso(startInput.value),
    end: toIso(endInput.value),
    business: business.value.trim() || undefined,
    environment: environment.value.trim() || undefined,
  }
}

function message(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}

async function loadMetrics(): Promise<void> {
  try {
    metrics.value = await fetchReportMetrics()
    if (!activeCode.value && metrics.value.length) activeCode.value = metrics.value[0].code
  } catch (e) {
    error.value = message(e, '报表口径加载失败')
  }
}

async function runAll(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    allResults.value = await fetchReportsAll(range())
    result.value = allResults.value.find((r) => r.code === activeCode.value) ?? allResults.value[0] ?? null
    if (result.value) activeCode.value = result.value.code
  } catch (e) {
    error.value = message(e, '报表计算失败')
  } finally {
    loading.value = false
  }
}

async function runOne(code: string): Promise<void> {
  loading.value = true
  error.value = ''
  activeCode.value = code
  try {
    result.value = await fetchReport(code, range())
  } catch (e) {
    error.value = message(e, '报表计算失败')
  } finally {
    loading.value = false
  }
}

onMounted(async () => {
  await loadMetrics()
  await runAll()
})

const ROW_TITLES: Record<string, string> = {
  cause_code: '原因码',
  count: '数量',
  composite: '复合原因',
  rule_version_id: '规则版本',
  rule_code: '规则',
  hits: '命中',
  runs: '执行量',
  correct: '正确',
  accuracy: '判准率',
  business: '业务',
  missed: '漏判',
  samples: '样本',
  miss_rate: '漏判率',
  bucket: '分类',
  episodes: '发作数',
  triggers: '触发次数',
  suppressed: '抑制次数',
}

const rowSource = computed<Array<Record<string, unknown>>>(() => {
  const rows = result.value?.rows ?? []
  return rows.map((row, idx) => ({ __row: idx, ...row }))
})

const rowColumns = computed<TableColumn[]>(() => {
  const keys = new Set<string>()
  for (const row of result.value?.rows ?? []) {
    for (const key of Object.keys(row)) keys.add(key)
  }
  return [...keys].map((key) => ({ key, title: ROW_TITLES[key] ?? key, mono: true }))
})

const NOTE_TEXT: Record<string, string> = {
  no_samples: '无样本：分母为零，按口径显示空值',
  unreviewed_incidents: '含未复核事件（单列统计）',
  unresolved_incidents: '含未恢复事件（单列统计）',
  no_conclusion: '已复核但无诊断结论',
}

function fmtValue(r: ReportResultDto | null): string {
  if (!r || r.value === null || r.value === undefined) return '无样本'
  if (r.unit === 'ratio') return `${(Number(r.value) * 100).toFixed(2)}%`
  if (r.unit === 'seconds') return `${Number(r.value).toFixed(1)} s`
  return String(r.value)
}
</script>

<template>
  <div class="reports">
    <header class="page-head">
      <div>
        <p class="page-kicker">分析 · REPORTS</p>
        <h2 class="page-title">报表分析</h2>
        <p class="hint">
          六项口径由配置表 report_metric 驱动（03 §18）；窗口左闭右开，最长 366 天。
          结果按资产范围与权限版本缓存，口径停用返回 409。
        </p>
      </div>
      <div class="head-actions">
        <BaseButton :loading="loading" @click="runAll">全部计算</BaseButton>
      </div>
    </header>

    <section class="card filters">
      <label class="field">
        <span class="label">开始（本地时间）</span>
        <input v-model="startInput" type="datetime-local" class="control" />
      </label>
      <label class="field">
        <span class="label">结束（本地时间）</span>
        <input v-model="endInput" type="datetime-local" class="control" />
      </label>
      <label class="field">
        <span class="label">业务（可选）</span>
        <input v-model="business" class="control" placeholder="订单中心" />
      </label>
      <label class="field">
        <span class="label">环境（可选）</span>
        <input v-model="environment" class="control" placeholder="prod" />
      </label>
      <div class="field">
        <span class="label">当前口径</span>
        <select v-model="activeCode" class="control" @change="runOne(activeCode)">
          <option v-for="m in metrics" :key="m.code" :value="m.code">
            {{ m.name }}（{{ m.code }}）
          </option>
        </select>
      </div>
    </section>

    <ErrorState v-if="error" :text="error" @retry="runAll" />

    <section class="cards">
      <article
        v-for="r in allResults"
        :key="r.code"
        class="metric-card"
        :class="{ on: result?.code === r.code }"
        @click="runOne(r.code)"
      >
        <div class="metric-head">
          <h3 class="metric-title">{{ r.name }}</h3>
          <StatusTag :tone="r.notes.includes('no_samples') ? 'warning' : 'ok'" :text="r.cached ? '缓存' : '实时'" />
        </div>
        <div class="metric-value">{{ fmtValue(r) }}</div>
        <p class="hint">
          样本 {{ r.samples }} · 分母 {{ r.denominator ?? '—' }} · 单位 {{ r.unit }}
        </p>
        <p class="hint">{{ r.description || '—' }}</p>
      </article>
      <EmptyState v-if="!allResults.length && !loading" text="暂无口径计算结果" />
    </section>

    <section v-if="result" class="card detail">
      <div class="card-head">
        <div>
          <h3 class="card-title">{{ result.name }} · {{ result.code }}</h3>
          <p class="hint">
            窗口 {{ result.window.start }} → {{ result.window.end }} ·
            业务 {{ result.window.business || '全部' }} ·
            环境 {{ result.window.environment || '全部' }} ·
            计算于 {{ result.generated_at }}
          </p>
        </div>
        <div class="value-box">{{ fmtValue(result) }}</div>
      </div>

      <div class="notes">
        <StatusTag
          v-for="note in result.notes"
          :key="note"
          tone="neutral"
          :text="NOTE_TEXT[note] ?? note"
        />
        <span class="hint">口径声明：{{ JSON.stringify(result.formula) }}</span>
      </div>

      <BaseTable
        :columns="rowColumns"
        :rows="rowSource"
        row-key="__row"
        :loading="loading"
      >
        <template #empty>
          <EmptyState text="该口径在当前时间窗内无样本" />
        </template>
      </BaseTable>
    </section>
  </div>
</template>

<style scoped>
.reports {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 26px 28px 40px;
  overflow: auto;
}
.page-kicker { margin-bottom: 6px; color: var(--acc); font: 9.5px/1 var(--font-mono); letter-spacing: 0.18em; text-transform: uppercase; }
.page-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 14px 24px;
  flex-wrap: wrap;
}
.page-title {
  margin: 0;
  font-size: 26px;
  line-height: 1.15;
  font-weight: 720;
  letter-spacing: -0.03em;
}
.hint {
  color: var(--txt-3);
  font-size: 11.5px;
  line-height: 1.65;
  margin: 5px 0 0;
}
.card {
  border: 1px solid var(--line-strong);
  border-radius: 16px;
  padding: 16px 18px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.035), rgba(255, 255, 255, 0) 32%), rgba(14, 19, 23, 0.58);
  box-shadow: var(--edge), var(--e1);
  background-clip: padding-box;
}
.filters {
  display: grid;
  grid-template-columns: repeat(5, minmax(150px, 1fr));
  gap: 12px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.field .label {
  font-size: 10.5px;
  letter-spacing: 0.04em;
  color: var(--txt-3);
}
.control {
  height: 34px;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 0 10px;
  background: rgba(0, 0, 0, 0.24);
  color: var(--txt);
  font-size: 12.5px;
}
.cards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 12px;
}
.metric-card {
  border: 1px solid var(--line);
  border-radius: 14px;
  padding: 15px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.03), rgba(255, 255, 255, 0) 34%), rgba(12, 17, 21, 0.5);
  cursor: pointer;
  transition: border-color 160ms ease, background 160ms ease;
}
.metric-card:hover,
.metric-card.on {
  border-color: rgba(145, 168, 204, 0.5);
  background: rgba(145, 168, 204, 0.06);
}
.metric-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.metric-title {
  margin: 0;
  font-size: 12.5px;
  color: var(--txt-2);
}
.metric-value {
  margin: 10px 0 6px;
  font-size: 26px;
  font-weight: 620;
  letter-spacing: -0.03em;
  font-family: var(--font-mono);
}
.card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 12px;
}
.card-title {
  margin: 0 0 4px;
  font-size: 14px;
  font-weight: 620;
}
.value-box {
  font-size: 22px;
  font-weight: 620;
  letter-spacing: -0.03em;
  font-family: var(--font-mono);
  white-space: nowrap;
}
.notes {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}
.mono {
  font-family: var(--font-mono);
  font-size: 12px;
}
</style>
