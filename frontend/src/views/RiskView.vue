<script setup lang="ts">
/* M4-05 风险预测：指标配置（趋势窗口/预测时限/恢复阈值）+ 立即预测 + 结果回判
 * 后端：core/api/v1/risk.py、core/api/v1/metrics.py（/metrics/definitions）；无 JSON 输入 */
import { computed, onMounted, reactive, ref } from 'vue'
import { useToastStore } from '@/stores/toast'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseCheckList from '@/components/ui/BaseCheckList.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import {
  createRiskIndicator,
  evaluateRiskForecasts,
  fetchAssets,
  fetchMetricDefinitions,
  fetchRiskForecasts,
  fetchRiskIndicators,
  runRiskIndicator,
  updateRiskIndicator,
} from '@/api/endpoints'
import type {
  AssetDto,
  MetricDefinitionDto,
  RiskAssetScope,
  RiskForecastDto,
  RiskIndicatorBody,
  RiskIndicatorDto,
} from '@/api/types'

const toast = useToastStore()

const indicators = ref<RiskIndicatorDto[]>([])
const forecasts = ref<RiskForecastDto[]>([])
const metrics = ref<MetricDefinitionDto[]>([])
const loading = ref(false)
const error = ref('')
const actingId = ref<number | null>(null)
const forecastStatus = ref<'' | 'ACTIVE' | 'HIT' | 'MISSED' | 'EXPIRED'>('')
const evaluating = ref(false)
const assets = ref<AssetDto[]>([])
const assetsLoading = ref(false)

const assetOptions = computed(() =>
  assets.value.map((a) => ({
    id: a.assetId,
    label: a.name,
    hint: `${a.assetType} · ${a.environment}`,
    disabled: a.status !== 'ACTIVE',
  })),
)

async function loadAssets(): Promise<void> {
  assetsLoading.value = true
  try {
    const res = await fetchAssets({ page: 1, pageSize: 200 })
    assets.value = res.items
  } catch {
    assets.value = []
  } finally {
    assetsLoading.value = false
  }
}

function message(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const [rows, defs] = await Promise.all([
      fetchRiskIndicators(),
      fetchMetricDefinitions(true).catch(() => [] as MetricDefinitionDto[]),
    ])
    indicators.value = rows
    metrics.value = defs
    await Promise.all([loadForecasts(), loadAssets()])
  } catch (e) {
    error.value = message(e, '风险预测数据加载失败')
  } finally {
    loading.value = false
  }
}

async function loadForecasts(): Promise<void> {
  forecasts.value = await fetchRiskForecasts({
    status: forecastStatus.value || undefined,
    limit: 200,
  })
}
onMounted(load)

function metricLabel(id: number): string {
  const def = metrics.value.find((m) => m.metricId === id)
  return def ? `${def.displayName || def.name}（${def.unit}）` : `#${id}`
}

function scopeLabel(scope: RiskAssetScope): string {
  const ids = scope?.assetIds ?? []
  if (ids.length > 0) return `指定资产 ${ids.length} 个`
  const parts: string[] = []
  if (scope?.environment) parts.push(`环境 ${scope.environment}`)
  if (scope?.business) parts.push(`业务 ${scope.business}`)
  return parts.length > 0 ? parts.join(' · ') : '全部资产'
}

function humanSeconds(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  if (value % 3600 === 0) return `${value / 3600} 小时`
  if (value % 60 === 0) return `${value / 60} 分钟`
  return `${value} 秒`
}

function fmt(value: string | null | undefined): string {
  return value ? value.replace('T', ' ').slice(0, 19) : '—'
}

function lead(value: number | null): string {
  if (value === null) return '—'
  const h = Math.floor(value / 3600)
  const m = Math.floor((value % 3600) / 60)
  return h > 0 ? `${h}h${m}m` : `${m}m`
}

function statusTone(status: string): 'ok' | 'warning' | 'critical' | 'neutral' {
  if (status === 'HIT') return 'ok'
  if (status === 'ACTIVE') return 'warning'
  if (status === 'MISSED') return 'critical'
  return 'neutral'
}

function statusText(status: string): string {
  return ({ ACTIVE: '预测中', HIT: '命中', MISSED: '漏报', EXPIRED: '已过期' } as Record<string, string>)[status] ?? status
}

const indicatorColumns: TableColumn[] = [
  { key: 'name', title: '指标名称' },
  { key: 'metric', title: '指标口径' },
  { key: 'scope', title: '资产范围' },
  { key: 'trendWindowS', title: '趋势窗口', width: '110px' },
  { key: 'forecastHorizonS', title: '预测时限', width: '110px' },
  { key: 'threshold', title: '恢复阈值', width: '110px' },
  { key: 'enabled', title: '状态', width: '90px' },
  { key: 'actions', title: '操作', width: '280px' },
]

const forecastColumns: TableColumn[] = [
  { key: 'created', title: '生成时间', width: '170px' },
  { key: 'indicator', title: '指标' },
  { key: 'assetId', title: '资产', width: '90px' },
  { key: 'predictedTouchAt', title: '预计触线', width: '170px' },
  { key: 'value', title: '当前/阈值', width: '150px' },
  { key: 'status', title: '状态', width: '100px' },
  { key: 'leadTimeS', title: '提前量', width: '90px' },
]

/* ---------- 新建 / 编辑 ---------- */
type ScopeMode = 'all' | 'org' | 'assets'

const editorOpen = ref(false)
const editing = ref<RiskIndicatorDto | null>(null)
const saving = ref(false)
const formError = ref('')

const form = reactive({
  name: '',
  metricDefId: '',
  scopeMode: 'all' as ScopeMode,
  environment: '',
  business: '',
  assetIds: [] as number[],
  trendWindowS: '3600',
  forecastHorizonS: '86400',
  recoverThreshold: '90',
  unit: '%',
  samplingPeriodS: '60',
  enabled: true,
})

const isEdit = computed(() => editing.value !== null)

function resetForm(): void {
  form.name = ''
  form.metricDefId = metrics.value[0] ? String(metrics.value[0].metricId) : ''
  form.scopeMode = 'all'
  form.environment = ''
  form.business = ''
  form.assetIds = []
  form.trendWindowS = '3600'
  form.forecastHorizonS = '86400'
  form.recoverThreshold = '90'
  form.unit = '%'
  form.samplingPeriodS = '60'
  form.enabled = true
  formError.value = ''
}

function openCreate(): void {
  editing.value = null
  resetForm()
  editorOpen.value = true
}

function openEdit(row: RiskIndicatorDto): void {
  editing.value = row
  form.name = row.name
  form.metricDefId = String(row.metricDefId)
  const scope = row.assetScope ?? {}
  const ids = scope.assetIds ?? []
  form.scopeMode = ids.length > 0 ? 'assets' : (scope.environment || scope.business) ? 'org' : 'all'
  form.environment = scope.environment ?? ''
  form.business = scope.business ?? ''
  form.assetIds = ids.map((id) => Number(id))
  form.trendWindowS = String(row.trendWindowS)
  form.forecastHorizonS = String(row.forecastHorizonS)
  form.recoverThreshold = String(row.recoverThreshold)
  form.unit = row.unit
  form.samplingPeriodS = String(row.samplingPeriodS)
  form.enabled = row.enabled
  formError.value = ''
  editorOpen.value = true
}

function buildScope(): RiskAssetScope {
  if (form.scopeMode === 'assets') {
    const ids = form.assetIds
    return ids.length > 0 ? { assetIds: [...ids] } : {}
  }
  if (form.scopeMode === 'org') {
    const scope: RiskAssetScope = {}
    if (form.environment.trim()) scope.environment = form.environment.trim()
    if (form.business.trim()) scope.business = form.business.trim()
    return scope
  }
  return {}
}

function validate(): string {
  if (!form.name.trim()) return '请填写指标名称'
  if (!form.metricDefId) return '请选择指标口径'
  if (form.scopeMode === 'assets' && buildScope().assetIds === undefined) return '请选择至少一个资产'
  const numbers: [string, string][] = [
    [form.trendWindowS, '趋势窗口'],
    [form.forecastHorizonS, '预测时限'],
    [form.samplingPeriodS, '采样周期'],
  ]
  for (const [raw, label] of numbers) {
    const value = Number(raw)
    if (!Number.isInteger(value) || value < 5) return `${label}需为不小于 5 的整数秒`
  }
  if (Number(form.recoverThreshold) <= 0) return '恢复阈值需大于 0'
  return ''
}

async function save(): Promise<void> {
  formError.value = validate()
  if (formError.value) return
  saving.value = true
  try {
    if (editing.value) {
      await updateRiskIndicator(editing.value.indicatorId, {
        name: form.name.trim(),
        assetScope: buildScope(),
        trendWindowS: Number(form.trendWindowS),
        forecastHorizonS: Number(form.forecastHorizonS),
        recoverThreshold: Number(form.recoverThreshold),
        unit: form.unit.trim() || '%',
        samplingPeriodS: Number(form.samplingPeriodS),
        enabled: form.enabled,
        expectedRevision: editing.value.revision,
      })
      toast.success(`已更新指标「${form.name.trim()}」`)
    } else {
      const body: RiskIndicatorBody = {
        name: form.name.trim(),
        metricDefId: Number(form.metricDefId),
        assetScope: buildScope(),
        trendWindowS: Number(form.trendWindowS),
        forecastHorizonS: Number(form.forecastHorizonS),
        recoverThreshold: Number(form.recoverThreshold),
        unit: form.unit.trim() || '%',
        samplingPeriodS: Number(form.samplingPeriodS),
        enabled: form.enabled,
      }
      await createRiskIndicator(body)
      toast.success(`已创建指标「${body.name}」`)
    }
    editorOpen.value = false
    await load()
  } catch (e) {
    const msg = message(e, '保存失败')
    formError.value = /409/.test(msg) || /revision/i.test(msg) ? '配置已被他人修改，请关闭后刷新再试' : msg
  } finally {
    saving.value = false
  }
}

/* ---------- 行内操作 ---------- */
async function runNow(row: RiskIndicatorDto): Promise<void> {
  actingId.value = row.indicatorId
  error.value = ''
  try {
    const result = await runRiskIndicator(row.indicatorId)
    if (result.created > 0) {
      toast.success(`已生成 ${result.created} 条预测`)
    } else {
      toast.error(`未生成预测：${result.skipped.map((s) => s.reason).join('、') || '无可用样本'}`)
    }
    await loadForecasts()
  } catch (e) {
    error.value = message(e, '执行预测失败')
  } finally {
    actingId.value = null
  }
}

async function toggle(row: RiskIndicatorDto): Promise<void> {
  actingId.value = row.indicatorId
  error.value = ''
  try {
    await updateRiskIndicator(row.indicatorId, {
      enabled: !row.enabled,
      expectedRevision: row.revision,
    })
    toast.success(`${row.enabled ? '已停用' : '已启用'}指标「${row.name}」`)
    await load()
  } catch (e) {
    error.value = message(e, '切换状态失败')
  } finally {
    actingId.value = null
  }
}

async function evaluate(): Promise<void> {
  evaluating.value = true
  error.value = ''
  try {
    const r = await evaluateRiskForecasts()
    toast.success(`回判 ${r.evaluated} 条：命中 ${r.hit}、漏报 ${r.missed}、过期 ${r.expired}`)
    await loadForecasts()
  } catch (e) {
    error.value = message(e, '回判失败')
  } finally {
    evaluating.value = false
  }
}

async function filterForecasts(): Promise<void> {
  error.value = ''
  try {
    await loadForecasts()
  } catch (e) {
    error.value = message(e, '预测结果加载失败')
  }
}

function indicatorName(id: number): string {
  return indicators.value.find((i) => i.indicatorId === id)?.name ?? `#${id}`
}
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div>
        <p class="page-kicker">通用配置 · 风险预测</p>
        <h1 class="page-title">风险预测</h1>
        <p class="page-desc">按指标趋势外推预计触线时间；阈值、窗口与时限全部表单化配置，无需填写 JSON。</p>
      </div>
      <div class="toolbar">
        <BaseButton @click="load">刷新</BaseButton>
        <BaseButton type="primary" @click="openCreate">新建指标</BaseButton>
      </div>
    </header>

    <ErrorState v-if="error" :text="error" @retry="load" />

    <section class="panel">
      <h2>指标配置 <span class="muted">{{ indicators.length }} 项</span></h2>
      <BaseTable :columns="indicatorColumns" :rows="indicators" row-key="indicatorId" :loading="loading">
        <template #cell-metric="{ row }">{{ metricLabel((row as RiskIndicatorDto).metricDefId) }}</template>
        <template #cell-scope="{ row }">{{ scopeLabel((row as RiskIndicatorDto).assetScope ?? {}) }}</template>
        <template #cell-trendWindowS="{ row }">{{ humanSeconds((row as RiskIndicatorDto).trendWindowS) }}</template>
        <template #cell-forecastHorizonS="{ row }">{{ humanSeconds((row as RiskIndicatorDto).forecastHorizonS) }}</template>
        <template #cell-threshold="{ row }">
          <span class="mono">{{ (row as RiskIndicatorDto).recoverThreshold }} {{ (row as RiskIndicatorDto).unit }}</span>
        </template>
        <template #cell-enabled="{ row }">
          <StatusTag :tone="(row as RiskIndicatorDto).enabled ? 'ok' : 'neutral'" :text="(row as RiskIndicatorDto).enabled ? '启用' : '停用'" />
        </template>
        <template #cell-actions="{ row }">
          <div class="actions">
            <BaseButton
              :loading="actingId === (row as RiskIndicatorDto).indicatorId"
              @click.stop="runNow(row as RiskIndicatorDto)"
            >立即预测</BaseButton>
            <BaseButton @click.stop="openEdit(row as RiskIndicatorDto)">编辑</BaseButton>
            <BaseButton @click.stop="toggle(row as RiskIndicatorDto)">
              {{ (row as RiskIndicatorDto).enabled ? '停用' : '启用' }}
            </BaseButton>
          </div>
        </template>
      </BaseTable>
    </section>

    <section class="panel">
      <div class="panel-head">
        <h2>预测结果 <span class="muted">{{ forecasts.length }} 条</span></h2>
        <div class="toolbar">
          <label class="select-field select-field--inline">
            <span>状态</span>
            <select v-model="forecastStatus" @change="filterForecasts">
              <option value="">全部</option>
              <option value="ACTIVE">预测中</option>
              <option value="HIT">命中</option>
              <option value="MISSED">漏报</option>
              <option value="EXPIRED">已过期</option>
            </select>
          </label>
          <BaseButton :loading="evaluating" @click="evaluate">回判结果</BaseButton>
        </div>
      </div>
      <BaseTable :columns="forecastColumns" :rows="forecasts" row-key="forecastId" :loading="loading">
        <template #cell-created="{ row }"><span class="mono">{{ fmt((row as RiskForecastDto).forecastCreatedAt) }}</span></template>
        <template #cell-indicator="{ row }">{{ indicatorName((row as RiskForecastDto).indicatorConfigId) }}</template>
        <template #cell-predictedTouchAt="{ row }"><span class="mono">{{ fmt((row as RiskForecastDto).predictedTouchAt) }}</span></template>
        <template #cell-value="{ row }">
          <span class="mono">
            {{ (row as RiskForecastDto).basis?.current_value ?? '—' }} /
            {{ (row as RiskForecastDto).basis?.threshold ?? '—' }}
          </span>
        </template>
        <template #cell-status="{ row }">
          <StatusTag :tone="statusTone((row as RiskForecastDto).status)" :text="statusText((row as RiskForecastDto).status)" />
        </template>
        <template #cell-leadTimeS="{ row }">{{ lead((row as RiskForecastDto).leadTimeS) }}</template>
        <template #empty>
          暂无预测结果。选择指标点「立即预测」，或等待周期任务（每小时）执行。
        </template>
      </BaseTable>
    </section>

    <!-- 新建 / 编辑指标 -->
    <BaseDrawer v-model:open="editorOpen" :title="isEdit ? `编辑指标 · ${form.name}` : '新建风险指标'" :width="680">
      <div class="form">
        <BaseInput v-model="form.name" label="指标名称" placeholder="如：磁盘使用率触顶预测" />

        <label class="select-field">
          <span>指标口径</span>
          <select v-model="form.metricDefId" :disabled="isEdit">
            <option v-if="metrics.length === 0" value="">暂无可选指标（请先登记 metric_definition）</option>
            <option v-for="m in metrics" :key="m.metricId" :value="String(m.metricId)">
              {{ m.displayName || m.name }}（{{ m.unit }}，采样 {{ m.samplePeriodS }}s）
            </option>
          </select>
        </label>
        <p v-if="isEdit" class="hint">指标口径创建后不可更换；如需更换请停用后新建。</p>

        <fieldset class="scope">
          <legend>资产范围</legend>
          <label class="radio-row">
            <input v-model="form.scopeMode" type="radio" value="all" />
            <span>全部资产</span>
          </label>
          <label class="radio-row">
            <input v-model="form.scopeMode" type="radio" value="org" />
            <span>按环境 / 业务圈选</span>
          </label>
          <div v-if="form.scopeMode === 'org'" class="grid-2 indent">
            <BaseInput v-model="form.environment" label="环境（可选）" placeholder="prod" />
            <BaseInput v-model="form.business" label="业务（可选）" placeholder="payment" />
          </div>
          <label class="radio-row">
            <input v-model="form.scopeMode" type="radio" value="assets" />
            <span>指定资产</span>
          </label>
          <div v-if="form.scopeMode === 'assets'" class="indent">
            <BaseCheckList
              v-model="form.assetIds"
              :options="assetOptions"
              :loading="assetsLoading"
              empty-text="暂无可选资产：请先登记资产"
            />
          </div>
        </fieldset>

        <div class="grid-3">
          <BaseInput v-model="form.trendWindowS" label="趋势窗口（秒）" placeholder="3600" />
          <BaseInput v-model="form.forecastHorizonS" label="预测时限（秒）" placeholder="86400" />
          <BaseInput v-model="form.samplingPeriodS" label="采样周期（秒）" placeholder="60" />
        </div>
        <p class="hint">趋势窗口用于拟合最近样本；预测时限是允许外推的最远距离，超出则不给预测。</p>

        <div class="grid-2">
          <BaseInput v-model="form.recoverThreshold" label="恢复/触线阈值" placeholder="90" />
          <BaseInput v-model="form.unit" label="单位" placeholder="%" />
        </div>

        <label class="check-row">
          <input v-model="form.enabled" type="checkbox" />
          <span>启用（停用后周期任务与「立即预测」均跳过）</span>
        </label>

        <p v-if="formError" class="error-text">{{ formError }}</p>
      </div>
      <template #footer>
        <BaseButton @click="editorOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="saving" @click="save">
          {{ isEdit ? '保存修改' : '创建指标' }}
        </BaseButton>
      </template>
    </BaseDrawer>
  </div>
</template>

<style scoped>
.page { display: flex; flex-direction: column; gap: 16px; min-height: 100%; }
.page-kicker { margin-bottom: 6px; color: var(--acc); font: 9.5px/1 var(--font-mono); letter-spacing: 0.18em; text-transform: uppercase; }
.toolbar { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.panel { display: flex; flex-direction: column; gap: 10px; }
.panel h2 { font-size: 14px; font-weight: 620; color: var(--txt); }
.panel-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.muted { margin-left: 6px; font-size: 12px; color: var(--txt-3); font-weight: 400; }
.actions { display: flex; gap: 6px; flex-wrap: nowrap; }
.form { display: flex; flex-direction: column; gap: 14px; }
.grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.grid-3 { display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; }
.select-field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--txt-2); }
.select-field select { height: 32px; padding: 0 8px; border-radius: 6px; border: 1px solid var(--line); background: var(--panel-2); color: var(--txt); font-size: 12.5px; }
.select-field--inline { flex-direction: row; align-items: center; gap: 8px; }
.select-field--inline select { width: 120px; }
.hint { font-size: 11.5px; color: var(--txt-3); line-height: 1.5; }
.scope { display: flex; flex-direction: column; gap: 8px; border: 1px solid var(--line); border-radius: 10px; padding: 12px 14px; }
.scope legend { padding: 0 6px; font-size: 12px; color: var(--txt-2); }
.radio-row { display: flex; align-items: center; gap: 8px; font-size: 12.5px; color: var(--txt); }
.indent { margin-left: 22px; }
.check-row { display: flex; align-items: center; gap: 8px; font-size: 12.5px; color: var(--txt); }
.error-text { font-size: 12px; color: var(--danger, #b91c1c); }
.mono { font-family: var(--font-mono); }
</style>
