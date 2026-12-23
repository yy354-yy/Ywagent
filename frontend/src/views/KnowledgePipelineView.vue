<script setup lang="ts">
/* 知识流水线：选择/维护模板 → 仅选择文档上传（多文件顺序）→ 自动清洗/LLM 规划/切分/索引 →
 * 2 秒轮询运行状态，查看阶段进度、LLM 决策结果与分发明细，支持失败重试/重新规划。
 * 不改变现有知识库（KnowledgeView）与知识加工（KnowledgeCleanView）的功能。 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { useToastStore } from '@/stores/toast'
import { ApiClientError } from '@/api/client'
import {
  fetchCleanStrategies,
  fetchKnowledgePipelineOptions,
  fetchKnowledgePipelineRun,
  fetchKnowledgePipelineRuns,
  fetchKnowledgePipelines,
  fetchKnowledgeSets,
  replanKnowledgePipelineRun,
  reprocessKnowledgeDocument,
  retryKnowledgePipelineRun,
  uploadKnowledgeDocument,
} from '@/api/endpoints'
import type { KnowledgeSetDto } from '@/api/types'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseTable, { type TableColumn } from '@/components/ui/BaseTable.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import StatusTag from '@/components/ui/StatusTag.vue'
import PipelineRunDetailDrawer from '@/components/knowledge/PipelineRunDetailDrawer.vue'
import PipelineTemplateDrawer from '@/components/knowledge/PipelineTemplateDrawer.vue'
import {
  buildCleanView,
  buildDecisionView,
  buildRunCleanView,
  decisionIsFallback,
  extractPipelinePolicy,
  formatDuration,
  formatTime,
  isRunActive,
  modeLabel,
  modelRouteSelectOptions,
  normalizeCleanStrategyLibrary,
  normalizePipelineList,
  normalizePipelineOptions,
  normalizePipelinePolicy,
  normalizeRunList,
  normalizeUploadResult,
  pipelineStageItems,
  PIPELINE_FAILURE_POLICY_LABELS,
  runDocumentTitle,
  runIdOf,
  runStatusText,
  runStatusTone,
  stageLabel,
  type PipelineCleanLibraryItem,
  type PipelineOptions,
} from '@/utils/knowledgePipeline'

type AnyObj = Record<string, unknown>

interface UploadItem {
  key: string
  name: string
  size: number
  status: 'pending' | 'uploading' | 'success' | 'failed'
  message: string
  runId: number | null
  docId: number | null
  docVersionId: number | null
}

const router = useRouter()
const auth = useAuthStore()
const toast = useToastStore()

const canManage = computed(() => auth.me?.permissionCodes?.includes('knowledge:manage') ?? false)

const pipelines = ref<AnyObj[]>([])
const options = ref<PipelineOptions>(normalizePipelineOptions({}))
const optionsError = ref('')
const selectedTemplateId = ref<number | null>(null)
const loading = ref(false)
const loadError = ref('')

const sets = ref<KnowledgeSetDto[]>([])
const selectedKsIds = ref<number[]>([])
const ownerOrg = ref('')
const queuedFiles = ref<File[]>([])
const dragOver = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)
const uploadBusy = ref(false)
const uploadItems = ref<UploadItem[]>([])
const selectingSets = ref(false)

const runs = ref<AnyObj[]>([])
const runsTotal = ref(0)
const runsLoading = ref(false)
const runsError = ref('')
const pollTick = ref(0)

const templateDrawerOpen = ref(false)
const editingTemplate = ref<AnyObj | null>(null)

const detailOpen = ref(false)
const detailRunId = ref<number | null>(null)
const detailRun = ref<AnyObj | null>(null)
const actionBusy = ref<'' | 'retry' | 'replan'>('')
const actionRunId = ref<number | null>(null)

let pollTimer: number | null = null

const runColumns: TableColumn[] = [
  { key: 'title', title: '文档' },
  { key: 'pipeline', title: '流水线模板', width: '170px' },
  { key: 'stage', title: '阶段进度', width: '250px' },
  { key: 'status', title: '状态', width: '118px' },
  { key: 'startedAt', title: '开始 / 耗时', width: '168px' },
  { key: 'actions', title: '操作', width: '190px', align: 'right' },
]

function message(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback
}

function pipelineIdOf(p: AnyObj | null): number | null {
  if (!p) return null
  const n = Number(p.pipelineId ?? p.pipeline_id ?? p.id)
  return Number.isFinite(n) && n > 0 ? Math.trunc(n) : null
}

function pipelineNameOf(p: AnyObj | null): string {
  return String(p?.name ?? '未命名模板')
}

function asRun(run: unknown): AnyObj {
  return run && typeof run === 'object' ? (run as AnyObj) : {}
}

function pipelineIdOfRun(runInput: unknown): number | null {
  const run = asRun(runInput)
  const n = Number(run.pipelineId ?? run.pipeline_id ?? 0)
  return Number.isFinite(n) && n > 0 ? Math.trunc(n) : null
}

function documentIdOf(runInput: unknown): number | null {
  const run = asRun(runInput)
  const n = Number(run.documentId ?? run.document_id ?? 0)
  return Number.isFinite(n) && n > 0 ? Math.trunc(n) : null
}

function docVersionIdOf(runInput: unknown): number | null {
  const run = asRun(runInput)
  const n = Number(run.docVersionId ?? run.doc_version_id ?? 0)
  return Number.isFinite(n) && n > 0 ? Math.trunc(n) : null
}

function runPipelineName(runInput: unknown): string {
  const run = asRun(runInput)
  return String(run.pipelineName ?? run.pipeline_name ?? (pipelineIdOfRun(run) ? `模板 #${pipelineIdOfRun(run)}` : '—'))
}

function runStatusUpper(runInput: unknown): string {
  return String(asRun(runInput).status ?? '').toUpperCase()
}

function runStartedAt(runInput: unknown): unknown {
  const run = asRun(runInput)
  return run.startedAt ?? run.started_at
}

function runFinishedAt(runInput: unknown): unknown {
  const run = asRun(runInput)
  return run.finishedAt ?? run.finished_at
}

const templateSelectOptions = computed(() =>
  pipelines.value.map((p) => {
    const policy = normalizePipelinePolicy(extractPipelinePolicy(p), options.value)
    const clean = buildCleanView(policy.cleanConfig, options.value.cleanLibrary)
    const cleanText = clean.strategy === 'STRATEGY'
      ? `策略库：${clean.strategyName || '未记录名称'}`
      : clean.strategyLabel
    return {
      id: pipelineIdOf(p),
      label: `${pipelineNameOf(p)}${p.enabled === false ? '（已停用）' : ''} · 清洗：${cleanText}${clean.isFallback ? '（已回退）' : ''}`,
    }
  }),
)

const selectedTemplate = computed<AnyObj | null>(() => {
  const id = selectedTemplateId.value
  if (id === null) return null
  return pipelines.value.find((p) => pipelineIdOf(p) === id) ?? null
})

const selectedTemplateEnabled = computed(() => Boolean(selectedTemplate.value) && selectedTemplate.value?.enabled !== false)

const selectedPolicy = computed(() =>
  normalizePipelinePolicy(
    selectedTemplate.value ? extractPipelinePolicy(selectedTemplate.value) : {},
    options.value,
  ),
)

const selectedRouteText = computed(() => {
  const key = String(selectedTemplate.value?.modelRouteKey ?? selectedTemplate.value?.model_route_key ?? '').trim()
  if (!key) return '平台默认对话路由'
  const found = modelRouteSelectOptions(options.value).find((r) => r.routeKey === key)
  if (!found) return key
  const extra = [found.modelName, found.provider].filter(Boolean).join(' · ')
  return extra ? `${found.label}（${extra}）` : found.label
})

const selectedPolicySummary = computed(() => {
  const d = selectedPolicy.value.defaults
  const policyText = PIPELINE_FAILURE_POLICY_LABELS[d.llmFailurePolicy] ?? d.llmFailurePolicy
  return [
    modeLabel(d.mode),
    `每段 ≤ ${d.chunkSize} 字`,
    `重叠 ${d.overlap} 字`,
    ...(d.mode === 'PARENT_CHILD' ? [`父段 ≤ ${d.parentSize} 字（仅记录，不参与截断）`] : []),
    `回退策略：${policyText}`,
  ].join(' · ')
})

const selectedCleanView = computed(() => {
  if (!selectedTemplate.value) {
    return buildCleanView(null, options.value.cleanLibrary)
  }
  return buildCleanView(selectedPolicy.value.cleanConfig, options.value.cleanLibrary)
})

function runModeText(runInput: unknown): string {
  const d = buildDecisionView(runInput)
  const mode = d.appliedConfig.mode || d.mode
  return mode ? `${modeLabel(mode)}（${mode}）` : ''
}

function runModeFallbackText(runInput: unknown): string {
  const d = buildDecisionView(runInput)
  return d.modeFallback ? d.modeFallbackReason || '分段模式运行期回退' : ''
}

function runCleanViewOf(runInput: unknown) {
  return buildRunCleanView(runInput, options.value.cleanLibrary)
}

const anyActiveRun = computed(() => runs.value.some((r) => isRunActive(r)))

const selectedKsCount = computed(() => selectedKsIds.value.length)

function pickDefaultTemplate(keepId: number | null): void {
  const exists = keepId !== null && pipelines.value.some((p) => pipelineIdOf(p) === keepId)
  if (exists) {
    selectedTemplateId.value = keepId
    return
  }
  const enabledList = pipelines.value.filter((p) => p.enabled !== false)
  const defaultTemplate = enabledList.find((p) => p.isDefault === true || p.is_default === true)
  const fallback = defaultTemplate ?? enabledList[0] ?? pipelines.value[0]
  selectedTemplateId.value = pipelineIdOf(fallback ?? null)
}

async function loadFullCleanLibrary(): Promise<PipelineCleanLibraryItem[] | null> {
  try {
    const list = normalizeCleanStrategyLibrary(await fetchCleanStrategies())
    return list.length ? list : null
  } catch {
    return null
  }
}

async function loadOptions(): Promise<void> {
  optionsError.value = ''
  const fullLibrary = await loadFullCleanLibrary()
  try {
    const opts = normalizePipelineOptions(await fetchKnowledgePipelineOptions())
    // options 的 clean_strategies 仅含 ACTIVE 策略；合并完整策略库以展示已停用的绑定策略
    if (fullLibrary) opts.cleanLibrary = fullLibrary
    else if (!opts.cleanLibrary.length) opts.cleanLibrary = []
    options.value = opts
  } catch (e) {
    optionsError.value = message(e, '流水线选项加载失败，已使用内置默认参数')
    const fallback = normalizePipelineOptions({})
    fallback.cleanLibrary = fullLibrary ?? []
    options.value = fallback
  }
}

async function loadPipelines(keepSelection = true): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    pipelines.value = normalizePipelineList(await fetchKnowledgePipelines())
    pickDefaultTemplate(keepSelection ? selectedTemplateId.value : null)
  } catch (e) {
    loadError.value = message(e, '加载流水线模板失败')
  } finally {
    loading.value = false
  }
}

async function loadSets(): Promise<void> {
  selectingSets.value = true
  try {
    const list = await fetchKnowledgeSets()
    sets.value = (Array.isArray(list) ? list : []).filter((s) => s && s.status !== 'DISABLED')
    const valid = new Set(sets.value.map((s) => Number(s.ksId)))
    selectedKsIds.value = selectedKsIds.value.filter((id) => valid.has(id))
  } catch {
    sets.value = []
  } finally {
    selectingSets.value = false
  }
}

async function loadRuns(silent = false): Promise<void> {
  if (!silent) {
    runsLoading.value = true
    runsError.value = ''
  }
  try {
    const raw = await fetchKnowledgePipelineRuns({ page: 1, pageSize: 30 })
    const norm = normalizeRunList(raw)
    runs.value = norm.items
    runsTotal.value = norm.total
    if (!silent) runsError.value = ''
    if (detailRunId.value !== null) {
      const updated = runs.value.find((r) => runIdOf(r) === detailRunId.value)
      if (updated) detailRun.value = updated
    }
  } catch (e) {
    if (!silent) runsError.value = message(e, '加载运行记录失败')
  } finally {
    if (!silent) runsLoading.value = false
  }
}

function startPoll(): void {
  if (pollTimer !== null) return
  pollTimer = window.setInterval(() => {
    pollTick.value += 1
    void loadRuns(true)
  }, 2000)
}

function stopPoll(): void {
  if (pollTimer !== null) {
    window.clearInterval(pollTimer)
    pollTimer = null
  }
}

watch(anyActiveRun, (active) => {
  if (active) startPoll()
  else stopPoll()
})

async function refreshAll(): Promise<void> {
  await Promise.all([loadOptions(), loadPipelines(true), loadRuns()])
}

onMounted(() => {
  void (async () => {
    await Promise.all([loadOptions(), loadSets(), loadPipelines()])
    await loadRuns()
    if (anyActiveRun.value) startPoll()
  })()
})

onBeforeUnmount(stopPoll)

/* ---------- 模板管理 ---------- */
function openCreateTemplate(): void {
  editingTemplate.value = null
  templateDrawerOpen.value = true
}

function openEditTemplate(): void {
  if (!selectedTemplate.value) {
    toast.error('请先选择要编辑的流水线模板')
    return
  }
  editingTemplate.value = selectedTemplate.value
  templateDrawerOpen.value = true
}

async function onTemplateSaved(saved: AnyObj): Promise<void> {
  await loadPipelines(true)
  const savedId = pipelineIdOf(saved)
  if (savedId !== null && pipelines.value.some((p) => pipelineIdOf(p) === savedId)) {
    selectedTemplateId.value = savedId
  }
}

async function onTemplateConflict(): Promise<void> {
  await loadPipelines(true)
}

/* ---------- 文件选择与上传 ---------- */
function stripExt(name: string): string {
  const base = name.replace(/^.*[\\/]/, '')
  const idx = base.lastIndexOf('.')
  return (idx > 0 ? base.slice(0, idx) : base) || name
}

function fileKey(f: File): string {
  return `${f.name}::${f.size}::${f.lastModified}`
}

function addFiles(list: File[]): void {
  const existing = new Set(queuedFiles.value.map(fileKey))
  const added: File[] = []
  for (const f of list) {
    const key = fileKey(f)
    if (existing.has(key)) continue
    existing.add(key)
    added.push(f)
  }
  if (added.length) queuedFiles.value = [...queuedFiles.value, ...added]
  if (added.length < list.length) {
    toast.success(`已忽略 ${list.length - added.length} 个重复选择的文件`)
  }
}

function openFilePicker(): void {
  if (uploadBusy.value) return
  fileInput.value?.click()
}

function onFileInput(e: Event): void {
  const input = e.target as HTMLInputElement
  if (input.files?.length) addFiles(Array.from(input.files))
  input.value = ''
}

function onDrop(e: DragEvent): void {
  dragOver.value = false
  if (uploadBusy.value) return
  const list = e.dataTransfer?.files
  if (list?.length) addFiles(Array.from(list))
}

function removeQueued(index: number): void {
  if (uploadBusy.value) return
  queuedFiles.value = queuedFiles.value.filter((_, i) => i !== index)
}

function clearQueued(): void {
  if (uploadBusy.value) return
  queuedFiles.value = []
}

function toggleKs(id: number): void {
  if (selectedKsIds.value.includes(id)) selectedKsIds.value = selectedKsIds.value.filter((x) => x !== id)
  else selectedKsIds.value = [...selectedKsIds.value, id]
}

function formatSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '—'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`
}

async function startUpload(): Promise<void> {
  if (uploadBusy.value) return
  if (!canManage.value) {
    toast.error('当前账号没有 knowledge:manage 权限，无法上传')
    return
  }
  const pipeline = selectedTemplate.value
  const pipelineId = pipelineIdOf(pipeline)
  if (!pipeline || pipelineId === null) {
    toast.error('请先选择流水线模板')
    return
  }
  if (!selectedTemplateEnabled.value) {
    toast.error('所选流水线模板已停用，请选择启用的模板或先在模板管理中启用')
    return
  }
  if (!queuedFiles.value.length) {
    toast.error('请先选择要上传的文档')
    return
  }
  const files = [...queuedFiles.value]
  uploadItems.value = files.map((f) => ({
    key: fileKey(f),
    name: f.name,
    size: f.size,
    status: 'pending',
    message: '等待上传',
    runId: null,
    docId: null,
    docVersionId: null,
  }))
  uploadBusy.value = true
  let okCount = 0
  let failedCount = 0
  try {
    for (let i = 0; i < files.length; i += 1) {
      const file = files[i]
      const item = uploadItems.value[i]
      if (!item) continue
      item.status = 'uploading'
      item.message = '上传中…'
      try {
        const raw = await uploadKnowledgeDocument(file, {
          title: stripExt(file.name),
          ownerOrg: ownerOrg.value.trim() || undefined,
          knowledgeSetIds: selectedKsIds.value.length ? [...selectedKsIds.value] : undefined,
          pipelineId,
        })
        const out = normalizeUploadResult(raw)
        item.status = 'success'
        item.docId = out.docId
        item.docVersionId = out.docVersionId
        item.runId = out.runId
        item.message = out.runId ? `已入队运行 #${out.runId}，后台自动处理` : '已提交，后台自动清洗/规划/切分/入库'
        okCount += 1
      } catch (e) {
        item.status = 'failed'
        item.message = message(e, '上传失败')
        failedCount += 1
      }
    }
  } finally {
    uploadBusy.value = false
    queuedFiles.value = []
  }
  if (okCount > 0) {
    toast.success(`已提交 ${okCount} 个文档到「${pipelineNameOf(pipeline)}」，后台自动处理中`)
  }
  if (failedCount > 0 && okCount === 0) {
    toast.error('文档上传失败，请查看下方失败原因')
  } else if (failedCount > 0) {
    toast.error(`${failedCount} 个文档上传失败，请查看下方失败原因`)
  }
  await loadRuns()
  if (anyActiveRun.value) startPoll()
}

/* ---------- 运行记录与操作 ---------- */
function openRun(runInput: unknown): void {
  const run = asRun(runInput)
  detailRun.value = run
  detailRunId.value = runIdOf(run) || null
  detailOpen.value = true
}

async function openRunById(runId: number | null): Promise<void> {
  if (!runId) return
  const local = runs.value.find((r) => runIdOf(r) === runId)
  if (local) {
    openRun(local)
    return
  }
  try {
    const fetched = await fetchKnowledgePipelineRun(runId)
    detailRun.value = (fetched as AnyObj) ?? null
    detailRunId.value = runId
    detailOpen.value = true
  } catch (e) {
    toast.error(message(e, '读取运行详情失败'))
  }
}

function isUnsupportedEndpointError(e: unknown): boolean {
  if (!(e instanceof ApiClientError)) return false
  return e.status === 404 || e.status === 405 || e.status === 501 || e.code === 'COMMON-0404' || e.code === 'COMMON-0405'
}

async function performRunAction(kind: 'retry' | 'replan', runInput: unknown): Promise<void> {
  if (actionBusy.value) return
  const run = asRun(runInput)
  const runId = runIdOf(run)
  const docId = documentIdOf(run)
  if (!runId) {
    toast.error('运行记录缺少 run_id，无法操作')
    return
  }
  actionBusy.value = kind
  actionRunId.value = runId
  try {
    try {
      if (kind === 'retry') await retryKnowledgePipelineRun(runId)
      else await replanKnowledgePipelineRun(runId)
    } catch (e) {
      // 后端未提供独立 retry/replan 端点时，回落到文档重处理接口（replan=true 重新规划）
      if (isUnsupportedEndpointError(e) && docId) {
        if (kind === 'replan') await reprocessKnowledgeDocument(docId, { replan: true })
        else await reprocessKnowledgeDocument(docId)
      } else {
        throw e
      }
    }
    toast.success(kind === 'retry' ? '已重新入队，稍后自动刷新进度' : '已提交重新规划，稍后自动刷新进度')
    await loadRuns()
    if (detailRunId.value === runId) {
      try {
        detailRun.value = (await fetchKnowledgePipelineRun(runId)) as AnyObj
      } catch {
        /* 列表刷新已足够；单条详情失败不打断 */
      }
    }
    if (anyActiveRun.value) startPoll()
  } catch (e) {
    toast.error(message(e, kind === 'retry' ? '重试失败' : '重新规划失败'))
  } finally {
    actionBusy.value = ''
    actionRunId.value = null
  }
}

function onRetry(run: unknown): void {
  void performRunAction('retry', run)
}

function onReplan(run: unknown): void {
  void performRunAction('replan', run)
}

function onRefreshRun(): void {
  void loadRuns(true)
}

function runFallback(runInput: unknown): boolean {
  const run = asRun(runInput)
  const status = runStatusUpper(run)
  return status === 'FALLBACK' || (decisionIsFallback(run) && status !== 'FAILED')
}

function runErrorSummary(runInput: unknown): string {
  const run = asRun(runInput)
  const parts = [run.errorSummary ?? run.error_summary, run.errorCode ?? run.error_code].filter(Boolean).map(String)
  return parts.join(' · ')
}

function canRetryRun(runInput: unknown): boolean {
  if (!canManage.value) return false
  const run = asRun(runInput)
  if (typeof run.canRetry === 'boolean') return run.canRetry
  if (typeof run.can_retry === 'boolean') return run.can_retry
  const status = runStatusUpper(runInput)
  return status === 'FAILED' || status === 'CANCELED'
}

function canReplanRun(runInput: unknown): boolean {
  if (!canManage.value) return false
  const run = asRun(runInput)
  if (typeof run.canReplan === 'boolean') return run.canReplan
  if (typeof run.can_replan === 'boolean') return run.can_replan
  return documentIdOf(runInput) !== null && !isRunActive(runInput)
}

function activeStageText(runInput: unknown): string {
  const run = asRun(runInput)
  const items = pipelineStageItems(run)
  if (isRunActive(run)) {
    const cur = items.find((s) => s.state === 'active')
    if (cur) return cur.label
  }
  return stageLabel(run.stage ?? run.currentStage ?? '')
}

const detailActionBusy = computed<'' | 'retry' | 'replan'>(() =>
  detailRunId.value !== null && actionRunId.value === detailRunId.value ? actionBusy.value : '',
)

function gotoKnowledge(): void {
  void router.push('/knowledge')
}
</script>

<template>
  <div class="page page--workspace knowledge-pipeline">
    <header class="page-head">
      <div>
        <div class="page-kicker">KNOWLEDGE PIPELINE</div>
        <h1 class="page-title">知识流水线</h1>
        <p class="page-desc">
          只需选择文档上传：系统按模板自动完成解析/清洗 → LLM 规划分段参数 → 切分 → 索引，并记录决策理由与回退情况。
        </p>
      </div>
      <div class="head-actions">
        <BaseButton @click="gotoKnowledge">前往知识库</BaseButton>
      </div>
    </header>

    <p v-if="!canManage" class="perm-hint" role="note">
      当前账号没有 <code>knowledge:manage</code> 权限：可查看模板与运行决策结果，不能新建/编辑模板、上传文档或重试/重新规划。
    </p>

    <section class="card">
      <div class="card-head">
        <div>
          <h2>流水线模板</h2>
          <p class="hint">上传时按所选模板执行；修改模板只影响后续上传，不会重切历史文档。</p>
        </div>
        <div class="head-actions">
          <BaseButton v-if="canManage" type="primary" @click="openCreateTemplate">＋ 新建模板</BaseButton>
          <BaseButton v-if="canManage" :disabled="!selectedTemplate" @click="openEditTemplate">编辑模板</BaseButton>
          <BaseButton :loading="loading" @click="refreshAll">刷新</BaseButton>
        </div>
      </div>

      <ErrorState v-if="loadError" :text="loadError" @retry="refreshAll" />
      <template v-else>
        <div class="template-bar">
          <label class="template-select">
            <span class="label">当前模板</span>
            <select v-model="selectedTemplateId" class="select" :disabled="loading || !templateSelectOptions.length">
              <option v-if="!templateSelectOptions.length" :value="null">暂无可用模板</option>
              <option v-for="t in templateSelectOptions" :key="String(t.id)" :value="t.id">{{ t.label }}</option>
            </select>
          </label>
          <div v-if="selectedTemplate" class="template-meta">
            <div class="tags">
              <StatusTag :tone="selectedTemplateEnabled ? 'ok' : 'neutral'" :text="selectedTemplateEnabled ? '已启用' : '已停用'" />
              <StatusTag
                v-if="selectedTemplate.isDefault === true || selectedTemplate.is_default === true"
                tone="ok"
                text="默认模板"
              />
              <StatusTag tone="neutral" :text="`修订 r${selectedTemplate.revision ?? 0}`" />
            </div>
            <div class="meta-line"><span class="k">模型路由</span>{{ selectedRouteText }}</div>
            <div class="meta-line"><span class="k">默认参数</span>{{ selectedPolicySummary }}</div>
            <div class="meta-line"><span class="k">清洗策略</span>{{ selectedCleanView.displayText }}</div>
            <p v-if="selectedCleanView.fallbackWarning" class="warn-line" role="status">{{ selectedCleanView.fallbackWarning }}</p>
            <p v-if="selectedTemplate.description" class="template-desc">{{ selectedTemplate.description }}</p>
          </div>
          <p v-else-if="!loading" class="hint">
            还没有流水线模板。{{ canManage ? '点击「新建模板」创建一个启用的模板后即可上传文档。' : '请联系有 knowledge:manage 权限的成员创建。' }}
          </p>
        </div>
        <p v-if="optionsError" class="warn-line" role="status">{{ optionsError }}（模板校验以内置默认边界为准）</p>
      </template>
    </section>

    <section class="card">
      <div class="card-head">
        <div>
          <h2>上传文档</h2>
          <p class="hint">
            只需选择文件（可多选，按顺序逐个上传）；分段方式、分段符、分段长度等全部由流水线自动决策，无需手动设置分段参数。
          </p>
        </div>
      </div>

      <p v-if="selectedTemplate" class="upload-plan">
        将按当前模板执行：分段方式 {{ modeLabel(selectedPolicy.defaults.mode) }}（{{ selectedPolicy.defaults.mode }}） ·
        清洗策略 {{ selectedCleanView.displayText }}
      </p>
      <p v-if="selectedTemplate && selectedCleanView.fallbackWarning" class="warn-line" role="status">
        {{ selectedCleanView.fallbackWarning }}（仍可上传，实际生效策略以运行详情为准）
      </p>

      <div
        class="dropzone"
        :class="{ 'is-over': dragOver, 'is-disabled': uploadBusy || !canManage }"
        @dragover.prevent="dragOver = true"
        @dragleave.prevent="dragOver = false"
        @drop.prevent="onDrop"
      >
        <input
          ref="fileInput"
          class="file-input"
          type="file"
          multiple
          :disabled="uploadBusy || !canManage"
          aria-label="选择要上传的文档"
          @change="onFileInput"
        />
        <p class="drop-title">拖拽文档到此处，或</p>
        <BaseButton :disabled="uploadBusy || !canManage" @click="openFilePicker">选择文件（可多选）</BaseButton>
        <p class="drop-sub">支持一次选择多个文件，按队列顺序逐个上传；每个文件的处理进度独立展示。</p>
      </div>

      <ul v-if="queuedFiles.length" class="queue">
        <li v-for="(f, i) in queuedFiles" :key="fileKey(f)" class="queue-item">
          <span class="file-name" :title="f.name">{{ f.name }}</span>
          <span class="file-size mono">{{ formatSize(f.size) }}</span>
          <button type="button" class="link-btn" :disabled="uploadBusy" :aria-label="`移除 ${f.name}`" @click="removeQueued(i)">移除</button>
        </li>
      </ul>

      <div class="upload-options">
        <div class="ks-field">
          <span class="label">归属知识库（可选，多选）</span>
          <div v-if="selectingSets" class="hint">加载知识库中…</div>
          <div v-else-if="sets.length" class="ks-list">
            <label v-for="s in sets" :key="s.ksId" class="ks-chip" :class="{ on: selectedKsIds.includes(Number(s.ksId)) }">
              <input
                type="checkbox"
                :checked="selectedKsIds.includes(Number(s.ksId))"
                :disabled="uploadBusy || !canManage"
                @change="toggleKs(Number(s.ksId))"
              />
              <span>{{ s.name }}</span>
            </label>
          </div>
          <p v-else class="hint">暂无可用知识库；不选时只入库文档，归属由知识库后续添加。</p>
          <p v-if="selectedKsCount" class="hint">已选择 {{ selectedKsCount }} 个知识库</p>
        </div>
        <div class="owner-field">
          <BaseInput
            v-model="ownerOrg"
            label="归属组织（可选）"
            placeholder="如：运维部；留空按默认归属"
            :disabled="uploadBusy || !canManage"
          />
        </div>
      </div>

      <div class="upload-actions">
        <BaseButton v-if="queuedFiles.length" :disabled="uploadBusy" @click="clearQueued">清空选择</BaseButton>
        <BaseButton
          type="primary"
          :loading="uploadBusy"
          :disabled="uploadBusy || !canManage || !queuedFiles.length || !selectedTemplate || !selectedTemplateEnabled"
          @click="startUpload"
        >
          {{ uploadBusy ? '上传处理中…' : `上传并自动处理${queuedFiles.length ? `（${queuedFiles.length} 个）` : ''}` }}
        </BaseButton>
        <span v-if="selectedTemplate && !selectedTemplateEnabled" class="warn-line">当前模板已停用，请选择启用的模板后再上传。</span>
        <span v-else-if="!selectedTemplate && !loading" class="warn-line">请先选择或创建流水线模板。</span>
      </div>

      <ul v-if="uploadItems.length" class="upload-results" aria-label="上传结果">
        <li v-for="it in uploadItems" :key="it.key" class="upload-result" :class="`is-${it.status}`">
          <div class="ur-main">
            <span class="file-name" :title="it.name">{{ it.name }}</span>
            <StatusTag
              :tone="it.status === 'success' ? 'ok' : it.status === 'failed' ? 'critical' : it.status === 'uploading' ? 'warning' : 'neutral'"
              :text="it.status === 'success' ? '已提交' : it.status === 'failed' ? '失败' : it.status === 'uploading' ? '上传中' : '等待中'"
            />
            <span class="ur-msg" :class="{ err: it.status === 'failed' }">{{ it.message }}</span>
          </div>
          <BaseButton v-if="it.runId" @click="openRunById(it.runId)">查看运行 #{{ it.runId }}</BaseButton>
        </li>
      </ul>
    </section>

    <section class="card">
      <div class="card-head">
        <div>
          <h2>
            运行记录
            <span v-if="runsTotal" class="count mono">{{ runsTotal }}</span>
          </h2>
          <p class="hint">
            展示最近 30 条运行；有任务处理中时每 2 秒自动刷新状态与阶段。
            <span v-if="anyActiveRun" class="polling">● 正在自动刷新（第 {{ pollTick + 1 }} 次）</span>
          </p>
        </div>
        <div class="head-actions">
          <BaseButton :loading="runsLoading" @click="loadRuns()">刷新运行</BaseButton>
        </div>
      </div>

      <ErrorState v-if="runsError" :text="runsError" @retry="loadRuns()" />
      <EmptyState
        v-else-if="!runsLoading && !runs.length"
        text="还没有运行记录"
        hint="选择文档上传后，这里会显示每个文件的处理阶段、LLM 决策结果与失败原因。"
      />
      <BaseTable v-else :columns="runColumns" :rows="runs" row-key="runId" :loading="runsLoading">
        <template #cell-title="{ row }">
          <div class="doc-cell">
            <strong>{{ runDocumentTitle(row) }}</strong>
            <span class="mono doc-sub">运行 #{{ runIdOf(row) }} · 文档 #{{ documentIdOf(row) ?? '—' }}</span>
          </div>
        </template>
        <template #cell-pipeline="{ row }">
          <span class="pipeline-cell">{{ runPipelineName(row) }}</span>
        </template>
        <template #cell-stage="{ row }">
          <div class="stage-cell">
            <div class="stage-pills" aria-hidden="true">
              <span
                v-for="s in pipelineStageItems(row)"
                :key="s.key"
                class="stage-pill"
                :class="`is-${s.state}`"
                :title="`${s.label}：${s.state}`"
              />
            </div>
            <span class="stage-text">{{ activeStageText(row) || '—' }}</span>
          </div>
        </template>
        <template #cell-status="{ row }">
          <div class="status-cell">
            <StatusTag :tone="runStatusTone(row)" :text="runStatusText(row)" />
            <StatusTag v-if="runFallback(row) && runStatusUpper(row) !== 'FALLBACK'" tone="warning" text="已回退" />
            <span v-if="runModeText(row)" class="row-meta">实际分段：{{ runModeText(row) }}</span>
            <span v-if="runModeFallbackText(row)" class="warn-line" role="status">
              分段模式回退：{{ runModeFallbackText(row) }}
            </span>
            <span v-if="runCleanViewOf(row).present" class="row-meta">清洗：{{ runCleanViewOf(row).displayText }}</span>
            <span v-if="runCleanViewOf(row).fallbackWarning" class="warn-line">
              {{ runCleanViewOf(row).fallbackWarning }}
            </span>
            <span v-if="runErrorSummary(row)" class="row-error" :title="runErrorSummary(row)">{{ runErrorSummary(row) }}</span>
          </div>
        </template>
        <template #cell-startedAt="{ row }">
          <div class="time-cell">
            <span class="mono">{{ formatDuration(runStartedAt(row), runFinishedAt(row)) }}</span>
            <span class="time-sub mono">{{ formatTime(runStartedAt(row)) }}</span>
          </div>
        </template>
        <template #cell-actions="{ row }">
          <div class="row-actions">
            <BaseButton @click="openRun(row)">详情</BaseButton>
            <BaseButton
              v-if="canReplanRun(row)"
              :loading="actionBusy === 'replan' && actionRunId === runIdOf(row)"
              :disabled="!!actionBusy"
              @click="onReplan(row)"
            >重新规划</BaseButton>
            <BaseButton
              v-if="canRetryRun(row)"
              type="primary"
              :loading="actionBusy === 'retry' && actionRunId === runIdOf(row)"
              :disabled="!!actionBusy"
              @click="onRetry(row)"
            >重试</BaseButton>
          </div>
        </template>
      </BaseTable>
    </section>

    <PipelineTemplateDrawer
      v-model:open="templateDrawerOpen"
      :pipeline="editingTemplate"
      :options="options"
      @saved="onTemplateSaved"
      @conflict="onTemplateConflict"
    />

    <PipelineRunDetailDrawer
      v-model:open="detailOpen"
      :run="detailRun"
      :can-manage="canManage"
      :action-busy="detailActionBusy"
      :clean-library="options.cleanLibrary"
      @retry="onRetry"
      @replan="onReplan"
      @refresh="onRefreshRun"
    />
  </div>
</template>

<style scoped>
.knowledge-pipeline { display: flex; flex-direction: column; gap: 16px; }
.head-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; justify-content: flex-end; }
.perm-hint {
  margin: 0;
  padding: 9px 12px;
  border-radius: 10px;
  border: 1px solid color-mix(in srgb, var(--warn, #e3bd78) 40%, var(--line));
  background: color-mix(in srgb, var(--warn, #e3bd78) 8%, transparent);
  color: var(--txt-2);
  font-size: 12px;
  line-height: 1.6;
}
.perm-hint code { font-family: var(--font-mono, monospace); font-size: 11px; color: var(--txt); }
.card {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 16px 18px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--panel, rgba(255, 255, 255, 0.02));
}
.card-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; flex-wrap: wrap; }
.card-head h2 { margin: 0 0 4px; font-size: 14px; font-weight: 650; color: var(--txt); letter-spacing: -0.01em; }
.count { margin-left: 6px; font-size: 11px; color: var(--txt-3); font-weight: 500; }
.hint { margin: 0; color: var(--txt-3); font-size: 11.5px; line-height: 1.65; max-width: 760px; }
.polling { color: var(--acc, #6ea8ff); margin-left: 6px; }
.warn-line { color: var(--warn, #e3bd78); font-size: 11.5px; line-height: 1.5; }
.upload-plan { margin: 0; color: var(--txt-2); font-size: 12px; line-height: 1.6; }
.row-meta { color: var(--txt-3); font-size: 11px; line-height: 1.45; }
.label { font-size: 10.5px; letter-spacing: 0.04em; color: var(--txt-3); }
.template-bar { display: flex; flex-direction: column; gap: 12px; }
.template-select { display: flex; flex-direction: column; gap: 5px; max-width: 420px; }
.select {
  width: 100%;
  height: 34px;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: rgba(0, 0, 0, 0.22);
  color: var(--txt);
  font-size: 12.5px;
  padding: 0 11px;
  outline: none;
}
.select:focus { border-color: var(--line-hi); }
.select:disabled { opacity: 0.6; cursor: not-allowed; }
.template-meta {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 11px 12px;
  border-radius: 11px;
  border: 1px solid var(--line);
  background: rgba(0, 0, 0, 0.14);
}
.tags { display: flex; gap: 6px; flex-wrap: wrap; }
.meta-line { font-size: 12px; line-height: 1.55; color: var(--txt-2); }
.meta-line .k { color: var(--txt-3); font-size: 10.5px; margin-right: 8px; letter-spacing: 0.03em; }
.template-desc { margin: 0; color: var(--txt-3); font-size: 11.5px; line-height: 1.6; white-space: pre-wrap; }

.dropzone {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 22px 16px;
  border: 1px dashed var(--line-hi, var(--line));
  border-radius: 12px;
  background: rgba(0, 0, 0, 0.12);
  text-align: center;
  transition: border-color 0.15s ease, background 0.15s ease;
}
.dropzone.is-over { border-color: var(--acc, #6ea8ff); background: color-mix(in srgb, var(--acc, #6ea8ff) 8%, transparent); }
.dropzone.is-disabled { opacity: 0.65; }
.file-input { position: absolute; width: 1px; height: 1px; opacity: 0; pointer-events: none; }
.drop-title { margin: 0; color: var(--txt-2); font-size: 12.5px; }
.drop-sub { margin: 0; color: var(--txt-3); font-size: 11px; line-height: 1.5; }

.queue { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 5px; }
.queue-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 7px 10px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: rgba(0, 0, 0, 0.14);
  font-size: 12px;
}
.file-name { color: var(--txt); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.file-size { color: var(--txt-3); font-size: 11px; flex: none; }
.queue-item .link-btn { margin-left: auto; }
.link-btn {
  border: none;
  background: transparent;
  color: var(--txt-3);
  font-size: 11.5px;
  cursor: pointer;
  padding: 2px 4px;
  border-radius: 6px;
}
.link-btn:hover:not(:disabled) { color: var(--sev, #e06c75); }
.link-btn:disabled { opacity: 0.5; cursor: not-allowed; }

.upload-options { display: grid; grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr); gap: 14px 18px; align-items: start; }
.ks-field { display: flex; flex-direction: column; gap: 6px; }
.ks-list { display: flex; flex-wrap: wrap; gap: 6px; }
.ks-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 9px;
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 11.5px;
  color: var(--txt-2);
  cursor: pointer;
  user-select: none;
}
.ks-chip.on { border-color: var(--line-hi, var(--line)); color: var(--txt); background: rgba(255, 255, 255, 0.05); }
.ks-chip input { accent-color: var(--acc, #6ea8ff); margin: 0; }
.ks-chip input:disabled { cursor: not-allowed; }
.upload-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }

.upload-results { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 6px; }
.upload-result {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding: 8px 11px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: rgba(0, 0, 0, 0.14);
}
.upload-result.is-failed { border-color: color-mix(in srgb, var(--sev, #e06c75) 40%, var(--line)); }
.ur-main { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-width: 0; flex: 1; }
.ur-msg { color: var(--txt-3); font-size: 11.5px; line-height: 1.5; }
.ur-msg.err { color: var(--sev, #e06c75); }

.doc-cell { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.doc-cell strong { font-weight: 580; font-size: 12.5px; color: var(--txt); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.doc-sub { color: var(--txt-3); font-size: 10.5px; }
.pipeline-cell { font-size: 12px; color: var(--txt-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; display: block; }
.stage-cell { display: flex; flex-direction: column; gap: 5px; }
.stage-pills { display: flex; gap: 3px; align-items: center; }
.stage-pill { width: 100%; max-width: 22px; height: 5px; border-radius: 3px; background: var(--line); }
.stage-pill.is-done { background: var(--ok, #69c08b); }
.stage-pill.is-active { background: var(--acc, #6ea8ff); }
.stage-pill.is-failed { background: var(--sev, #e06c75); }
.stage-pill.is-fallback { background: var(--warn, #e3bd78); }
.stage-text { color: var(--txt-2); font-size: 11.5px; }
.status-cell { display: flex; flex-direction: column; gap: 4px; align-items: flex-start; }
.row-error { color: var(--sev, #e06c75); font-size: 10.5px; line-height: 1.4; max-width: 150px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.time-cell { display: flex; flex-direction: column; gap: 2px; }
.time-sub { color: var(--txt-3); font-size: 10.5px; }
.row-actions { display: flex; gap: 6px; justify-content: flex-end; flex-wrap: wrap; }
@media (max-width: 760px) {
  .upload-options { grid-template-columns: 1fr; }
  .template-select { max-width: none; }
}
</style>
