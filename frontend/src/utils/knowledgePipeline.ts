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
}

export const DEFAULT_PIPELINE_MODES: PipelineModeOption[] = [
  { value: 'PARENT_CHILD', label: '父子分段', description: '父段保留上下文，子段用于检索' },
  { value: 'GENERAL', label: '通用分段', description: '按分隔符切成等长片段' },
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
      modes.push({
        value,
        label: str(pick(m, ['label', 'name']), PIPELINE_MODE_LABELS[value] ?? value),
        description: str(pick(m, ['description', 'desc'])),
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

  return { modelRoutes, defaults, bounds, failurePolicies, modes, separatorPresets }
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
  }
  const bounds: PipelineBounds = {
    chunkSizeMin: bound('chunkSizeMin', 'chunk_size_min', options.bounds.chunkSizeMin),
    chunkSizeMax: bound('chunkSizeMax', 'chunk_size_max', options.bounds.chunkSizeMax),
    overlapMaxRatio: bound('overlapMaxRatio', 'overlap_max_ratio', options.bounds.overlapMaxRatio),
    parentSizeMin: bound('parentSizeMin', 'parent_size_min', options.bounds.parentSizeMin),
    parentSizeMax: bound('parentSizeMax', 'parent_size_max', options.bounds.parentSizeMax),
    separatorMaxLength: bound('separatorMaxLength', 'separator_max_length', options.bounds.separatorMaxLength),
  }
  const extra: AnyObj = {}
  for (const [key, value] of Object.entries(p)) {
    if (!KNOWN_POLICY_KEYS.includes(key)) extra[key] = value
  }
  return { defaults, bounds, llmFailurePolicy: defaults.llmFailurePolicy, extra, shape, boundsKey }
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
}

export function mapPipelineErrorField(field: string): keyof PipelineForm | null {
  const raw = String(field ?? '').trim()
  if (!raw) return null
  const direct = FIELD_ALIASES[raw] ?? FIELD_ALIASES[raw.toLowerCase()]
  if (direct) return direct
  const last = raw.split(/[.[\]/]/).filter(Boolean).pop() ?? raw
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
  appliedConfig: PipelineAppliedConfig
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
    mode: str(pick(cfgSource, ['mode']), '') || null,
    separatorPreset: str(pick(cfgSource, ['separatorPreset', 'separator_preset']), '') || null,
    separator: pick(cfgSource, ['separator']) !== undefined ? str(pick(cfgSource, ['separator'])) : null,
    chunkSize: pick(cfgSource, ['chunkSize', 'chunk_size']) !== undefined ? num(pick(cfgSource, ['chunkSize', 'chunk_size']), 0) : null,
    overlap: pick(cfgSource, ['overlap']) !== undefined ? num(pick(cfgSource, ['overlap']), 0) : null,
    parentSize: pick(cfgSource, ['parentSize', 'parent_size']) !== undefined ? num(pick(cfgSource, ['parentSize', 'parent_size']), 0) : null,
  }

  return {
    present,
    fallback,
    fallbackReason: str(pick(base, ['fallbackReason', 'fallback_reason']) ?? pick(r, ['fallbackReason', 'fallback_reason'])),
    modelRouteKey: str(
      pick(base, ['modelRouteKey', 'model_route_key', 'routeKey', 'route_key']) ??
        pick(r, ['modelRouteKey', 'model_route_key']),
    ),
    modelName: str(pick(base, ['modelName', 'model_name', 'model', 'actualModel', 'actual_model'])),
    provider: str(pick(base, ['provider', 'providerName', 'provider_name'])),
    configId: configIdRaw !== undefined ? num(configIdRaw, 0) : null,
    mode: str(base.mode),
    separatorPreset: str(pick(base, ['separatorPreset', 'separator_preset'])),
    separator: pick(base, ['separator']) !== undefined ? str(pick(base, ['separator'])) : '',
    chunkSize: pick(base, ['chunkSize', 'chunk_size']) !== undefined ? num(pick(base, ['chunkSize', 'chunk_size']), 0) : null,
    overlap: pick(base, ['overlap']) !== undefined ? num(pick(base, ['overlap']), 0) : null,
    parentSize: pick(base, ['parentSize', 'parent_size']) !== undefined ? num(pick(base, ['parentSize', 'parent_size']), 0) : null,
    appliedConfig,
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

export function modeLabel(value: unknown): string {
  const raw = str(value)
  return PIPELINE_MODE_LABELS[raw] ?? raw ?? '—'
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
