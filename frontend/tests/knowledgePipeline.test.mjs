import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, existsSync } from 'node:fs'
import {
  buildCleanConfigPayload,
  buildCleanView,
  buildDecisionView,
  buildPipelinePayload,
  buildRunCleanView,
  cleanStrategyLabel,
  humanizeCleanWarning,
  decisionIsFallback,
  defaultModeFallbackReason,
  DEFAULT_FAILURE_POLICIES,
  extractPipelinePolicy,
  formatDuration,
  hydratePipelineForm,
  isRunActive,
  mapPipelineErrorField,
  modeAdjustmentWarning,
  modeDescription,
  modeLabel,
  modelRouteSelectOptions,
  normalizeCleanConfig,
  normalizeCleanStrategyLibrary,
  normalizePipelineList,
  normalizePipelineOptions,
  normalizePipelinePolicy,
  normalizeRunList,
  normalizeUploadResult,
  parseValidationDetails,
  pipelineStageItems,
  runDocumentTitle,
  runIdOf,
  runStatusText,
  runStatusTone,
  stageLabel,
  validatePipelineForm,
} from '../src/utils/knowledgePipeline.ts'

const DEFAULT_OPTIONS = normalizePipelineOptions({
  modelRoutes: [
    { routeKey: 'chat.default', label: '默认对话', modelName: 'qwen-plus', provider: 'dashscope' },
    { routeKey: 'chat.strong', label: '强模型', modelName: 'qwen-max', provider: 'dashscope' },
  ],
})

function validForm(patch = {}) {
  return {
    ...hydratePipelineForm(null, DEFAULT_OPTIONS),
    name: '默认知识流水线',
    ...patch,
  }
}

test('options: 归一化 camel/snake 字段、模型路由与内置兜底', () => {
  const options = normalizePipelineOptions({
    model_routes: [
      { route_key: 'chat.default', label: '默认对话', model_name: 'qwen-plus', provider: 'dashscope' },
      { route_key: null, label: '平台默认' },
    ],
    defaults: {
      default_mode: 'PARENT_CHILD',
      default_separator_preset: 'PARAGRAPH',
      default_separator: '\n\n',
      default_chunk_size: 256,
      default_overlap: 16,
      default_parent_size: 768,
      llm_failure_policy: 'FALLBACK',
    },
    bounds: {
      chunk_size_min: 32,
      chunk_size_max: 2048,
      overlap_max_ratio: 0.4,
      parent_size_min: 128,
      parent_size_max: 4096,
      separator_max_length: 6,
    },
    llm_failure_policies: [{ value: 'FAIL', label: '失败终止' }],
    modes: [{ value: 'GENERAL', label: '通用分段' }],
    separator_presets: [{ value: 'LINE', label: '按换行', separator: '\n' }],
  })
  assert.equal(options.modelRoutes.length, 2)
  assert.equal(options.modelRoutes[0].routeKey, 'chat.default')
  assert.equal(options.modelRoutes[0].modelName, 'qwen-plus')
  assert.equal(options.defaults.chunkSize, 256)
  assert.equal(options.defaults.overlap, 16)
  assert.equal(options.defaults.parentSize, 768)
  assert.equal(options.bounds.chunkSizeMax, 2048)
  assert.equal(options.bounds.overlapMaxRatio, 0.4)
  assert.equal(options.bounds.separatorMaxLength, 6)
  // 后端未给 FALLBACK 选项时前端补上，保证默认策略可用
  assert.ok(options.failurePolicies.some((p) => p.value === 'FALLBACK'))
  assert.equal(options.modes.length, 1)
  assert.equal(options.separatorPresets[0].separator, '\n')

  const fallback = normalizePipelineOptions(null)
  assert.equal(fallback.defaults.mode, 'PARENT_CHILD')
  assert.equal(fallback.defaults.separator, '\n\n')
  assert.equal(fallback.bounds.chunkSizeMin, 32)
  assert.ok(fallback.modes.length >= 2)
  assert.ok(fallback.separatorPresets.length >= 2)

  const routes = modelRouteSelectOptions(options)
  assert.equal(routes[0].routeKey, null)
  assert.equal(routes[0].label, '平台默认对话路由')
  // 已有 null 路由不重复展示
  assert.equal(routes.filter((r) => r.routeKey === null).length, 1)
  assert.equal(routes[1].routeKey, 'chat.default')
})

test('options: 兼容后端当前 options 形态（limits/defaults.chunk_config/仅 FALLBACK）', () => {
  const options = normalizePipelineOptions({
    model_routes: [{ route_key: null, label: '平台默认' }],
    modes: [{ value: 'GENERAL', label: '通用分段' }, { value: 'PARENT_CHILD', label: '父子分段' }],
    separator_presets: [{ value: 'PARAGRAPH', label: '按段落（空行）', separator: '\n\n' }],
    defaults: {
      chunk_config: { mode: 'PARENT_CHILD', separator_preset: 'PARAGRAPH', separator: '\n\n', chunk_size: 128, overlap: 0, parent_size: 512 },
      fallback_config: { mode: 'PARENT_CHILD', separator_preset: 'PARAGRAPH', separator: '\n\n', chunk_size: 128, overlap: 0, parent_size: 512 },
    },
    limits: {
      chunk_size_min: 32,
      chunk_size_max: 4096,
      overlap_max_ratio: 0.5,
      separator_max_length: 8,
      parent_size_max: 32768,
      policy: { chunk_size_min: [32, 4096], chunk_size_max: [32, 4096], parent_size_max: [32, 32768] },
    },
    policy_defaults: { allowed_modes: ['GENERAL', 'PARENT_CHILD'], chunk_size_min: 32, llm_failure_policy: 'FALLBACK' },
    failure_policies: [
      { value: 'FALLBACK', label: '回退默认机械分段' },
      { value: 'FAIL', label: '规划失败则终止文档' },
    ],
  })
  assert.equal(options.defaults.mode, 'PARENT_CHILD')
  assert.equal(options.defaults.chunkSize, 128)
  assert.equal(options.defaults.parentSize, 512)
  assert.equal(options.defaults.llmFailurePolicy, 'FALLBACK')
  assert.equal(options.bounds.chunkSizeMin, 32)
  assert.equal(options.bounds.parentSizeMax, 32768)
  assert.equal(options.bounds.parentSizeMin, 32)
  assert.equal(options.bounds.separatorMaxLength, 8)
  // MVP 仅 FALLBACK，FAIL 选项不暴露
  assert.deepEqual(options.failurePolicies.map((p) => p.value), ['FALLBACK'])
})

test('policy: 兼容扁平 default_* 与嵌套 defaults，并保留未知字段', () => {
  const flat = normalizePipelinePolicy(
    {
      default_mode: 'GENERAL',
      default_separator_preset: 'LINE',
      default_separator: '\n',
      default_chunk_size: 200,
      default_overlap: 10,
      default_parent_size: 600,
      llm_failure_policy: 'FAIL',
      bounds: { chunk_size_min: 20, chunk_size_max: 1000 },
      customFlag: true,
    },
    DEFAULT_OPTIONS,
  )
  assert.equal(flat.shape, 'flat')
  assert.equal(flat.defaults.mode, 'GENERAL')
  assert.equal(flat.defaults.chunkSize, 200)
  assert.equal(flat.llmFailurePolicy, 'FAIL')
  assert.equal(flat.bounds.chunkSizeMin, 20)
  assert.equal(flat.bounds.parentSizeMax, DEFAULT_OPTIONS.bounds.parentSizeMax)
  assert.deepEqual(flat.extra, { customFlag: true })

  const nested = normalizePipelinePolicy(
    {
      defaults: {
        mode: 'PARENT_CHILD',
        separatorPreset: 'PARAGRAPH',
        separator: '\n\n',
        chunkSize: 128,
        overlap: 0,
        parentSize: 512,
      },
      llmFailurePolicy: 'FALLBACK',
      limits: { chunkSizeMin: 16, chunkSizeMax: 512, overlapMaxRatio: 0.25 },
      extraNote: 'keep',
    },
    DEFAULT_OPTIONS,
  )
  assert.equal(nested.shape, 'nested')
  assert.equal(nested.boundsKey, 'limits')
  assert.equal(nested.bounds.chunkSizeMin, 16)
  assert.equal(nested.bounds.overlapMaxRatio, 0.25)
  assert.equal(nested.llmFailurePolicy, 'FALLBACK')
  assert.deepEqual(nested.extra, { extraNote: 'keep' })

  // 后端当前 planner policy 形态：读取映射到边界/默认值，保存时不把 planner 键原样带回
  const planner = normalizePipelinePolicy(
    {
      allowed_modes: ['PARENT_CHILD', 'GENERAL'],
      chunk_size_min: 64,
      chunk_size_max: 2048,
      parent_size_max: 16384,
      overlap_max_ratio: 0.3,
      separator_max_length: 4,
      max_input_chars: 8000,
      sample_max_sections: 20,
      section_sample_chars: 300,
    },
    DEFAULT_OPTIONS,
  )
  assert.equal(planner.defaults.mode, 'PARENT_CHILD')
  assert.equal(planner.defaults.chunkSize, DEFAULT_OPTIONS.defaults.chunkSize)
  assert.deepEqual(planner.bounds, {
    chunkSizeMin: 64,
    chunkSizeMax: 2048,
    overlapMaxRatio: 0.3,
    parentSizeMin: 32,
    parentSizeMax: 16384,
    separatorMaxLength: 4,
  })
  assert.deepEqual(planner.extra, {})
  const canonicalPayload = buildPipelinePayload(validForm({ name: '规范化' }), DEFAULT_OPTIONS, planner, 2)
  assert.equal(canonicalPayload.policy.defaultMode, 'PARENT_CHILD')
  assert.equal(canonicalPayload.policy.chunkSizeMin, undefined)
  assert.equal(canonicalPayload.policy.allowed_modes, undefined)
  assert.equal(canonicalPayload.policy.max_input_chars, undefined)
  assert.equal(canonicalPayload.policy.defaults, undefined)
  assert.equal(canonicalPayload.policy.bounds.chunkSizeMin, 32)
  assert.equal(canonicalPayload.policy.llmFailurePolicy, 'FALLBACK')

  // 后端 014e544 最终响应：nested canonical（客户端 camel 化后）→ 读取正确、保存仍为 nested 且字段齐全
  const finalResponsePolicy = normalizePipelinePolicy(
    {
      allowedModes: ['PARENT_CHILD', 'GENERAL'],
      defaults: {
        mode: 'PARENT_CHILD',
        separatorPreset: 'PARAGRAPH',
        separator: '\n\n',
        chunkSize: 128,
        overlap: 0,
        parentSize: 512,
      },
      bounds: {
        chunkSizeMin: 32,
        chunkSizeMax: 4096,
        parentSizeMin: 32,
        parentSizeMax: 32768,
        overlapMaxRatio: 0.5,
        separatorMaxLength: 8,
      },
      llmFailurePolicy: 'FALLBACK',
      maxInputChars: 8000,
      sampleMaxSections: 20,
      sectionSampleChars: 300,
    },
    DEFAULT_OPTIONS,
  )
  assert.equal(finalResponsePolicy.shape, 'nested')
  assert.deepEqual(finalResponsePolicy.bounds, {
    chunkSizeMin: 32,
    chunkSizeMax: 4096,
    overlapMaxRatio: 0.5,
    parentSizeMin: 32,
    parentSizeMax: 32768,
    separatorMaxLength: 8,
  })
  assert.deepEqual(finalResponsePolicy.extra, {})
  const finalPayload = buildPipelinePayload(
    validForm({ name: '最终契约', defaultMode: 'PARENT_CHILD', defaultChunkSize: '128', defaultOverlap: '0', defaultParentSize: '512' }),
    DEFAULT_OPTIONS,
    finalResponsePolicy,
    3,
  )
  assert.equal(finalPayload.expectedRevision, 3)
  assert.equal(finalPayload.policy.defaults.chunkSize, 128)
  assert.equal(finalPayload.policy.defaults.parentSize, 512)
  assert.deepEqual(finalPayload.policy.defaults, {
    mode: 'PARENT_CHILD',
    separatorPreset: 'PARAGRAPH',
    separator: '\n\n',
    chunkSize: 128,
    overlap: 0,
    parentSize: 512,
  })
  assert.equal(finalPayload.policy.llmFailurePolicy, 'FALLBACK')
  assert.equal(finalPayload.policy.bounds.parentSizeMin, 32)
  assert.equal(finalPayload.policy.bounds.parentSizeMax, 32768)
  assert.equal(finalPayload.policy.bounds.overlapMaxRatio, 0.5)
  assert.equal(finalPayload.policy.bounds.separatorMaxLength, 8)
  assert.equal(finalPayload.policy.policySchemaVersion, 2)
  assert.deepEqual(finalPayload.policy.allowedModes, ['PARENT_CHILD', 'GENERAL'])
})

test('hydrate: 空模板使用选项默认值；已有模板回填字段与边界百分比', () => {
  const empty = hydratePipelineForm(null, DEFAULT_OPTIONS)
  assert.equal(empty.name, '')
  assert.equal(empty.enabled, true)
  assert.equal(empty.modelRouteKey, '')
  assert.equal(empty.defaultMode, 'PARENT_CHILD')
  assert.equal(empty.defaultChunkSize, '128')
  assert.equal(empty.overlapMaxPercent, '50')
  assert.equal(empty.chunkSizeMin, '32')

  const existing = {
    pipelineId: 3,
    name: '强模型详细模板',
    description: '测试描述',
    enabled: false,
    modelRouteKey: 'chat.strong',
    revision: 7,
    policyJson: {
      defaultMode: 'GENERAL',
      defaultSeparatorPreset: 'CUSTOM',
      defaultSeparator: '||',
      defaultChunkSize: 300,
      defaultOverlap: 30,
      defaultParentSize: 900,
      llmFailurePolicy: 'FAIL',
      bounds: { chunkSizeMin: 10, chunkSizeMax: 500, overlapMaxRatio: 0.2, parentSizeMin: 100, parentSizeMax: 1200, separatorMaxLength: 4 },
    },
  }
  const form = hydratePipelineForm(existing, DEFAULT_OPTIONS)
  assert.equal(form.name, '强模型详细模板')
  assert.equal(form.enabled, false)
  assert.equal(form.isDefault, false)
  assert.equal(hydratePipelineForm({ ...existing, isDefault: true }, DEFAULT_OPTIONS).isDefault, true)
  assert.equal(form.modelRouteKey, 'chat.strong')
  assert.equal(form.defaultMode, 'GENERAL')
  assert.equal(form.defaultSeparatorPreset, 'CUSTOM')
  assert.equal(form.defaultSeparator, '||')
  assert.equal(form.defaultChunkSize, '300')
  assert.equal(form.defaultParentSize, '900')
  // MVP 仅 FALLBACK：旧数据中的 FAIL 回填时收敛为受支持策略
  assert.equal(form.llmFailurePolicy, 'FALLBACK')
  assert.equal(form.overlapMaxPercent, '20')
  assert.equal(form.separatorMaxLength, '4')
  assert.deepEqual(extractPipelinePolicy({ policy: { a: 1 } }), { a: 1 })
  assert.deepEqual(extractPipelinePolicy({ policy_json: '{"a":2}' }), '{"a":2}')
})

test('validate: 覆盖名称、模式、路由、分隔符与边界/重叠/父子约束', () => {
  assert.deepEqual(validatePipelineForm(validForm(), DEFAULT_OPTIONS), {})

  const empty = validatePipelineForm(validForm({ name: '   ' }), DEFAULT_OPTIONS)
  assert.ok(empty.name)

  const badMode = validatePipelineForm(validForm({ defaultMode: 'UNKNOWN' }), DEFAULT_OPTIONS)
  assert.ok(badMode.defaultMode)

  const badRoute = validatePipelineForm(validForm({ modelRouteKey: 'chat.missing' }), DEFAULT_OPTIONS)
  assert.ok(badRoute.modelRouteKey)
  // 空字符串 = 平台默认，不报错
  assert.equal(validatePipelineForm(validForm({ modelRouteKey: '' }), DEFAULT_OPTIONS).modelRouteKey, undefined)

  const badBounds = validatePipelineForm(
    validForm({ chunkSizeMin: '100', chunkSizeMax: '50' }),
    DEFAULT_OPTIONS,
  )
  assert.ok(badBounds.chunkSizeMin)

  const defaultOut = validatePipelineForm(
    validForm({ defaultChunkSize: '5000', chunkSizeMax: '4096' }),
    DEFAULT_OPTIONS,
  )
  assert.ok(defaultOut.defaultChunkSize)

  // 不再要求 parent_size >= chunk_size（父段由模板兜底带入，范围 32–32768），但必须在边界内
  assert.equal(
    validatePipelineForm(
      validForm({ defaultMode: 'PARENT_CHILD', defaultChunkSize: '512', defaultParentSize: '512' }),
      DEFAULT_OPTIONS,
    ).defaultParentSize,
    undefined,
  )
  const parentTooSmall = validatePipelineForm(
    validForm({ defaultParentSize: '16', parentSizeMin: '32' }),
    DEFAULT_OPTIONS,
  )
  assert.ok(parentTooSmall.defaultParentSize)
  const parentTooBig = validatePipelineForm(
    validForm({ defaultParentSize: '40000', parentSizeMax: '32768' }),
    DEFAULT_OPTIONS,
  )
  assert.ok(parentTooBig.defaultParentSize)

  // 后端最终约束：PARENT_CHILD 下 parent_size >= chunk_size
  const parentLtChunk = validatePipelineForm(
    validForm({ defaultMode: 'PARENT_CHILD', defaultChunkSize: '512', defaultParentSize: '256' }),
    DEFAULT_OPTIONS,
  )
  assert.ok(parentLtChunk.defaultParentSize)
  assert.equal(
    validatePipelineForm(
      validForm({ defaultMode: 'GENERAL', defaultChunkSize: '512', defaultParentSize: '256' }),
      DEFAULT_OPTIONS,
    ).defaultParentSize,
    undefined,
  )
  // 后端边界：chunk 32–4096、parent 32–32768、overlap ≤ 50%、分段符长度 ≤ 8
  assert.ok(validatePipelineForm(validForm({ chunkSizeMin: '16' }), DEFAULT_OPTIONS).chunkSizeMin)
  assert.ok(validatePipelineForm(validForm({ chunkSizeMax: '5000', defaultChunkSize: '128' }), DEFAULT_OPTIONS).chunkSizeMax)
  assert.ok(validatePipelineForm(validForm({ parentSizeMin: '16' }), DEFAULT_OPTIONS).parentSizeMin)
  assert.ok(validatePipelineForm(validForm({ overlapMaxPercent: '60' }), DEFAULT_OPTIONS).overlapMaxPercent)
  assert.ok(validatePipelineForm(validForm({ separatorMaxLength: '9' }), DEFAULT_OPTIONS).separatorMaxLength)

  const overlapTooBig = validatePipelineForm(
    validForm({ defaultChunkSize: '100', overlapMaxPercent: '20', defaultOverlap: '30' }),
    DEFAULT_OPTIONS,
  )
  assert.ok(overlapTooBig.defaultOverlap)

  const overlapNegative = validatePipelineForm(validForm({ defaultOverlap: '-1' }), DEFAULT_OPTIONS)
  assert.ok(overlapNegative.defaultOverlap)

  const badPct = validatePipelineForm(validForm({ overlapMaxPercent: '120' }), DEFAULT_OPTIONS)
  assert.ok(badPct.overlapMaxPercent)

  const nonInt = validatePipelineForm(validForm({ defaultChunkSize: '12.5' }), DEFAULT_OPTIONS)
  assert.ok(nonInt.defaultChunkSize)

  const customEmpty = validatePipelineForm(
    validForm({ defaultSeparatorPreset: 'CUSTOM', defaultSeparator: '' }),
    DEFAULT_OPTIONS,
  )
  assert.ok(customEmpty.defaultSeparator)

  const tooLong = validatePipelineForm(
    validForm({ defaultSeparatorPreset: 'CUSTOM', defaultSeparator: '123456789', separatorMaxLength: '4' }),
    DEFAULT_OPTIONS,
  )
  assert.ok(tooLong.defaultSeparator)

  const badFailure = validatePipelineForm(validForm({ llmFailurePolicy: 'NOPE' }), DEFAULT_OPTIONS)
  assert.ok(badFailure.llmFailurePolicy)
})

test('payload: 生成 camelCase 请求体（序列化自动转 snake）、按原 shape 回写策略并携带 expected_revision', () => {
  const options = DEFAULT_OPTIONS
  const flatPolicy = normalizePipelinePolicy({ default_mode: 'GENERAL', extraFlag: 1 }, options)
  const form = validForm({
    name: '  默认知识流水线  ',
    description: '',
    modelRouteKey: '',
    enabled: true,
    isDefault: true,
    defaultMode: 'GENERAL',
    defaultSeparatorPreset: 'LINE',
    defaultSeparator: '\n',
    defaultChunkSize: '256',
    defaultOverlap: '16',
    defaultParentSize: '768',
    llmFailurePolicy: 'FALLBACK',
    chunkSizeMin: '32',
    chunkSizeMax: '2048',
    overlapMaxPercent: '25',
    parentSizeMin: '64',
    parentSizeMax: '2048',
    separatorMaxLength: '8',
  })
  const payload = buildPipelinePayload(form, options, flatPolicy, 5)
  assert.equal(payload.name, '默认知识流水线')
  assert.equal(payload.description, null)
  assert.equal(payload.modelRouteKey, null)
  assert.equal(payload.isDefault, true)
  assert.equal(payload.expectedRevision, 5)
  assert.equal(payload.policy.defaultMode, 'GENERAL')
  assert.equal(payload.policy.defaultSeparatorPreset, 'LINE')
  assert.equal(payload.policy.defaultChunkSize, 256)
  assert.equal(payload.policy.defaultOverlap, 16)
  assert.equal(payload.policy.defaultParentSize, 768)
  assert.equal(payload.policy.llmFailurePolicy, 'FALLBACK')
  assert.equal(payload.policy.extraFlag, 1)
  assert.deepEqual(payload.policy.bounds, {
    chunkSizeMin: 32,
    chunkSizeMax: 2048,
    overlapMaxRatio: 0.25,
    parentSizeMin: 64,
    parentSizeMax: 2048,
    separatorMaxLength: 8,
  })
  assert.equal(payload.policy.defaults, undefined)

  const nestedPolicy = normalizePipelinePolicy({ defaults: { mode: 'PARENT_CHILD' } }, options)
  const nestedPayload = buildPipelinePayload(
    validForm({ name: '嵌套', modelRouteKey: 'chat.strong' }),
    options,
    nestedPolicy,
  )
  assert.equal(nestedPayload.expectedRevision, undefined)
  assert.equal(nestedPayload.isDefault, false)
  assert.equal(nestedPayload.modelRouteKey, 'chat.strong')
  assert.equal(nestedPayload.policy.defaults.mode, 'PARENT_CHILD')
  assert.equal(nestedPayload.policy.defaultMode, undefined)
  assert.equal(nestedPayload.policy.bounds.chunkSizeMin, 32)

  assert.throws(() => buildPipelinePayload(validForm({ name: '' }), options, flatPolicy, 1), /名称/)
})

test('error mapping: COMMON-0422 字段路径（policy/bounds/default_*）映射到表单字段', () => {
  assert.equal(mapPipelineErrorField('name'), 'name')
  assert.equal(mapPipelineErrorField('policy.default_mode'), 'defaultMode')
  assert.equal(mapPipelineErrorField('policy.default_chunk_size'), 'defaultChunkSize')
  assert.equal(mapPipelineErrorField('bounds.overlap_max_ratio'), 'overlapMaxPercent')
  assert.equal(mapPipelineErrorField('policy.bounds.parent_size_max'), 'parentSizeMax')
  assert.equal(mapPipelineErrorField('defaults.parent_size'), 'defaultParentSize')
  assert.equal(mapPipelineErrorField('default.chunk_size'), 'defaultChunkSize')
  assert.equal(mapPipelineErrorField('defaults.separator'), 'defaultSeparator')
  assert.equal(mapPipelineErrorField('bounds.chunk_size_min'), 'chunkSizeMin')
  assert.equal(mapPipelineErrorField('bounds.parent_size_min'), 'parentSizeMin')
  assert.equal(mapPipelineErrorField('llm_failure_policy'), 'llmFailurePolicy')
  assert.equal(mapPipelineErrorField('model_route_key'), 'modelRouteKey')
  assert.equal(mapPipelineErrorField('unknown'), null)

  const parsed = parseValidationDetails({
    field: 'policy.default_mode',
    reason: '取值不在允许范围内',
    allowed: ['GENERAL', 'PARENT_CHILD'],
  })
  assert.ok(parsed.fields.defaultMode.includes('取值不在允许范围内'))
  assert.ok(parsed.fields.defaultMode.includes('GENERAL'))
  assert.ok(parsed.summary.includes('policy.default_mode'))

  const multi = parseValidationDetails({
    fields: {
      'policy.default_chunk_size': { reason: '必须 < 128', allowed: [32, 64] },
      'policy.bounds.overlap_max_ratio': '必须 <= 1',
      name: '名称重复',
    },
  })
  assert.equal(multi.fields.defaultChunkSize, '必须 < 128（允许：32、64）')
  assert.equal(multi.fields.overlapMaxPercent, '必须 <= 1')
  assert.equal(multi.fields.name, '名称重复')

  const arr = parseValidationDetails({
    errors: [{ loc: 'policy.bounds.chunk_size_min', msg: '过小' }],
  })
  assert.equal(arr.fields.chunkSizeMin, '过小')
})

test('runs/stages: 状态、阶段进度、回退与失败定位', () => {
  const running = { runId: 1, status: 'RUNNING', stage: 'PLAN' }
  assert.equal(runIdOf(running), 1)
  assert.equal(isRunActive(running), true)
  assert.equal(runStatusText(running), '处理中')
  assert.equal(runStatusTone(running), 'neutral')
  const runningStages = pipelineStageItems(running)
  assert.deepEqual(
    runningStages.map((s) => s.state),
    ['done', 'done', 'done', 'active', 'pending', 'pending', 'pending'],
  )
  assert.equal(runningStages.map((s) => s.label).join('→'), '上传→解析→清洗→LLM 规划→切分→索引→完成')

  const failed = { runId: 2, status: 'FAILED', stage: 'CHUNK' }
  assert.equal(runStatusTone(failed), 'critical')
  assert.equal(runStatusText(failed), '失败')
  assert.deepEqual(
    pipelineStageItems(failed).map((s) => s.state),
    ['done', 'done', 'done', 'done', 'failed', 'pending', 'pending'],
  )
  assert.equal(isRunActive(failed), false)

  const succeeded = {
    runId: 3,
    status: 'SUCCEEDED',
    stage: 'DONE',
    decision: { fallback: false, mode: 'GENERAL', reason: '结构规范' },
  }
  assert.deepEqual(
    pipelineStageItems(succeeded).map((s) => s.state),
    ['done', 'done', 'done', 'done', 'done', 'done', 'done'],
  )
  assert.equal(runStatusTone(succeeded), 'ok')

  const fallback = {
    runId: 4,
    status: 'FALLBACK',
    stage: 'DONE',
    decisionJson: JSON.stringify({ fallback: true, fallback_reason: '模型超时' }),
  }
  assert.equal(decisionIsFallback(fallback), true)
  assert.equal(runStatusText(fallback), '已回退完成')
  assert.equal(runStatusTone(fallback), 'warning')
  const fbStages = pipelineStageItems(fallback)
  assert.equal(fbStages.find((s) => s.key === 'PLAN').state, 'fallback')
  assert.equal(fbStages.find((s) => s.key === 'DONE').state, 'fallback')
  assert.equal(stageLabel('PLAN'), 'LLM 规划')
  assert.equal(modeLabel('PARENT_CHILD'), '父子分段')

  const canceled = { runId: 5, status: 'CANCELED', stage: 'UPLOAD' }
  assert.equal(runStatusText(canceled), '已取消')
  assert.equal(isRunActive(canceled), false)

  assert.equal(runDocumentTitle({ documentId: 9, docTitle: '巡检手册.pdf' }), '巡检手册.pdf')
  assert.equal(runDocumentTitle({ documentId: 9 }), '文档 #9')
  assert.equal(formatDuration('2026-01-01T00:00:00Z', '2026-01-01T00:01:05Z'), '1 分 5 秒')
})

test('decision: 解析对象/字符串 decisionJson、appliedConfig 覆盖、tokens 与 fallback', () => {
  const run = {
    runId: 10,
    status: 'SUCCEEDED',
    modelRouteKey: 'chat.default',
    // 对齐后端 planner.py decision_json 真实结构（snake_case、tokens 嵌套对象、adjustments 为对象数组）
    decisionJson: JSON.stringify({
      prompt_version: 'knowledge_pipeline_planner_v1',
      fallback: false,
      fallback_reason: null,
      route_key: 'chat.default',
      model_name: 'qwen-plus',
      config_id: 12,
      tokens: { prompt: 200, completion: 121, total: 321 },
      usage: { prompt_tokens: 200, completion_tokens: 121, total_tokens: 321 },
      latency_ms: 850,
      reason: '文档为多级标题手册，适合父子分段',
      confidence: 0.92,
      adjustments: [
        { field: 'chunk_size', from: 4096, to: 1024, reason: 'clamp' },
        { field: 'separator', from: 'x', to: 'y', reason: 'preset_separator_applied' },
        'overlap 自动收敛到 0',
      ],
      applied_config: {
        mode: 'PARENT_CHILD',
        separator_preset: 'PARAGRAPH',
        separator: '\n\n',
        chunk_size: 256,
        overlap: 16,
        parent_size: 768,
      },
      requested_config: { chunk_size: 4096 },
      evidence: {
        doc_type: 'PDF',
        total_chars: 1000,
        section_count: 12,
        sampled_sections: 5,
        truncated: false,
        raw_output: 'SECRET_RAW_LLM_OUTPUT',
        summary: { text: 'SECRET_DOC_BODY' },
      },
    }),
  }
  const view = buildDecisionView(run)
  assert.equal(view.present, true)
  assert.equal(view.fallback, false)
  assert.equal(view.modelRouteKey, 'chat.default')
  assert.equal(view.modelName, 'qwen-plus')
  assert.equal(view.provider, '')
  assert.equal(view.configId, 12)
  assert.equal(view.reason, '文档为多级标题手册，适合父子分段')
  assert.equal(view.confidence, 0.92)
  assert.equal(view.tokens, 321)
  assert.equal(view.promptTokens, 200)
  assert.equal(view.completionTokens, 121)
  assert.equal(view.latencyMs, 850)
  assert.equal(view.promptVersion, 'knowledge_pipeline_planner_v1')
  assert.deepEqual(view.adjustments, [
    'chunk_size：4096 → 1024：clamp',
    'separator：x → y：preset_separator_applied',
    'overlap 自动收敛到 0',
  ])
  // 实际生效配置优先于 LLM 原始建议
  assert.equal(view.appliedConfig.chunkSize, 256)
  assert.equal(view.appliedConfig.overlap, 16)
  assert.equal(view.appliedConfig.parentSize, 768)
  assert.equal(view.appliedConfig.mode, 'PARENT_CHILD')
  // 证据仅保留白名单计数，不泄露 raw_output/正文/提示词
  assert.deepEqual(view.evidenceSummary, {
    docType: 'PDF',
    totalChars: 1000,
    sectionCount: 12,
    sampledSections: 5,
    truncated: false,
  })
  assert.equal(JSON.stringify(view).includes('SECRET'), false)
  assert.equal('evidence' in view, false)

  const fromRun = buildDecisionView({
    runId: 11,
    status: 'FALLBACK',
    fallbackReason: 'LLM 输出非法 JSON',
    decision: { mode: 'PARENT_CHILD', separator_preset: 'PARAGRAPH', separator: '\n\n', chunk_size: 128, overlap: 0, parent_size: 512 },
  })
  assert.equal(fromRun.present, true)
  assert.equal(fromRun.fallback, true)
  assert.equal(fromRun.fallbackReason, 'LLM 输出非法 JSON')
  assert.equal(fromRun.mode, 'PARENT_CHILD')
  assert.equal(fromRun.appliedConfig.chunkSize, 128)

  const pending = buildDecisionView({ runId: 12, status: 'RUNNING', stage: 'PARSE' })
  assert.equal(pending.present, false)
  assert.equal(pending.fallback, false)
})

test('list/upload: 列表与上传返回兼容数组、分页与嵌套对象', () => {
  assert.equal(normalizePipelineList([{ pipelineId: 1 }, { pipelineId: 2 }]).length, 2)
  assert.equal(normalizePipelineList({ items: [{ pipelineId: 1 }], total: 1 }).length, 1)
  // 模板列表排序：启用优先、isDefault 优先、pipelineId 升序
  const sorted = normalizePipelineList({
    data: [
      { pipeline_id: 3, enabled: true, is_default: false },
      { pipeline_id: 4, enabled: false, is_default: true },
      { pipeline_id: 2, enabled: true, is_default: true },
      { pipeline_id: 1, enabled: true, is_default: false },
    ],
  })
  assert.deepEqual(sorted.map((p) => p.pipelineId ?? p.pipeline_id), [2, 1, 3, 4])
  // 本地默认失败策略仅 FALLBACK（FAIL 已隐藏/过滤）
  assert.deepEqual(DEFAULT_FAILURE_POLICIES.map((p) => p.value), ['FALLBACK'])
  assert.equal(normalizeRunList([{ runId: 1 }]).total, 1)
  const paged = normalizeRunList({ items: [{ runId: 1 }, { runId: 2 }], total: 9 })
  assert.equal(paged.items.length, 2)
  assert.equal(paged.total, 9)

  const direct = normalizeUploadResult({
    docId: 5,
    docPublicId: 'doc_x',
    docVersionId: 7,
    runId: 9,
    pipelineId: 1,
    status: 'RUNNING',
  })
  assert.deepEqual(direct, {
    docId: 5,
    docPublicId: 'doc_x',
    docVersionId: 7,
    runId: 9,
    pipelineId: 1,
    status: 'RUNNING',
  })
  const nested = normalizeUploadResult({
    document: { doc_id: 6, public_id: 'doc_y', doc_version_id: 8 },
    run: { run_id: 10, pipeline_id: 2, status: 'RUNNING' },
  })
  assert.equal(nested.docId, 6)
  assert.equal(nested.docVersionId, 8)
  assert.equal(nested.runId, 10)
  assert.equal(nested.pipelineId, 2)
  const empty = normalizeUploadResult({})
  assert.equal(empty.runId, null)
  assert.equal(empty.docId, null)
})

test('phase2 options：清洗策略库/内置策略选项与 HEADING/SEMANTIC/QA 模式适配', () => {
  const options = normalizePipelineOptions({
    modes: [
      { value: 'GENERAL', label: '通用分段' },
      { value: 'PARENT_CHILD', label: '父子分段' },
      { value: 'HEADING', label: '按标题' },
      { value: 'SEMANTIC', label: '按语义', description: '按语义相关性切分' },
      { value: 'QA', label: '按问答' },
    ],
    allowed_modes: ['PARENT_CHILD', 'GENERAL', 'HEADING', 'SEMANTIC', 'QA'],
    defaults: {
      mode: 'PARENT_CHILD',
      separator_preset: 'PARAGRAPH',
      separator: '\n\n',
      chunk_size: 128,
      overlap: 0,
      parent_size: 512,
      default_clean_strategy: 'STANDARD',
    },
    clean_strategies: [
      { id: 7, name: '合同清洗', step_summary: '基础归一化 → 排除页眉', status: 'ACTIVE', revision: 3 },
      { clean_strategy_id: 8, name: '旧策略', step_summary: 'HTML/Markdown 清理', status: 'DISABLED', revision: 1 },
    ],
  })
  assert.equal(options.defaults.mode, 'PARENT_CHILD')
  assert.equal(options.defaults.separator, '\n\n')
  assert.equal(options.defaults.chunkSize, 128)
  assert.equal(options.defaults.overlap, 0)
  assert.equal(options.defaults.parentSize, 512)
  assert.equal(options.defaults.cleanStrategy, 'STANDARD')
  assert.deepEqual(options.modes.map((m) => m.value), ['GENERAL', 'PARENT_CHILD', 'HEADING', 'SEMANTIC', 'QA'])
  assert.equal(options.allowedModes.length, 5)
  assert.equal(modeLabel('HEADING'), '按标题')
  assert.equal(modeLabel('semantic'), '按语义')
  assert.equal(modeLabel('QA'), '按问答')
  assert.ok(modeDescription('SEMANTIC', options).includes('语义'))
  assert.ok(modeDescription('QA', options).length > 0)
  assert.equal(cleanStrategyLabel('STRATEGY'), '自定义策略库')
  assert.equal(options.cleanLibrary.length, 2)
  assert.deepEqual(options.cleanLibrary[0], {
    id: 7,
    name: '合同清洗',
    description: '',
    stepSummary: '基础归一化 → 排除页眉',
    status: 'ACTIVE',
    revision: 3,
  })
  assert.equal(options.cleanLibrary[1].id, 8)
  assert.equal(options.cleanLibrary[1].status, 'DISABLED')
  // 内置五种清洗策略选项始终可用（后端 clean_options 仅返回四种内置时补 STRATEGY）
  assert.deepEqual(options.cleanStrategyOptions.map((o) => o.value), ['NONE', 'BASIC', 'STANDARD', 'CUSTOM', 'STRATEGY'])

  // 兼容：options 里 cleanStrategies 仍是旧内置 {value,label,desc} 列表；策略库可回退 /clean-strategies 响应
  const compat = normalizePipelineOptions({
    cleanStrategies: [
      { value: 'NONE', label: '不清洗', desc: '原文入库' },
      { value: 'STANDARD', label: '标准清洗（推荐）', desc: '标准' },
    ],
  })
  assert.deepEqual(compat.cleanStrategyOptions.map((o) => o.value), ['NONE', 'STANDARD', 'BASIC', 'CUSTOM', 'STRATEGY'])
  assert.equal(compat.cleanLibrary.length, 0)
  const fromEndpoint = normalizeCleanStrategyLibrary({
    items: [
      { clean_strategy_id: 7, name: '合同清洗', step_summary: '基础归一化 → 排除页眉', status: 'ACTIVE', revision: 2 },
    ],
  })
  assert.equal(fromEndpoint[0].stepSummary, '基础归一化 → 排除页眉')

  // 未返回 modes 时本地兜底包含新候选模式，但默认参数保持不变
  const local = normalizePipelineOptions(null)
  assert.ok(local.modes.some((m) => m.value === 'HEADING'))
  assert.ok(local.modes.some((m) => m.value === 'SEMANTIC'))
  assert.ok(local.modes.some((m) => m.value === 'QA'))
  assert.equal(local.defaults.mode, 'PARENT_CHILD')
  assert.equal(local.defaults.parentSize, 512)

  // 后端当前 options 形态：clean_strategies 为 {builtin, strategies, default}，defaults 带 clean_strategy/clean_config
  const backend = normalizePipelineOptions({
    clean_strategies: {
      builtin: [
        { value: 'NONE', label: '不清洗', description: '保留解析原文' },
        { value: 'BASIC', label: '基础清洗', description: '去噪' },
        { value: 'STANDARD', label: '标准清洗', description: '推荐默认' },
        { value: 'CUSTOM', label: '自定义规则', description: '自主规则' },
      ],
      strategies: [
        {
          id: 7,
          strategy_id: 7,
          clean_strategy_id: 7,
          value: 'STRATEGY',
          name: '合同清洗',
          label: '合同清洗',
          description: '合同',
          step_summary: '基础归一化 → 排除页眉',
          revision: 3,
          llm_failure_policy: 'FALLBACK',
        },
      ],
      default: { strategy: 'STANDARD' },
    },
    clean_config: { strategy: 'STANDARD' },
    defaults: {
      mode: 'PARENT_CHILD',
      clean_config: { strategy: 'STANDARD' },
      clean_strategy: 'STANDARD',
    },
    clean_strategy_options: [
      { value: 'NONE', label: '不清洗（后端）', description: '保留解析原文' },
    ],
  })
  assert.equal(backend.defaults.cleanStrategy, 'STANDARD')
  assert.equal(backend.cleanLibrary.length, 1)
  assert.equal(backend.cleanLibrary[0].id, 7)
  assert.equal(backend.cleanLibrary[0].name, '合同清洗')
  assert.equal(backend.cleanLibrary[0].stepSummary, '基础归一化 → 排除页眉')
  assert.equal(backend.cleanLibrary[0].status, 'ACTIVE')
  assert.equal(backend.cleanLibrary[0].revision, 3)
  assert.equal(backend.cleanStrategyOptions.find((o) => o.value === 'NONE')?.label, '不清洗（后端）')
  assert.equal(backend.cleanStrategyOptions.find((o) => o.value === 'STRATEGY')?.label, '自定义策略库')

  // v3 options：policy_schema_version=2、clean_config_default 与 clean_strategies 默认模板开箱 5 模式
  const v3 = normalizePipelineOptions({
    policy_schema_version: 2,
    modes: [
      { value: 'GENERAL', label: '通用分段' },
      { value: 'PARENT_CHILD', label: '父子分段' },
      { value: 'HEADING', label: '按标题分段' },
      { value: 'SEMANTIC', label: '按语义分段' },
      { value: 'QA', label: '按问答分段' },
    ],
    clean_config_default: { strategy: 'STANDARD' },
    clean_strategies: {
      builtin: [{ value: 'STANDARD', label: '标准清洗' }],
      strategies: [
        { id: 7, strategy_id: 7, name: '合同清洗', step_summary: '基础归一化 → 排除页眉', revision: 3 },
      ],
      default: { strategy: 'STANDARD' },
    },
  })
  assert.equal(v3.defaults.cleanStrategy, 'STANDARD')
  assert.equal(v3.defaults.mode, 'PARENT_CHILD')
  assert.deepEqual(v3.modes.map((m) => m.value), ['GENERAL', 'PARENT_CHILD', 'HEADING', 'SEMANTIC', 'QA'])
  assert.equal(v3.cleanLibrary.length, 1)
  assert.equal(v3.cleanLibrary[0].status, 'ACTIVE')
  // clean_config_default 也接受字符串形式
  const v3String = normalizePipelineOptions({ clean_config_default: 'standard' })
  assert.equal(v3String.defaults.cleanStrategy, 'STANDARD')
})

test('phase2 clean_config：hydrate/validate/payload/0422 字段映射（内置、CUSTOM、STRATEGY 与禁用回退）', () => {
  const baseOptions = normalizePipelineOptions({
    modes: [
      { value: 'GENERAL', label: '通用分段' },
      { value: 'PARENT_CHILD', label: '父子分段' },
      { value: 'HEADING', label: '按标题' },
      { value: 'SEMANTIC', label: '按语义' },
      { value: 'QA', label: '按问答' },
    ],
    clean_strategies: [
      { id: 7, name: '合同清洗', step_summary: '基础归一化 → 排除页眉', status: 'ACTIVE', revision: 3 },
      { id: 8, name: '旧策略', step_summary: 'HTML/Markdown 清理', status: 'DISABLED', revision: 1 },
    ],
  })
  const formWith = (patch = {}) => ({ ...hydratePipelineForm(null, baseOptions), name: '清洗模板', ...patch })

  // 默认新模板绑定 STANDARD
  const empty = hydratePipelineForm(null, baseOptions)
  assert.equal(empty.cleanStrategy, 'STANDARD')
  assert.equal(empty.cleanStrategyId, null)
  assert.deepEqual(empty.cleanCustomRules, [])
  assert.equal(empty.cleanExcludePatterns, '')
  assert.equal(validatePipelineForm(formWith(), baseOptions).cleanStrategy, undefined)

  // canonical policy.clean_config（camel/snake）读取与 payload 回写
  const existing = {
    pipelineId: 9,
    name: '合同模板',
    revision: 4,
    policy: {
      allowedModes: ['PARENT_CHILD', 'GENERAL'],
      defaults: { mode: 'HEADING', separatorPreset: 'PARAGRAPH', separator: '\n\n', chunkSize: 128, overlap: 0, parentSize: 512 },
      bounds: { chunkSizeMin: 32, chunkSizeMax: 4096, overlapMaxRatio: 0.5, parentSizeMin: 32, parentSizeMax: 32768, separatorMaxLength: 8 },
      llmFailurePolicy: 'FALLBACK',
      cleanConfig: {
        strategy: 'STRATEGY',
        strategyId: 7,
        strategyName: '合同清洗',
        stepSummary: '基础归一化 → 排除页眉',
        steps: [{ type: 'NORMALIZE' }, { type: 'EXCLUDE_LINES' }],
        llmFailurePolicy: 'FALLBACK',
      },
    },
  }
  const policy = normalizePipelinePolicy(extractPipelinePolicy(existing), baseOptions)
  assert.equal(policy.cleanConfig.strategy, 'STRATEGY')
  assert.equal(policy.cleanConfig.strategyId, 7)
  assert.equal(policy.cleanConfig.strategyName, '合同清洗')
  assert.equal(policy.cleanConfig.stepSummary, '基础归一化 → 排除页眉')
  const strategyForm = hydratePipelineForm(existing, baseOptions)
  assert.equal(strategyForm.cleanStrategy, 'STRATEGY')
  assert.equal(strategyForm.cleanStrategyId, 7)
  assert.equal(strategyForm.defaultMode, 'HEADING')
  assert.deepEqual(validatePipelineForm(strategyForm, baseOptions), {})
  const strategyPayload = buildPipelinePayload(strategyForm, baseOptions, policy, 4)
  // v3：模板读写固定 policy_schema_version=2
  assert.equal(strategyPayload.policy.policySchemaVersion, 2)
  // 与后端 normalize_pipeline_clean_config 严格对齐：STRATEGY 只携带 strategy + strategyId
  assert.deepEqual(strategyPayload.policy.cleanConfig, { strategy: 'STRATEGY', strategyId: 7 })
  // 选中新 mode 且旧 allowedModes 不含该 mode 时补充，避免后端 allowed_modes 0422
  assert.ok(strategyPayload.policy.allowedModes.includes('HEADING'))
  assert.ok(strategyPayload.policy.allowedModes.includes('PARENT_CHILD'))

  // 后端扁平 snake clean_config 亦可读取
  const flatPolicy = normalizePipelinePolicy(
    {
      defaults: { mode: 'GENERAL', separatorPreset: 'PARAGRAPH', separator: '\n\n', chunkSize: 128, overlap: 0, parentSize: 512 },
      llmFailurePolicy: 'FALLBACK',
      clean_config: { strategy: 'CUSTOM', custom_rules: [{ pattern: '\\s+', replacement: ' ', is_regex: true }], exclude_patterns: ['^目录$'] },
    },
    baseOptions,
  )
  assert.equal(flatPolicy.cleanConfig.strategy, 'CUSTOM')
  assert.equal(flatPolicy.cleanConfig.customRules[0].pattern, '\\s+')
  assert.equal(flatPolicy.cleanConfig.customRules[0].isRegex, true)
  assert.deepEqual(flatPolicy.cleanConfig.excludePatterns, ['^目录$'])

  // STRATEGY 校验：未选/不存在/已停用均字段级报错
  assert.ok(validatePipelineForm(formWith({ cleanStrategy: 'STRATEGY', cleanStrategyId: null }), baseOptions).cleanStrategyId)
  assert.ok(validatePipelineForm(formWith({ cleanStrategy: 'STRATEGY', cleanStrategyId: 999 }), baseOptions).cleanStrategyId)
  const disabledErr = validatePipelineForm(formWith({ cleanStrategy: 'STRATEGY', cleanStrategyId: 8 }), baseOptions).cleanStrategyId
  assert.ok(disabledErr && disabledErr.includes('已停用'))
  assert.ok(validatePipelineForm(formWith({ cleanStrategy: 'MAGIC' }), baseOptions).cleanStrategy)

  // CUSTOM：规则与排除行序列化、非法正则字段级报错
  const customForm = formWith({
    cleanStrategy: 'CUSTOM',
    cleanCustomRules: [
      { pattern: '\\s+', replacement: ' ', isRegex: true },
      { pattern: '广告', replacement: '', isRegex: false },
      { pattern: '   ', replacement: '', isRegex: true },
    ],
    cleanExcludePatterns: '^目录$, ^附录',
  })
  assert.deepEqual(validatePipelineForm(customForm, baseOptions), {})
  const customPayload = buildPipelinePayload(customForm, baseOptions, null)
  assert.deepEqual(customPayload.policy.cleanConfig, {
    strategy: 'CUSTOM',
    customRules: [
      { pattern: '\\s+', replacement: ' ', isRegex: true },
      { pattern: '广告', replacement: '', isRegex: false },
    ],
    excludePatterns: ['^目录$', '^附录'],
  })
  // NONE/BASIC/STANDARD 只发 strategy（携带其它字段会被后端 0422 拒绝）
  assert.deepEqual(buildPipelinePayload(formWith({ cleanStrategy: 'STANDARD' }), baseOptions, null).policy.cleanConfig, {
    strategy: 'STANDARD',
  })
  assert.deepEqual(buildPipelinePayload(formWith({ cleanStrategy: 'NONE' }), baseOptions, null).policy.cleanConfig, {
    strategy: 'NONE',
  })
  // 自定义规则/排除行与后端一致的边界校验
  assert.ok(
    validatePipelineForm(
      formWith({
        cleanStrategy: 'CUSTOM',
        cleanCustomRules: [{ pattern: 'a'.repeat(513), replacement: '' }],
      }),
      baseOptions,
    ).cleanCustomRules,
  )
  assert.ok(
    validatePipelineForm(
      formWith({
        cleanStrategy: 'CUSTOM',
        cleanCustomRules: [{ pattern: 'a', replacement: 'b'.repeat(513) }],
      }),
      baseOptions,
    ).cleanCustomRules,
  )
  assert.ok(
    validatePipelineForm(
      formWith({
        cleanStrategy: 'CUSTOM',
        cleanExcludePatterns: Array.from({ length: 101 }, (_, i) => `行${i}`).join(','),
      }),
      baseOptions,
    ).cleanExcludePatterns,
  )
  assert.ok(
    validatePipelineForm(formWith({ cleanStrategy: 'CUSTOM', cleanCustomRules: [{ pattern: '[', replacement: '' }] }), baseOptions).cleanCustomRules,
  )
  assert.ok(
    validatePipelineForm(formWith({ cleanStrategy: 'CUSTOM', cleanExcludePatterns: '[' }), baseOptions).cleanExcludePatterns,
  )

  // 0422 canonical 路径映射到字段
  assert.equal(mapPipelineErrorField('policy.clean_config.strategy'), 'cleanStrategy')
  assert.equal(mapPipelineErrorField('policy.clean_config.strategy_id'), 'cleanStrategyId')
  assert.equal(mapPipelineErrorField('policy.clean_config.custom_rules.0.pattern'), 'cleanCustomRules')
  assert.equal(mapPipelineErrorField('policy.clean_config.exclude_patterns.0'), 'cleanExcludePatterns')
  assert.equal(mapPipelineErrorField('cleanConfig.strategy'), 'cleanStrategy')
  const parsed = parseValidationDetails({
    errors: [
      { field: 'policy.clean_config.strategy', reason: '不支持的清洗策略' },
      { field: 'policy.clean_config.strategy_id', reason: '策略不存在' },
    ],
  })
  assert.equal(parsed.fields.cleanStrategy, '不支持的清洗策略')
  assert.equal(parsed.fields.cleanStrategyId, '策略不存在')
  // 直接构造 canonical clean config 归一化
  assert.equal(normalizeCleanConfig({ strategy: 'STRATEGY', strategy_id: 7 }).strategyId, 7)
  const existingClean = policy.cleanConfig
  assert.equal(buildCleanConfigPayload(customForm, baseOptions, existingClean).strategy, 'CUSTOM')
})

test('phase2 v3 run/decision：adjustments 回退原因、semantic_layout 不泄露、清洗绑定与告警', () => {
  const library = normalizeCleanStrategyLibrary([
    { id: 7, name: '合同清洗', step_summary: '基础归一化 → 排除页眉', status: 'ACTIVE', revision: 3 },
    { id: 8, name: '旧策略', step_summary: 'HTML/Markdown 清理', status: 'DISABLED', revision: 1 },
  ])

  // v3：run SUCCEEDED，仅 decision.adjustments 记录 mode_runtime_fallback；requested_config 不参与判断
  const headingRun = {
    runId: 21,
    status: 'SUCCEEDED',
    decision: {
      source: 'LLM',
      fallback: false,
      adjustments: [
        {
          type: 'mode_runtime_fallback',
          from_mode: 'HEADING',
          to_mode: 'GENERAL',
          reason: 'heading_structure_unavailable',
        },
      ],
      applied_config: { mode: 'GENERAL', separator_preset: 'PARAGRAPH', separator: '\n\n', chunk_size: 128, overlap: 0, parent_size: 512 },
      clean_config: { strategy: 'STRATEGY', strategy_id: 7, strategy_name: '合同清洗', step_summary: '基础归一化 → 排除页眉' },
      evidence: { doc_type: 'MD', section_count: 3, raw_output: 'SECRET_RAW', summary: 'SECRET_BODY' },
    },
  }
  const headingView = buildDecisionView(headingRun)
  assert.equal(headingView.appliedConfig.mode, 'GENERAL')
  assert.equal(headingView.requestedMode, 'HEADING')
  assert.equal(headingView.modeFallback, true)
  assert.ok(headingView.modeFallbackReason.includes('标题'))
  assert.ok(headingView.modeFallbackReason.includes('GENERAL'))
  assert.ok(!headingView.modeFallbackReason.includes('heading_structure_unavailable'))
  // mode_runtime_fallback 不进入边界收敛调整列表
  assert.deepEqual(headingView.adjustments, [])
  assert.equal(headingView.cleanConfig.strategy, 'STRATEGY')
  assert.equal(headingView.cleanConfig.strategyId, 7)
  assert.equal(headingView.cleanConfig.strategyName, '合同清洗')
  assert.equal(JSON.stringify(headingView).includes('SECRET'), false)

  // QA 无问答结构 → GENERAL
  const qaRun = {
    runId: 27,
    status: 'SUCCEEDED',
    decision: {
      fallback: false,
      adjustments: [{ type: 'mode_runtime_fallback', from_mode: 'QA', to_mode: 'GENERAL', reason: 'qa_structure_unavailable' }],
      applied_config: { mode: 'GENERAL', chunk_size: 128 },
    },
  }
  const qaView = buildDecisionView(qaRun)
  assert.equal(qaView.modeFallback, true)
  assert.ok(qaView.modeFallbackReason.includes('问答'))
  assert.ok(qaView.modeFallbackReason.includes('GENERAL'))
  assert.equal(qaView.requestedMode, 'QA')

  // SEMANTIC 成功写 semantic_layout：前端只展示模式，不泄露 raw/布局内容
  const semanticOk = buildDecisionView({
    status: 'SUCCEEDED',
    decision: {
      source: 'LLM',
      fallback: false,
      requested_config: { mode: 'SEMANTIC' },
      applied_config: { mode: 'SEMANTIC', chunk_size: 128 },
      semantic_layout: { raw: 'SECRET_LAYOUT', chunks: ['SECRET_RAW'] },
    },
  })
  assert.equal(semanticOk.modeFallback, false)
  assert.equal(semanticOk.appliedConfig.mode, 'SEMANTIC')
  assert.equal(JSON.stringify(semanticOk).includes('SECRET'), false)

  // 合同精确 reason 代码逐项映射中文，不暴露原始 code
  const reasonCases = {
    heading_structure_unavailable: ['HEADING', '标题'],
    qa_structure_unavailable: ['QA', '问答'],
    semantic_model_unavailable: ['SEMANTIC', '模型'],
    semantic_input_too_short: ['SEMANTIC', '过短'],
    semantic_input_too_long: ['SEMANTIC', '长度'],
    semantic_budget_exceeded: ['SEMANTIC', '预算'],
    semantic_timeout: ['SEMANTIC', '超时'],
    semantic_no_boundary: ['SEMANTIC', '边界'],
    semantic_output_too_short: ['SEMANTIC', '过短'],
    semantic_output_expanded: ['SEMANTIC', '原文'],
    semantic_invalid_output: ['SEMANTIC', '不合法'],
    semantic_model_error: ['SEMANTIC', '调用失败'],
    semantic_layout_missing: ['SEMANTIC', '布局'],
    semantic_layout_invalid: ['SEMANTIC', '布局'],
  }
  for (const [code, [fromMode, keyword]] of Object.entries(reasonCases)) {
    const view = buildDecisionView({
      status: 'SUCCEEDED',
      decision: {
        adjustments: [{ type: 'mode_runtime_fallback', from_mode: fromMode, to_mode: 'GENERAL', reason: code }],
        applied_config: { mode: 'GENERAL', chunk_size: 128 },
      },
    })
    assert.equal(view.modeFallback, true, code)
    assert.ok(view.modeFallbackReason.includes(keyword), code)
    assert.ok(view.modeFallbackReason.includes('GENERAL'), code)
    assert.ok(!view.modeFallbackReason.includes(code), code)
  }
  assert.ok(defaultModeFallbackReason('HEADING', 'GENERAL').includes('标题'))
  assert.ok(defaultModeFallbackReason('SEMANTIC', 'GENERAL').includes('语义'))
  assert.ok(defaultModeFallbackReason('QA', 'GENERAL').includes('问答'))

  // 非回退：HEADING 实际生效
  const headingOk = buildDecisionView({
    status: 'SUCCEEDED',
    decision: { requested_config: { mode: 'HEADING' }, applied_config: { mode: 'HEADING', chunk_size: 128 } },
  })
  assert.equal(headingOk.modeFallback, false)
  assert.equal(headingOk.appliedConfig.mode, 'HEADING')
  assert.equal(modeLabel(headingOk.appliedConfig.mode), '按标题')

  // 手工上传路径：parse_meta_json.chunk_adjustment（无 decision）
  const manualAdjustment = {
    chunk_adjustment: { type: 'mode_runtime_fallback', from_mode: 'QA', to_mode: 'GENERAL', reason: 'qa_structure_unavailable' },
    applied_config: { mode: 'GENERAL', chunk_size: 128 },
  }
  assert.ok(modeAdjustmentWarning(manualAdjustment).includes('问答'))
  assert.ok(modeAdjustmentWarning(manualAdjustment).includes('GENERAL'))
  const manualView = buildDecisionView({ status: 'SUCCEEDED', ...manualAdjustment })
  assert.equal(manualView.modeFallback, true)
  assert.ok(manualView.modeFallbackReason.includes('问答'))

  // v3 清洗回退审计：parse_meta_json.clean_config_binding（非旧 clean_config_fallback）
  const bindingFallbackView = buildRunCleanView(
    {
      runId: 26,
      status: 'SUCCEEDED',
      clean_config: { strategy: 'STANDARD' },
      clean_config_binding: {
        source: 'PIPELINE',
        pipeline_id: 3,
        requested_strategy: 'STRATEGY',
        strategy_id: 8,
        effective_strategy: 'STANDARD',
        fallback: true,
        reason: 'strategy_disabled',
        resolved_at: '2026-12-24T02:00:00+08:00',
      },
    },
    library,
  )
  assert.equal(bindingFallbackView.isFallback, true)
  assert.ok(bindingFallbackView.fallbackWarning.includes('停用'))
  assert.ok(bindingFallbackView.fallbackWarning.includes('STANDARD'))
  assert.ok(bindingFallbackView.fallbackWarning.includes('8'))
  assert.equal(bindingFallbackView.strategy, 'STANDARD')

  // clean-config 响应直接携带 cleanConfigBinding 亦可展示
  const responseBindingView = buildCleanView(
    {
      docVersionId: 11,
      status: 'READY',
      cleanConfig: { strategy: 'STANDARD' },
      cleanConfigBinding: {
        source: 'PIPELINE',
        pipeline_id: 3,
        requested_strategy: 'STRATEGY',
        strategy_id: 8,
        effective_strategy: 'STANDARD',
        fallback: true,
        reason: 'strategy_missing',
      },
    },
    library,
  )
  assert.equal(responseBindingView.isFallback, true)
  assert.ok(responseBindingView.fallbackWarning.includes('缺失'))
  assert.ok(responseBindingView.fallbackWarning.includes('STANDARD'))

  // clean_result.warnings 中的回退告警
  const warningsView = buildCleanView(
    { strategy: 'STANDARD', warnings: ['绑定策略已停用，已回退 STANDARD 标准清洗'] },
    library,
  )
  assert.equal(warningsView.isFallback, true)
  assert.ok(warningsView.fallbackWarning.includes('STANDARD'))

  // 后端实际快照告警文案：原因代码转为可读中文，不暴露 strategy_disabled
  const backendWarningsView = buildCleanView(
    {
      docVersionId: 12,
      status: 'READY',
      cleanConfig: { strategy: 'STANDARD' },
      warnings: ['清洗策略不可用，已确定性回退 STANDARD（原因：strategy_disabled）'],
    },
    library,
  )
  assert.equal(backendWarningsView.isFallback, true)
  assert.ok(backendWarningsView.fallbackWarning.includes('STANDARD'))
  assert.ok(backendWarningsView.fallbackWarning.includes('停用'))
  assert.ok(!backendWarningsView.fallbackWarning.includes('strategy_disabled'))
  assert.ok(
    humanizeCleanWarning('清洗策略不可用，已确定性回退 STANDARD（原因：policy_invalid）').includes('配置无效'),
  )

  // 后端 binding reason=policy_invalid 的文案
  const invalidBindingView = buildCleanView(
    {
      cleanConfig: { strategy: 'STANDARD' },
      cleanConfigBinding: {
        source: 'PIPELINE',
        requested_strategy: 'CUSTOM',
        effective_strategy: 'STANDARD',
        fallback: true,
        reason: 'policy_invalid',
      },
    },
    library,
  )
  assert.equal(invalidBindingView.isFallback, true)
  assert.ok(invalidBindingView.fallbackWarning.includes('配置无效'))
  assert.ok(invalidBindingView.fallbackWarning.includes('STANDARD'))

  // 非回退绑定：fallback=false 且策略一致，不产生告警
  const bindingOkView = buildRunCleanView(
    {
      runId: 28,
      status: 'SUCCEEDED',
      clean_config: { strategy: 'STRATEGY', strategy_id: 7, strategy_name: '合同清洗' },
      clean_config_binding: {
        requested_strategy: 'STRATEGY',
        strategy_id: 7,
        effective_strategy: 'STRATEGY',
        fallback: false,
        reason: null,
      },
    },
    library,
  )
  assert.equal(bindingOkView.isFallback, false)
  assert.equal(bindingOkView.fallbackWarning, '')

  // 旧字段 clean_config_fallback 不再作为回退依据（v3 只认 clean_config_binding/warnings）
  const legacyMetaView = buildRunCleanView(
    {
      runId: 29,
      status: 'SUCCEEDED',
      clean_config: { strategy: 'STANDARD' },
      clean_config_fallback: {
        runtime_fallback: true,
        runtime_fallback_reason: 'strategy_disabled',
        runtime_fallback_from_strategy_id: 8,
        applied_strategy: 'STANDARD',
      },
    },
    library,
  )
  assert.equal(legacyMetaView.isFallback, false)

  // 运行实际清洗策略：策略库名称 + 步骤摘要
  const cleanView = buildRunCleanView(headingRun, library)
  assert.equal(cleanView.present, true)
  assert.equal(cleanView.strategy, 'STRATEGY')
  assert.equal(cleanView.strategyName, '合同清洗')
  assert.equal(cleanView.stepSummary, '基础归一化 → 排除页眉')
  assert.ok(cleanView.displayText.includes('策略库：合同清洗'))
  assert.ok(cleanView.displayText.includes('基础归一化 → 排除页眉'))
  assert.equal(cleanView.isFallback, false)

  // 模板/运行仅有策略库绑定且库中已停用 → 前端库状态推导告警
  const disabledRun = {
    runId: 22,
    status: 'SUCCEEDED',
    clean_config: { strategy: 'STRATEGY', strategy_id: 8, strategy_name: '旧策略' },
  }
  const disabledView = buildRunCleanView(disabledRun, library)
  assert.equal(disabledView.isFallback, true)
  assert.ok(disabledView.fallbackWarning.includes('停用'))
  assert.ok(disabledView.fallbackWarning.includes('STANDARD'))

  // CUSTOM 展示规则数量；无清洗记录按默认口径并标记 present=false
  const customView = buildRunCleanView(
    { runId: 24, clean_config: { strategy: 'CUSTOM', custom_rules: [{ pattern: 'a', replacement: '' }], exclude_patterns: ['^目录$'] } },
    library,
  )
  assert.ok(customView.displayText.includes('自定义规则'))
  assert.ok(customView.displayText.includes('替换 1 条'))
  assert.ok(customView.displayText.includes('排除行 1 条'))
  const legacyView = buildRunCleanView({ runId: 25, status: 'SUCCEEDED' }, library)
  assert.equal(legacyView.present, false)
  assert.ok(legacyView.displayText.includes('历史记录未单独记录'))
  // 模板清洗展示复用 buildCleanView
  const templateView = buildCleanView({ strategy: 'STRATEGY', strategyId: 8, strategyName: '旧策略' }, library)
  assert.equal(templateView.isFallback, true)
  assert.ok(templateView.displayText.includes('策略库：旧策略'))
})

test('静态检查：入口路由/导航/权限、上传 pipeline_id、2 秒轮询、模板抽屉与旧页面保持', () => {
  const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8')

  const view = read('../src/views/KnowledgePipelineView.vue')
  assert.ok(view.includes('knowledge:manage'))
  assert.ok(view.includes('uploadKnowledgeDocument'))
  assert.ok(view.includes('pipelineId'))
  assert.ok(view.includes('setInterval'))
  assert.ok(view.includes('2000'))
  assert.ok(view.includes('PipelineTemplateDrawer'))
  assert.ok(view.includes('PipelineRunDetailDrawer'))
  assert.ok(view.includes('isDefault'))
  assert.ok(view.includes('fetchKnowledgePipelineOptions'))
  assert.ok(view.includes('fetchKnowledgePipelineRuns'))
  assert.ok(view.includes('retryKnowledgePipelineRun'))
  assert.ok(view.includes('replanKnowledgePipelineRun'))
  // 流水线上传页不暴露手动分段参数输入
  assert.ok(!view.includes('chunk_size'))
  assert.ok(!view.includes('clean_config'))

  const router = read('../src/router/index.ts')
  assert.ok(router.includes("path: '/knowledge-pipeline'"))
  assert.ok(router.includes("name: 'knowledge-pipeline'"))
  assert.ok(router.includes("path: '/knowledge'"))
  assert.ok(router.includes("path: '/knowledge-clean'"))

  const shell = read('../src/components/layout/AppShell.vue')
  assert.ok(shell.includes("label: '知识流水线'"))
  assert.ok(shell.includes("to: '/knowledge-pipeline'"))
  assert.ok(shell.includes("allowed.add('/knowledge-pipeline')"))

  const endpoints = read('../src/api/endpoints.ts')
  assert.ok(endpoints.includes("form.append('pipeline_id'"))
  assert.ok(endpoints.includes("'/api/v1/knowledge/pipelines'"))
  assert.ok(endpoints.includes("'/api/v1/knowledge/pipelines/options'"))
  assert.ok(endpoints.includes('/api/v1/knowledge/pipelines/runs'))
  assert.ok(endpoints.includes('/retry'))
  assert.ok(endpoints.includes('/replan'))
  assert.ok(endpoints.includes('replan?: boolean'))
  assert.ok(endpoints.includes("body.replan ? { body }"))

  const labels = read('../src/utils/labels.ts')
  assert.ok(labels.includes('PIPELINE_STAGE_LABELS'))
  assert.ok(labels.includes('PIPELINE_RUN_STATUS_LABELS'))
  assert.ok(labels.includes('PIPELINE_FAILURE_POLICY_LABELS'))
  assert.ok(labels.includes('knowledge_pipeline_created'))
  assert.ok(labels.includes('knowledge_pipeline_updated'))

  const drawer = read('../src/components/knowledge/PipelineTemplateDrawer.vue')
  assert.ok(drawer.includes('buildPipelinePayload'))
  assert.ok(drawer.includes('revisionOf'))
  assert.ok(drawer.includes('COMMON-1409'))
  assert.ok(drawer.includes('COMMON-0422'))
  assert.ok(drawer.includes('isDefault'))
  assert.ok(drawer.includes('平台默认'))

  const decisionPanel = read('../src/components/knowledge/PipelineDecisionPanel.vue')
  assert.ok(decisionPanel.includes('回退'))
  assert.ok(decisionPanel.includes('appliedConfig'))
  assert.ok(decisionPanel.includes('置信度'))
  assert.ok(decisionPanel.includes('Token'))
  assert.ok(decisionPanel.includes('evidenceSummary'))
  assert.ok(!decisionPanel.includes('raw_output'))
  assert.ok(!decisionPanel.includes('JSON.stringify'))

  const runDrawer = read('../src/components/knowledge/PipelineRunDetailDrawer.vue')
  assert.ok(runDrawer.includes('pipelineStageItems'))
  assert.ok(runDrawer.includes('PipelineDecisionPanel'))
  assert.ok(runDrawer.includes('fetchDocumentChunkGroups'))
  assert.ok(runDrawer.includes('重新规划'))
  assert.ok(runDrawer.includes('重试'))
  assert.ok(runDrawer.includes('canRetry'))
  assert.ok(runDrawer.includes('canReplan'))
  // parent_size 保留但明确标注已知限制（仅校验/记录，不参与截断）
  assert.ok(drawer.includes('当前仅校验/记录，切分仍按章节，不按 parent_size 截断'))
  assert.ok(decisionPanel.includes('当前仅校验/记录，切分仍按章节，不按 parent_size 截断'))
  assert.ok(runDrawer.includes('当前仅校验/记录，切分仍按章节，不按 parent_size 截断'))
  // 流水线上传页不传显式 chunk_config/clean_config，仅传 pipeline_id
  assert.ok(!view.includes('chunkConfig:') && !view.includes('cleanConfig:'))
  assert.ok(view.includes('canRetry') && view.includes('canReplan'))
  assert.ok(labels.includes('knowledge_pipeline_deleted'))
  assert.ok(labels.includes('knowledge_pipeline_run_started'))

  // 纯逻辑工具不依赖 @/ 别名，保证 node --test 可直接导入
  const util = read('../src/utils/knowledgePipeline.ts')
  assert.ok(!util.includes("from '@/"))
  assert.ok(util.includes('parseValidationDetails'))
  assert.ok(util.includes('normalizeUploadResult'))

  // 现有知识库/知识加工页面仍保留
  assert.ok(existsSync(new URL('../src/views/KnowledgeView.vue', import.meta.url)))
  assert.ok(existsSync(new URL('../src/views/KnowledgeCleanView.vue', import.meta.url)))
  const knowledgeView = read('../src/views/KnowledgeView.vue')
  assert.ok(knowledgeView.includes('uploadKnowledgeDocument'))
  assert.ok(knowledgeView.includes('previewKnowledgeUpload'))

  // phase2：清洗策略绑定 / 策略库 / 新模式 / 回退展示在页面与抽屉中可用
  assert.ok(drawer.includes('清洗策略绑定'))
  assert.ok(drawer.includes('策略库'))
  assert.ok(drawer.includes('cleanCustomRules'))
  assert.ok(drawer.includes('cleanExcludePatterns'))
  assert.ok(drawer.includes('modeDescription'))
  assert.ok(view.includes('清洗策略'))
  assert.ok(view.includes('cleanLibrary'))
  assert.ok(view.includes('buildRunCleanView'))
  assert.ok(decisionPanel.includes('实际清洗策略'))
  assert.ok(decisionPanel.includes('模式回退'))
  assert.ok(decisionPanel.includes('策略库名称'))
  assert.ok(decisionPanel.includes('不展示正文、提示词或模型原始输出'))
  assert.ok(runDrawer.includes('清洗策略回退'))
  assert.ok(runDrawer.includes('cleanView'))
  assert.ok(runDrawer.includes('fetchDocumentCleanConfig'))
  assert.ok(knowledgeView.includes('策略库：'))
  assert.ok(knowledgeView.includes('fetchDocumentCleanConfig'))
  assert.ok(knowledgeView.includes('cleanResultView'))
  assert.ok(knowledgeView.includes('chunkModeLabel'))
  // v3 契约静态守卫：旧回退字段不再使用；读取 clean_config_binding / clean_result.warnings / adjustments / chunk_adjustment
  assert.ok(!util.includes('clean_config_fallback'))
  assert.ok(!util.includes('runtime_fallback_reason'))
  assert.ok(!util.includes('mode_fallback_reason'))
  assert.ok(!util.includes('no_headings_detected'))
  assert.ok(util.includes('clean_config_binding'))
  assert.ok(util.includes('policySchemaVersion = 2'))
  assert.ok(util.includes('semantic_layout_missing'))
  assert.ok(util.includes('export function modeAdjustmentWarning'))
  assert.ok(util.includes('extractModeRuntimeFallback'))
  assert.ok(runDrawer.includes('fetchDocumentCleanResult'))
  assert.ok(runDrawer.includes('chunkAdjustmentText'))
  assert.ok(knowledgeView.includes('chunkAdjustmentText'))
  assert.ok(knowledgeView.includes('cleanConfigBinding'))
  assert.ok(view.includes('runModeFallbackText'))
})
