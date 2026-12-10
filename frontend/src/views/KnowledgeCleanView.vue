<script setup lang="ts">
/* 知识加工（M4-39）：可维护的清洗 / 语义分段策略
 * 链路：解析 → 清洗（本页策略）→ 语义分段 → 切分 → 向量索引
 * 后端：core/api/v1/knowledge.py + core/modules/knowledge/pipeline.py */
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { ApiClientError } from '@/api/client'
import { useToastStore } from '@/stores/toast'
import ListPageTemplate from '@/views/templates/ListPageTemplate.vue'
import BaseButton from '@/components/ui/BaseButton.vue'
import BaseInput from '@/components/ui/BaseInput.vue'
import BaseSwitch from '@/components/ui/BaseSwitch.vue'
import BaseModal from '@/components/ui/BaseModal.vue'
import EmptyState from '@/components/ui/EmptyState.vue'
import ErrorState from '@/components/ui/ErrorState.vue'
import {
  createCleanStrategy,
  deleteCleanStrategy,
  fetchCleanStrategies,
  fetchCleanStrategyOptions,
  previewCleanStrategy,
  updateCleanStrategy,
} from '@/api/endpoints'
import type {
  CleanPreviewDto,
  CleanStepDto,
  CleanStepType,
  CleanStepTypeOptionDto,
  CleanStrategyDto,
  CleanStrategyOptionsDto,
} from '@/api/types'

const toast = useToastStore()

/* ---------- 列表 ---------- */
const strategies = ref<CleanStrategyDto[]>([])
const options = ref<CleanStrategyOptionsDto>({
  stepTypes: [],
  separatorPresets: [],
  modelRoutes: [],
  ocrRoutes: [],
  llmFailurePolicies: [],
})
const loading = ref(false)
const error = ref('')
const page = ref(1)
const statusToggling = ref<number | null>(null)

const activeCount = computed(
  () => strategies.value.filter((s) => s.status === 'ACTIVE').length,
)

function message(e: unknown, fallback: string): string {
  if (e instanceof ApiClientError) return e.message || fallback
  return e instanceof Error && e.message ? e.message : fallback
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    strategies.value = await fetchCleanStrategies()
  } catch (e) {
    error.value = message(e, '加载清洗策略失败')
  } finally {
    loading.value = false
  }
}

async function loadOptions(): Promise<void> {
  try {
    options.value = await fetchCleanStrategyOptions()
  } catch {
    /* 选项失败不阻断列表；编辑器会给出提示 */
  }
}

onMounted(() => {
  void load()
  void loadOptions()
})

function fmt(ts?: string | null): string {
  if (!ts) return '—'
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return '—'
  const p = (n: number): string => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

/* ---------- 步骤编辑模型 ---------- */
interface EditableStep extends CleanStepDto {
  key: number
  patternsText?: string
}

let stepSeq = 1

function nextKey(): number {
  stepSeq += 1
  return stepSeq
}

function stepOption(type: string): CleanStepTypeOptionDto | undefined {
  return options.value.stepTypes.find((s) => s.type === type)
}

function stepTypeMeta(type: string): { label: string; description: string; disabled: boolean } {
  const found = stepOption(type)
  return found ?? { label: type, description: '', disabled: false }
}

function llmDefaults(type: CleanStepType): { system: string; prompt: string } {
  const meta = stepOption(type)
  return {
    system: meta?.defaultSystemPrompt ?? '',
    prompt: meta?.defaultPromptTemplate ?? '{{text}}',
  }
}

function defaultStep(type: CleanStepType): EditableStep {
  const base: EditableStep = { key: nextKey(), type }
  if (type === 'EXCLUDE_LINES') base.patternsText = ''
  if (type === 'REGEX_REPLACE') {
    base.pattern = ''
    base.replacement = ''
    base.isRegex = true
  }
  if (type === 'SPLIT_SEPARATOR') {
    base.separator = options.value.separatorPresets[0]?.value ?? '\n\n'
    base.keepSeparator = false
  }
  if (type === 'LLM_CLEAN') {
    base.routeKey = null
    base.instruction = ''
    base.maxChars = 3000
    base.systemPrompt = llmDefaults(type).system
    base.promptTemplate = llmDefaults(type).prompt
  }
  if (type === 'LLM_SPLIT') {
    base.routeKey = null
    base.instruction = ''
    base.targetChars = 1200
    base.systemPrompt = llmDefaults(type).system
    base.promptTemplate = llmDefaults(type).prompt
  }
  if (type === 'OCR') {
    base.routeKey = null
    base.lang = 'ch'
    base.mode = 'AUTO'
    base.backend = 'AUTO'
    base.minChars = 20
  }
  return base
}

/* ---------- 编辑器 ---------- */
const editorOpen = ref(false)
const editingId = ref<number | null>(null)
const editingRevision = ref<number | null>(null)
const saving = ref(false)
const formError = ref('')

const draft = reactive({
  name: '',
  description: '',
  llmFailurePolicy: 'FALLBACK',
  steps: [] as EditableStep[],
})

/* 画布交互：自由定位、连线排序、缩放 */
const NODE_W = 220
const NODE_H = 96
const selectedKey = ref<number | null>(null)
const canvasZoom = ref(1)
const stageRef = ref<HTMLElement | null>(null)
const canvasWrapRef = ref<HTMLElement | null>(null)
const positions = reactive<Record<number, { x: number; y: number }>>({})
const draggingKey = ref<number | null>(null)
const linking = ref<{ fromKey: number; x: number; y: number } | null>(null)
const selectedStep = computed(
  () => draft.steps.find((s) => s.key === selectedKey.value) ?? null,
)
const activeStep = computed<EditableStep>(
  () => selectedStep.value ?? ({ key: -1, type: 'NORMALIZE' } as EditableStep),
)
const selectedIndex = computed(
  () => draft.steps.findIndex((s) => s.key === selectedKey.value),
)

function selectStep(step: EditableStep): void {
  selectedKey.value = step.key
}

function zoomBy(delta: number): void {
  canvasZoom.value = Math.min(1.4, Math.max(0.4, Math.round((canvasZoom.value + delta) * 10) / 10))
}

/** 自动适配：按画布可视宽度缩放，保证横向节点一次看全（0.4–1 倍）。 */
function fitCanvas(): void {
  const wrap = canvasWrapRef.value
  if (!wrap) return
  const available = wrap.clientWidth - 24
  const stageWidth = stageSize.value.width
  if (available <= 0 || stageWidth <= 0) return
  const fit = available / stageWidth
  canvasZoom.value = Math.min(1, Math.max(0.4, Math.round(fit * 100) / 100))
}

function pos(step: EditableStep): { x: number; y: number } {
  return positions[step.key] ?? { x: 32, y: 56 }
}

/** 横向排布：从当前顺序生成一行节点，供新建/整理使用。 */
function layoutNodes(): void {
  draft.steps.forEach((step, index) => {
    positions[step.key] = { x: 32 + index * 264, y: 56 }
  })
  nextTick(fitCanvas)
}

/** 连线重排后避免节点重叠：按顺序把后面的节点推到前一个右侧。 */
function resolveOverlaps(): void {
  let prevRight = 0
  for (const step of draft.steps) {
    const p = pos(step)
    if (p.x < prevRight + 60) p.x = prevRight + 60
    prevRight = p.x + NODE_W
  }
}

const stageSize = computed(() => {
  const list = Object.values(positions)
  const maxX = list.reduce((m, p) => Math.max(m, p.x), 0)
  const maxY = list.reduce((m, p) => Math.max(m, p.y), 0)
  return {
    width: Math.max(560, maxX + NODE_W + 24),
    height: Math.max(420, maxY + NODE_H + 60),
  }
})

function connectionPath(from: EditableStep, to: EditableStep): string {
  const a = pos(from)
  const b = pos(to)
  const x1 = a.x + NODE_W
  const y1 = a.y + 46
  const x2 = b.x
  const y2 = b.y + 46
  const curve = Math.max(50, Math.abs(x2 - x1) * 0.45)
  return `M ${x1} ${y1} C ${x1 + curve} ${y1}, ${x2 - curve} ${y2}, ${x2} ${y2}`
}

const connections = computed(() =>
  draft.steps.slice(0, -1).map((step, index) => ({
    key: `${step.key}-${draft.steps[index + 1].key}`,
    path: connectionPath(step, draft.steps[index + 1]),
  })),
)

const linkPreviewPath = computed(() => {
  const link = linking.value
  if (!link) return ''
  const source = draft.steps.find((s) => s.key === link.fromKey)
  if (!source) return ''
  const a = pos(source)
  const x1 = a.x + NODE_W
  const y1 = a.y + 46
  const curve = Math.max(50, Math.abs(link.x - x1) * 0.45)
  return `M ${x1} ${y1} C ${x1 + curve} ${y1}, ${link.x - curve} ${link.y}, ${link.x} ${link.y}`
})

function stagePoint(event: PointerEvent): { x: number; y: number } {
  const rect = stageRef.value?.getBoundingClientRect()
  if (!rect) return { x: 0, y: 0 }
  return {
    x: (event.clientX - rect.left) / canvasZoom.value,
    y: (event.clientY - rect.top) / canvasZoom.value,
  }
}

/** 拖动节点本身只改变位置；拖动右侧圆点到另一个节点才改变执行顺序。 */
let nodeDrag: { key: number; offsetX: number; offsetY: number } | null = null

function onNodePointerDown(event: PointerEvent, step: EditableStep): void {
  const target = event.target as HTMLElement
  if (target.closest('button, input, textarea, select, .port-out')) return
  event.preventDefault()
  selectStep(step)
  const p = pos(step)
  const point = stagePoint(event)
  nodeDrag = { key: step.key, offsetX: point.x - p.x, offsetY: point.y - p.y }
  draggingKey.value = step.key
  ;(event.currentTarget as HTMLElement).setPointerCapture?.(event.pointerId)
}

function onNodePointerMove(event: PointerEvent): void {
  if (!nodeDrag) return
  const point = stagePoint(event)
  const p = positions[nodeDrag.key]
  if (!p) return
  p.x = Math.max(8, Math.round(point.x - nodeDrag.offsetX))
  p.y = Math.max(8, Math.round(point.y - nodeDrag.offsetY))
}

function onNodePointerUp(): void {
  nodeDrag = null
  draggingKey.value = null
}

function startLink(event: PointerEvent, step: EditableStep): void {
  event.preventDefault()
  const point = stagePoint(event)
  linking.value = { fromKey: step.key, x: point.x, y: point.y }
  const move = (ev: PointerEvent): void => {
    const p = stagePoint(ev)
    linking.value = { fromKey: step.key, x: p.x, y: p.y }
  }
  const up = (ev: PointerEvent): void => {
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', up)
    linking.value = null
    const el = document.elementFromPoint(ev.clientX, ev.clientY)?.closest('[data-node-key]') as HTMLElement | null
    const targetKey = Number(el?.dataset.nodeKey ?? 0)
    if (targetKey && targetKey !== step.key) reorderAfter(step.key, targetKey)
  }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
}

function reorderAfter(fromKey: number, targetKey: number): void {
  const rows = draft.steps
  const target = rows.find((s) => s.key === targetKey)
  if (!target) return
  const targetIndex = rows.indexOf(target)
  rows.splice(targetIndex, 1)
  const fromIndex = rows.findIndex((s) => s.key === fromKey)
  if (fromIndex < 0) {
    rows.push(target)
    return
  }
  rows.splice(fromIndex + 1, 0, target)
  layoutNodes()
}


const editorTitle = computed(() => (editingId.value ? '编辑清洗策略' : '新建清洗策略'))

/* 弹窗打开后再量画布宽度：首次渲染时元素还不在 DOM 里，量不到。 */
watch(editorOpen, async (open) => {
  if (!open) return
  await nextTick()
  fitCanvas()
})

function resetDraft(): void {
  draft.name = ''
  draft.description = ''
  draft.llmFailurePolicy = 'FALLBACK'
  draft.steps = []
  selectedKey.value = null
  for (const key of Object.keys(positions)) delete positions[Number(key)]
  draggingKey.value = null
  linking.value = null
  canvasZoom.value = 1
  formError.value = ''
  preview.value = null
  previewError.value = ''
}

function openCreate(): void {
  editingId.value = null
  editingRevision.value = null
  resetDraft()
  draft.steps = [defaultStep('NORMALIZE'), defaultStep('HTML_MD')]
  layoutNodes()
  selectedKey.value = draft.steps[0]?.key ?? null
  editorOpen.value = true
}

function openEdit(row: CleanStrategyDto): void {
  editingId.value = row.cleanStrategyId
  editingRevision.value = row.revision
  resetDraft()
  draft.name = row.name
  draft.description = row.description ?? ''
  draft.llmFailurePolicy = row.llmFailurePolicy || 'FALLBACK'
  draft.steps = row.steps.map((s) => {
    const item: EditableStep = {
      ...s,
      key: nextKey(),
      patternsText: (s.patterns ?? []).join('\n'),
    }
    if (s.type === 'LLM_CLEAN' || s.type === 'LLM_SPLIT') {
      const defaults = llmDefaults(s.type)
      item.systemPrompt = s.systemPrompt || defaults.system
      item.promptTemplate = s.promptTemplate || defaults.prompt
    }
    if (s.type === 'SPLIT_SEPARATOR') {
      item.keepSeparator = s.keepSeparator === true
    }
    return item
  })
  selectedKey.value = draft.steps[0]?.key ?? null
  layoutNodes()
  editorOpen.value = true
}

function addStep(type: string): void {
  if (stepTypeMeta(type).disabled) {
    toast.error(`${stepTypeMeta(type).label}尚未接入，当前不可选`)
    return
  }
  const step = defaultStep(type as CleanStepType)
  draft.steps.push(step)
  const last = draft.steps[draft.steps.length - 2]
  positions[step.key] = last
    ? { x: pos(last).x + 264, y: pos(last).y }
    : { x: 32, y: 56 }
  selectedKey.value = step.key
  nextTick(fitCanvas)
}

function removeStep(index: number): void {
  const [removed] = draft.steps.splice(index, 1)
  if (removed) delete positions[removed.key]
  if (removed && selectedKey.value === removed.key) {
    selectedKey.value = draft.steps[Math.min(index, draft.steps.length - 1)]?.key ?? null
  }
  resolveOverlaps()
  nextTick(fitCanvas)
}

function moveStep(index: number, delta: number): void {
  const target = index + delta
  if (target < 0 || target >= draft.steps.length) return
  const rows = draft.steps
  const [item] = rows.splice(index, 1)
  rows.splice(target, 0, item)
  layoutNodes()
}

function resetPrompt(step: EditableStep): void {
  const defaults = llmDefaults(step.type)
  step.systemPrompt = defaults.system
  step.promptTemplate = defaults.prompt
}

function separatorLabel(value?: string): string {
  if (!value) return '未设置'
  return JSON.stringify(value)
}

function routeLabel(step: EditableStep, routes = options.value.modelRoutes): string {
  const found = routes.find(
    (r) => String(r.routeKey ?? '') === String(step.routeKey ?? ''),
  )
  if (!found) return '平台默认'
  return found.modelName ? `${found.label} · ${found.modelName}` : found.label
}

function ocrModeLabel(value?: string): string {
  return value === 'FORCE' ? '强制识别' : '自动识别'
}

function ocrLangLabel(value?: string): string {
  const langs = stepOption('OCR')?.ocrLangs ?? []
  return langs.find((l) => l.value === value)?.label ?? value ?? '中文'
}

function stepSummary(step: EditableStep): string {
  switch (step.type) {
    case 'EXCLUDE_LINES':
      return `${(step.patternsText ?? '').split('\n').filter((v) => v.trim()).length} 条排除规则`
    case 'REGEX_REPLACE':
      return `${step.isRegex === false ? '文本' : '正则'}：${step.pattern || '未设置'}`
    case 'SPLIT_SEPARATOR':
      return `分隔符 ${separatorLabel(step.separator)}${step.keepSeparator ? ' · 保留分隔符' : ''}`
    case 'LLM_CLEAN':
      return `${routeLabel(step)} · 每次 ${step.maxChars ?? 3000} 字`
    case 'LLM_SPLIT':
      return `${routeLabel(step)} · 目标 ${step.targetChars ?? 1200} 字`
    case 'OCR':
      return `${ocrModeLabel(step.mode)} · ${ocrLangLabel(step.lang)} · ${routeLabel(step, options.value.ocrRoutes)}`
    default:
      return '无需参数'
  }
}

function toSaveSteps(): CleanStepDto[] {
  return draft.steps.map((s) => {
    const out: CleanStepDto = { type: s.type }
    if (s.type === 'EXCLUDE_LINES') {
      out.patterns = (s.patternsText ?? '')
        .split('\n')
        .map((v) => v.trim())
        .filter(Boolean)
    }
    if (s.type === 'REGEX_REPLACE') {
      out.pattern = s.pattern ?? ''
      out.replacement = s.replacement ?? ''
      out.isRegex = s.isRegex !== false
    }
    if (s.type === 'SPLIT_SEPARATOR') {
      out.separator = s.separator ?? ''
      out.keepSeparator = s.keepSeparator === true
    }
    if (s.type === 'LLM_CLEAN' || s.type === 'LLM_SPLIT') {
      out.routeKey = s.routeKey ?? null
      out.instruction = s.instruction ?? ''
      out.systemPrompt = s.systemPrompt ?? ''
      out.promptTemplate = s.promptTemplate ?? ''
      if (s.type === 'LLM_CLEAN') out.maxChars = Number(s.maxChars) || 3000
      else out.targetChars = Number(s.targetChars) || 1200
    }
    if (s.type === 'OCR') {
      out.routeKey = s.routeKey ?? null
      out.lang = s.lang ?? 'ch'
      out.mode = s.mode ?? 'AUTO'
      out.backend = s.backend ?? 'AUTO'
      out.minChars = Number(s.minChars ?? 20)
    }
    return out
  })
}

function validateDraft(): string {
  if (!draft.name.trim()) return '请填写策略名称'
  if (!draft.steps.length) return '至少添加一个清洗步骤'
  for (const [index, step] of draft.steps.entries()) {
    const label = `第 ${index + 1} 步（${stepTypeMeta(step.type).label}）`
    if (step.type === 'EXCLUDE_LINES' && !(step.patternsText ?? '').trim()) {
      return `${label}还没有填写排除规则`
    }
    if (step.type === 'REGEX_REPLACE' && !(step.pattern ?? '').trim()) {
      return `${label}还没有填写匹配内容`
    }
    if (step.type === 'SPLIT_SEPARATOR' && !(step.separator ?? '')) {
      return `${label}还没有填写分隔符`
    }
    if (step.type === 'LLM_CLEAN' || step.type === 'LLM_SPLIT') {
      const prompt = step.promptTemplate ?? ''
      if (!prompt.includes('{{text}}')) {
        return `${label}的用户提示词必须包含 {{text}} 变量`
      }
      if (step.type === 'LLM_SPLIT' && !prompt.includes('{{marker}}')) {
        return `${label}的用户提示词必须包含 {{marker}} 分段标记`
      }
    }
    if (step.type === 'LLM_CLEAN') {
      const value = Number(step.maxChars)
      if (!Number.isFinite(value) || value < 500 || value > 6000) {
        return `${label}的单次字符数需在 500 ~ 6000 之间`
      }
    }
    if (step.type === 'LLM_SPLIT') {
      const value = Number(step.targetChars)
      if (!Number.isFinite(value) || value < 200 || value > 4000) {
        return `${label}的目标段长需在 200 ~ 4000 之间`
      }
    }
  }
  return ''
}

async function save(): Promise<void> {
  formError.value = validateDraft()
  if (formError.value) return
  saving.value = true
  try {
    const steps = toSaveSteps()
    if (editingId.value) {
      await updateCleanStrategy(editingId.value, {
        name: draft.name.trim(),
        description: draft.description.trim() || null,
        steps,
        llmFailurePolicy: draft.llmFailurePolicy,
        expectedRevision: editingRevision.value ?? undefined,
      })
      toast.success(`策略「${draft.name.trim()}」已更新`)
    } else {
      await createCleanStrategy({
        name: draft.name.trim(),
        description: draft.description.trim() || null,
        steps,
        llmFailurePolicy: draft.llmFailurePolicy,
      })
      toast.success(`策略「${draft.name.trim()}」已创建`)
    }
    editorOpen.value = false
    await load()
  } catch (e) {
    formError.value = message(e, '保存失败')
  } finally {
    saving.value = false
  }
}

/* ---------- 试运行 ---------- */
const SAMPLE_TEXT = `智能运维助手 技术方案

第 1 页

## 2.1 五层逻辑架构与依赖约束
智能体层负责对话编排、工具选择与答案组织；模型层统一封装对话、向量化与重排能力；
知识层负责文档解析、清洗、切分与检索。各层通过统一协议解耦，便于离线内网部署。

[广告] 本文档仅用于内部培训，请勿外传。
Page 2

## 2.2 数据层
数据层包含关系库、向量库与对象存储。关系库保存配置与状态，向量库保存分段向量，
对象存储保存原始文档与附件。`

const sampleText = ref(SAMPLE_TEXT)
const preview = ref<CleanPreviewDto | null>(null)
const previewError = ref('')
const previewBusy = ref(false)
const previewTab = ref<'diff' | 'sections' | 'trace'>('diff')

function loadSample(): void {
  sampleText.value = SAMPLE_TEXT
}

async function runPreview(): Promise<void> {
  previewError.value = ''
  if (!sampleText.value.trim()) {
    previewError.value = '请先粘贴一段样本文本'
    return
  }
  if (!draft.steps.length) {
    previewError.value = '至少添加一个清洗步骤后再试运行'
    return
  }
  previewBusy.value = true
  try {
    const out = await previewCleanStrategy({
      text: sampleText.value,
      steps: toSaveSteps(),
      llmFailurePolicy: draft.llmFailurePolicy,
    })
    preview.value = out
    previewTab.value = 'diff'
  } catch (e) {
    previewError.value = message(e, '试运行失败')
  } finally {
    previewBusy.value = false
  }
}

/* ---------- 删除 ---------- */
const deleteOpen = ref(false)
const deleteTarget = ref<CleanStrategyDto | null>(null)
const deleting = ref(false)

/** 列表行内启停：开关接管后不再需要进编辑器改状态。 */
async function toggleStatus(row: CleanStrategyDto, next: boolean): Promise<void> {
  const key = row.cleanStrategyId
  statusToggling.value = key
  try {
    const updated = await updateCleanStrategy(key, {
      status: next ? 'ACTIVE' : 'DISABLED',
      expectedRevision: row.revision,
    })
    const index = strategies.value.findIndex((item) => item.cleanStrategyId === key)
    if (index >= 0) strategies.value[index] = updated
    toast.success(`策略「${row.name}」已${next ? '启用' : '停用'}`)
  } catch (e) {
    toast.error(message(e, '更新策略状态失败'))
  } finally {
    if (statusToggling.value === key) statusToggling.value = null
  }
}

function askDelete(row: CleanStrategyDto): void {
  deleteTarget.value = row
  deleteOpen.value = true
}

async function confirmDelete(): Promise<void> {
  if (!deleteTarget.value) return
  deleting.value = true
  try {
    await deleteCleanStrategy(deleteTarget.value.cleanStrategyId)
    toast.success(`策略「${deleteTarget.value.name}」已删除（已上传文档使用步骤快照，不受影响）`)
    deleteOpen.value = false
    deleteTarget.value = null
    await load()
  } catch (e) {
    toast.error(message(e, '删除失败'))
  } finally {
    deleting.value = false
  }
}

/* ---------- 试运行弹窗（列表行内快速预览已保存策略） ---------- */
const quickOpen = ref(false)
const quickTarget = ref<CleanStrategyDto | null>(null)
const quickText = ref(SAMPLE_TEXT)
const quickResult = ref<CleanPreviewDto | null>(null)
const quickError = ref('')
const quickBusy = ref(false)

function openQuick(row: CleanStrategyDto): void {
  quickTarget.value = row
  quickText.value = SAMPLE_TEXT
  quickResult.value = null
  quickError.value = ''
  quickOpen.value = true
}

async function runQuick(): Promise<void> {
  if (!quickTarget.value) return
  quickError.value = ''
  quickBusy.value = true
  try {
    quickResult.value = await previewCleanStrategy({
      text: quickText.value,
      strategyId: quickTarget.value.cleanStrategyId,
    })
  } catch (e) {
    quickError.value = message(e, '试运行失败')
  } finally {
    quickBusy.value = false
  }
}
</script>

<template>
  <ListPageTemplate
    v-model:page="page"
    title="知识加工"
    :total="strategies.length"
    :page-size="Math.max(1, strategies.length)"
    :loading="loading"
  >
    <template #actions>
      <BaseButton type="primary" @click="openCreate">新建清洗策略</BaseButton>
      <BaseButton @click="load">刷新</BaseButton>
    </template>

    <template #filters>
      
    </template>

    

    <ErrorState v-if="error" :text="error" @retry="load" />
    <EmptyState
      v-else-if="!loading && !strategies.length"
      text="还没有自定义清洗策略"
      hint="先建一个策略：基础归一化 + 排除目录行 + 大模型清洗，上传时即可复用"
    >
      <BaseButton type="primary" @click="openCreate">新建清洗策略</BaseButton>
    </EmptyState>

    <div v-else class="strategy-grid">
      <article v-for="row in strategies" :key="row.cleanStrategyId" class="strategy-card">
        <header class="strategy-card__head">
          <div class="strategy-card__title">
            <h3>{{ row.name }}</h3>
            <span class="toggle-cell" :class="{ 'is-off': row.status !== 'ACTIVE' }">
              <BaseSwitch
                size="sm"
                :model-value="row.status === 'ACTIVE'"
                :loading="statusToggling === row.cleanStrategyId"
                :label="`策略 ${row.name} 启用状态`"
                @change="(v: boolean) => toggleStatus(row, v)"
              />
              <span>{{ row.status === 'ACTIVE' ? '启用' : '停用' }}</span>
            </span>
          </div>
          <span class="caption">v{{ row.revision }} · {{ fmt(row.updatedAt) }}</span>
        </header>

        <p v-if="row.description" class="strategy-card__desc">{{ row.description }}</p>
        <p v-else class="strategy-card__desc strategy-card__desc--muted">未填写说明</p>

        <div class="step-chips">
          <span v-for="(step, index) in row.steps" :key="index" class="step-chip">
            <i>{{ index + 1 }}</i>{{ stepTypeMeta(step.type).label }}
          </span>
        </div>

        <footer class="strategy-card__foot">
          <div class="actions">
            <BaseButton @click="openQuick(row)">试运行</BaseButton>
            <BaseButton @click="openEdit(row)">编辑</BaseButton>
            <BaseButton type="danger" @click="askDelete(row)">删除</BaseButton>
          </div>
        </footer>
      </article>
    </div>

    <!-- ================= 编辑器 ================= -->
    <BaseModal
      v-model:open="editorOpen"
      :title="editorTitle"
      description="横向画布：拖动节点调整位置，拖动节点右侧圆点到另一个节点可调整执行顺序；大模型步骤选择模型路由，不需要填写任何 ID。"
      :width="1560"
    >
      <div class="editor">
        <div class="form-grid">
          <BaseInput v-model="draft.name" label="策略名称" placeholder="例如：技术方案清洗（去页眉 + 语义分段）" />
          <label class="field">
            <span class="field__label">大模型失败时</span>
            <select v-model="draft.llmFailurePolicy" class="select">
              <option v-for="p in options.llmFailurePolicies" :key="p.value" :value="p.value">
                {{ p.label }}
              </option>
            </select>
            <span class="field__hint">
              {{ options.llmFailurePolicies.find((p) => p.value === draft.llmFailurePolicy)?.desc ?? '' }}
            </span>
          </label>
        </div>
        <label class="field">
          <span class="field__label">策略说明（可选）</span>
          <input v-model="draft.description" class="input" maxlength="512" placeholder="写清楚这个策略适合哪类文档" />
        </label>

        <section class="editor__section">
          <header class="editor__section-head">
            <div>
              <strong>流程画布</strong>
              <span class="caption">共 {{ draft.steps.length }} 个节点 · 横向排布；拖动节点换位置，拖动右侧圆点到另一个节点可调整执行顺序</span>
            </div>
            <div class="canvas-tools">
              <button type="button" class="icon-btn" title="横向整理并适配画布" @click="layoutNodes">整理</button>
              <button type="button" class="icon-btn" title="缩放至看全所有节点" @click="fitCanvas">适应</button>
              <button type="button" class="icon-btn" title="缩小" @click="zoomBy(-0.1)">−</button>
              <span class="caption">{{ Math.round(canvasZoom * 100) }}%</span>
              <button type="button" class="icon-btn" title="放大" @click="zoomBy(0.1)">＋</button>
            </div>
          </header>

          <div class="workbench">
            <aside class="palette">
              <span class="palette__title">步骤库</span>
              <button
                v-for="t in options.stepTypes"
                :key="t.type"
                type="button"
                class="palette-item"
                :class="{ 'is-disabled': t.disabled }"
                :title="t.description"
                :disabled="t.disabled"
                @click="addStep(t.type)"
              >
                <b>＋ {{ t.label }}</b>
                <small>{{ t.description }}</small>
              </button>
            </aside>

            <div ref="canvasWrapRef" class="canvas-scroll">
              <div
                ref="stageRef"
                class="canvas-stage"
                :style="{ width: `${stageSize.width}px`, height: `${stageSize.height}px`, zoom: canvasZoom }"
              >
                <svg class="wires" :width="stageSize.width" :height="stageSize.height" aria-hidden="true">
                  <path v-for="c in connections" :key="c.key" :d="c.path" class="wire" />
                  <path v-if="linking" :d="linkPreviewPath" class="wire is-temp" />
                </svg>
                <div v-if="!draft.steps.length" class="canvas-empty">
                  画布还是空的。从左侧步骤库点击节点，按「归一化 → 规则清洗 → 大模型 → 分段」的顺序搭建。
                </div>
                <div
                  v-for="(step, index) in draft.steps"
                  :key="step.key"
                  class="canvas-node"
                  :class="{
                    'is-selected': selectedKey === step.key,
                    'is-dragging': draggingKey === step.key,
                  }"
                  :style="{ left: `${pos(step).x}px`, top: `${pos(step).y}px` }"
                  :data-node-key="step.key"
                  @click="selectStep(step)"
                  @pointerdown="onNodePointerDown($event, step)"
                  @pointermove="onNodePointerMove($event)"
                  @pointerup="onNodePointerUp"
                  @pointercancel="onNodePointerUp"
                >
                  <span class="node-port node-port--in" aria-hidden="true"></span>
                  <span
                    class="node-port node-port--out"
                    title="拖到另一个节点，把它排到这个节点之后"
                    @pointerdown.stop="startLink($event, step)"
                  ></span>
                  <div class="canvas-node__head">
                    <span class="drag-handle" title="拖动节点">⠿</span>
                    <span class="node-index">{{ index + 1 }}</span>
                    <div class="node-title">
                      <b>{{ stepTypeMeta(step.type).label }}</b>
                      <small>{{ stepSummary(step) }}</small>
                    </div>
                    <button type="button" class="node-del" title="删除节点" @click.stop="removeStep(index)">×</button>
                  </div>
                  <p class="node-desc">{{ stepTypeMeta(step.type).description }}</p>
                </div>
              </div>
            </div>

            <aside class="inspector">
              <template v-if="selectedStep">
                <header class="inspector__head">
                  <span class="node-index">{{ selectedIndex + 1 }}</span>
                  <div class="inspector__title">
                    <b>{{ stepTypeMeta(activeStep.type).label }}</b>
                    <small>{{ stepTypeMeta(activeStep.type).description }}</small>
                  </div>
                  <div class="inspector__move">
                    <button type="button" :disabled="selectedIndex <= 0" title="提前一步" @click="moveStep(selectedIndex, -1)">←</button>
                    <button type="button" :disabled="selectedIndex >= draft.steps.length - 1" title="延后一步" @click="moveStep(selectedIndex, 1)">→</button>
                  </div>
                </header>

                <div v-if="activeStep.type === 'EXCLUDE_LINES'" class="inspector__body">
                  <label class="field">
                    <span class="field__label">整行排除规则（每行一条正则）</span>
                    <textarea
                      v-model="activeStep.patternsText"
                      class="textarea"
                      rows="6"
                      placeholder="^目\s*录$&#10;^第\s*\d+\s*页$&#10;内部资料.*请勿外传"
                    />
                    <span class="field__hint">整行匹配成功即删除该行；例如目录占位、页脚声明、水印行。</span>
                  </label>
                </div>

                <div v-else-if="activeStep.type === 'REGEX_REPLACE'" class="inspector__body">
                  <label class="field">
                    <span class="field__label">匹配内容</span>
                    <input v-model="activeStep.pattern" class="input mono" placeholder="例如：\s{2,}" />
                  </label>
                  <label class="field">
                    <span class="field__label">替换为</span>
                    <input v-model="activeStep.replacement" class="input mono" placeholder="留空表示删除" />
                  </label>
                  <label class="checkbox">
                    <input v-model="activeStep.isRegex" type="checkbox" />
                    <span>按正则匹配（取消则按纯文本替换）</span>
                  </label>
                </div>

                <div v-else-if="activeStep.type === 'SPLIT_SEPARATOR'" class="inspector__body">
                  <label class="field">
                    <span class="field__label">分隔符</span>
                    <input v-model="activeStep.separator" class="input mono" placeholder="例如：\n\n 或 ---" />
                    <span class="field__hint">支持 \n、\t 转义；最长 32 字符。未命中的章节保持原样。</span>
                  </label>
                  <div class="preset-row">
                    <button
                      v-for="p in stepOption('SPLIT_SEPARATOR')?.separatorPresets ?? options.separatorPresets"
                      :key="p.label"
                      type="button"
                      class="preset-chip"
                      :class="{ active: activeStep.separator === p.value }"
                      @click="activeStep.separator = p.value"
                    >
                      {{ p.label }}
                    </button>
                  </div>
                  <label class="checkbox">
                    <input v-model="activeStep.keepSeparator" type="checkbox" />
                    <span>分段后保留分隔符（例如保留句号）</span>
                  </label>
                </div>

                <div v-else-if="activeStep.type === 'LLM_CLEAN' || activeStep.type === 'LLM_SPLIT'" class="inspector__body">
                  <label class="field">
                    <span class="field__label">模型路由</span>
                    <select v-model="activeStep.routeKey" class="select">
                      <option v-for="r in options.modelRoutes" :key="String(r.routeKey)" :value="r.routeKey">
                        {{ r.label }}<template v-if="r.modelName"> · {{ r.modelName }}</template>
                      </option>
                    </select>
                    <span class="field__hint">只列已启用的对话模型路由；「平台默认」即模型配置里的默认对话路由。</span>
                  </label>
                  <label v-if="activeStep.type === 'LLM_CLEAN'" class="field">
                    <span class="field__label">单次送入字符数</span>
                    <input v-model.number="activeStep.maxChars" class="input" type="number" min="500" max="6000" step="100" />
                    <span class="field__hint">超长章节会按段落切开分多次调用，500 ~ 6000。</span>
                  </label>
                  <label v-else class="field">
                    <span class="field__label">目标段长（字）</span>
                    <input v-model.number="activeStep.targetChars" class="input" type="number" min="200" max="4000" step="100" />
                    <span class="field__hint">章节超过该长度才调用模型分段；模型异常时自动回退机械切分。</span>
                  </label>

                  <label class="field">
                    <span class="field__label">系统提示词</span>
                    <textarea v-model="activeStep.systemPrompt" class="textarea mono" rows="5" />
                    <span class="field__hint">
                      完整替换内置系统提示词。可用变量：
                      <code v-for="v in stepOption(activeStep.type)?.promptVariables ?? []" :key="v" v-text="'{{' + v + '}}'"></code>
                    </span>
                  </label>
                  <label class="field">
                    <span class="field__label">用户提示词模板</span>
                    <textarea v-model="activeStep.promptTemplate" class="textarea mono" rows="6" />
                    <span class="field__hint">
                      必须包含 <code v-text="'{{text}}'"></code><template v-if="activeStep.type === 'LLM_SPLIT'">，并包含 <code v-text="'{{marker}}'"></code> 分段标记</template>。
                    </span>
                  </label>
                  <button type="button" class="link-btn" @click="resetPrompt(activeStep)">恢复默认提示词</button>

                  <label class="field">
                    <span class="field__label">补充要求（可选，追加到系统提示词）</span>
                    <input v-model="activeStep.instruction" class="input" placeholder="例如：保留表格行，删除所有英文页脚" />
                  </label>
                </div>

                <div v-else-if="activeStep.type === 'OCR'" class="inspector__body">
                  <label class="field">
                    <span class="field__label">OCR 模型路由</span>
                    <select v-model="activeStep.routeKey" class="select">
                      <option v-for="r in options.ocrRoutes" :key="String(r.routeKey)" :value="r.routeKey">
                        {{ r.label }}<template v-if="r.modelName"> · {{ r.modelName }}</template>
                      </option>
                    </select>
                    <span class="field__hint">
                      只列已启用的 OCR 路由。首次使用请到「模型配置」新增 OCR 模型
                      （MinerU / PaddleOCR / 自建 /ocr 服务），并设为平台默认。
                    </span>
                  </label>
                  <label class="field">
                    <span class="field__label">识别模式</span>
                    <select v-model="activeStep.mode" class="select">
                      <option v-for="m in stepOption('OCR')?.ocrModes ?? []" :key="m.value" :value="m.value">
                        {{ m.label }}
                      </option>
                    </select>
                    <span class="field__hint">
                      {{ (stepOption('OCR')?.ocrModes ?? []).find((m) => m.value === activeStep.mode)?.desc }}
                    </span>
                  </label>
                  <label v-if="activeStep.mode !== 'FORCE'" class="field">
                    <span class="field__label">扫描页判定阈值（字/页）</span>
                    <input v-model.number="activeStep.minChars" class="input" type="number" min="0" max="5000" step="10" />
                    <span class="field__hint">PDF 每页可提取文字少于该值即视为扫描页，自动转 OCR；0 表示只要有文字就不识别。</span>
                  </label>
                  <label class="field">
                    <span class="field__label">识别语言</span>
                    <select v-model="activeStep.lang" class="select">
                      <option v-for="l in stepOption('OCR')?.ocrLangs ?? []" :key="l.value" :value="l.value">
                        {{ l.label }}
                      </option>
                    </select>
                  </label>
                  <label class="field">
                    <span class="field__label">服务协议</span>
                    <select v-model="activeStep.backend" class="select">
                      <option v-for="b in stepOption('OCR')?.ocrBackends ?? []" :key="b.value" :value="b.value">
                        {{ b.label }}
                      </option>
                    </select>
                    <span class="field__hint">「自动识别」按模型名/地址判断；不确定时保持自动。</span>
                  </label>
                  <p class="caption">
                    OCR 在解析阶段最先执行（不受画布位置影响）：扫描版 PDF 自动识别，图片文档必须识别；识别结果再进入后续清洗与切分步骤。
                  </p>
                </div>

                <div v-else class="inspector__body">
                  <p class="caption">该节点无需参数，按顺序执行。</p>
                </div>
              </template>
              <div v-else class="inspector-empty">点击画布节点后，在这里配置参数和提示词。</div>
            </aside>
          </div>
        </section>

        <section class="editor__section">
          <header class="editor__section-head">
            <div>
              <strong>试运行</strong>
              <span class="caption">只做清洗与分段预览，不入库、不调用向量化</span>
            </div>
            <div class="actions">
              <BaseButton @click="loadSample">载入示例</BaseButton>
              <BaseButton type="primary" :loading="previewBusy" @click="runPreview">运行当前步骤</BaseButton>
            </div>
          </header>

          <textarea v-model="sampleText" class="textarea sample" rows="6" placeholder="粘贴一段真实文档内容，看看每一步删掉了什么" />
          <p v-if="previewError" class="form-error">{{ previewError }}</p>

          <div v-if="preview" class="preview">
            <div class="preview__stats">
              <div><span>字符</span><b>{{ preview.charsBefore }} → {{ preview.charsAfter }}</b></div>
              <div><span>语义段</span><b>{{ preview.sectionCount }}</b></div>
              <div><span>步骤</span><b>{{ preview.trace.length }}</b></div>
              <div><span>警告</span><b :class="{ 'is-warn': preview.warnings.length }">{{ preview.warnings.length }}</b></div>
            </div>

            <div v-if="preview.warnings.length" class="warnings">
              <p v-for="(w, i) in preview.warnings" :key="i">{{ w }}</p>
            </div>

            <div class="tabs">
              <button type="button" :class="{ active: previewTab === 'diff' }" @click="previewTab = 'diff'">前后对照</button>
              <button type="button" :class="{ active: previewTab === 'sections' }" @click="previewTab = 'sections'">分段结果</button>
              <button type="button" :class="{ active: previewTab === 'trace' }" @click="previewTab = 'trace'">步骤耗时</button>
            </div>

            <div v-if="previewTab === 'diff'" class="diff">
              <div class="diff__pane">
                <span class="caption">清洗前</span>
                <pre>{{ preview.before }}</pre>
              </div>
              <div class="diff__pane">
                <span class="caption">清洗后</span>
                <pre>{{ preview.after }}</pre>
              </div>
            </div>

            <div v-else-if="previewTab === 'sections'" class="section-list">
              <div v-for="(sec, i) in preview.sections" :key="i" class="section-item">
                <div class="section-item__head">
                  <b>{{ sec.sectionPath }}</b>
                  <span class="caption">{{ sec.chars }} 字</span>
                </div>
                <p>{{ sec.preview }}</p>
              </div>
            </div>

            <div v-else class="trace">
              <div v-for="(t, i) in preview.trace" :key="i" class="trace__row">
                <span class="trace__idx">{{ i + 1 }}</span>
                <b>{{ t.label }}</b>
                <span class="mono">{{ t.durationMs }} ms</span>
                <span class="caption">{{ t.charsBefore }} → {{ t.charsAfter }} 字 · {{ t.sectionCount }} 段</span>
                <span v-if="t.warnings.length" class="trace__warn" :title="t.warnings.join('；')">警告</span>
              </div>
            </div>
          </div>
        </section>

        <p v-if="formError" class="form-error">{{ formError }}</p>
      </div>

      <template #footer>
        <BaseButton @click="editorOpen = false">取消</BaseButton>
        <BaseButton type="primary" :loading="saving" @click="save">
          {{ editingId ? '保存修改' : '创建策略' }}
        </BaseButton>
      </template>
    </BaseModal>

    <!-- ================= 快速试运行 ================= -->
    <BaseModal
      v-model:open="quickOpen"
      :title="`试运行 · ${quickTarget?.name ?? ''}`"
      description="使用该策略已保存的步骤处理样本文本，不会影响任何文档。"
      :width="900"
    >
      <div class="editor">
        <textarea v-model="quickText" class="textarea sample" rows="6" />
        <div class="actions">
          <BaseButton type="primary" :loading="quickBusy" @click="runQuick">运行</BaseButton>
        </div>
        <p v-if="quickError" class="form-error">{{ quickError }}</p>
        <div v-if="quickResult" class="preview">
          <div class="preview__stats">
            <div><span>字符</span><b>{{ quickResult.charsBefore }} → {{ quickResult.charsAfter }}</b></div>
            <div><span>语义段</span><b>{{ quickResult.sectionCount }}</b></div>
            <div><span>警告</span><b :class="{ 'is-warn': quickResult.warnings.length }">{{ quickResult.warnings.length }}</b></div>
          </div>
          <div v-if="quickResult.warnings.length" class="warnings">
            <p v-for="(w, i) in quickResult.warnings" :key="i">{{ w }}</p>
          </div>
          <div class="diff">
            <div class="diff__pane">
              <span class="caption">清洗前</span>
              <pre>{{ quickResult.before }}</pre>
            </div>
            <div class="diff__pane">
              <span class="caption">清洗后</span>
              <pre>{{ quickResult.after }}</pre>
            </div>
          </div>
        </div>
      </div>
    </BaseModal>

    <!-- ================= 删除确认 ================= -->
    <BaseModal v-model:open="deleteOpen" title="删除清洗策略" :width="480">
      <p class="confirm-text">
        确定删除策略「{{ deleteTarget?.name }}」吗？已上传的文档保存的是步骤快照，不会被重新清洗；
        之后上传文档将不能再选择该策略。
      </p>
      <template #footer>
        <BaseButton @click="deleteOpen = false">取消</BaseButton>
        <BaseButton type="danger" :loading="deleting" @click="confirmDelete">确认删除</BaseButton>
      </template>
    </BaseModal>
  </ListPageTemplate>
</template>

<style scoped>
.flow-guide {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 22px;
  padding: 9px 14px;
  border-radius: 13px;
  border: 1px solid var(--glass-line-soft);
  background: rgba(145, 168, 204, 0.045);
  color: var(--txt-3);
  font-size: 11.5px;
}
.flow-guide b {
  color: var(--txt-2);
  font-weight: 600;
  margin-right: 4px;
}
.strategy-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(330px, 1fr));
  gap: 12px;
}
.strategy-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 16px 12px;
  border: 1px solid var(--border-subtle);
  border-radius: 8px;
  background: rgba(255, 255, 255, 0.02);
  box-shadow: none;
  transition: border-color 180ms var(--ease), background 180ms var(--ease);
}
.strategy-card:hover {
  border-color: var(--line-strong);
  background: rgba(255, 255, 255, 0.035);
}
.strategy-card__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.strategy-card__title {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.strategy-card__title h3 {
  font-size: 14px;
  font-weight: 660;
  letter-spacing: -0.01em;
  color: var(--txt);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.strategy-card__desc {
  font-size: 12px;
  line-height: 1.65;
  color: var(--txt-2);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  min-height: 20px;
}
.strategy-card__desc--muted {
  color: var(--txt-3);
}
.step-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.step-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 9px 3px 5px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.03);
  color: var(--txt-2);
  font-size: 11px;
}
.step-chip i {
  display: grid;
  place-items: center;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: rgba(145, 168, 204, 0.16);
  color: var(--acc);
  font-style: normal;
  font-size: 10px;
}
.strategy-card__foot {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 10px;
  padding-top: 4px;
  border-top: 1px solid var(--line);
}
.actions {
  display: flex;
  align-items: center;
  gap: 7px;
  flex-wrap: nowrap;
}

/* ---------- 编辑器 ---------- */
.editor {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.form-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 12px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}
.field--wide {
  grid-column: 1 / -1;
}
.field__label {
  font-size: 10.5px;
  letter-spacing: 0.04em;
  color: var(--txt-3);
}
.field__hint {
  font-size: 10.5px;
  line-height: 1.5;
  color: var(--txt-3);
}
.input,
.select,
.textarea {
  width: 100%;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: rgba(0, 0, 0, 0.22);
  color: var(--txt);
  font-family: var(--font-ui);
  font-size: 12.5px;
  transition: border-color 160ms var(--ease), box-shadow 160ms var(--ease);
}
.input,
.select {
  height: 34px;
  padding: 0 10px;
}
.textarea {
  padding: 8px 10px;
  line-height: 1.65;
  resize: vertical;
}
.input:focus,
.select:focus,
.textarea:focus {
  outline: none;
  border-color: var(--acc);
  box-shadow: 0 0 0 3px var(--acc-12);
}
.select option {
  background: var(--pearl-deep);
  color: var(--txt);
}
.mono {
  font-family: var(--font-mono);
}
.checkbox {
  grid-column: 1 / -1;
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 12px;
  color: var(--txt-2);
}
.editor__section {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 17px 18px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: rgba(255, 255, 255, 0.018);
}
.editor__section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
}
.editor__section-head strong {
  font-size: 12.5px;
  font-weight: 640;
  color: var(--txt);
  margin-right: 8px;
}
/* ---------- 流程画布 ---------- */
.workbench {
  display: grid;
  grid-template-columns: 214px minmax(0, 1fr) 330px;
  gap: 14px;
  align-items: stretch;
  /* 画布与两侧面板同高：窗口越高，画布越大，节点不用来回滚动 */
  --wb-h: clamp(480px, 56vh, 680px);
}
.palette {
  display: flex;
  flex-direction: column;
  gap: 8px;
  height: var(--wb-h);
  padding: 12px;
  overflow-y: auto;
  border: 1px solid var(--glass-line-soft);
  border-radius: 12px;
  background: rgba(11, 15, 21, 0.5);
}
.palette__title {
  padding: 0 2px 4px;
  font-size: 10.5px;
  letter-spacing: 0.09em;
  text-transform: uppercase;
  color: var(--txt-3);
}
.palette-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 11px;
  text-align: left;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.025);
  cursor: pointer;
  transition: background 150ms ease, border-color 150ms ease;
}
.palette-item b {
  font-size: 12px;
  font-weight: 600;
  color: var(--txt);
}
.palette-item small {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  font-size: 10.5px;
  line-height: 1.55;
  color: var(--txt-3);
}
.palette-item:hover:not(:disabled) {
  border-color: var(--acc);
  background: rgba(145, 168, 204, 0.1);
}
.palette-item.is-disabled {
  opacity: 0.38;
  cursor: not-allowed;
}
.canvas-scroll {
  position: relative;
  height: var(--wb-h);
  overflow: auto;
  border: 1px solid var(--glass-line-soft);
  border-radius: 12px;
  background: rgba(6, 9, 13, 0.62);
}
.canvas-stage {
  position: relative;
  min-width: 100%;
  background-image:
    radial-gradient(120% 90% at 12% 0%, rgba(145, 168, 204, 0.08), transparent 60%),
    repeating-linear-gradient(0deg, transparent 0 23px, rgba(187, 188, 203, 0.05) 23px 24px),
    repeating-linear-gradient(90deg, transparent 0 23px, rgba(187, 188, 203, 0.05) 23px 24px);
}
.wires {
  position: absolute;
  left: 0;
  top: 0;
  overflow: visible;
  pointer-events: none;
}
.wire {
  fill: none;
  stroke: rgba(145, 168, 204, 0.55);
  stroke-width: 1.6;
}
.wire.is-temp {
  stroke: var(--acc);
  stroke-dasharray: 5 4;
}
.canvas-empty {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  max-width: 430px;
  margin: auto;
  padding: 28px;
  text-align: center;
  font-size: 12px;
  line-height: 1.85;
  color: var(--txt-3);
}
.canvas-node {
  position: absolute;
  width: 220px;
  padding: 12px 13px;
  border: 1px solid var(--glass-line-soft);
  border-radius: 12px;
  background: linear-gradient(180deg, rgba(30, 37, 49, 0.94), rgba(16, 21, 29, 0.94));
  box-shadow: 0 10px 22px rgba(0, 0, 0, 0.35), inset 0 1px 0 rgba(255, 255, 255, 0.05);
  cursor: grab;
  user-select: none;
  touch-action: none;
  transition: border-color 160ms ease, box-shadow 160ms ease;
}
.canvas-node:hover {
  border-color: rgba(187, 188, 203, 0.28);
}
.canvas-node.is-selected {
  border-color: var(--acc);
  box-shadow: 0 0 0 1px rgba(145, 168, 204, 0.42), 0 12px 26px rgba(0, 0, 0, 0.42);
}
.canvas-node.is-dragging {
  z-index: 3;
  cursor: grabbing;
  box-shadow: 0 18px 36px rgba(0, 0, 0, 0.5), 0 0 0 1px rgba(145, 168, 204, 0.3);
}
.canvas-node__head {
  display: flex;
  align-items: center;
  gap: 9px;
}
.drag-handle {
  flex: none;
  color: var(--txt-3);
  font-size: 13px;
  letter-spacing: -1px;
  cursor: grab;
  user-select: none;
}
.node-port {
  position: absolute;
  top: 41px;
  width: 11px;
  height: 11px;
  border-radius: 50%;
  border: 1.5px solid rgba(145, 168, 204, 0.85);
  background: #0d131b;
}
.node-port--in {
  left: -6px;
}
.node-port--out {
  right: -6px;
  background: rgba(145, 168, 204, 0.9);
  cursor: crosshair;
}
.node-port--out:hover {
  box-shadow: 0 0 0 4px rgba(145, 168, 204, 0.2);
}
.node-index {
  display: grid;
  place-items: center;
  flex: none;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  background: rgba(145, 168, 204, 0.14);
  color: var(--acc);
  font-size: 10.5px;
}
.node-title {
  display: flex;
  flex-direction: column;
  gap: 1px;
  flex: 1;
  min-width: 0;
}
.node-title b {
  font-size: 12.5px;
  font-weight: 620;
  color: var(--txt);
}
.node-title small {
  font-size: 10.5px;
  color: var(--txt-3);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.node-del {
  flex: none;
  width: 22px;
  height: 22px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: var(--txt-3);
  font-size: 15px;
  line-height: 1;
  cursor: pointer;
}
.node-del:hover {
  background: var(--sev-bg);
  color: var(--sev);
}
.node-desc {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  margin: 7px 0 0 29px;
  font-size: 10.5px;
  line-height: 1.55;
  color: var(--txt-3);
}
.inspector {
  display: flex;
  flex-direction: column;
  gap: 14px;
  height: var(--wb-h);
  padding: 14px;
  overflow-y: auto;
  border: 1px solid var(--glass-line-soft);
  border-radius: 12px;
  background: rgba(11, 15, 21, 0.58);
}
.inspector__head {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--line);
}
.inspector__title {
  flex: 1;
  min-width: 0;
}
.inspector__move {
  display: flex;
  flex: none;
  gap: 4px;
}
.inspector__move button {
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: transparent;
  color: var(--txt-2);
  font-size: 12px;
  cursor: pointer;
}
.inspector__move button:hover:not(:disabled) {
  border-color: var(--acc);
  color: var(--txt);
}
.inspector__move button:disabled {
  opacity: 0.3;
  cursor: not-allowed;
}
.inspector__head b {
  display: block;
  font-size: 12.5px;
  color: var(--txt);
}
.inspector__head small {
  display: block;
  margin-top: 2px;
  font-size: 10.5px;
  line-height: 1.5;
  color: var(--txt-3);
}
.inspector__body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.inspector-empty {
  display: grid;
  place-items: center;
  padding: 30px 14px;
  text-align: center;
  font-size: 11.5px;
  line-height: 1.8;
  color: var(--txt-3);
}
.preset-row {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: -4px;
}
.preset-chip {
  padding: 4px 9px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: rgba(255, 255, 255, 0.03);
  color: var(--txt-2);
  font-size: 10.5px;
  cursor: pointer;
  transition: background 150ms ease, border-color 150ms ease, color 150ms ease;
}
.preset-chip:hover {
  border-color: var(--acc);
  color: var(--txt);
}
.preset-chip.active {
  border-color: var(--acc);
  background: rgba(145, 168, 204, 0.16);
  color: var(--txt);
}
.link-btn {
  align-self: flex-start;
  padding: 0;
  border: none;
  background: transparent;
  color: var(--acc);
  font-size: 11px;
  cursor: pointer;
  text-decoration: underline;
  text-underline-offset: 3px;
}
.link-btn:hover {
  color: var(--txt);
}
.icon-btn {
  width: 26px;
  height: 26px;
  display: grid;
  place-items: center;
  border-radius: 7px;
  border: 1px solid var(--line);
  background: transparent;
  color: var(--txt-2);
  font-size: 13px;
  cursor: pointer;
  transition: background 150ms ease, color 150ms ease, border-color 150ms ease;
}
.icon-btn:hover:not(:disabled) {
  background: rgba(255, 255, 255, 0.07);
  color: var(--txt);
}
.icon-btn:disabled {
  opacity: 0.32;
  cursor: not-allowed;
}
.icon-btn--danger:hover:not(:disabled) {
  color: var(--sev);
  border-color: var(--sev);
  background: var(--sev-bg);
}
.canvas-tools {
  display: flex;
  align-items: center;
  gap: 6px;
}
.sample {
  min-height: 120px;
  font-family: var(--font-mono);
  font-size: 12px;
}
.preview {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.preview__stats {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}
.preview__stats > div {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.02);
}
.preview__stats span {
  font-size: 10.5px;
  color: var(--txt-3);
}
.preview__stats b {
  font-size: 13px;
  font-weight: 620;
  color: var(--txt);
  font-variant-numeric: tabular-nums;
}
.preview__stats b.is-warn {
  color: var(--warn);
}
.warnings {
  padding: 8px 11px;
  border-radius: 10px;
  border: 1px solid rgba(214, 178, 108, 0.35);
  background: rgba(214, 178, 108, 0.08);
  color: var(--warn);
  font-size: 11.5px;
  line-height: 1.6;
}
.tabs {
  display: flex;
  gap: 4px;
  padding: 3px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: rgba(0, 0, 0, 0.18);
  width: fit-content;
}
.tabs button {
  padding: 5px 12px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--txt-3);
  font-size: 11.5px;
  cursor: pointer;
  transition: background 150ms ease, color 150ms ease;
}
.tabs button.active {
  background: rgba(255, 255, 255, 0.08);
  color: var(--txt);
}
.diff {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 10px;
}
.diff__pane {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}
.diff__pane pre {
  margin: 0;
  max-height: 280px;
  overflow: auto;
  padding: 10px 11px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: rgba(5, 8, 12, 0.6);
  color: var(--txt-2);
  font-family: var(--font-mono);
  font-size: 11.5px;
  line-height: 1.65;
  white-space: pre-wrap;
  word-break: break-word;
}
.section-list {
  display: flex;
  flex-direction: column;
  gap: 7px;
  max-height: 300px;
  overflow: auto;
}
.section-item {
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.02);
}
.section-item__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
}
.section-item__head b {
  font-size: 12px;
  color: var(--txt);
  font-weight: 600;
}
.section-item p {
  margin-top: 4px;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--txt-3);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.trace {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.trace__row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 7px 10px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: rgba(255, 255, 255, 0.02);
  font-size: 11.5px;
  color: var(--txt-2);
}
.trace__idx {
  display: grid;
  place-items: center;
  width: 18px;
  height: 18px;
  flex: none;
  border-radius: 50%;
  background: rgba(145, 168, 204, 0.14);
  color: var(--acc);
  font-size: 10px;
}
.trace__row b {
  color: var(--txt);
  font-weight: 600;
}
.trace__warn {
  margin-left: auto;
  color: var(--warn);
  font-size: 10.5px;
}
.form-error {
  margin: 0;
  padding: 8px 11px;
  border-radius: 9px;
  border: 1px solid rgba(214, 108, 108, 0.4);
  background: rgba(214, 108, 108, 0.09);
  color: var(--sev);
  font-size: 12px;
}
.confirm-text {
  font-size: 12.5px;
  line-height: 1.75;
  color: var(--txt-2);
}
@media (max-width: 1240px) {
  .workbench {
    grid-template-columns: 190px minmax(0, 1fr);
  }
  .inspector {
    grid-column: 1 / -1;
    height: 320px;
  }
}
@media (max-width: 860px) {
  .form-grid,
  .diff {
    grid-template-columns: minmax(0, 1fr);
  }
  .preview__stats {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .workbench {
    grid-template-columns: minmax(0, 1fr);
  }
  .palette {
    flex-direction: row;
    flex-wrap: wrap;
    height: auto;
    max-height: none;
  }
  .palette__title {
    width: 100%;
  }
  .palette-item {
    flex: 1 1 140px;
  }
  .canvas-scroll {
    height: 380px;
  }
  .inspector {
    height: auto;
    max-height: 420px;
  }
}
</style>
