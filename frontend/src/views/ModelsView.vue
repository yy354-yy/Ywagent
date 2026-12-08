<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useToastStore } from '@/stores/toast'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseDrawer from '@/components/ui/BaseDrawer.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import Odometer from '@/components/instruments/Odometer.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import { ApiClientError } from '@/api/client'
import {
  createModelConfig,
  createModelProvider,
  createModelQuota,
  createModelRoute,
  deleteModelConfig,
  deleteModelProvider,
  deleteModelRoute,
  fetchModelConfigs,
  fetchModelProviders,
  fetchModelQuotas,
  fetchModelRoutes,
  fetchModelUsage,
  fetchProviderModels,
  testModelProvider,
  testModelProviderParams,
  updateModelConfig,
  updateModelProvider,
  updateModelQuota,
  updateModelRoute,
  type AdminRow,
  type ProviderModelDto,
} from '@/api/endpoints'
import type { ModelUsageDto } from '@/api/types'

type Capability = 'CHAT' | 'EMBEDDING' | 'RERANK' | 'OCR'

const toast = useToastStore()

const tab = ref<'providers' | 'configs' | 'routes' | 'quotas' | 'usage'>('providers')
const providers = ref<AdminRow[]>([])
const configs = ref<AdminRow[]>([])
const routes = ref<AdminRow[]>([])
const quotas = ref<AdminRow[]>([])
const loading = ref(false)
const error = ref('')

const capabilityOptions: { value: Capability; label: string }[] = [
  { value: 'CHAT', label: '对话 CHAT' },
  { value: 'EMBEDDING', label: '向量 EMBEDDING' },
  { value: 'RERANK', label: '重排 RERANK' },
  { value: 'OCR', label: '识别 OCR（MinerU / PaddleOCR）' },
]
const capabilityPlaceholder: Record<Capability, string> = {
  CHAT: '如：gpt-4o-mini / qwen-plus / deepseek-chat',
  EMBEDDING: '如：text-embedding-v3 / bge-m3',
  RERANK: '如：bge-reranker-v2-m3 / qwen3-rerank',
  OCR: '如：mineru / paddleocr / pp-ocr-v4',
}
const capLabel = (value: unknown) =>
  capabilityOptions.find((x) => x.value === String(value))?.label ?? String(value ?? '—')

const providerColumns: TableColumn[] = [
  { key: 'name', title: '供应商', width: '180px' },
  { key: 'baseUrl', title: 'Base URL', width: '240px', mono: true },
  { key: 'apiKeySet', title: 'API Key', width: '110px' },
  { key: 'configCount', title: '模型数', width: '80px', mono: true },
  { key: 'enabled', title: '状态', width: '90px' },
  { key: 'actions', title: '操作', width: '230px' },
]
const configColumns: TableColumn[] = [
  { key: 'capability', title: '能力', width: '150px' },
  { key: 'modelName', title: '模型', width: '200px', mono: true },
  { key: 'provider', title: '供应商', width: '160px' },
  { key: 'maxTokens', title: 'max_tokens', width: '110px', mono: true },
  { key: 'temperature', title: 'temperature', width: '110px', mono: true },
  { key: 'enabled', title: '状态', width: '90px' },
  { key: 'actions', title: '操作', width: '170px' },
]
const routeColumns: TableColumn[] = [
  { key: 'capability', title: '能力', width: '110px', mono: true },
  { key: 'routeKey', title: '路由键', width: '150px', mono: true },
  { key: 'provider', title: '供应方', width: '150px' },
  { key: 'modelName', title: '模型', width: '190px', mono: true },
  { key: 'priority', title: '优先级', width: '80px', mono: true },
  { key: 'quotaRef', title: '配额引用', width: '130px', mono: true },
  { key: 'enabled', title: '状态', width: '90px' },
  { key: 'actions', title: '操作', width: '200px' },
]
const quotaColumns: TableColumn[] = [
  { key: 'subjectType', title: '主体类型', width: '100px' },
  { key: 'subjectRef', title: '主体', width: '190px', mono: true },
  { key: 'maxConcurrency', title: '并发', width: '80px', mono: true },
  { key: 'dailyTokenLimit', title: '日 Token', width: '110px', mono: true },
  { key: 'qpsLimit', title: 'QPS', width: '80px', mono: true },
  { key: 'alertThresholdPct', title: '预警阈值', width: '100px', mono: true },
  { key: 'enabled', title: '状态', width: '90px' },
  { key: 'actions', title: '操作', width: '150px' },
]

const message = (e: unknown, fallback: string) => {
  if (e instanceof ApiClientError) {
    const reason = typeof e.details?.reason === 'string' ? e.details.reason : ''
    return reason ? `${e.message}（${reason}）` : e.message
  }
  return e instanceof Error ? e.message : fallback
}
const num = (value: unknown) => Number(value ?? 0)

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const [p, c, r, q] = await Promise.all([
      fetchModelProviders(),
      fetchModelConfigs(),
      fetchModelRoutes(),
      fetchModelQuotas(),
    ])
    providers.value = p
    configs.value = c
    routes.value = r
    quotas.value = q
  } catch (e) {
    error.value = message(e, '模型配置加载失败')
  } finally {
    loading.value = false
  }
}
onMounted(load)

/* ---------- 调用用量 ---------- */
function isoDate(d: Date): string {
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}
const today = new Date()
const weekAgo = new Date(today.getTime() - 6 * 86400_000)
const usageType = ref<'USER' | 'APP'>('USER')
const usageRef = ref('')
const usageStart = ref(isoDate(weekAgo))
const usageEnd = ref(isoDate(today))
const usageBusy = ref(false)
const usageError = ref('')
const usage = ref<ModelUsageDto | null>(null)

const usageColumns: TableColumn[] = [
  { key: 'day', title: '日期', width: '140px', mono: true },
  { key: 'calls', title: '调用次数', width: '120px', mono: true },
  { key: 'tokens', title: 'Token 合计', width: '140px', mono: true },
]

async function runUsage(): Promise<void> {
  usageError.value = ''
  usage.value = null
  if (!usageRef.value.trim()) {
    usageError.value = '请填写主体标识（用户 ID 或应用标识）'
    return
  }
  if (!usageStart.value || !usageEnd.value) {
    usageError.value = '请选择起止日期'
    return
  }
  const start = new Date(`${usageStart.value}T00:00:00`)
  const endExclusive = new Date(`${usageEnd.value}T00:00:00`)
  endExclusive.setDate(endExclusive.getDate() + 1)
  if (start >= endExclusive) {
    usageError.value = '起始日期需早于结束日期'
    return
  }
  usageBusy.value = true
  try {
    usage.value = await fetchModelUsage({
      subjectType: usageType.value,
      subjectRef: usageRef.value.trim(),
      start: `${usageStart.value}T00:00:00`,
      end: isoDate(endExclusive) + 'T00:00:00',
    })
  } catch (e) {
    usageError.value = message(e, '用量查询失败')
  } finally {
    usageBusy.value = false
  }
}

/* ---------- 供应商 ---------- */
const providerOpen = ref(false)
const providerSaving = ref(false)
const providerTesting = ref(false)
const providerTarget = ref<AdminRow | null>(null)
const providerTestResult = ref('')
const providerForm = reactive({
  name: '',
  baseUrl: '',
  apiKey: '',
  clearApiKey: false,
  enabled: 'true',
})

function openProvider(row?: AdminRow): void {
  providerTarget.value = row ?? null
  providerTestResult.value = ''
  Object.assign(providerForm, row ? {
    name: String(row.name ?? ''),
    baseUrl: String(row.baseUrl ?? ''),
    apiKey: '',
    clearApiKey: false,
    enabled: row.enabled ? 'true' : 'false',
  } : {
    name: '',
    baseUrl: 'https://api.openai.com/v1',
    apiKey: '',
    clearApiKey: false,
    enabled: 'true',
  })
  providerOpen.value = true
}

async function saveProvider(): Promise<void> {
  if (!providerForm.name.trim()) {
    providerTestResult.value = '请填写供应商名称'
    return
  }
  if (!providerForm.baseUrl.trim()) {
    providerTestResult.value = '请填写 Base URL'
    return
  }
  providerSaving.value = true
  try {
    if (providerTarget.value) {
      await updateModelProvider(num(providerTarget.value.providerId), {
        name: providerForm.name.trim(),
        baseUrl: providerForm.baseUrl.trim(),
        apiKey: providerForm.apiKey.trim() || undefined,
        clearApiKey: providerForm.clearApiKey,
        enabled: providerForm.enabled === 'true',
      })
      toast.success('供应商已更新')
    } else {
      await createModelProvider({
        name: providerForm.name.trim(),
        baseUrl: providerForm.baseUrl.trim(),
        apiKey: providerForm.apiKey.trim() || null,
        enabled: providerForm.enabled === 'true',
      })
      toast.success('供应商已创建')
    }
    providerOpen.value = false
    await load()
  } catch (e) {
    providerTestResult.value = message(e, '保存失败')
  } finally {
    providerSaving.value = false
  }
}

async function runProviderTest(): Promise<void> {
  providerTestResult.value = ''
  if (!providerForm.baseUrl.trim()) {
    providerTestResult.value = '请先填写 Base URL'
    return
  }
  providerTesting.value = true
  try {
    const target = providerTarget.value
    const unchanged = target
      && providerForm.baseUrl.trim().replace(/\/+$/, '') === String(target.baseUrl ?? '')
      && !providerForm.apiKey.trim()
    const result = unchanged
      ? await testModelProvider(num(target.providerId))
      : await testModelProviderParams({
          baseUrl: providerForm.baseUrl.trim(),
          apiKey: providerForm.apiKey.trim() || null,
        })
    providerTestResult.value = result.ok
      ? `连接成功：${String(result.detail ?? 'reachable')}（${String(result.latencyMs ?? 0)} ms）`
      : `连接失败：${String(result.detail ?? '未知原因')}`
  } catch (e) {
    providerTestResult.value = message(e, '连接测试失败')
  } finally {
    providerTesting.value = false
  }
}

async function toggleProvider(row: AdminRow): Promise<void> {
  try {
    await updateModelProvider(num(row.providerId), { enabled: !Boolean(row.enabled) })
    toast.success(`供应商已${row.enabled ? '停用' : '启用'}`)
    await load()
  } catch (e) {
    toast.error(message(e, '更新失败'))
  }
}

async function removeProvider(row: AdminRow): Promise<void> {
  if (!window.confirm(`删除供应商「${String(row.name ?? '')}」？其下仍有模型配置时会被拒绝。`)) return
  try {
    await deleteModelProvider(num(row.providerId))
    toast.success('供应商已删除')
    await load()
  } catch (e) {
    toast.error(message(e, '删除失败'))
  }
}

/* ---------- 模型配置 ---------- */
const configOpen = ref(false)
const configSaving = ref(false)
const configTarget = ref<AdminRow | null>(null)
const configForm = reactive({
  providerId: '',
  capability: 'CHAT' as Capability,
  modelName: '',
  maxTokens: '',
  temperature: '',
  enabled: 'true',
  makeDefaultRoute: true,
  routeKey: '',
  priority: '100',
})

function openConfig(row?: AdminRow): void {
  configTarget.value = row ?? null
  Object.assign(configForm, row ? {
    providerId: String(row.providerId ?? ''),
    capability: String(row.capability ?? 'CHAT') as Capability,
    modelName: String(row.modelName ?? ''),
    maxTokens: row.maxTokens == null ? '' : String(row.maxTokens),
    temperature: row.temperature == null ? '' : String(row.temperature),
    enabled: row.enabled ? 'true' : 'false',
    makeDefaultRoute: false,
    routeKey: '',
    priority: '100',
  } : {
    providerId: providers.value.length ? String(providers.value[0].providerId) : '',
    capability: 'CHAT',
    modelName: '',
    maxTokens: '',
    temperature: '',
    enabled: 'true',
    makeDefaultRoute: true,
    routeKey: '',
    priority: '100',
  })
  resetRemoteModels()
  configOpen.value = true
  // 新建时自动探测一次，避免用户不知道可以拉取；失败不影响手填
  if (!row && configForm.providerId) void loadRemoteModels()
}

/* 供应商 /models 拉取：只读探测，结果用于下拉选择，仍允许手动填写 */
const remoteModels = ref<ProviderModelDto[]>([])
const remoteLoading = ref(false)
const remoteError = ref('')
const remoteDetail = ref('')
const remoteUnknown = ref(0)

function resetRemoteModels(): void {
  remoteModels.value = []
  remoteError.value = ''
  remoteDetail.value = ''
  remoteUnknown.value = 0
}

/** 切换供应商：清空旧清单并重新拉取（失败只提示，不阻塞手填） */
function onProviderChange(): void {
  resetRemoteModels()
  if (configForm.providerId) void loadRemoteModels()
}

/** 切换能力：清空旧清单，只拉取该能力的候选模型 */
function onCapabilityChange(): void {
  resetRemoteModels()
  if (configForm.providerId) void loadRemoteModels()
}

async function loadRemoteModels(): Promise<void> {
  const providerId = Number(configForm.providerId)
  if (!providerId) {
    remoteError.value = '请先选择供应商'
    return
  }
  remoteLoading.value = true
  remoteError.value = ''
  remoteDetail.value = ''
  try {
    const capability = configForm.capability
    const result = await fetchProviderModels(providerId, capability)
    remoteUnknown.value = result.unknownCount
    remoteDetail.value = result.ok
      ? `已按「${capLabel(capability)}」筛选 ${result.count} 个（供应商共 ${result.total} 个，${result.latencyMs}ms）`
      : `探测失败：${result.detail}`
    if (!result.ok) {
      remoteError.value = '供应商不可达或拒绝访问，可手动填写模型名称'
      return
    }
    remoteModels.value = result.models
    if (!result.models.length) {
      remoteError.value = result.total
        ? `未找到可识别的「${capLabel(capability)}」模型；可在下方手动填写，或切换能力查看其他候选`
        : '供应商未返回模型清单（该端点可能不实现 /models），可手动填写'
    }
  } catch (e) {
    remoteError.value = message(e, '获取模型列表失败，可手动填写')
  } finally {
    remoteLoading.value = false
  }
}

async function saveConfig(): Promise<void> {
  if (!configForm.providerId) {
    toast.error('请先在「供应商」页签创建供应商')
    return
  }
  if (!configForm.modelName.trim()) {
    toast.error('请填写模型名称')
    return
  }
  const maxTokens = configForm.maxTokens.trim() ? Number(configForm.maxTokens) : null
  const temperature = configForm.temperature.trim() === ''
    ? null : Number(configForm.temperature)
  configSaving.value = true
  try {
    if (configTarget.value) {
      const target = configTarget.value
      const patch: Record<string, unknown> = {}
      if (Number(configForm.providerId) !== num(target.providerId)) {
        patch.providerId = Number(configForm.providerId)
      }
      if (configForm.capability !== String(target.capability)) {
        patch.capability = configForm.capability
      }
      if (configForm.modelName.trim() !== String(target.modelName ?? '')) {
        patch.modelName = configForm.modelName.trim()
      }
      if (maxTokens !== (target.maxTokens == null ? null : Number(target.maxTokens))) {
        patch.maxTokens = maxTokens
      }
      const oldTemp = target.temperature == null ? null : Number(target.temperature)
      if (temperature !== oldTemp) patch.temperature = temperature
      if ((configForm.enabled === 'true') !== Boolean(target.enabled)) {
        patch.enabled = configForm.enabled === 'true'
      }
      if (Object.keys(patch).length === 0) {
        configOpen.value = false
        return
      }
      await updateModelConfig(num(target.configId), patch)
      toast.success('模型配置已更新')
    } else {
      await createModelConfig({
        providerId: Number(configForm.providerId),
        capability: configForm.capability,
        modelName: configForm.modelName.trim(),
        maxTokens,
        temperature,
        enabled: configForm.enabled === 'true',
        makeDefaultRoute: configForm.makeDefaultRoute,
        routeKey: configForm.makeDefaultRoute ? (configForm.routeKey.trim() || null) : null,
        priority: Number(configForm.priority) || 100,
      })
      toast.success(configForm.makeDefaultRoute
        ? '模型已创建，并已生成对应能力路由'
        : '模型已创建（未生成路由）')
    }
    configOpen.value = false
    await load()
  } catch (e) {
    toast.error(message(e, configTarget.value ? '更新失败' : '创建失败'))
  } finally {
    configSaving.value = false
  }
}

async function toggleConfig(row: AdminRow): Promise<void> {
  try {
    await updateModelConfig(num(row.configId), { enabled: !Boolean(row.enabled) })
    toast.success(`模型已${row.enabled ? '停用' : '启用'}`)
    await load()
  } catch (e) {
    toast.error(message(e, '更新失败'))
  }
}

async function removeConfig(row: AdminRow): Promise<void> {
  if (!window.confirm(
    `删除模型「${String(row.modelName ?? '')}」？\n仍被启用中的路由引用时会被拒绝；已停用的路由会随模型一起清理。`,
  )) return
  try {
    const res = await deleteModelConfig(num(row.configId))
    const dropped = Array.isArray(res?.deleted_routes) ? res.deleted_routes.length : 0
    toast.success(dropped
      ? `模型已删除，同时清理了 ${dropped} 条已停用路由`
      : '模型已删除')
    await load()
  } catch (e) {
    toast.error(message(e, '删除失败'))
  }
}

/* ---------- 路由新建 / 编辑 ---------- */
const routeOpen = ref(false)
const routeSaving = ref(false)
const routeTarget = ref<AdminRow | null>(null)
const routeForm = reactive({
  capability: 'CHAT' as Capability,
  configId: '',
  fallbackConfigId: '',
  quotaRef: '',
  routeKey: '',
  priority: '10',
  enabled: 'true',
})

const routeConfigOptions = computed(() => configs.value.filter(
  (c) => String(c.capability) === routeForm.capability,
))
const fallbackOptions = computed(() => configs.value.filter(
  (c) => String(c.capability) === routeForm.capability
    && num(c.configId) !== num(routeForm.configId),
))

function openRoute(row?: AdminRow): void {
  routeTarget.value = row ?? null
  Object.assign(routeForm, row ? {
    capability: String(row.capability ?? 'CHAT') as Capability,
    configId: String(row.configId ?? ''),
    fallbackConfigId: row.fallbackConfigId == null ? '' : String(row.fallbackConfigId),
    quotaRef: String(row.quotaRef ?? ''),
    routeKey: row.routeKey == null ? '' : String(row.routeKey),
    priority: String(row.priority ?? 10),
    enabled: row.enabled ? 'true' : 'false',
  } : {
    capability: 'CHAT',
    configId: '',
    fallbackConfigId: '',
    quotaRef: '',
    routeKey: '',
    priority: '10',
    enabled: 'true',
  })
  if (!row) {
    routeForm.configId = configs.value.find((c) => c.capability === 'CHAT')
      ? String(configs.value.find((c) => c.capability === 'CHAT')!.configId) : ''
  }
  routeOpen.value = true
}

function onRouteCapabilityChange(): void {
  if (routeTarget.value) return
  routeForm.configId = routeConfigOptions.value.length
    ? String(routeConfigOptions.value[0].configId) : ''
  routeForm.fallbackConfigId = ''
}

async function saveRoute(): Promise<void> {
  if (!routeForm.configId) {
    toast.error('请选择主模型')
    return
  }
  routeSaving.value = true
  try {
    if (routeTarget.value) {
      await updateModelRoute(num(routeTarget.value.routeId), {
        fallbackConfigId: routeForm.fallbackConfigId ? Number(routeForm.fallbackConfigId) : null,
        quotaRef: routeForm.quotaRef.trim() || null,
        priority: Number(routeForm.priority) || 0,
        enabled: routeForm.enabled === 'true',
      })
      toast.success('模型路由已更新')
    } else {
      await createModelRoute({
        capability: routeForm.capability,
        configId: Number(routeForm.configId),
        routeKey: routeForm.routeKey.trim() || null,
        priority: Number(routeForm.priority) || 0,
        fallbackConfigId: routeForm.fallbackConfigId ? Number(routeForm.fallbackConfigId) : null,
        quotaRef: routeForm.quotaRef.trim() || null,
        enabled: routeForm.enabled === 'true',
      })
      toast.success('模型路由已创建')
    }
    routeOpen.value = false
    await load()
  } catch (e) {
    toast.error(message(e, '路由保存失败'))
  } finally {
    routeSaving.value = false
  }
}

async function toggleRoute(row: AdminRow): Promise<void> {
  try {
    await updateModelRoute(num(row.routeId), { enabled: !Boolean(row.enabled) })
    toast.success(`路由已${row.enabled ? '停用' : '启用'}`)
    await load()
  } catch (e) {
    toast.error(message(e, '更新失败'))
  }
}

async function removeRoute(row: AdminRow): Promise<void> {
  const label = row.routeKey ? `路由「${String(row.routeKey)}」` : '平台默认路由'
  if (!window.confirm(`删除${label}？删除后对应能力将无法调用该模型。`)) return
  try {
    await deleteModelRoute(num(row.routeId))
    toast.success('模型路由已删除')
    await load()
  } catch (e) {
    toast.error(message(e, '删除失败'))
  }
}

/* ---------- 配额新建 / 编辑 ---------- */
const quotaOpen = ref(false)
const quotaSaving = ref(false)
const quotaTarget = ref<AdminRow | null>(null)
const quotaForm = reactive({
  subjectType: 'APP' as 'USER' | 'APP',
  subjectRef: '',
  maxConcurrency: '2',
  dailyTokenLimit: '',
  qpsLimit: '',
  alertThresholdPct: '80',
  enabled: 'true',
})

function openQuota(row?: AdminRow): void {
  quotaTarget.value = row ?? null
  Object.assign(quotaForm, row ? {
    subjectType: String(row.subjectType ?? 'APP') as 'USER' | 'APP',
    subjectRef: String(row.subjectRef ?? ''),
    maxConcurrency: String(row.maxConcurrency ?? 2),
    dailyTokenLimit: row.dailyTokenLimit == null ? '' : String(row.dailyTokenLimit),
    qpsLimit: row.qpsLimit == null ? '' : String(row.qpsLimit),
    alertThresholdPct: String(row.alertThresholdPct ?? 80),
    enabled: row.enabled ? 'true' : 'false',
  } : {
    subjectType: 'APP', subjectRef: '', maxConcurrency: '2',
    dailyTokenLimit: '', qpsLimit: '', alertThresholdPct: '80', enabled: 'true',
  })
  quotaOpen.value = true
}

async function saveQuota(): Promise<void> {
  if (!quotaForm.subjectRef.trim()) {
    toast.error('请填写主体标识')
    return
  }
  quotaSaving.value = true
  try {
    if (quotaTarget.value) {
      await updateModelQuota(num(quotaTarget.value.quotaId), {
        maxConcurrency: Number(quotaForm.maxConcurrency) || 1,
        dailyTokenLimit: quotaForm.dailyTokenLimit ? Number(quotaForm.dailyTokenLimit) : null,
        qpsLimit: quotaForm.qpsLimit ? Number(quotaForm.qpsLimit) : null,
        alertThresholdPct: Number(quotaForm.alertThresholdPct) || 80,
        enabled: quotaForm.enabled === 'true',
        expectedRevision: num(quotaTarget.value.revision) || 1,
      })
      toast.success('配额已更新')
    } else {
      await createModelQuota({
        subjectType: quotaForm.subjectType,
        subjectRef: quotaForm.subjectRef.trim(),
        maxConcurrency: Number(quotaForm.maxConcurrency) || 1,
        dailyTokenLimit: quotaForm.dailyTokenLimit ? Number(quotaForm.dailyTokenLimit) : null,
        qpsLimit: quotaForm.qpsLimit ? Number(quotaForm.qpsLimit) : null,
        alertThresholdPct: Number(quotaForm.alertThresholdPct) || 80,
        enabled: quotaForm.enabled === 'true',
      })
      toast.success('配额已创建')
    }
    quotaOpen.value = false
    await load()
  } catch (e) {
    toast.error(message(e, quotaTarget.value ? '配额更新失败' : '配额创建失败'))
  } finally {
    quotaSaving.value = false
  }
}

async function toggleQuota(row: AdminRow): Promise<void> {
  try {
    await updateModelQuota(num(row.quotaId), {
      enabled: !Boolean(row.enabled),
      expectedRevision: num(row.revision) || 1,
    })
    toast.success(`配额已${row.enabled ? '停用' : '启用'}`)
    await load()
  } catch (e) {
    toast.error(message(e, '更新失败'))
  }
}
</script>

<template>
  <div class="page">
    <header class="page-head">
      <div>
        <p class="page-kicker">系统配置 · 模型与路由</p>
        <h1 class="page-title">模型配置</h1>
        <p class="page-desc">登记供应商与模型（对话 / 向量 / 重排 / OCR），再维护能力路由、回退链与调用配额；对话、向量化与扫描件识别都走真实网关。</p>
      </div>
      <div class="head-actions">
        <BaseButton v-if="tab === 'providers'" type="primary" @click="openProvider()">新建供应商</BaseButton>
        <BaseButton v-else-if="tab === 'configs'" type="primary" @click="openConfig()">新建模型</BaseButton>
        <BaseButton v-else-if="tab === 'routes'" type="primary" @click="openRoute()">新建路由</BaseButton>
        <BaseButton v-else-if="tab === 'quotas'" type="primary" @click="openQuota()">新建配额</BaseButton>
        <button class="ghost-action" type="button" :disabled="loading" @click="load">刷新</button>
      </div>
    </header>

    <div class="stats">
      <div class="metric m-surface">
        <span class="metric-label">模型供应商</span>
        <span class="metric-figure"><Odometer :value="providers.length" /></span>
      </div>
      <div class="metric m-surface">
        <span class="metric-label">模型配置</span>
        <span class="metric-figure"><Odometer :value="configs.length" /></span>
      </div>
      <div class="metric m-surface">
        <span class="metric-label">能力路由</span>
        <span class="metric-figure"><Odometer :value="routes.length" /></span>
      </div>
      <div class="metric m-surface">
        <span class="metric-label">配额主体</span>
        <span class="metric-figure"><Odometer :value="quotas.length" /></span>
      </div>
    </div>

    <div class="tabs">
      <button :class="{ active: tab === 'providers' }" @click="tab = 'providers'">供应商</button>
      <button :class="{ active: tab === 'configs' }" @click="tab = 'configs'">模型</button>
      <button :class="{ active: tab === 'routes' }" @click="tab = 'routes'">模型路由</button>
      <button :class="{ active: tab === 'quotas' }" @click="tab = 'quotas'">调用配额</button>
      <button :class="{ active: tab === 'usage' }" @click="tab = 'usage'">调用用量</button>
    </div>

    <ErrorState v-if="error" :text="error" @retry="load" />
    <BaseTable
      v-else-if="tab === 'providers'"
      :columns="providerColumns"
      :rows="providers"
      :loading="loading"
      row-key="providerId"
    >
      <template #cell-apiKeySet="{ value }">
        <StatusTag :tone="value ? 'ok' : 'neutral'" :text="value ? '已设置' : '未设置'" />
      </template>
      <template #cell-enabled="{ value }">
        <StatusTag :tone="value ? 'ok' : 'neutral'" :text="value ? '启用' : '停用'" />
      </template>
      <template #cell-actions="{ row }">
        <div class="actions">
          <BaseButton @click="openProvider(row as AdminRow)">编辑</BaseButton>
          <BaseButton @click="toggleProvider(row as AdminRow)">{{ (row as AdminRow).enabled ? '停用' : '启用' }}</BaseButton>
          <BaseButton @click="removeProvider(row as AdminRow)">删除</BaseButton>
        </div>
      </template>
      <template #empty>
        <EmptyState text="尚未配置模型供应商，点击右上角新建（支持任意 OpenAI 兼容网关）" />
      </template>
    </BaseTable>

    <BaseTable
      v-else-if="tab === 'configs'"
      :columns="configColumns"
      :rows="configs"
      :loading="loading"
      row-key="configId"
    >
      <template #cell-capability="{ value }">{{ capLabel(value) }}</template>
      <template #cell-provider="{ value }">{{ value || '—' }}</template>
      <template #cell-maxTokens="{ value }">{{ value ?? '默认' }}</template>
      <template #cell-temperature="{ value }">{{ value ?? '默认' }}</template>
      <template #cell-enabled="{ value }">
        <StatusTag :tone="value ? 'ok' : 'neutral'" :text="value ? '启用' : '停用'" />
      </template>
      <template #cell-actions="{ row }">
        <div class="actions">
          <BaseButton @click="openConfig(row as AdminRow)">编辑</BaseButton>
          <BaseButton @click="toggleConfig(row as AdminRow)">{{ (row as AdminRow).enabled ? '停用' : '启用' }}</BaseButton>
          <BaseButton @click="removeConfig(row as AdminRow)">删除</BaseButton>
        </div>
      </template>
      <template #empty>
        <EmptyState text="尚未登记模型，先在「供应商」页签创建供应商，再新建对话 / 向量 / 重排 / OCR 模型" />
      </template>
    </BaseTable>

    <BaseTable
      v-else-if="tab === 'routes'"
      :columns="routeColumns"
      :rows="routes"
      :loading="loading"
      row-key="routeId"
    >
      <template #cell-routeKey="{ value }">{{ value || '平台默认' }}</template>
      <template #cell-provider="{ value }">{{ value || '—' }}</template>
      <template #cell-modelName="{ value }">{{ value || '—' }}</template>
      <template #cell-enabled="{ value }">
        <StatusTag :tone="value ? 'ok' : 'neutral'" :text="value ? '启用' : '停用'" />
      </template>
      <template #cell-actions="{ row }">
        <div class="actions">
          <BaseButton @click="openRoute(row as AdminRow)">编辑</BaseButton>
          <BaseButton @click="toggleRoute(row as AdminRow)">{{ (row as AdminRow).enabled ? '停用' : '启用' }}</BaseButton>
          <BaseButton @click="removeRoute(row as AdminRow)">删除</BaseButton>
        </div>
      </template>
      <template #empty>
        <EmptyState text="暂无模型路由。新建模型时勾选「同时创建默认路由」会自动生成，也可在此手动新建" />
      </template>
    </BaseTable>

    <BaseTable
      v-else-if="tab === 'quotas'"
      :columns="quotaColumns"
      :rows="quotas"
      :loading="loading"
      row-key="quotaId"
    >
      <template #cell-enabled="{ value }">
        <StatusTag :tone="value ? 'ok' : 'neutral'" :text="value ? '启用' : '停用'" />
      </template>
      <template #cell-alertThresholdPct="{ value }">{{ value }}%</template>
      <template #cell-actions="{ row }">
        <div class="actions">
          <BaseButton @click="openQuota(row as AdminRow)">编辑</BaseButton>
          <BaseButton @click="toggleQuota(row as AdminRow)">{{ (row as AdminRow).enabled ? '停用' : '启用' }}</BaseButton>
        </div>
      </template>
      <template #empty><EmptyState text="暂无调用配额，点击右上角新建" /></template>
    </BaseTable>

    <div v-else class="usage">
      <div class="usage-form">
        <label class="field">
          <span>主体类型</span>
          <select v-model="usageType">
            <option value="USER">用户</option>
            <option value="APP">应用</option>
          </select>
        </label>
        <BaseInput v-model="usageRef" label="主体标识（用户 ID / 应用标识）" placeholder="例如：12 或 ops-console" />
        <label class="field">
          <span>起始日期</span>
          <input v-model="usageStart" type="date" />
        </label>
        <label class="field">
          <span>结束日期（含）</span>
          <input v-model="usageEnd" type="date" />
        </label>
        <BaseButton type="primary" :loading="usageBusy" @click="runUsage">查询</BaseButton>
      </div>
      <p class="hint">用量来自 `usage_log`，按主体与时间窗汇总；日 token/QPS 配额由“调用配额”页维护。</p>
      <p v-if="usageError" class="err" role="alert">{{ usageError }}</p>
      <template v-if="usage">
        <div class="usage-cards">
          <div><span>调用次数</span><strong>{{ usage.calls }}</strong></div>
          <div><span>Prompt Token</span><strong>{{ usage.promptTokens }}</strong></div>
          <div><span>Completion Token</span><strong>{{ usage.completionTokens }}</strong></div>
          <div><span>Token 合计</span><strong>{{ usage.totalTokens }}</strong></div>
        </div>
        <BaseTable :columns="usageColumns" :rows="usage.byDay" row-key="day">
          <template #cell-day="{ value }"><span class="mono">{{ String(value).slice(0, 10) }}</span></template>
          <template #empty><EmptyState text="该时间窗内没有调用记录" /></template>
        </BaseTable>
      </template>
    </div>

    <!-- 供应商抽屉 -->
    <BaseDrawer v-model:open="providerOpen" :title="providerTarget ? '编辑模型供应商' : '新建模型供应商'" :width="620">
      <div class="form">
        <BaseInput v-model="providerForm.name" label="供应商名称" placeholder="如：内网 OpenAI 网关 / 智谱 / DeepSeek" />
        <BaseInput v-model="providerForm.baseUrl" label="Base URL（OpenAI 兼容）" placeholder="https://api.example.com/v1" />
        <p class="hint">平台会请求 <span class="mono">{base_url}/models</span> 做连通性检查；兼容 OpenAI Chat / Embeddings / Rerank 协议。</p>
        <BaseInput
          v-model="providerForm.apiKey"
          type="password"
          label="API Key"
          :placeholder="providerTarget?.apiKeySet ? '留空则保留已保存密钥' : 'sk-...（可留空，适用于免鉴权网关）'"
          autocomplete="new-password"
        />
        <label v-if="providerTarget" class="check">
          <input v-model="providerForm.clearApiKey" type="checkbox" />
          <span>清空已保存的密钥</span>
        </label>
        <label class="field">
          <span>状态</span>
          <select v-model="providerForm.enabled"><option value="true">启用</option><option value="false">停用</option></select>
        </label>
        <p v-if="providerTestResult" class="test-result" :class="{ ok: providerTestResult.startsWith('连接成功') }">
          {{ providerTestResult }}
        </p>
        <p class="hint">密钥加密后只进不出，列表仅显示“已设置/未设置”。若网关在内网或回环地址，出站策略可能拒绝（egress_denied），需运维放行。</p>
      </div>
      <template #footer>
        <BaseButton :loading="providerTesting" @click="runProviderTest">测试连通</BaseButton>
        <span class="spacer" />
        <BaseButton @click="providerOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="providerSaving" @click="saveProvider">{{ providerTarget ? '保存' : '创建' }}</BaseButton>
      </template>
    </BaseDrawer>

    <!-- 模型抽屉 -->
    <BaseDrawer v-model:open="configOpen" :title="configTarget ? '编辑模型配置' : '新建模型配置'" :width="620">
      <div class="form">
        <label class="field">
          <span>供应商</span>
          <select v-model="configForm.providerId" @change="onProviderChange">
            <option value="" disabled>请选择供应商</option>
            <option v-for="p in providers" :key="String(p.providerId)" :value="String(p.providerId)">
              {{ p.name }}{{ p.enabled ? '' : '（已停用）' }}
            </option>
          </select>
        </label>
        <p v-if="!providers.length" class="hint warn">还没有供应商，请先在「供应商」页签创建。</p>
        <label class="field">
          <span>能力</span>
          <select v-model="configForm.capability" :disabled="Boolean(configTarget)" @change="onCapabilityChange">
            <option v-for="c in capabilityOptions" :key="c.value" :value="c.value">{{ c.label }}</option>
          </select>
        </label>
        <BaseInput
          v-model="configForm.modelName"
          label="模型名称"
          :placeholder="capabilityPlaceholder[configForm.capability]"
          :list="remoteModels.length ? 'provider-models' : undefined"
        />
        <datalist v-if="remoteModels.length" id="provider-models">
          <option v-for="m in remoteModels" :key="m.id" :value="m.id">
            {{ m.alreadyAdded ? '已添加' : (m.capabilityInferred ? (m.ownedBy && m.ownedBy !== 'system' ? m.ownedBy : '') : '能力未识别，请确认') }}
          </option>
        </datalist>
        <div class="model-fetch">
          <BaseButton :loading="remoteLoading" :disabled="!configForm.providerId" @click="loadRemoteModels">
            从供应商获取模型列表
          </BaseButton>
          <span v-if="remoteDetail" class="hint">{{ remoteDetail }}</span>
        </div>
        <p v-if="remoteError" class="hint warn">{{ remoteError }}</p>
        <p v-if="configForm.capability === 'OCR'" class="hint">
          OCR 供应商填服务根地址即可：MinerU 自建服务用 <span class="mono">/file_parse</span>（可整包解析 PDF），
          PaddleOCR 用 <span class="mono">/ocr</span>（图片识别，PDF 会逐页渲染）。
          创建后在「知识加工」策略里加入「OCR 识别」步骤即可用于扫描件。
        </p>
        <p v-else-if="remoteModels.length" class="hint">
          仅显示「{{ capLabel(configForm.capability) }}」相关候选；在「模型名称」中输入即可按前缀筛选，带「已添加」表示该供应商下已登记。
          <template v-if="remoteUnknown">
            {{ configForm.capability === 'CHAT'
              ? `另有 ${remoteUnknown} 个无法从名称判断能力的候选已一并列出（标「能力未识别」），请自行确认。`
              : `另有 ${remoteUnknown} 个能力未识别的模型未列出。` }}
          </template>
        </p>
        <p class="hint">清单来自供应商 <span class="mono">/models</span>，可能仍包含已下线模型；保存前建议先用「供应商 → 测试连通」确认，创建后在对话/知识库中实测一次。</p>
        <div class="grid">
          <BaseInput v-model="configForm.maxTokens" label="max_tokens（可选）" placeholder="如 8192" />
          <BaseInput v-model="configForm.temperature" label="temperature（0 ~ 2，可选）" placeholder="如 0.3" />
        </div>
        <label class="field">
          <span>状态</span>
          <select v-model="configForm.enabled"><option value="true">启用</option><option value="false">停用</option></select>
        </label>
        <template v-if="!configTarget">
          <label class="check">
            <input v-model="configForm.makeDefaultRoute" type="checkbox" />
            <span>同时创建平台默认路由（route_key 留空；同能力多条时按优先级取最高）</span>
          </label>
          <div v-if="configForm.makeDefaultRoute" class="grid">
            <BaseInput v-model="configForm.routeKey" label="路由键（可选，留空=平台默认）" placeholder="如 incident-agent" />
            <BaseInput v-model="configForm.priority" label="优先级（越大越优先）" />
          </div>
        </template>
        <p class="hint">同一供应商下「模型 + 能力」唯一；已被路由引用的模型不能改能力或换供应商，需先删除路由。</p>
      </div>
      <template #footer>
        <BaseButton @click="configOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="configSaving" @click="saveConfig">{{ configTarget ? '保存' : '创建模型' }}</BaseButton>
      </template>
    </BaseDrawer>

    <!-- 路由抽屉 -->
    <BaseDrawer v-model:open="routeOpen" :title="routeTarget ? '编辑模型路由' : '新建模型路由'" :width="600">
      <div class="form">
        <label class="field">
          <span>能力</span>
          <select v-model="routeForm.capability" :disabled="Boolean(routeTarget)" @change="onRouteCapabilityChange">
            <option v-for="c in capabilityOptions" :key="c.value" :value="c.value">{{ c.label }}</option>
          </select>
        </label>
        <label class="field">
          <span>主模型</span>
          <select v-model="routeForm.configId" :disabled="Boolean(routeTarget)">
            <option value="" disabled>请选择模型</option>
            <option v-for="c in routeConfigOptions" :key="String(c.configId)" :value="String(c.configId)">
              {{ c.provider }} / {{ c.modelName }}{{ c.enabled ? '' : '（已停用）' }}
            </option>
          </select>
        </label>
        <p v-if="!routeConfigOptions.length" class="hint warn">该能力下还没有模型，请先在「模型」页签登记。</p>
        <div v-if="!routeTarget" class="grid">
          <BaseInput v-model="routeForm.routeKey" label="路由键（可选，留空=平台默认）" placeholder="如 incident-agent" />
          <BaseInput v-model="routeForm.priority" label="优先级（越大越优先）" />
        </div>
        <label class="field">
          <span>熔断回退模型（可选）</span>
          <select v-model="routeForm.fallbackConfigId">
            <option value="">不回退（熔断即失败）</option>
            <option v-for="c in fallbackOptions" :key="String(c.configId)" :value="String(c.configId)">
              {{ c.provider }} / {{ c.modelName }}{{ c.enabled ? '' : '（已停用）' }}
            </option>
          </select>
        </label>
        <p class="hint">回退模型只在主模型熔断时启用；必须与主模型同能力，且不能选择主模型本身。</p>
        <div class="grid">
          <BaseInput v-if="routeTarget" v-model="routeForm.priority" label="优先级（越大越优先）" />
          <BaseInput v-model="routeForm.quotaRef" label="配额引用（可选）" placeholder="对应配额主体标识" />
        </div>
        <label class="field">
          <span>路由状态</span>
          <select v-model="routeForm.enabled"><option value="true">启用</option><option value="false">停用</option></select>
        </label>
      </div>
      <template #footer>
        <BaseButton @click="routeOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="routeSaving" @click="saveRoute">{{ routeTarget ? '保存' : '创建路由' }}</BaseButton>
      </template>
    </BaseDrawer>

    <!-- 配额抽屉 -->
    <BaseDrawer v-model:open="quotaOpen" :title="quotaTarget ? '编辑调用配额' : '新建调用配额'" :width="560">
      <div class="form">
        <label class="field">
          <span>主体类型</span>
          <select v-model="quotaForm.subjectType" :disabled="Boolean(quotaTarget)">
            <option value="APP">应用</option>
            <option value="USER">用户</option>
          </select>
        </label>
        <BaseInput
          v-model="quotaForm.subjectRef"
          label="主体标识"
          placeholder="如：incident-agent / 用户 ID"
          :disabled="Boolean(quotaTarget)"
        />
        <div class="grid">
          <BaseInput v-model="quotaForm.maxConcurrency" label="最大并发" />
          <BaseInput v-model="quotaForm.qpsLimit" label="QPS 限制（可选）" />
        </div>
        <div class="grid">
          <BaseInput v-model="quotaForm.dailyTokenLimit" label="每日 Token 上限（可选）" />
          <BaseInput v-model="quotaForm.alertThresholdPct" label="预警阈值（%）" />
        </div>
        <label class="field">
          <span>状态</span>
          <select v-model="quotaForm.enabled"><option value="true">启用</option><option value="false">停用</option></select>
        </label>
        <p class="hint">主体创建后不可修改；配额按日自然日累计 token，达到阈值记告警，超过上限拒绝调用。</p>
      </div>
      <template #footer>
        <BaseButton @click="quotaOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="quotaSaving" @click="saveQuota">{{ quotaTarget ? '保存' : '创建配额' }}</BaseButton>
      </template>
    </BaseDrawer>
  </div>
</template>

<style scoped>
.page { width: 100%; }
.page-kicker {
  margin-bottom: 6px;
  color: var(--acc);
  font: 9.5px/1 var(--font-mono);
  letter-spacing: 0.18em;
  text-transform: uppercase;
}
.head-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; justify-content: flex-end; }
.ghost-action {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 0 11px;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.03);
  color: var(--txt-2);
  font-size: 11.5px;
}
.ghost-action:hover:not(:disabled) { border-color: var(--line-strong); background: rgba(255, 255, 255, 0.06); color: var(--txt); }
.ghost-action:disabled { opacity: 0.5; }
.stats { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-top: 4px; }
.stats .metric { padding: 13px 15px; border-radius: 13px; }
.stats .metric-figure { font-size: 26px; }
.tabs {
  display: inline-flex;
  align-self: flex-start;
  gap: 2px;
  margin-top: 4px;
  padding: 3px;
  border-radius: 11px;
  border: 1px solid var(--glass-line-soft);
  background: rgba(0, 0, 0, 0.22);
  box-shadow: inset 0 1px 2px rgba(0, 0, 0, 0.34);
  flex-wrap: wrap;
}
.tabs button {
  height: 29px;
  padding: 0 12px;
  border: 0;
  border-radius: 8px;
  background: none;
  color: var(--txt-3);
  font-size: 11.5px;
  cursor: pointer;
}
.tabs button:hover { color: var(--txt-2); }
.tabs button.active {
  color: var(--txt);
  background: linear-gradient(150deg, rgba(255, 255, 255, 0.13), rgba(255, 255, 255, 0.045));
  box-shadow: var(--edge-strong), 0 2px 6px rgba(0, 0, 0, 0.26);
}
.actions { display: flex; gap: 8px; flex-wrap: nowrap; }
.form { display: flex; flex-direction: column; gap: 16px; }
.field { display: flex; flex-direction: column; gap: 6px; color: var(--txt-2); font-size: 12px; }
.field select { height: 32px; padding: 0 10px; border: 1px solid var(--line); border-radius: 6px; background: var(--panel-2); color: var(--txt); }
.grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.model-fetch { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-top: -6px; }
.hint { color: var(--txt-3); font-size: 12px; line-height: 1.6; }
.hint.warn { color: var(--warn, #d19a66); }
.check { display: flex; align-items: center; gap: 8px; color: var(--txt-2); font-size: 12px; }
.check input { accent-color: var(--acc); }
.test-result { padding: 10px 12px; border: 1px solid var(--line); border-radius: 8px; background: var(--panel-2); color: var(--sev); font-size: 12px; line-height: 1.6; word-break: break-all; }
.test-result.ok { color: var(--ok); }
.spacer { flex: 1; }
.usage { display: flex; flex-direction: column; gap: 12px; padding-top: 16px; }
.usage-form { display: grid; grid-template-columns: 130px minmax(220px, 1fr) 160px 170px auto; gap: 12px; align-items: end; }
.usage-form input[type='date'] { height: 32px; padding: 0 10px; border: 1px solid var(--line); border-radius: 6px; background: var(--panel-2); color: var(--txt); }
.usage-cards { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; }
.usage-cards > div { padding: 14px 16px; border: 1px solid var(--line); border-radius: 10px; background: var(--panel-2); }
.usage-cards span { display: block; color: var(--txt-3); font-size: 12px; }
.usage-cards strong { display: block; margin-top: 6px; font: 500 22px/1 var(--font-mono); }
.err { color: var(--sev); font-size: 12px; }
.mono { font-family: var(--font-mono); }
@media (max-width: 960px) {
  .stats { grid-template-columns: 1fr 1fr; }
  .usage-form { grid-template-columns: 1fr 1fr; }
  .usage-cards { grid-template-columns: 1fr 1fr; }
}
</style>
