/* 知识流水线纯逻辑：选项/模板策略归一化、表单校验与 payload、错误字段解析、
 * 运行状态/阶段进度与 LLM 决策展示模型。
 * 不依赖 Vue / Vite 别名，Node 测试可直接导入。 */

type AnyObj = Record<string, unknown>

function asObj(value: unknown): AnyObj {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as AnyObj) : {}
}

function pick(obj: AnyObj, keys: string[]): unknown {
  for (const key of keys) {
    const value = obj[key]
    if (value !== undefined && value !== null) return value
  }
  return undefined
}

function str(value: unknown, fallback = ''): string {
  if (typeof value === 'string') return value
  if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  return fallback
}

function num(value: unknown, fallback: number): number {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim() !== '') {
    const n = Number(value)
    if (Number.isFinite(n)) return n
  }
  return fallback
}

function bool(value: unknown, fallback: boolean): boolean {
  if (typeof value === 'boolean') return value
  if (value === 1 || value === 'true' || value === '1') return true
  if (value === 0 || value === 'false' || value === '0') return false
  return fallback
}

function strList(value: unknown): string[] {
  if (Array.isArray(value)) return value.map((v) => str(v).trim()).filter(Boolean)
  if (typeof value === 'string' && value.trim()) return [value.trim()]
  return []
}

/* ---------- 文案与枚举 ---------- */
export const PIPELINE_STAGES = ['UPLOAD', 'PARSE', 'CLEAN', 'PLAN', 'CHUNK', 'INDEX', 'DONE'] as const
export type PipelineStageKey = (typeof PIPELINE_STAGES)[number]

export const PIPELINE_STAGE_LABELS: Record<string, string> = {
  UPLOAD: '上传',
  PARSE: '解析',
  CLEAN: '清洗',
  PLAN: 'LLM 规划',
  CHUNK: '切分',
  INDEX: '索引',
  DONE: '完成',
}

export const PIPELINE_RUN_STATUS_LABELS: Record<string, string> = {
  RUNNING: '处理中',
  SUCCEEDED: '已完成',
  FALLBACK: '已回退完成',
  FAILED: '失败',
  CANCELED: '已取消',
  DELETED: '已删除',
}

export const PIPELINE_FAILURE_POLICY_LABELS: Record<string, string> = {
  FALLBACK: '回退默认机械分段',
  FAIL: '规划失败则终止文档',
}

export const PIPELINE_MODE_LABELS: Record<string, string> = {
  GENERAL: '通用分段',
  PARENT_CHILD: '父子分段',
  HEADING: '按标题',
  SEMANTIC: '按语义',
  QA: '按问答',
}

/* 清洗策略：公共层按候选契约适配，最终枚举/字段以架构师冻结契约为准。
 * 内置 NONE/BASIC/STANDARD/CUSTOM/STRATEGY；策略库来自 /knowledge/pipelines/options 或 /clean-strategies。 */
export const PIPELINE_CLEAN_STRATEGIES = ['NONE', 'BASIC', 'STANDARD', 'CUSTOM', 'STRATEGY'] as const
export type PipelineCleanStrategyValue = (typeof PIPELINE_CLEAN_STRATEGIES)[number]

export const PIPELINE_CLEAN_LABELS: Record<string, string> = {
  NONE: '不清洗（原文入库）',
  BASIC: '基础清洗',
  STANDARD: '标准清洗（推荐）',
  CUSTOM: '自定义规则',
  STRATEGY: '自定义策略库',
}

export const PIPELINE_CLEAN_FALLBACK_HINT = '绑定清洗策略不可用，运行时回退 STANDARD 标准清洗'
export const DEFAULT_PIPELINE_CLEAN_STRATEGY = 'STANDARD'
export const PIPELINE_PARENT_SIZE_HINT = '父段参数来自模板/默认兜底，不来自 LLM 规划；当前仅校验/记录，切分仍按章节，不按 parent_size 截断'

export interface PipelineCleanStrategyOption {
  value: string
  label: string
  desc: string
}

export const DEFAULT_PIPELINE_CLEAN_STRATEGY_OPTIONS: PipelineCleanStrategyOption[] = [
  { value: 'NONE', label: '不清洗（原文入库）', desc: '不做任何清洗，原文直接进入后续规划/切分' },
  { value: 'BASIC', label: '基础清洗', desc: '统一空白/换行等基础规范化' },
  { value: 'STANDARD', label: '标准清洗（推荐）', desc: '按平台标准口径清洗，适配大多数文档' },
  { value: 'CUSTOM', label: '自定义规则', desc: '使用自定义替换规则与排除行模式' },
  { value: 'STRATEGY', label: '自定义策略库', desc: '选用「知识加工 → 清洗策略」中维护的策略' },
]

export interface PipelineCleanLibraryItem {
  id: number
  name: string
  description: string
  stepSummary: string
  status: string
  revision: number | null
}

export interface PipelineCleanRule {
  pattern: string
  replacement: string
  isRegex: boolean
}

export interface PipelineCleanConfig {
  strategy: string
  strategyId: number | null
  strategyName: string
  steps: unknown[]
  stepSummary: string
  customRules: PipelineCleanRule[]
  excludePatterns: string[]
  llmFailurePolicy: string
}

export interface PipelineCleanView {
  present: boolean
  strategy: string
  strategyLabel: string
  strategyId: number | null
  strategyName: string
  stepSummary: string
  customRulesCount: number
  excludePatternsCount: number
  displayText: string
  fallbackWarning: string
  isFallback: boolean
}

export const PIPELINE_DECISION_LABELS: Record<string, string> = {
  mode: '分段方式',
  separatorPreset: '分段符预设',
  separator: '分段符',
  chunkSize: '每段最大字数',
  overlap: '相邻段重叠字数',
  parentSize: '父段最大字数',
  modelRouteKey: '模型路由',
  modelName: '实际模型',
  provider: '模型供应商',
  configId: '模型配置 ID',
  reason: '决策理由',
  confidence: '置信度',
  fallback: '是否回退',
  fallbackReason: '回退原因',
  adjustments: '边界收敛调整',
  tokens: 'Token 消耗',
  latencyMs: '规划耗时',
  promptVersion: '提示词版本',
}

/* ---------- 选项 / 默认值 / 边界 ---------- */
export interface PipelineBounds {
  chunkSizeMin: number
  chunkSizeMax: number
  overlapMaxRatio: number
  parentSizeMin: number
  parentSizeMax: number
  separatorMaxLength: number
}

export interface PipelineDefaults {
  mode: string
  separatorPreset: string
  separator: string
  chunkSize: number
  overlap: number
  parentSize: number
  llmFailurePolicy: string
  cleanStrategy: string
}

export interface PipelineModelRouteOption {
  routeKey: string | null
  label: string
  modelName: string | null
  provider: string | null
}

export interface PipelineFailurePolicyOption {
  value: string
  label: string
  desc: string
}

export interface PipelineModeOption {
  value: string
  label: string
  description: string
}

export interface PipelineSeparatorOption {
  value: string
  label: string
  separator: string
}

export interface PipelineOptions {
  modelRoutes: PipelineModelRouteOption[]
  defaults: PipelineDefaults
  bounds: PipelineBounds
  failurePolicies: PipelineFailurePolicyOption[]
  modes: PipelineModeOption[]
  separatorPresets: PipelineSeparatorOption[]
  /** 后端支持的 mode 清单；未返回时回落到 modes 的 value 列表 */
  allowedModes: string[]
  cleanStrategyOptions: PipelineCleanStrategyOption[]
  cleanLibrary: PipelineCleanLibraryItem[]
}

export const DEFAULT_PIPELINE_BOUNDS: PipelineBounds = {
  chunkSizeMin: 32,
  chunkSizeMax: 4096,
  overlapMaxRatio: 0.5,
  parentSizeMin: 32,
  parentSizeMax: 32768,
  separatorMaxLength: 8,
}

export const DEFAULT_PIPELINE_DEFAULTS: PipelineDefaults = {
  mode: 'PARENT_CHILD',
  separatorPreset: 'PARAGRAPH',
  separator: '\n\n',
  chunkSize: 128,
  overlap: 0,
  parentSize: 512,
  llmFailurePolicy: 'FALLBACK',
  cleanStrategy: DEFAULT_PIPELINE_CLEAN_STRATEGY,
}

export const DEFAULT_PIPELINE_MODES: PipelineModeOption[] = [
  { value: 'PARENT_CHILD', label: '父子分段', description: '父段保留上下文，子段用于检索' },
  { value: 'GENERAL', label: '通用分段', description: '按分隔符切成等长片段' },
  { value: 'HEADING', label: '按标题', description: '按标题层级切分；文档无可用标题时回退通用分段' },
  { value: 'SEMANTIC', label: '按语义', description: '按语义相关性切分；语义分段失败时回退通用分段' },
  { value: 'QA', label: '按问答', description: '按问答对切分；未识别到问答对时回退通用分段' },
]

export const DEFAULT_SEPARATOR_PRESETS: PipelineSeparatorOption[] = [
  { value: 'PARAGRAPH', label: '按段落（空行）', separator: '\n\n' },
  { value: 'LINE', label: '按换行', separator: '\n' },
  { value: 'SENTENCE', label: '按句号', separator: '。' },
  { value: 'CUSTOM', label: '自定义', separator: '' },
]

// MVP 仅 FALLBACK；FAIL 已按契约隐藏/过滤，本地默认不再包含 FAIL
export const DEFAULT_FAILURE_POLICIES: PipelineFailurePolicyOption[] = [
  { value: 'FALLBACK', label: '回退默认机械分段', desc: '模型失败/超时/输出非法时回退默认参数，不阻断入库' },
]

export const PLATFORM_DEFAULT_ROUTE: PipelineModelRouteOption = {
  routeKey: null,
  label: '平台默认对话路由',
  modelName: null,
  provider: null,
}

function optPositiveInt(value: unknown): number | null {
  const n = Number(value)
  return Number.isFinite(n) && n > 0 ? Math.trunc(n) : null
}

function normalizeCleanRuleList(raw: unknown): PipelineCleanRule[] {
  const list = Array.isArray(raw) ? raw : []
  const out: PipelineCleanRule[] = []
  for (const item of list) {
    const r = asObj(item)
    const pattern = str(pick(r, ['pattern', 'regex', 'from']), '')
    if (!pattern && !str(pick(r, ['replacement', 'replace', 'to']), '')) continue
    out.push({
      pattern,
      replacement: str(pick(r, ['replacement', 'replace', 'to']), ''),
      isRegex: bool(pick(r, ['isRegex', 'is_regex']), true),
    })
  }
  return out
}

function normalizeExcludePatterns(raw: unknown): string[] {
  if (Array.isArray(raw)) return raw.map((v) => str(v).trim()).filter(Boolean)
  if (typeof raw === 'string') return raw.split(/[,，\n]+/).map((s) => s.trim()).filter(Boolean)
  return []
}

export function normalizeCleanStrategyLibrary(raw: unknown): PipelineCleanLibraryItem[] {
  const source = Array.isArray(raw)
    ? raw
    : Array.isArray(asObj(raw).items)
      ? asObj(raw).items as unknown[]
      : Array.isArray(asObj(raw).data)
        ? asObj(raw).data as unknown[]
        : Array.isArray(asObj(raw).strategies)
          ? asObj(raw).strategies as unknown[]
          : []
  const out: PipelineCleanLibraryItem[] = []
  const seen = new Set<number>()
  for (const item of source) {
    const r = asObj(item)
    const id = optPositiveInt(
      pick(r, ['id', 'cleanStrategyId', 'clean_strategy_id', 'strategyId', 'strategy_id']),
    )
    if (!id || seen.has(id)) continue
    seen.add(id)
    const rawSteps = pick(r, ['steps'])
    const steps = Array.isArray(rawSteps) ? rawSteps : []
    let stepSummary = str(pick(r, ['stepSummary', 'step_summary', 'stepsSummary', 'steps_summary']), '')
    if (!stepSummary && steps.length) {
      stepSummary = steps
        .map((s) => {
          const so = asObj(s)
          return str(pick(so, ['label', 'name', 'type']), '')
        })
        .filter(Boolean)
        .join(' → ')
    }
    out.push({
      id,
      name: str(pick(r, ['name', 'strategyName', 'strategy_name']), `策略 #${id}`),
      description: str(pick(r, ['description', 'desc']), ''),
      stepSummary,
      status: str(pick(r, ['status', 'state']), 'ACTIVE').toUpperCase(),
      revision: optPositiveIntOrZero(pick(r, ['revision', 'version'])),
    })
  }
  return out
}

function optPositiveIntOrZero(value: unknown): number | null {
  const n = Number(value)
  return Number.isFinite(n) && n >= 0 ? Math.trunc(n) : null
}

function normalizeCleanStrategyOptions(raw: unknown): PipelineCleanStrategyOption[] {
  const out: PipelineCleanStrategyOption[] = []
  if (Array.isArray(raw)) {
    for (const item of raw) {
      const o = asObj(item)
      const value = str(pick(o, ['value', 'key', 'code', 'strategy']), '').toUpperCase()
      if (!value) continue
      out.push({
        value,
        label: str(pick(o, ['label', 'name', 'title']), PIPELINE_CLEAN_LABELS[value] ?? value),
        desc: str(pick(o, ['desc', 'description']), ''),
      })
    }
  }
  const byValue = new Map(out.map((o) => [o.value, o]))
  const base = out.length ? out : DEFAULT_PIPELINE_CLEAN_STRATEGY_OPTIONS.map((o) => ({ ...o }))
  // 内置五种策略始终可用：后端仅返回四种内置时补充 自定义策略库（STRATEGY）
  for (const def of DEFAULT_PIPELINE_CLEAN_STRATEGY_OPTIONS) {
    if (!byValue.has(def.value)) byValue.set(def.value, { ...def })
  }
  const merged = base
    .map((o) => ({ ...(byValue.get(o.value) ?? o) }))
  for (const def of DEFAULT_PIPELINE_CLEAN_STRATEGY_OPTIONS) {
    if (!merged.some((o) => o.value === def.value)) merged.push({ ...def })
  }
  return merged
}

export function normalizePipelineOptions(raw: unknown): PipelineOptions {
  const o = asObj(raw)
  const rawRoutes = pick(o, ['modelRoutes', 'model_routes', 'routes'])
  const modelRoutes: PipelineModelRouteOption[] = []
  if (Array.isArray(rawRoutes)) {
    for (const item of rawRoutes) {
      const r = asObj(item)
      const routeKeyRaw = pick(r, ['routeKey', 'route_key', 'key', 'value'])
      const routeKey =
        routeKeyRaw === null || routeKeyRaw === undefined || String(routeKeyRaw).trim() === ''
          ? null
          : String(routeKeyRaw)
      const label = str(pick(r, ['label', 'name', 'title']), routeKey ?? '平台默认')
      modelRoutes.push({
        routeKey,
        label,
        modelName: str(pick(r, ['modelName', 'model_name', 'model']), '') || null,
        provider: str(pick(r, ['provider', 'providerName', 'provider_name']), '') || null,
      })
    }
  }

  const rawDefaults = asObj(pick(o, ['defaults', 'default', 'policyDefaults', 'policy_defaults']))
  const rawPolicyDefaults = asObj(pick(o, ['policyDefaults', 'policy_defaults']))
  // 兼容两种 options 形态：扁平 defaults {mode,separator,...} 与 {chunk_config,fallback_config}
  const defaultSource: AnyObj = {
    ...asObj(pick(rawDefaults, ['chunkConfig', 'chunk_config'])),
    ...asObj(pick(rawDefaults, ['fallbackConfig', 'fallback_config'])),
    ...rawDefaults,
    ...rawPolicyDefaults,
  }
  const rawBounds = asObj(pick(o, ['bounds', 'limits', 'policyBounds', 'policy_bounds']))
  const rawLimits = asObj(pick(o, ['limits', 'bounds']))
  const bounds: PipelineBounds = {
    chunkSizeMin: num(
      pick(rawBounds, ['chunkSizeMin', 'chunk_size_min']) ?? pick(rawLimits, ['chunk_size_min']),
      DEFAULT_PIPELINE_BOUNDS.chunkSizeMin,
    ),
    chunkSizeMax: num(
      pick(rawBounds, ['chunkSizeMax', 'chunk_size_max']) ?? pick(rawLimits, ['chunk_size_max']),
      DEFAULT_PIPELINE_BOUNDS.chunkSizeMax,
    ),
    overlapMaxRatio: num(
      pick(rawBounds, ['overlapMaxRatio', 'overlap_max_ratio']) ?? pick(rawLimits, ['overlap_max_ratio']),
      DEFAULT_PIPELINE_BOUNDS.overlapMaxRatio,
    ),
    parentSizeMin: num(
      pick(rawBounds, ['parentSizeMin', 'parent_size_min']) ?? pick(rawLimits, ['parent_size_min']),
      DEFAULT_PIPELINE_BOUNDS.parentSizeMin,
    ),
    parentSizeMax: num(
      pick(rawBounds, ['parentSizeMax', 'parent_size_max']) ?? pick(rawLimits, ['parent_size_max']),
      DEFAULT_PIPELINE_BOUNDS.parentSizeMax,
    ),
    separatorMaxLength: num(
      pick(rawBounds, ['separatorMaxLength', 'separator_max_length']) ?? pick(rawLimits, ['separator_max_length']),
      DEFAULT_PIPELINE_BOUNDS.separatorMaxLength,
    ),
  }
  const defaults: PipelineDefaults = {
    mode: str(pick(defaultSource, ['defaultMode', 'default_mode', 'mode']), DEFAULT_PIPELINE_DEFAULTS.mode),
    separatorPreset: str(
      pick(defaultSource, ['defaultSeparatorPreset', 'default_separator_preset', 'separatorPreset', 'separator_preset']),
      DEFAULT_PIPELINE_DEFAULTS.separatorPreset,
    ),
    separator: str(
      pick(defaultSource, ['defaultSeparator', 'default_separator', 'separator']),
      DEFAULT_PIPELINE_DEFAULTS.separator,
    ),
    chunkSize: num(
      pick(defaultSource, ['defaultChunkSize', 'default_chunk_size', 'chunkSize', 'chunk_size']),
      DEFAULT_PIPELINE_DEFAULTS.chunkSize,
    ),
    overlap: num(
      pick(defaultSource, ['defaultOverlap', 'default_overlap', 'overlap']),
      DEFAULT_PIPELINE_DEFAULTS.overlap,
    ),
    parentSize: num(
      pick(defaultSource, ['defaultParentSize', 'default_parent_size', 'parentSize', 'parent_size']),
      DEFAULT_PIPELINE_DEFAULTS.parentSize,
    ),
    llmFailurePolicy: str(
      pick(defaultSource, ['llmFailurePolicy', 'llm_failure_policy', 'failurePolicy', 'failure_policy']),
      str(pick(o, ['llmFailurePolicy', 'llm_failure_policy', 'failurePolicy', 'failure_policy']), DEFAULT_PIPELINE_DEFAULTS.llmFailurePolicy),
    ),
    cleanStrategy: str(
      pick(asObj(pick(defaultSource, ['cleanConfig', 'clean_config'])), ['strategy', 'cleanStrategy', 'clean_strategy']) ??
        pick(asObj(pick(o, ['cleanConfigDefault', 'clean_config_default', 'cleanConfig', 'clean_config'])), ['strategy', 'cleanStrategy', 'clean_strategy']) ??
        pick(defaultSource, ['cleanStrategy', 'clean_strategy', 'defaultCleanStrategy', 'default_clean_strategy']) ??
        pick(o, ['cleanConfigDefault', 'clean_config_default', 'cleanStrategy', 'clean_strategy', 'defaultCleanStrategy', 'default_clean_strategy']),
      DEFAULT_PIPELINE_CLEAN_STRATEGY,
    ).toUpperCase(),
  }

  const rawPolicies = pick(o, ['failurePolicies', 'failure_policies', 'llmFailurePolicies', 'llm_failure_policies'])
  const failurePolicies: PipelineFailurePolicyOption[] = []
  if (Array.isArray(rawPolicies)) {
    for (const item of rawPolicies) {
      const p = asObj(item)
      const value = str(pick(p, ['value', 'key', 'code']))
      // MVP 仅接受 FALLBACK，FAIL 不展示
      if (!value || value.toUpperCase() === 'FAIL') continue
      failurePolicies.push({
        value,
        label: str(pick(p, ['label', 'name']), PIPELINE_FAILURE_POLICY_LABELS[value] ?? value),
        desc: str(pick(p, ['desc', 'description'])),
      })
    }
  }
  if (!failurePolicies.some((p) => p.value === 'FALLBACK')) {
    failurePolicies.push({ ...DEFAULT_FAILURE_POLICIES[0] })
  }

  const rawModes = pick(o, ['modes', 'chunkModes', 'chunk_modes'])
  const modes: PipelineModeOption[] = []
  if (Array.isArray(rawModes)) {
    for (const item of rawModes) {
      const m = asObj(item)
      const value = str(pick(m, ['value', 'key', 'mode']))
      if (!value) continue
      const defaultDesc = DEFAULT_PIPELINE_MODES.find((x) => x.value === value)?.description ?? ''
      modes.push({
        value,
        label: str(pick(m, ['label', 'name']), PIPELINE_MODE_LABELS[value] ?? value),
        description: str(pick(m, ['description', 'desc']), defaultDesc),
      })
    }
  }
  if (!modes.length) modes.push(...DEFAULT_PIPELINE_MODES.map((m) => ({ ...m })))

  const rawPresets = pick(o, ['separatorPresets', 'separator_presets'])
  const separatorPresets: PipelineSeparatorOption[] = []
  if (Array.isArray(rawPresets)) {
    for (const item of rawPresets) {
      const p = asObj(item)
      const value = str(pick(p, ['value', 'key']))
      if (!value) continue
      separatorPresets.push({
        value,
        label: str(pick(p, ['label', 'name']), value),
        separator: str(pick(p, ['separator', 'value_str'])),
      })
    }
  }
  if (!separatorPresets.length) separatorPresets.push(...DEFAULT_SEPARATOR_PRESETS.map((p) => ({ ...p })))

  const allowedRaw = strList(pick(o, ['allowedModes', 'allowed_modes']))
  const allowedModes = allowedRaw.length ? allowedRaw : modes.map((m) => m.value)

  const nestedClean = asObj(pick(o, ['clean', 'cleanConfig', 'clean_config']))
  const cleanLibSource =
    pick(o, ['cleanStrategies', 'clean_strategies', 'cleanLibrary', 'clean_library', 'cleanStrategyLibrary', 'clean_strategy_library']) ??
    pick(nestedClean, ['library', 'strategies', 'items'])
  const cleanLibrary = normalizeCleanStrategyLibrary(cleanLibSource)
  const builtinRaw =
    pick(o, ['cleanStrategyOptions', 'clean_strategy_options', 'cleanOptions', 'clean_options']) ??
    pick(nestedClean, ['strategyOptions', 'strategy_options', 'options']) ??
    pick(asObj(cleanLibSource), ['builtin', 'builtins', 'options'])
  let cleanStrategyOptions = normalizeCleanStrategyOptions(builtinRaw)
  if (Array.isArray(cleanLibSource)) {
    const builtFromSameList = cleanLibSource.filter((item) => {
      const r = asObj(item)
      return pick(r, ['value', 'key', 'code']) !== undefined && optPositiveInt(pick(r, ['id', 'cleanStrategyId', 'clean_strategy_id'])) === null
    })
    if (builtFromSameList.length) cleanStrategyOptions = normalizeCleanStrategyOptions(builtFromSameList)
  }

  return {
    modelRoutes,
    defaults,
    bounds,
    failurePolicies,
    modes,
    separatorPresets,
    allowedModes,
    cleanStrategyOptions,
    cleanLibrary,
  }
}

/** 供下拉使用：始终保证有「平台默认」空值项，并去重已有 null 路由 */
export function modelRouteSelectOptions(options: PipelineOptions): PipelineModelRouteOption[] {
  const rest = options.modelRoutes.filter((r) => r.routeKey !== null && r.routeKey !== '')
  return [PLATFORM_DEFAULT_ROUTE, ...rest]
}

export function routeOptionLabel(route: PipelineModelRouteOption): string {
  const parts = [route.label]
  if (route.modelName) parts.push(route.modelName)
  if (route.provider) parts.push(route.provider)
  return parts.join(' · ')
}

/* ---------- 模板策略 ---------- */
export interface PipelinePolicy {
  defaults: PipelineDefaults
  bounds: PipelineBounds
  llmFailurePolicy: string
  /** 模板绑定的清洗配置（canonical policy.clean_config） */
  cleanConfig: PipelineCleanConfig
  /** 模板允许的分段方式；保存时保留并确保当前默认 mode 在其中 */
  allowedModes: string[]
  /** 读取自后端 policy_json 的未知字段，保存时原样带回 */
  extra: AnyObj
  /** 后端 policy 采用嵌套 defaults 还是扁平 default_* */
  shape: 'flat' | 'nested'
  boundsKey: string
}

const KNOWN_POLICY_KEYS = [
  'defaultMode', 'default_mode', 'defaultSeparatorPreset', 'default_separator_preset',
  'defaultSeparator', 'default_separator', 'defaultChunkSize', 'default_chunk_size',
  'defaultOverlap', 'default_overlap', 'defaultParentSize', 'default_parent_size',
  'mode', 'separatorPreset', 'separator_preset', 'separator', 'chunkSize', 'chunk_size',
  'overlap', 'parentSize', 'parent_size',
  'llmFailurePolicy', 'llm_failure_policy', 'failurePolicy', 'failure_policy',
  'defaults', 'bounds', 'limits', 'policyBounds', 'policy_bounds', 'allowedModes', 'allowed_modes',
  'allowedSeparatorPresets', 'allowed_separator_presets',
  // 后端内部 planner 策略键（读取时映射到规范化边界，保存时不带回）
  'chunk_size_min', 'chunk_size_max', 'parent_size_min', 'parent_size_max',
  'overlap_max_ratio', 'separator_max_length', 'max_input_chars',
  'sample_max_sections', 'section_sample_chars',
  'chunkSizeMin', 'chunkSizeMax', 'parentSizeMin', 'parentSizeMax',
  'overlapMaxRatio', 'separatorMaxLength', 'maxInputChars',
  'sampleMaxSections', 'sectionSampleChars',
  // v3 策略版本：模板读写固定 policy_schema_version=2
  'policySchemaVersion', 'policy_schema_version',
  // 清洗策略绑定（canonical policy.clean_config）
  'cleanConfig', 'clean_config', 'cleanStrategy', 'clean_strategy',
  'cleanStrategyId', 'clean_strategy_id', 'strategy', 'strategyId', 'strategy_id',
  'strategyName', 'strategy_name', 'steps', 'stepSummary', 'step_summary',
  'customRules', 'custom_rules', 'excludePatterns', 'exclude_patterns',
]

export function normalizePipelinePolicy(rawPolicy: unknown, options: PipelineOptions): PipelinePolicy {
  const p = asObj(rawPolicy)
  const nested = asObj(p.defaults)
  const shape: 'flat' | 'nested' = Object.keys(nested).length ? 'nested' : 'flat'
  const source = shape === 'nested' ? nested : p
  const boundsKey = ['bounds', 'limits', 'policyBounds', 'policy_bounds'].find((k) => p[k] !== undefined) ?? 'bounds'
  const rawBounds = asObj(p[boundsKey])
  const bound = (camel: string, snake: string, fallback: number): number =>
    num(pick(rawBounds, [camel, snake]) ?? pick(p, [snake, camel]), fallback)

  const allowedModes = strList(pick(p, ['allowedModes', 'allowed_modes']))
  const modeRaw = pick(source, ['mode', 'defaultMode', 'default_mode'])
  const mode =
    modeRaw !== undefined
      ? str(modeRaw)
      : allowedModes.includes('PARENT_CHILD')
        ? 'PARENT_CHILD'
        : allowedModes[0] ?? options.defaults.mode

  const defaults: PipelineDefaults = {
    mode,
    separatorPreset: str(
      pick(source, ['separatorPreset', 'separator_preset', 'defaultSeparatorPreset', 'default_separator_preset']),
      options.defaults.separatorPreset,
    ),
    separator: str(
      pick(source, ['separator', 'defaultSeparator', 'default_separator']),
      options.defaults.separator,
    ),
    chunkSize: num(
      pick(source, ['chunkSize', 'chunk_size', 'defaultChunkSize', 'default_chunk_size']),
      options.defaults.chunkSize,
    ),
    overlap: num(pick(source, ['overlap', 'defaultOverlap', 'default_overlap']), options.defaults.overlap),
    parentSize: num(
      pick(source, ['parentSize', 'parent_size', 'defaultParentSize', 'default_parent_size']),
      options.defaults.parentSize,
    ),
    llmFailurePolicy: str(
      pick(p, ['llmFailurePolicy', 'llm_failure_policy', 'failurePolicy', 'failure_policy']),
      pick(source, ['llmFailurePolicy', 'llm_failure_policy', 'failurePolicy', 'failure_policy']) !== undefined
        ? str(pick(source, ['llmFailurePolicy', 'llm_failure_policy', 'failurePolicy', 'failure_policy']))
        : options.defaults.llmFailurePolicy || 'FALLBACK',
    ),
    cleanStrategy: options.defaults.cleanStrategy || DEFAULT_PIPELINE_CLEAN_STRATEGY,
  }
  const bounds: PipelineBounds = {
    chunkSizeMin: bound('chunkSizeMin', 'chunk_size_min', options.bounds.chunkSizeMin),
    chunkSizeMax: bound('chunkSizeMax', 'chunk_size_max', options.bounds.chunkSizeMax),
    overlapMaxRatio: bound('overlapMaxRatio', 'overlap_max_ratio', options.bounds.overlapMaxRatio),
    parentSizeMin: bound('parentSizeMin', 'parent_size_min', options.bounds.parentSizeMin),
    parentSizeMax: bound('parentSizeMax', 'parent_size_max', options.bounds.parentSizeMax),
    separatorMaxLength: bound('separatorMaxLength', 'separator_max_length', options.bounds.separatorMaxLength),
  }
  const rawCleanNested = asObj(pick(p, ['cleanConfig', 'clean_config']))
  const rawCleanDefaults = asObj(pick(nested, ['cleanConfig', 'clean_config']))
  const rawClean =
    Object.keys(rawCleanNested).length
      ? rawCleanNested
      : Object.keys(rawCleanDefaults).length
        ? rawCleanDefaults
        : pick(p, ['cleanStrategy', 'clean_strategy', 'strategy']) !== undefined
          ? {
              strategy: pick(p, ['cleanStrategy', 'clean_strategy', 'strategy']),
              strategyId: pick(p, ['cleanStrategyId', 'clean_strategy_id', 'strategyId', 'strategy_id']),
              strategyName: pick(p, ['cleanStrategyName', 'clean_strategy_name', 'strategyName', 'strategy_name']),
              stepSummary: pick(p, ['cleanStepSummary', 'clean_step_summary', 'stepSummary', 'step_summary']),
              customRules: pick(p, ['customRules', 'custom_rules']),
              excludePatterns: pick(p, ['excludePatterns', 'exclude_patterns']),
              steps: pick(p, ['steps']),
              llmFailurePolicy: pick(p, ['cleanLlmFailurePolicy', 'clean_llm_failure_policy']),
            }
          : undefined
  const cleanConfig = normalizeCleanConfig(rawClean, options)
  defaults.cleanStrategy = cleanConfig.strategy

  const extra: AnyObj = {}
  for (const [key, value] of Object.entries(p)) {
    if (!KNOWN_POLICY_KEYS.includes(key)) extra[key] = value
  }
  return {
    defaults,
    bounds,
    llmFailurePolicy: defaults.llmFailurePolicy,
    cleanConfig,
    allowedModes,
    extra,
    shape,
    boundsKey,
  }
}

/** 清洗配置归一化：兼容 canonical snake/camel、策略库字段与扁平常量，缺省回退 STANDARD。 */
export function normalizeCleanConfig(raw: unknown, options?: PipelineOptions): PipelineCleanConfig {
  const r = asObj(raw)
  const inner = asObj(pick(r, ['cleanConfig', 'clean_config']))
  const src = Object.keys(inner).length ? { ...r, ...inner } : r
  const fallbackStrategy = options?.defaults?.cleanStrategy || DEFAULT_PIPELINE_CLEAN_STRATEGY
  const rawStrategy = str(
    pick(src, ['strategy', 'cleanStrategy', 'clean_strategy']),
    fallbackStrategy,
  ).toUpperCase()
  const strategy = rawStrategy || fallbackStrategy
  const strategyId = optPositiveInt(
    pick(src, ['strategyId', 'strategy_id', 'cleanStrategyId', 'clean_strategy_id', 'id']),
  )
  let strategyName = str(pick(src, ['strategyName', 'strategy_name', 'name']), '')
  const rawSteps = pick(src, ['steps'])
  const steps = Array.isArray(rawSteps) ? rawSteps : []
  let stepSummary = str(pick(src, ['stepSummary', 'step_summary', 'stepsSummary', 'steps_summary']), '')
  if (!stepSummary && steps.length) {
    stepSummary = steps
      .map((s) => {
        const so = asObj(s)
        return str(pick(so, ['label', 'name', 'type']), '')
      })
      .filter(Boolean)
      .join(' → ')
  }
  if (strategy === 'STRATEGY' && options?.cleanLibrary?.length) {
    const hit = options.cleanLibrary.find(
      (item) => (strategyId !== null && item.id === strategyId) || (strategyName !== '' && item.name === strategyName),
    )
    if (hit) {
      if (!strategyName) strategyName = hit.name
      if (!stepSummary) stepSummary = hit.stepSummary
    }
  }
  return {
    strategy,
    strategyId,
    strategyName,
    steps,
    stepSummary,
    customRules: normalizeCleanRuleList(pick(src, ['customRules', 'custom_rules'])),
    excludePatterns: normalizeExcludePatterns(pick(src, ['excludePatterns', 'exclude_patterns'])),
    llmFailurePolicy: str(pick(src, ['llmFailurePolicy', 'llm_failure_policy']), 'FALLBACK').toUpperCase(),
  }
}

/** 生成 canonical 清洗配置 payload（camel 输出，request 序列化后为 snake；对应后端 normalize_clean_config）。 */
export function buildCleanConfigPayload(
  form: PipelineForm,
  _options: PipelineOptions,
  _existing?: PipelineCleanConfig | null,
): Record<string, unknown> {
  const strategy = String(form.cleanStrategy ?? '').toUpperCase()
  // 与后端 normalize_pipeline_clean_config 严格对齐：
  // - STRATEGY 只允许 strategy + strategy_id；
  // - CUSTOM 允许 strategy + custom_rules + exclude_patterns；
  // - NONE/BASIC/STANDARD 只允许 strategy（携带其它字段会被 0422 拒绝）。
  if (strategy === 'STRATEGY') {
    return {
      strategy: 'STRATEGY',
      strategyId: optPositiveInt(form.cleanStrategyId),
    }
  }
  if (strategy === 'CUSTOM') {
    const rules = (form.cleanCustomRules ?? [])
      .filter((r) => String(r.pattern ?? '').trim() !== '')
      .map((r) => ({
        pattern: String(r.pattern),
        replacement: String(r.replacement ?? ''),
        isRegex: r.isRegex !== false,
      }))
    return {
      strategy: 'CUSTOM',
      customRules: rules,
      excludePatterns: splitExcludePatterns(form.cleanExcludePatterns),
    }
  }
  return { strategy }
}

export function splitExcludePatterns(raw: unknown): string[] {
  return normalizeExcludePatterns(raw)
}

export function extractPipelinePolicy(pipeline: unknown): unknown {
  const p = asObj(pipeline)
  return pick(p, ['policy', 'policyJson', 'policy_json']) ?? {}
}

/* ---------- 表单 ---------- */
export interface PipelineForm {
  name: string
  description: string
  enabled: boolean
  /** 默认模板：只上传文档（不显式指定模板）时自动走该模板 */
  isDefault: boolean
  /** '' 表示平台默认对话路由 */
  modelRouteKey: string
  defaultMode: string
  defaultSeparatorPreset: string
  defaultSeparator: string
  defaultChunkSize: string
  defaultOverlap: string
  defaultParentSize: string
  llmFailurePolicy: string
  chunkSizeMin: string
  chunkSizeMax: string
  /** 百分比（0–100，如 50 表示 0.5） */
  overlapMaxPercent: string
  parentSizeMin: string
  parentSizeMax: string
  separatorMaxLength: string
  /** 清洗策略绑定：内置 NONE/BASIC/STANDARD/CUSTOM/STRATEGY */
  cleanStrategy: string
  cleanStrategyId: number | null
  cleanCustomRules: { pattern: string; replacement: string; isRegex?: boolean }[]
  cleanExcludePatterns: string
}

function ratioToPercent(ratio: number): string {
  const pct = Math.round(ratio * 10000) / 100
  return String(Number.isFinite(pct) ? pct : 50)
}

export function hydratePipelineForm(pipeline: unknown, options: PipelineOptions): PipelineForm {
  const p = pipeline && typeof pipeline === 'object' ? asObj(pipeline) : null
  const policy = normalizePipelinePolicy(p ? extractPipelinePolicy(p) : {}, options)
  const d = p ? policy.defaults : options.defaults
  const b = p ? policy.bounds : options.bounds
  const routeKey = p ? pick(p, ['modelRouteKey', 'model_route_key']) : undefined
  const rawFailure = String(d.llmFailurePolicy ?? '').toUpperCase()
  const failurePolicy = options.failurePolicies.some((f) => f.value === rawFailure)
    ? rawFailure
    : options.failurePolicies[0]?.value ?? 'FALLBACK'
  return {
    name: p ? str(p.name) : '',
    description: p ? str(p.description) : '',
    enabled: p ? bool(p.enabled, true) : true,
    isDefault: p ? bool(pick(p, ['isDefault', 'is_default']), false) : false,
    modelRouteKey: routeKey === null || routeKey === undefined ? '' : String(routeKey),
    defaultMode: d.mode,
    defaultSeparatorPreset: d.separatorPreset,
    defaultSeparator: d.separator,
    defaultChunkSize: String(d.chunkSize),
    defaultOverlap: String(d.overlap),
    defaultParentSize: String(d.parentSize),
    llmFailurePolicy: failurePolicy,
    chunkSizeMin: String(b.chunkSizeMin),
    chunkSizeMax: String(b.chunkSizeMax),
    overlapMaxPercent: ratioToPercent(b.overlapMaxRatio),
    parentSizeMin: String(b.parentSizeMin),
    parentSizeMax: String(b.parentSizeMax),
    separatorMaxLength: String(b.separatorMaxLength),
    cleanStrategy: policy.cleanConfig.strategy || d.cleanStrategy,
    cleanStrategyId: policy.cleanConfig.strategyId,
    cleanCustomRules: policy.cleanConfig.customRules.map((r) => ({ ...r })),
    cleanExcludePatterns: policy.cleanConfig.excludePatterns.join(', '),
  }
}

function intField(value: string, label: string, errors: Record<string, string>, key: string): number | null {
  const text = String(value ?? '').trim()
  if (!/^-?\d+$/.test(text)) {
    errors[key] = `${label}必须是整数`
    return null
  }
  const n = Number(text)
  if (!Number.isSafeInteger(n)) {
    errors[key] = `${label}超出可表示范围`
    return null
  }
  return n
}

export function validatePipelineForm(form: PipelineForm, options?: PipelineOptions): Record<string, string> {
  const errors: Record<string, string> = {}
  const opt = options ?? normalizePipelineOptions({})

  const name = String(form.name ?? '').trim()
  if (!name) errors.name = '请填写流水线模板名称'
  else if (name.length > 128) errors.name = '流水线模板名称最多 128 个字符'
  if (String(form.description ?? '').trim().length > 512) errors.description = '描述最多 512 个字符'

  const routeKey = String(form.modelRouteKey ?? '').trim()
  if (routeKey && opt.modelRoutes.length && !opt.modelRoutes.some((r) => r.routeKey === routeKey)) {
    errors.modelRouteKey = '所选模型路由不存在或已停用，请重新选择'
  }
  if (!opt.modes.some((m) => m.value === form.defaultMode)) {
    errors.defaultMode = '请选择受支持的分段方式'
  }
  if (!opt.separatorPresets.some((p) => p.value === form.defaultSeparatorPreset)) {
    errors.defaultSeparatorPreset = '请选择受支持的分段符预设'
  }
  if (!opt.failurePolicies.some((p) => p.value === form.llmFailurePolicy)) {
    errors.llmFailurePolicy = '请选择受支持的 LLM 失败回退策略'
  }

  const cleanStrategy = String(form.cleanStrategy ?? '').toUpperCase()
  if (!opt.cleanStrategyOptions.some((o) => o.value === cleanStrategy)) {
    errors.cleanStrategy = '请选择受支持的清洗策略'
  } else if (cleanStrategy === 'STRATEGY') {
    const id = optPositiveInt(form.cleanStrategyId)
    if (id === null) {
      errors.cleanStrategyId = '请选择清洗策略库中的策略'
    } else {
      const hit = opt.cleanLibrary.find((s) => s.id === id)
      if (!hit) {
        errors.cleanStrategyId = '未找到所选清洗策略，请检查策略库或重新选择'
      } else if (hit.status !== 'ACTIVE') {
        errors.cleanStrategyId = `所选清洗策略「${hit.name}」已停用，请重新选择启用策略`
      }
    }
  } else if (cleanStrategy === 'CUSTOM') {
    const allRules = form.cleanCustomRules ?? []
    const activeRules = allRules
      .map((rule, index) => ({ rule, index }))
      .filter(({ rule }) => String(rule.pattern ?? '').trim() !== '')
    if (activeRules.length > 100) {
      errors.cleanCustomRules = '自定义替换规则最多 100 条'
    }
    for (const { rule, index } of activeRules) {
      if (errors.cleanCustomRules) break
      const pattern = String(rule.pattern ?? '')
      const replacement = String(rule.replacement ?? '')
      if (pattern.length > 512) {
        errors.cleanCustomRules = `第 ${index + 1} 条替换规则的模式最多 512 个字符`
        break
      }
      if (replacement.length > 512) {
        errors.cleanCustomRules = `第 ${index + 1} 条替换规则的替换文本最多 512 个字符`
        break
      }
      if (rule.isRegex !== false) {
        try {
          new RegExp(pattern)
        } catch {
          errors.cleanCustomRules = `第 ${index + 1} 条替换规则不是合法的正则表达式`
          break
        }
      }
    }
    const excludes = splitExcludePatterns(form.cleanExcludePatterns)
    if (excludes.length > 100) {
      errors.cleanExcludePatterns = '排除行模式最多 100 条'
    }
    for (let i = 0; i < excludes.length; i += 1) {
      if (errors.cleanExcludePatterns) break
      if (excludes[i].length > 512) {
        errors.cleanExcludePatterns = `第 ${i + 1} 条排除行模式最多 512 个字符`
        break
      }
      try {
        new RegExp(excludes[i])
      } catch {
        errors.cleanExcludePatterns = `第 ${i + 1} 条排除行模式不是合法的正则表达式`
        break
      }
    }
  }

  const separatorsMax = intField(form.separatorMaxLength, '分段符最大长度', errors, 'separatorMaxLength')
  if (separatorsMax !== null && (separatorsMax < 1 || separatorsMax > 8)) {
    errors.separatorMaxLength = '分段符最大长度需在 1–8 之间'
  }
  const maxSepLen = separatorsMax !== null && separatorsMax >= 1 ? separatorsMax : 8
  const separator = String(form.defaultSeparator ?? '')
  if (form.defaultSeparatorPreset === 'CUSTOM' && !separator) {
    errors.defaultSeparator = '自定义分段符不能为空'
  } else if (separator.length > maxSepLen) {
    errors.defaultSeparator = `分段符长度不能超过 ${maxSepLen} 个字符`
  }

  const chunkMin = intField(form.chunkSizeMin, '每段最小字数', errors, 'chunkSizeMin')
  const chunkMax = intField(form.chunkSizeMax, '每段最大字数上限', errors, 'chunkSizeMax')
  const parentMin = intField(form.parentSizeMin, '父段最小字数', errors, 'parentSizeMin')
  const parentMax = intField(form.parentSizeMax, '父段最大字数上限', errors, 'parentSizeMax')
  if (chunkMin !== null && (chunkMin < 32 || chunkMin > 4096)) {
    errors.chunkSizeMin = '每段最小字数需在 32–4096 之间'
  }
  if (chunkMax !== null && (chunkMax < 32 || chunkMax > 4096)) {
    errors.chunkSizeMax = '每段最大字数上限需在 32–4096 之间'
  }
  if (chunkMin !== null && chunkMax !== null && chunkMin > chunkMax) {
    errors.chunkSizeMin = '每段最小字数不能大于最大字数上限'
  }
  if (parentMin !== null && (parentMin < 32 || parentMin > 32768)) {
    errors.parentSizeMin = '父段最小字数需在 32–32768 之间'
  }
  if (parentMax !== null && (parentMax < 32 || parentMax > 32768)) {
    errors.parentSizeMax = '父段最大字数上限需在 32–32768 之间'
  }
  if (parentMin !== null && parentMax !== null && parentMin > parentMax) {
    errors.parentSizeMin = '父段最小字数不能大于最大字数上限'
  }

  const pctText = String(form.overlapMaxPercent ?? '').trim()
  let ratio: number | null = null
  if (!/^-?\d+(\.\d+)?$/.test(pctText)) {
    errors.overlapMaxPercent = '重叠上限比例必须是数字'
  } else {
    ratio = Number(pctText) / 100
    if (!Number.isFinite(ratio) || ratio < 0 || ratio > 0.5) {
      errors.overlapMaxPercent = '重叠上限比例需在 0–50 之间'
      ratio = null
    }
  }

  const chunkSize = intField(form.defaultChunkSize, '默认每段最大字数', errors, 'defaultChunkSize')
  const overlap = intField(form.defaultOverlap, '默认相邻段重叠字数', errors, 'defaultOverlap')
  const parentSize = intField(form.defaultParentSize, '默认父段最大字数', errors, 'defaultParentSize')

  if (chunkSize !== null && chunkMin !== null && chunkMax !== null) {
    if (chunkSize < chunkMin || chunkSize > chunkMax) {
      errors.defaultChunkSize = `默认每段最大字数需在 ${chunkMin}–${chunkMax} 之间`
    }
  }
  if (parentSize !== null && parentMin !== null && parentMax !== null) {
    if (parentSize < parentMin || parentSize > parentMax) {
      errors.defaultParentSize = `默认父段最大字数需在 ${parentMin}–${parentMax} 之间`
    }
  }
  // 后端约束：PARENT_CHILD 下 parent_size >= chunk_size
  if (form.defaultMode === 'PARENT_CHILD' && parentSize !== null && chunkSize !== null && parentSize < chunkSize) {
    errors.defaultParentSize = '父子分段下默认父段最大字数不能小于默认每段最大字数'
  }
  if (overlap !== null && chunkSize !== null && chunkSize > 0) {
    if (overlap < 0) {
      errors.defaultOverlap = '默认相邻段重叠字数不能为负数'
    } else {
      const cap = Math.min(
        Math.floor(chunkSize / 2),
        ratio !== null ? Math.floor(chunkSize * ratio) : Math.floor(chunkSize / 2),
      )
      if (overlap > cap) {
        errors.defaultOverlap =
          ratio !== null
            ? `默认相邻段重叠字数不能超过 ${cap}（每段字数 × 重叠上限比例）`
            : `默认相邻段重叠字数不能超过 ${Math.floor(chunkSize / 2)}`
      }
    }
  }
  return errors
}

export interface PipelineSaveBody {
  name: string
  description: string | null
  modelRouteKey: string | null
  enabled: boolean
  isDefault: boolean
  policy: Record<string, unknown>
  expectedRevision?: number
}

export function buildPipelinePayload(
  form: PipelineForm,
  options: PipelineOptions,
  existingPolicy?: PipelinePolicy | null,
  revision?: number,
): PipelineSaveBody {
  const errors = validatePipelineForm(form, options)
  const first = Object.values(errors)[0]
  if (first) throw new Error(first)

  const bounds: PipelineBounds = {
    chunkSizeMin: Number(form.chunkSizeMin),
    chunkSizeMax: Number(form.chunkSizeMax),
    overlapMaxRatio: Number(form.overlapMaxPercent) / 100,
    parentSizeMin: Number(form.parentSizeMin),
    parentSizeMax: Number(form.parentSizeMax),
    separatorMaxLength: Number(form.separatorMaxLength),
  }
  const defaults: PipelineDefaults = {
    mode: form.defaultMode,
    separatorPreset: form.defaultSeparatorPreset,
    separator: form.defaultSeparator,
    chunkSize: Number(form.defaultChunkSize),
    overlap: Number(form.defaultOverlap),
    parentSize: Number(form.defaultParentSize),
    llmFailurePolicy: form.llmFailurePolicy,
    cleanStrategy: form.cleanStrategy,
  }
  const extra = existingPolicy ? { ...existingPolicy.extra } : {}
  const shape = existingPolicy?.shape ?? 'flat'
  const boundsKey = existingPolicy?.boundsKey ?? 'bounds'
  const policy: Record<string, unknown> = { ...extra }
  if (shape === 'nested') {
    policy.defaults = {
      mode: defaults.mode,
      separatorPreset: defaults.separatorPreset,
      separator: defaults.separator,
      chunkSize: defaults.chunkSize,
      overlap: defaults.overlap,
      parentSize: defaults.parentSize,
    }
  } else {
    policy.defaultMode = defaults.mode
    policy.defaultSeparatorPreset = defaults.separatorPreset
    policy.defaultSeparator = defaults.separator
    policy.defaultChunkSize = defaults.chunkSize
    policy.defaultOverlap = defaults.overlap
    policy.defaultParentSize = defaults.parentSize
  }
  policy.llmFailurePolicy = defaults.llmFailurePolicy
  policy[boundsKey] = { ...bounds }
  policy.cleanConfig = buildCleanConfigPayload(form, options, existingPolicy?.cleanConfig)
  // v3：模板写 policy_schema_version=2 并显式写 allowed_modes（保留旧模板受限列表，不默认扩回 5 项）
  policy.policySchemaVersion = 2
  const baseAllowedModes = existingPolicy?.allowedModes?.length
    ? existingPolicy.allowedModes
    : options.allowedModes?.length
      ? options.allowedModes
      : DEFAULT_PIPELINE_MODES.map((m) => m.value)
  policy.allowedModes = Array.from(new Set([...baseAllowedModes, defaults.mode]))

  const payload: PipelineSaveBody = {
    name: String(form.name).trim(),
    description: String(form.description ?? '').trim() || null,
    modelRouteKey: String(form.modelRouteKey ?? '').trim() || null,
    enabled: Boolean(form.enabled),
    isDefault: Boolean(form.isDefault),
    policy,
  }
  if (revision !== undefined) {
    if (!Number.isInteger(revision) || revision < 0) throw new Error('模板修订号无效，请重新加载后再保存')
    payload.expectedRevision = revision
  }
  return payload
}

/* ---------- API 错误字段解析（COMMON-0422 / 1409） ---------- */
const FIELD_ALIASES: Record<string, keyof PipelineForm> = {
  name: 'name',
  description: 'description',
  modelroutekey: 'modelRouteKey',
  model_route_key: 'modelRouteKey',
  enabled: 'enabled',
  llmfailurepolicy: 'llmFailurePolicy',
  llm_failure_policy: 'llmFailurePolicy',
  failurepolicy: 'llmFailurePolicy',
  failure_policy: 'llmFailurePolicy',
  defaultmode: 'defaultMode',
  default_mode: 'defaultMode',
  policydefaultmode: 'defaultMode',
  policy_default_mode: 'defaultMode',
  policydefault_mode: 'defaultMode',
  defaultseparatorpreset: 'defaultSeparatorPreset',
  default_separator_preset: 'defaultSeparatorPreset',
  defaultseparator: 'defaultSeparator',
  default_separator: 'defaultSeparator',
  defaultchunksize: 'defaultChunkSize',
  default_chunk_size: 'defaultChunkSize',
  defaultoverlap: 'defaultOverlap',
  default_overlap: 'defaultOverlap',
  defaultparentsize: 'defaultParentSize',
  default_parent_size: 'defaultParentSize',
  chunksizemin: 'chunkSizeMin',
  chunk_size_min: 'chunkSizeMin',
  chunksizemax: 'chunkSizeMax',
  chunk_size_max: 'chunkSizeMax',
  overlapmaxratio: 'overlapMaxPercent',
  overlap_max_ratio: 'overlapMaxPercent',
  parentsizeMin: 'parentSizeMin',
  parentsizemin: 'parentSizeMin',
  parent_size_min: 'parentSizeMin',
  parentsizemax: 'parentSizeMax',
  parent_size_max: 'parentSizeMax',
  separatormaxlength: 'separatorMaxLength',
  separator_max_length: 'separatorMaxLength',
  boundschunksizemin: 'chunkSizeMin',
  bounds_chunk_size_min: 'chunkSizeMin',
  boundschunksizemax: 'chunkSizeMax',
  bounds_chunk_size_max: 'chunkSizeMax',
  boundsoverlapmaxratio: 'overlapMaxPercent',
  bounds_overlap_max_ratio: 'overlapMaxPercent',
  boundsparentsizemin: 'parentSizeMin',
  bounds_parent_size_min: 'parentSizeMin',
  boundsparentsizemax: 'parentSizeMax',
  bounds_parent_size_max: 'parentSizeMax',
  boundsseparatormaxlength: 'separatorMaxLength',
  bounds_separator_max_length: 'separatorMaxLength',
  defaults: 'defaultMode',
  bounds: 'chunkSizeMin',
  policy: 'defaultMode',
  // 后端 canonical 字段路径末段（defaults.parent_size / bounds.chunk_size_min / policy.xxx 等）
  mode: 'defaultMode',
  separator_preset: 'defaultSeparatorPreset',
  separatorpreset: 'defaultSeparatorPreset',
  separator: 'defaultSeparator',
  chunk_size: 'defaultChunkSize',
  overlap: 'defaultOverlap',
  parent_size: 'defaultParentSize',
  allowed_modes: 'defaultMode',
  allowedmodes: 'defaultMode',
  // 清洗策略绑定：canonical policy.clean_config 字段与常见别名
  cleanstrategy: 'cleanStrategy',
  clean_strategy: 'cleanStrategy',
  cleanconfig: 'cleanStrategy',
  clean_config: 'cleanStrategy',
  strategy: 'cleanStrategy',
  strategytype: 'cleanStrategy',
  strategy_type: 'cleanStrategy',
  cleanstrategyid: 'cleanStrategyId',
  clean_strategy_id: 'cleanStrategyId',
  strategyid: 'cleanStrategyId',
  strategy_id: 'cleanStrategyId',
  customrules: 'cleanCustomRules',
  custom_rules: 'cleanCustomRules',
  customrule: 'cleanCustomRules',
  excludepatterns: 'cleanExcludePatterns',
  exclude_patterns: 'cleanExcludePatterns',
  excludepattern: 'cleanExcludePatterns',
}

export function mapPipelineErrorField(field: string): keyof PipelineForm | null {
  const raw = String(field ?? '').trim()
  if (!raw) return null
  const direct = FIELD_ALIASES[raw] ?? FIELD_ALIASES[raw.toLowerCase()]
  if (direct) return direct
  // 先识别 clean_config 组合路径，避免 custom_rules.0.pattern 等末段丢失语义
  if (/clean[_.]?config/i.test(raw)) {
    if (/(strategy[_.]?id|clean[_.]?strategy[_.]?id)/i.test(raw)) return 'cleanStrategyId'
    if (/(custom[_.]?rules?|exclude[_.]?patterns?)/i.test(raw)) {
      return /exclude/i.test(raw) ? 'cleanExcludePatterns' : 'cleanCustomRules'
    }
    if (/strateg/i.test(raw)) return 'cleanStrategy'
  }
  const last = raw.split(/[.[\]/]/).filter(Boolean).pop() ?? raw
  if (last === 'pattern' || last === 'replacement' || last === 'is_regex' || last === 'isRegex') {
    if (/rules?/i.test(raw)) return 'cleanCustomRules'
  }
  return FIELD_ALIASES[last] ?? FIELD_ALIASES[last.toLowerCase()] ?? null
}

export function parseValidationDetails(details: unknown): { fields: Record<string, string>; summary: string } {
  const fields: Record<string, string> = {}
  const parts: string[] = []
  const d = asObj(details)

  const add = (rawField: unknown, rawReason: unknown, allowed?: unknown) => {
    const reason = str(pick(asObj({ v: rawReason }), ['v']), '') || '取值不合法'
    const allowedText = Array.isArray(allowed) && allowed.length ? `（允许：${allowed.map((v) => str(v)).join('、')}）` : ''
    const rawFieldStr = str(rawField)
    const mapped = mapPipelineErrorField(rawFieldStr)
    if (mapped) {
      fields[mapped] = `${reason}${allowedText}`
    }
    parts.push(rawFieldStr ? `${rawFieldStr}: ${reason}${allowedText}` : `${reason}${allowedText}`)
  }

  const detailField = pick(d, ['field', 'path', 'property', 'loc'])
  const allowed = pick(d, ['allowed', 'allowedValues', 'allowed_values'])
  if (detailField !== undefined) {
    const reasonKey = pick(d, ['reason', 'message', 'msg', 'detail'])
    add(detailField, reasonKey, allowed)
  }
  const rawFields = asObj(pick(d, ['fields', 'fieldErrors', 'field_errors', 'errors']))
  for (const [key, value] of Object.entries(rawFields)) {
    const v = asObj(value)
    const reason = typeof value === 'string' ? value : pick(v, ['reason', 'message', 'msg', 'detail']) ?? '取值不合法'
    add(key, reason, pick(v, ['allowed', 'allowedValues', 'allowed_values']))
  }
  const rawErrors = pick(d, ['errors', 'details'])
  if (Array.isArray(rawErrors)) {
    for (const item of rawErrors) {
      const e = asObj(item)
      const field = pick(e, ['field', 'path', 'property', 'loc'])
      if (field === undefined) continue
      add(field, pick(e, ['reason', 'message', 'msg', 'detail']), pick(e, ['allowed', 'allowedValues', 'allowed_values']))
    }
  }
  return { fields, summary: parts.join('；') }
}

/* ---------- 列表/运行/决策归一化 ---------- */
function unwrapList(raw: unknown): unknown[] {
  if (Array.isArray(raw)) return raw
  const o = asObj(raw)
  const candidate = pick(o, ['items', 'rows', 'data', 'list'])
  if (Array.isArray(candidate)) return candidate
  return []
}

export function normalizePipelineList(raw: unknown): AnyObj[] {
  // 列表排序：启用优先、默认模板优先、pipelineId 升序（与后端 enabled DESC, is_default DESC 对齐）
  return unwrapList(raw)
    .map((item) => asObj(item))
    .sort((a, b) => {
      const enabledA = a.enabled === false ? 0 : 1
      const enabledB = b.enabled === false ? 0 : 1
      if (enabledA !== enabledB) return enabledB - enabledA
      const defA = a.isDefault === true || a.is_default === true ? 1 : 0
      const defB = b.isDefault === true || b.is_default === true ? 1 : 0
      if (defA !== defB) return defB - defA
      return num(pick(a, ['pipelineId', 'pipeline_id', 'id']), 0) - num(pick(b, ['pipelineId', 'pipeline_id', 'id']), 0)
    })
}

export function normalizeRunList(raw: unknown): { items: AnyObj[]; total: number } {
  const items = unwrapList(raw).map((item) => asObj(item))
  const o = asObj(raw)
  const total = num(o.total, items.length)
  return { items, total }
}

export function runIdOf(run: unknown): number {
  const r = asObj(run)
  return num(pick(r, ['runId', 'run_id', 'id']), 0)
}

export function normalizeRun(raw: unknown): AnyObj | null {
  if (!raw || typeof raw !== 'object') return null
  const r = asObj(raw)
  if (!runIdOf(r) && !pick(r, ['documentId', 'document_id', 'docVersionId', 'doc_version_id'])) return null
  return r
}

export function runDocumentTitle(run: unknown): string {
  const r = asObj(run)
  return (
    str(pick(r, ['docTitle', 'doc_title', 'documentTitle', 'document_title', 'filename', 'fileName'])) ||
    `文档 #${str(pick(r, ['documentId', 'document_id']), '—')}`
  )
}

export function isRunActive(run: unknown): boolean {
  const r = asObj(run)
  const status = str(r.status).toUpperCase()
  return status === 'RUNNING' || status === 'PENDING' || status === 'QUEUED' || status === 'RETRYING'
}

export function runStatusText(run: unknown): string {
  const r = asObj(run)
  const status = str(r.status).toUpperCase()
  if (PIPELINE_RUN_STATUS_LABELS[status]) return PIPELINE_RUN_STATUS_LABELS[status]
  return status || '未知'
}

export function runStatusTone(run: unknown): 'ok' | 'warning' | 'critical' | 'neutral' {
  const r = asObj(run)
  const status = str(r.status).toUpperCase()
  if (status === 'SUCCEEDED') return 'ok'
  if (status === 'FALLBACK') return 'warning'
  if (status === 'FAILED') return 'critical'
  return 'neutral'
}

export interface PipelineStageItem {
  key: string
  label: string
  state: 'done' | 'active' | 'failed' | 'fallback' | 'pending'
  hint?: string
}

export function normalizeStage(stage: unknown, status?: unknown): PipelineStageKey | null {
  const raw = str(stage).toUpperCase()
  if ((PIPELINE_STAGES as readonly string[]).includes(raw)) return raw as PipelineStageKey
  if (raw === 'PARSING') return 'PARSE'
  if (raw === 'CLEANING') return 'CLEAN'
  if (raw === 'PLANNING' || raw === 'AUTO_CHUNK') return 'PLAN'
  if (raw === 'CHUNKING') return 'CHUNK'
  if (raw === 'INDEXING' || raw === 'VECTORIZING') return 'INDEX'
  if (raw === 'COMPLETED' || raw === 'FINISHED') return 'DONE'
  const st = str(status).toUpperCase()
  if (st === 'SUCCEEDED' || st === 'FALLBACK') return 'DONE'
  return null
}

/** 阶段进度：完成/当前/失败/回退/待处理 */
export function pipelineStageItems(run: unknown): PipelineStageItem[] {
  const r = asObj(run)
  const status = str(r.status).toUpperCase()
  const stage = normalizeStage(pick(r, ['stage', 'currentStage', 'current_stage']), status)
  const currentIndex = stage ? PIPELINE_STAGES.indexOf(stage) : -1
  const failed = status === 'FAILED' || status === 'CANCELED'
  const finished = status === 'SUCCEEDED' || status === 'FALLBACK'
  const fallback = status === 'FALLBACK' || decisionIsFallback(r)

  return PIPELINE_STAGES.map((key, index) => {
    const item: PipelineStageItem = { key, label: PIPELINE_STAGE_LABELS[key] ?? key, state: 'pending' }
    if (finished) {
      item.state = 'done'
      if (fallback && (key === 'PLAN' || key === 'DONE')) item.state = 'fallback'
      return item
    }
    if (failed) {
      if (currentIndex >= 0 && index < currentIndex) item.state = 'done'
      else if (index === currentIndex) item.state = 'failed'
      else if (currentIndex < 0 && index === 0) item.state = 'failed'
      return item
    }
    if (currentIndex >= 0) {
      if (index < currentIndex) item.state = 'done'
      else if (index === currentIndex) item.state = key === 'DONE' ? 'done' : 'active'
    } else if (status === 'RUNNING' && index === 0) {
      item.state = 'done'
      if (index === 0 && PIPELINE_STAGES.length > 1) item.state = 'active'
    }
    return item
  })
}

export interface PipelineAppliedConfig {
  mode: string | null
  separatorPreset: string | null
  separator: string | null
  chunkSize: number | null
  overlap: number | null
  parentSize: number | null
}

export interface PipelineDecisionView {
  present: boolean
  source: string
  fallback: boolean
  fallbackReason: string
  modelRouteKey: string
  modelName: string
  provider: string
  configId: number | null
  mode: string
  separatorPreset: string
  separator: string
  chunkSize: number | null
  overlap: number | null
  parentSize: number | null
  /** 请求模式（LLM 建议/模板请求）；与实际 mode 不同表示发生模式回退 */
  requestedMode: string
  modeFallback: boolean
  modeFallbackReason: string
  appliedConfig: PipelineAppliedConfig
  /** 实际生效清洗配置（canonical policy.clean_config / decision.clean_config）；只保留白名单字段 */
  cleanConfig: PipelineCleanConfig
  cleanFallbackReason: string
  reason: string
  confidence: number | null
  adjustments: string[]
  tokens: number | null
  promptTokens: number | null
  completionTokens: number | null
  latencyMs: number | null
  promptVersion: string
  /** 白名单证据计数，不展示 raw_output / 文档正文 / prompt */
  evidenceSummary: PipelineEvidenceSummary | null
}

export interface PipelineEvidenceSummary {
  docType: string
  totalChars: number | null
  sectionCount: number | null
  sampledSections: number | null
  truncated: boolean | null
}

function normalizeAdjustments(value: unknown): string[] {
  if (!Array.isArray(value)) return strList(value)
  const out: string[] = []
  for (const item of value) {
    if (typeof item === 'string') {
      if (item.trim()) out.push(item.trim())
      continue
    }
    const a = asObj(item)
    // v3 运行时模式回退由独立 adjustments 条目记录（type=mode_runtime_fallback），由模式回退横幅展示，不进入边界收敛列表
    const adjType = str(pick(a, ['type', 'kind'])).toLowerCase()
    if (adjType === 'mode_runtime_fallback' || adjType === 'chunk_adjustment' || adjType === 'mode_fallback') continue
    const field = str(pick(a, ['field', 'key', 'name']))
    const from = pick(a, ['from', 'old', 'oldValue'])
    const to = pick(a, ['to', 'new', 'newValue'])
    const reason = str(pick(a, ['reason', 'message', 'desc']))
    const parts: string[] = []
    if (field) parts.push(field)
    if (from !== undefined && to !== undefined) parts.push(`${str(from)} → ${str(to)}`)
    else if (to !== undefined) parts.push(`→ ${str(to)}`)
    if (reason) parts.push(reason)
    if (parts.length) out.push(parts.join('：'))
  }
  return out
}

function buildEvidenceSummary(evidence: unknown): PipelineEvidenceSummary | null {
  const e = asObj(evidence)
  if (!Object.keys(e).length) return null
  const docType = str(pick(e, ['doc_type', 'docType']))
  const totalChars = pick(e, ['total_chars', 'totalChars'])
  const sectionCount = pick(e, ['section_count', 'sectionCount'])
  const sampled = pick(e, ['sampled_sections', 'sampledSections', 'sampled_count', 'sampledCount'])
  const truncated = pick(e, ['truncated'])
  if (
    docType === '' &&
    totalChars === undefined &&
    sectionCount === undefined &&
    sampled === undefined &&
    truncated === undefined
  ) {
    return null
  }
  return {
    docType,
    totalChars: totalChars !== undefined ? num(totalChars, 0) : null,
    sectionCount: sectionCount !== undefined ? num(sectionCount, 0) : null,
    sampledSections: sampled !== undefined ? num(sampled, 0) : null,
    truncated: truncated !== undefined ? bool(truncated, false) : null,
  }
}

function parseMaybeJson(value: unknown): AnyObj {
  if (typeof value === 'string' && value.trim()) {
    try {
      const parsed = JSON.parse(value) as unknown
      return asObj(parsed)
    } catch {
      return {}
    }
  }
  return asObj(value)
}

export function decisionIsFallback(run: unknown): boolean {
  const r = asObj(run)
  const status = str(r.status).toUpperCase()
  if (status === 'FALLBACK') return true
  const decision = parseMaybeJson(pick(r, ['decision', 'decisionJson', 'decision_json']))
  const inner = asObj(pick(decision, ['decision', 'plan']))
  return bool(pick(decision, ['fallback', 'isFallback', 'is_fallback']), bool(pick(inner, ['fallback', 'isFallback', 'is_fallback']), false))
}

export function buildDecisionView(run: unknown): PipelineDecisionView {
  const r = asObj(run)
  const rawDecision = parseMaybeJson(pick(r, ['decision', 'decisionJson', 'decision_json']))
  const inner = asObj(pick(rawDecision, ['decision', 'plan', 'llm', 'result']))
  const base = Object.keys(inner).length ? { ...rawDecision, ...inner } : rawDecision
  const applied = asObj(
    pick(base, ['appliedConfig', 'applied_config', 'applied', 'effectiveConfig', 'effective_config', 'finalConfig', 'final_config']) ??
      pick(rawDecision, ['appliedConfig', 'applied_config', 'applied', 'effectiveConfig', 'effective_config', 'finalConfig', 'final_config']) ??
      pick(r, ['appliedConfig', 'applied_config']),
  )
  const cfgSource = Object.keys(applied).length ? { ...base, ...applied } : base

  const fallback = decisionIsFallback(r)
  const status = str(r.status).toUpperCase()
  const usage = asObj(pick(base, ['usage', 'tokenUsage', 'token_usage']))
  // 后端 decision.tokens 为 {prompt, completion, total}；也兼容 {promptTokens, completionTokens, totalTokens} 与 usage
  const tokensObj = asObj(pick(base, ['tokens']))
  const promptTokens =
    pick(base, ['promptTokens', 'prompt_tokens']) ??
    pick(tokensObj, ['prompt', 'promptTokens', 'prompt_tokens', 'input', 'inputTokens', 'input_tokens']) ??
    pick(usage, ['promptTokens', 'prompt_tokens', 'inputTokens', 'input_tokens'])
  const completionTokens =
    pick(base, ['completionTokens', 'completion_tokens']) ??
    pick(tokensObj, ['completion', 'completionTokens', 'completion_tokens', 'output', 'outputTokens', 'output_tokens']) ??
    pick(usage, ['completionTokens', 'completion_tokens', 'outputTokens', 'output_tokens'])
  const totalTokenRaw =
    pick(tokensObj, ['total', 'totalTokens', 'total_tokens']) ??
    pick(base, ['totalTokens', 'total_tokens']) ??
    pick(usage, ['totalTokens', 'total_tokens'])
  const tokensScalar = typeof pick(base, ['tokens']) === 'number' ? num(pick(base, ['tokens']), 0) : null
  const promptNum = promptTokens !== undefined ? num(promptTokens, 0) : null
  const completionNum = completionTokens !== undefined ? num(completionTokens, 0) : null
  const tokens =
    tokensScalar !== null
      ? tokensScalar
      : totalTokenRaw !== undefined
        ? num(totalTokenRaw, 0)
        : promptNum !== null || completionNum !== null
          ? (promptNum ?? 0) + (completionNum ?? 0)
          : null
  const confidenceRaw = pick(base, ['confidence', 'score'])
  const configIdRaw = pick(base, ['configId', 'config_id', 'modelConfigId', 'model_config_id'])
  const latencyRaw = pick(base, ['latencyMs', 'latency_ms', 'latency'])
  const adjustments = normalizeAdjustments(
    pick(base, ['adjustments', 'adjustmentNotes', 'adjustment_notes', 'adjustmentsList']),
  )
  const evidenceSummary = buildEvidenceSummary(pick(base, ['evidence']))
  const present =
    Object.keys(base).length > 0 ||
    Object.keys(applied).length > 0 ||
    fallback ||
    status === 'FALLBACK' ||
    Boolean(pick(r, ['fallbackReason', 'fallback_reason']) ?? pick(r, ['decisionJson', 'decision_json']))

  const appliedConfig: PipelineAppliedConfig = {
    mode: str(pick(cfgSource, ['mode']), '').toUpperCase() || null,
    separatorPreset: str(pick(cfgSource, ['separatorPreset', 'separator_preset']), '') || null,
    separator: pick(cfgSource, ['separator']) !== undefined ? str(pick(cfgSource, ['separator'])) : null,
    chunkSize: pick(cfgSource, ['chunkSize', 'chunk_size']) !== undefined ? num(pick(cfgSource, ['chunkSize', 'chunk_size']), 0) : null,
    overlap: pick(cfgSource, ['overlap']) !== undefined ? num(pick(cfgSource, ['overlap']), 0) : null,
    parentSize: pick(cfgSource, ['parentSize', 'parent_size']) !== undefined ? num(pick(cfgSource, ['parentSize', 'parent_size']), 0) : null,
  }

  const requestedRaw = pick(base, ['requestedConfig', 'requested_config', 'requested', 'llmConfig', 'llm_config']) ??
    pick(rawDecision, ['requestedConfig', 'requested_config', 'requested']) ??
    pick(r, ['requestedConfig', 'requested_config'])
  const requestedObj = asObj(requestedRaw)
  const fallbackReason = str(
    pick(base, ['fallbackReason', 'fallback_reason']) ?? pick(r, ['fallbackReason', 'fallback_reason']),
  )
  // v3：运行时模式回退只读取 decision.adjustments 的 mode_runtime_fallback（手工路径读 chunk_adjustment）
  const modeAdjustment =
    extractModeRuntimeFallback(base) ||
    extractModeRuntimeFallback(rawDecision) ||
    extractModeRuntimeFallback(applied) ||
    extractModeRuntimeFallback(r)
  const adjustmentFromMode = modeAdjustment ? modeAdjustment.fromMode.toUpperCase() : ''
  const adjustmentToMode = modeAdjustment ? (modeAdjustment.toMode || 'GENERAL').toUpperCase() : ''
  const requestedMode = (
    adjustmentFromMode ||
    str(
      pick(requestedObj, ['mode', 'requestedMode', 'requested_mode']) ??
        pick(base, ['requestedMode', 'requested_mode', 'llmMode', 'llm_mode']) ??
        pick(r, ['requestedMode', 'requested_mode']),
    )
  ).toUpperCase()
  const actualMode =
    appliedConfig.mode ||
    adjustmentToMode ||
    str(pick(base, ['mode'])).toUpperCase()
  const mismatch = Boolean(requestedMode && actualMode && requestedMode !== actualMode)
  const modeFallback = Boolean(modeAdjustment || mismatch)
  const modeFallbackReason = modeAdjustment
    ? runtimeModeFallbackReason(
        adjustmentFromMode || requestedMode,
        modeAdjustment.reason,
        adjustmentToMode || actualMode || 'GENERAL',
      )
    : mismatch
      ? defaultModeFallbackReason(requestedMode, actualMode)
      : ''

  const cleanSource = pick(applied, ['cleanConfig', 'clean_config', 'clean']) ??
    pick(base, ['cleanConfig', 'clean_config', 'clean']) ??
    pick(rawDecision, ['cleanConfig', 'clean_config']) ??
    pick(r, ['cleanConfig', 'clean_config'])
  const cleanConfig = normalizeCleanConfig(cleanSource ?? {}, undefined)
  const cleanFallbackReason =
    extractCleanFallbackWarning(applied) ||
    extractCleanFallbackWarning(base) ||
    extractCleanFallbackWarning(rawDecision) ||
    extractCleanFallbackWarning(r) ||
    extractCleanFallbackWarning(cleanSource)
  const rawSource = str(
    pick(base, ['source', 'decisionSource', 'decision_source']) ??
      pick(rawDecision, ['source', 'decisionSource', 'decision_source']) ??
      pick(r, ['source', 'decisionSource', 'decision_source']),
  ).toUpperCase()
  const source = rawSource || (fallback ? 'FALLBACK' : present ? 'LLM' : '')

  return {
    present,
    source,
    fallback,
    fallbackReason,
    modelRouteKey: str(
      pick(base, ['modelRouteKey', 'model_route_key', 'routeKey', 'route_key']) ??
        pick(r, ['modelRouteKey', 'model_route_key']),
    ),
    modelName: str(pick(base, ['modelName', 'model_name', 'model', 'actualModel', 'actual_model'])),
    provider: str(pick(base, ['provider', 'providerName', 'provider_name'])),
    configId: configIdRaw !== undefined ? num(configIdRaw, 0) : null,
    mode: str(base.mode).toUpperCase(),
    separatorPreset: str(pick(base, ['separatorPreset', 'separator_preset'])),
    separator: pick(base, ['separator']) !== undefined ? str(pick(base, ['separator'])) : '',
    chunkSize: pick(base, ['chunkSize', 'chunk_size']) !== undefined ? num(pick(base, ['chunkSize', 'chunk_size']), 0) : null,
    overlap: pick(base, ['overlap']) !== undefined ? num(pick(base, ['overlap']), 0) : null,
    parentSize: pick(base, ['parentSize', 'parent_size']) !== undefined ? num(pick(base, ['parentSize', 'parent_size']), 0) : null,
    requestedMode,
    modeFallback,
    modeFallbackReason,
    appliedConfig,
    cleanConfig,
    cleanFallbackReason,
    reason: str(pick(base, ['reason', 'rationale', 'explanation'])),
    confidence: confidenceRaw !== undefined ? num(confidenceRaw, 0) : null,
    adjustments,
    tokens,
    promptTokens: promptNum,
    completionTokens: completionNum,
    latencyMs: latencyRaw !== undefined ? num(latencyRaw, 0) : null,
    promptVersion: str(pick(base, ['promptVersion', 'prompt_version', 'plannerVersion', 'planner_version'])),
    evidenceSummary,
  }
}

/** v3 合同精确的运行时模式回退原因代码（不兼容旧代码；未知代码走模式兜底文案）。 */
const RUNTIME_MODE_FALLBACK_REASON_LABELS: Record<string, string> = {
  heading_structure_unavailable: '文档未检测到可用标题结构',
  qa_structure_unavailable: '未检测到可用问答结构',
  semantic_model_unavailable: '语义分段模型不可用',
  semantic_input_too_short: '语义分段输入内容过短',
  semantic_input_too_long: '语义分段输入内容超出长度上限',
  semantic_budget_exceeded: '语义分段超出字数、调用次数或时长预算',
  semantic_timeout: '语义分段调用超时',
  semantic_no_boundary: '语义分段未识别到可用主题边界',
  semantic_output_too_short: '语义分段输出内容过短',
  semantic_output_expanded: '语义分段输出超出原文范围',
  semantic_invalid_output: '语义分段输出不合法',
  semantic_model_error: '语义分段模型调用失败',
  semantic_layout_missing: '语义分段布局信息缺失',
  semantic_layout_invalid: '语义分段布局信息不可用',
}

export interface PipelineModeRuntimeFallback {
  fromMode: string
  toMode: string
  reason: string
}

function parseModeAdjustment(value: unknown): PipelineModeRuntimeFallback | null {
  const o = asObj(value)
  if (!Object.keys(o).length) return null
  const type = str(pick(o, ['type', 'kind', 'code'])).toLowerCase()
  const from = str(pick(o, ['fromMode', 'from_mode'])).toUpperCase()
  const to = str(pick(o, ['toMode', 'to_mode'])).toUpperCase()
  const reason = str(pick(o, ['reason', 'reasonCode', 'reason_code']))
  const isModeType = type === 'mode_runtime_fallback' || type === 'chunk_adjustment' || type === 'mode_fallback'
  if (!isModeType && !(from && to)) return null
  if (!from && !reason) return null
  return { fromMode: from || 'UNKNOWN', toMode: to || 'GENERAL', reason }
}

/** v3：运行时模式回退读取 decision.adjustments 的 {type:mode_runtime_fallback,from_mode,to_mode,reason}；手工路径读 chunk_adjustment。 */
export function extractModeRuntimeFallback(raw: unknown): PipelineModeRuntimeFallback | null {
  const r = asObj(raw)
  const sources: unknown[] = [
    pick(r, ['adjustments']),
    pick(r, ['chunkAdjustment', 'chunk_adjustment']),
  ]
  for (const source of sources) {
    if (Array.isArray(source)) {
      for (const item of source) {
        const hit = parseModeAdjustment(item)
        if (hit) return hit
      }
    } else if (source !== undefined && source !== null) {
      const hit = parseModeAdjustment(source)
      if (hit) return hit
    }
  }
  return null
}

/** 将后端合同原因代码转为可读中文原因，并拼出实际回退目标。 */
export function runtimeModeFallbackReason(
  fromMode: unknown,
  reasonCode: unknown,
  toMode: unknown,
): string {
  const rawFrom = str(fromMode).toUpperCase()
  const from = rawFrom && rawFrom !== 'UNKNOWN' ? rawFrom : ''
  const to = str(toMode).toUpperCase() || 'GENERAL'
  const toLabel = modeLabel(to)
  const code = str(reasonCode)
  const detail = RUNTIME_MODE_FALLBACK_REASON_LABELS[code]
  if (detail) {
    return from
      ? `${modeLabel(from)}（${from}）运行期回退：${detail}，改用${toLabel}（${to}）`
      : `分段模式运行期回退：${detail}，改用${toLabel}（${to}）`
  }
  if (from && from !== to) return defaultModeFallbackReason(from, to)
  return `分段模式运行期回退，实际采用${toLabel}（${to}）`
}

export function defaultModeFallbackReason(fromMode: unknown, toMode: unknown): string {
  const from = str(fromMode).toUpperCase()
  const to = str(toMode).toUpperCase() || 'GENERAL'
  const toLabel = modeLabel(to)
  if (from === 'HEADING' && to === 'GENERAL') return `文档缺少可用标题结构，回退${toLabel}（${to}）`
  if (from === 'SEMANTIC' && to === 'GENERAL') return `语义分段不可用或未产出可用边界，回退${toLabel}（${to}）`
  if (from === 'QA' && to === 'GENERAL') return `未检测到可用问答结构，回退${toLabel}（${to}）`
  return `${modeLabel(from)}不可用，回退${toLabel}（${to}）`
}

/** 手工上传等无 pipeline decision 的路径：从 chunk_adjustment 生成可读回退提示。 */
export function modeAdjustmentWarning(raw: unknown): string {
  const adj = extractModeRuntimeFallback(raw)
  if (!adj) return ''
  return runtimeModeFallbackReason(adj.fromMode, adj.reason, adj.toMode)
}

/** v3 清洗绑定审计：parse_meta_json.clean_config_binding。 */
function extractCleanBinding(raw: unknown): AnyObj {
  const r = asObj(raw)
  const direct = pick(r, ['cleanConfigBinding', 'clean_config_binding'])
  if (direct !== undefined && direct !== null) return asObj(direct)
  const cfg = asObj(pick(r, ['cleanConfig', 'clean_config']))
  const nested = pick(cfg, ['cleanConfigBinding', 'clean_config_binding'])
  if (nested !== undefined && nested !== null) return asObj(nested)
  return {}
}

function cleanBindingWarning(rawBinding: unknown): string {
  const b = asObj(rawBinding)
  if (!Object.keys(b).length) return ''
  const requested = str(pick(b, ['requestedStrategy', 'requested_strategy'])).toUpperCase()
  const effective =
    str(pick(b, ['effectiveStrategy', 'effective_strategy'])).toUpperCase() || 'STANDARD'
  const strategyId = pick(b, ['strategyId', 'strategy_id'])
  const reason = str(pick(b, ['reason']))
  const flag = pick(b, ['fallback'])
  const fallback =
    flag === true ||
    str(flag).toLowerCase() === 'true' ||
    Boolean(reason) ||
    Boolean(requested && effective && requested !== effective)
  if (!fallback) return ''
  const idText =
    strategyId !== undefined && strategyId !== null && String(strategyId).trim() !== ''
      ? `（ID ${String(strategyId)}）`
      : ''
  const target =
    effective === 'STANDARD'
      ? 'STANDARD 标准清洗'
      : `${cleanStrategyLabel(effective)}（${effective}）`
  const lower = reason.toLowerCase()
  if (lower.includes('disabled') || reason.includes('停用') || reason.includes('禁用')) {
    return `绑定策略${idText}已停用，运行时回退 ${target}`
  }
  if (lower.includes('not_found') || lower.includes('missing') || reason.includes('缺失') || reason.includes('不存在')) {
    return `绑定策略${idText}已缺失，运行时回退 ${target}`
  }
  if (lower.includes('invalid') || reason.includes('无效')) {
    return `绑定策略${idText}配置无效，运行时回退 ${target}`
  }
  if (lower.includes('unresolvable') || lower.includes('unavailable') || reason.includes('无法解析') || reason.includes('不可用')) {
    return `绑定策略${idText}不可用，运行时回退 ${target}`
  }
  return `绑定策略${idText}未生效，运行时回退 ${target}`
}

/** 后端 clean_result.warnings 中的绑定原因代码转为可读中文，不直接展示原始 code。 */
const CLEAN_WARNING_REASON_LABELS: Record<string, string> = {
  strategy_disabled: '绑定策略已停用',
  strategy_missing: '绑定策略已缺失',
  policy_invalid: '绑定策略配置无效',
  strategy_unavailable: '绑定策略不可用',
  strategy_unresolvable: '绑定策略无法解析',
}

export function humanizeCleanWarning(warning: string): string {
  return warning.replace(
    /(原因[：:]\s*)(strategy_disabled|strategy_missing|policy_invalid|strategy_unavailable|strategy_unresolvable)/g,
    (_m, prefix: string, code: string) => `${prefix}${CLEAN_WARNING_REASON_LABELS[code] ?? '绑定策略未生效'}`,
  )
}

function collectCleanWarnings(raw: unknown): string[] {
  const r = asObj(raw)
  const out: string[] = []
  const push = (value: unknown): void => {
    if (!Array.isArray(value)) return
    for (const item of value) {
      const w = str(item).trim()
      if (w) out.push(w)
    }
  }
  push(pick(r, ['warnings']))
  push(pick(asObj(pick(r, ['cleanConfig', 'clean_config'])), ['warnings']))
  return Array.from(new Set(out))
}

function warningFromCleanWarnings(warnings: string[]): string {
  const hit =
    warnings.find(
      (w) =>
        /(回退|fallback|STANDARD)/i.test(w) ||
        /(策略|清洗)[^。；]{0,24}(停用|禁用|缺失|不存在|不可用)/.test(w),
    ) || ''
  return hit ? humanizeCleanWarning(hit) : ''
}

function extractCleanFallbackWarning(raw: unknown): string {
  const r = asObj(raw)
  const bindingWarning = cleanBindingWarning(extractCleanBinding(r))
  if (bindingWarning) return bindingWarning
  const fromWarnings = warningFromCleanWarnings(collectCleanWarnings(r))
  if (fromWarnings) return fromWarnings
  const direct = pick(r, [
    'cleanFallbackReason', 'cleanFallbackWarning', 'cleanWarning', 'fallbackWarning',
  ])
  if (typeof direct === 'string' && direct.trim()) return direct.trim()
  const fb = str(pick(r, ['fallbackReason']))
  if (fb && /清洗|策略|clean|STANDARD/i.test(fb)) return fb
  return ''
}

/** 模板/运行通用清洗配置展示视图（白名单：不包含原始 steps 内容/LLM 输出）。 */
export function buildCleanView(input: unknown, library: PipelineCleanLibraryItem[] = []): PipelineCleanView {
  const src = asObj(input)
  const wrapped =
    pick(src, ['cleanConfig', 'clean_config']) !== undefined ||
    pick(src, ['strategy', 'cleanStrategy', 'clean_strategy']) !== undefined
  const rawClean = wrapped ? pick(src, ['cleanConfig', 'clean_config']) ?? src : undefined
  const present = rawClean !== undefined && rawClean !== null
  const cfg = normalizeCleanConfig(rawClean ?? {})
  const hit = cfg.strategyId !== null
    ? library.find((item) => item.id === cfg.strategyId)
    : cfg.strategyName
      ? library.find((item) => item.name === cfg.strategyName)
      : undefined
  const strategyName = cfg.strategyName || hit?.name || ''
  const stepSummary = cfg.stepSummary || hit?.stepSummary || ''
  const binding = extractCleanBinding(src)
  let fallbackWarning =
    cleanBindingWarning(binding) ||
    warningFromCleanWarnings([
      ...collectCleanWarnings(src),
      ...collectCleanWarnings(rawClean),
    ]) ||
    extractCleanFallbackWarning(rawClean) ||
    extractCleanFallbackWarning(src)
  if (!fallbackWarning && cfg.strategy === 'STRATEGY') {
    if (hit && hit.status !== 'ACTIVE') {
      fallbackWarning = `绑定策略「${hit.name}」已${hit.status === 'DISABLED' ? '停用' : '不可用'}，运行时回退 STANDARD 标准清洗`
    } else if (!hit && cfg.strategyId !== null && library.length) {
      fallbackWarning = '绑定策略已不存在或不可用，运行时回退 STANDARD 标准清洗'
    }
  }
  const strategyLabel = PIPELINE_CLEAN_LABELS[cfg.strategy] ?? cfg.strategy
  let displayText: string
  if (cfg.strategy === 'STRATEGY') {
    displayText = `策略库：${strategyName || '未记录名称'}${stepSummary ? `（${stepSummary}）` : ''}`
  } else if (cfg.strategy === 'CUSTOM') {
    displayText = `自定义规则（替换 ${cfg.customRules.length} 条 · 排除行 ${cfg.excludePatterns.length} 条）`
  } else {
    displayText = strategyLabel
  }
  if (!present) displayText = `${strategyLabel}（历史记录未单独记录，按默认口径）`
  return {
    present,
    strategy: cfg.strategy,
    strategyLabel,
    strategyId: cfg.strategyId,
    strategyName,
    stepSummary,
    customRulesCount: cfg.customRules.length,
    excludePatternsCount: cfg.excludePatterns.length,
    displayText,
    fallbackWarning,
    isFallback: Boolean(fallbackWarning),
  }
}

/** 从运行/决策记录中读取实际生效清洗策略并生成展示视图。 */
export function buildRunCleanView(run: unknown, library: PipelineCleanLibraryItem[] = []): PipelineCleanView {
  const r = asObj(run)
  const rawDecision = parseMaybeJson(pick(r, ['decision', 'decisionJson', 'decision_json']))
  const inner = asObj(pick(rawDecision, ['decision', 'plan', 'llm', 'result']))
  const base = Object.keys(inner).length ? { ...rawDecision, ...inner } : rawDecision
  const applied = asObj(
    pick(base, ['appliedConfig', 'applied_config', 'applied', 'effectiveConfig', 'effective_config', 'finalConfig', 'final_config']) ??
      pick(rawDecision, ['appliedConfig', 'applied_config']) ??
      pick(r, ['appliedConfig', 'applied_config']),
  )
  let cleanRaw = pick(applied, ['cleanConfig', 'clean_config', 'clean']) ??
    pick(base, ['cleanConfig', 'clean_config', 'clean']) ??
    pick(rawDecision, ['cleanConfig', 'clean_config']) ??
    pick(r, ['cleanConfig', 'clean_config', 'clean'])
  if (cleanRaw === undefined && pick(r, ['cleanStrategy', 'clean_strategy', 'strategy']) !== undefined) {
    cleanRaw = {
      strategy: pick(r, ['cleanStrategy', 'clean_strategy', 'strategy']),
      strategyId: pick(r, ['cleanStrategyId', 'clean_strategy_id', 'strategyId', 'strategy_id']),
      strategyName: pick(r, ['cleanStrategyName', 'clean_strategy_name', 'strategyName', 'strategy_name']),
      stepSummary: pick(r, ['cleanStepSummary', 'clean_step_summary', 'stepSummary', 'step_summary']),
      customRules: pick(r, ['customRules', 'custom_rules']),
      excludePatterns: pick(r, ['excludePatterns', 'exclude_patterns']),
    }
  }
  const binding =
    [r, rawDecision, base, applied, cleanRaw]
      .map((item) => extractCleanBinding(item))
      .find((b) => Object.keys(b).length) ?? {}
  const effectiveFromBinding = str(
    pick(binding, ['effectiveStrategy', 'effective_strategy', 'appliedStrategy', 'applied_strategy']),
  ).toUpperCase()
  if (cleanRaw === undefined && effectiveFromBinding) {
    cleanRaw = { strategy: effectiveFromBinding }
  }
  const warnings = Array.from(
    new Set([
      ...collectCleanWarnings(r),
      ...collectCleanWarnings(rawDecision),
      ...collectCleanWarnings(base),
      ...collectCleanWarnings(applied),
      ...collectCleanWarnings(cleanRaw),
    ]),
  )
  const fallbackReason =
    cleanBindingWarning(binding) ||
    warningFromCleanWarnings(warnings) ||
    extractCleanFallbackWarning(cleanRaw)
  return buildCleanView(
    {
      cleanConfig: cleanRaw,
      cleanConfigBinding: binding,
      warnings,
      fallbackReason,
      present: cleanRaw !== undefined && cleanRaw !== null,
    },
    library,
  )
}

export function modeLabel(value: unknown): string {
  const raw = str(value).toUpperCase()
  return PIPELINE_MODE_LABELS[raw] ?? (str(value) || '—')
}

export function modeDescription(value: unknown, options?: PipelineOptions): string {
  const raw = str(value).toUpperCase()
  const hit = options?.modes.find((m) => m.value === raw)
  return hit?.description || DEFAULT_PIPELINE_MODES.find((m) => m.value === raw)?.description || ''
}

export function cleanStrategyLabel(value: unknown): string {
  const raw = str(value).toUpperCase()
  return PIPELINE_CLEAN_LABELS[raw] ?? (str(value) || '—')
}

export function stageLabel(value: unknown): string {
  const raw = str(value)
  return PIPELINE_STAGE_LABELS[raw.toUpperCase()] ?? raw
}

export function formatDuration(startedAt: unknown, finishedAt: unknown, now: number = Date.now()): string {
  const start = Date.parse(str(startedAt))
  if (!Number.isFinite(start)) return '—'
  const end = Date.parse(str(finishedAt))
  const ms = (Number.isFinite(end) ? end : now) - start
  if (ms < 0 || !Number.isFinite(ms)) return '—'
  const sec = Math.round(ms / 1000)
  if (sec < 60) return `${sec} 秒`
  const min = Math.floor(sec / 60)
  return `${min} 分 ${sec % 60} 秒`
}

export function formatTime(value: unknown): string {
  const raw = str(value)
  if (!raw) return '—'
  return raw.replace('T', ' ').slice(0, 19)
}

export interface UploadResultView {
  docId: number | null
  docPublicId: string
  docVersionId: number | null
  runId: number | null
  pipelineId: number | null
  status: string
}

function positiveInt(value: unknown): number | null {
  const n = Number(value)
  return Number.isFinite(n) && n > 0 ? Math.trunc(n) : null
}

/** 上传返回归一化：兼容 {docId,docVersionId,runId,...} 与嵌套 {document:{...},run:{...}} */
export function normalizeUploadResult(raw: unknown): UploadResultView {
  const r = asObj(raw)
  const doc = asObj(pick(r, ['document', 'doc']))
  const run = asObj(pick(r, ['run', 'pipelineRun', 'pipeline_run']))
  return {
    docId: positiveInt(pick(r, ['docId', 'doc_id', 'documentId', 'document_id']) ?? pick(doc, ['docId', 'doc_id', 'documentId', 'document_id'])),
    docPublicId: str(pick(r, ['docPublicId', 'doc_public_id', 'publicId', 'public_id']) ?? pick(doc, ['publicId', 'public_id'])),
    docVersionId: positiveInt(
      pick(r, ['docVersionId', 'doc_version_id', 'versionId', 'version_id']) ??
        pick(doc, ['docVersionId', 'doc_version_id', 'versionId', 'version_id']) ??
        pick(run, ['docVersionId', 'doc_version_id']),
    ),
    runId: positiveInt(pick(r, ['runId', 'run_id', 'pipelineRunId', 'pipeline_run_id']) ?? pick(run, ['runId', 'run_id', 'id'])),
    pipelineId: positiveInt(pick(r, ['pipelineId', 'pipeline_id']) ?? pick(run, ['pipelineId', 'pipeline_id'])),
    status: str(pick(r, ['status', 'docStatus', 'doc_status']) ?? pick(run, ['status'])),
  }
}
